"""釘選擷圖：把圖片浮在桌面最上層當參考，可拖曳、縮放、調透明度，隨時關閉。"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from PIL import Image, ImageTk

from . import studio as ui
from .logging_utils import get_logger
from .win32_bridge import copy_image_to_clipboard, cursor_position, get_virtual_screen_rect, monitor_bounds


logger = get_logger("pin")

ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0)
OPACITY_STEPS = (1.0, 0.85, 0.7, 0.5, 0.3)


class PinWindow:
    """
    無邊框、永遠在最上層的圖片視窗。
    左鍵拖曳移動 · 滾輪縮放 · Ctrl＋滾輪調透明度 · 右鍵選單（複製／原始大小／透明度／關閉） · 雙擊或 Esc 關閉。
    圖片以實體像素 1:1 顯示（程式已開啟 Per-Monitor DPI），超過螢幕工作區時先縮到放得下。
    """

    def __init__(
        self,
        root: tk.Misc,
        image: Image.Image,
        title: str = "",
        anchor: tuple[int, int] | None = None,
        on_close: Callable[["PinWindow"], None] | None = None,
    ) -> None:
        self.root = root
        self.image = image.convert("RGB")
        self.title = title
        self.on_close = on_close
        self.closed = False
        self.opacity = 1.0
        self._drag: tuple[int, int, int, int] | None = None
        self._tk_img: ImageTk.PhotoImage | None = None

        self.top = tk.Toplevel(root)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=ui.ACCENT)  # 1px 外框，讓淺色圖片在淺色背景上也看得出邊界
        self.canvas = tk.Canvas(self.top, highlightthickness=0, bd=0, bg=ui.CANVAS, cursor="fleur")
        self.canvas.pack(fill="both", expand=True, padx=1, pady=1)

        # 放在游標所在螢幕：多螢幕時跟著使用者目前看的那一個
        point = anchor or cursor_position() or (self.top.winfo_pointerx(), self.top.winfo_pointery())
        vx, vy, vw, vh = get_virtual_screen_rect()
        if vw <= 0 or vh <= 0:
            vx, vy, vw, vh = 0, 0, self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        desktop = (vx, vy, vx + vw, vy + vh)
        self.work = monitor_bounds(point[0], point[1], desktop, work_area=True)
        wl, wt, wr, wb = self.work
        w, h = self.image.size
        fit = min(1.0, (wr - wl) * 0.8 / w, (wb - wt) * 0.8 / h)
        self.zoom = fit
        self._place_initial(point)
        self._render()

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", None))
        self.canvas.bind("<Double-Button-1>", lambda _e: self.close())
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<ButtonPress-3>", self._show_menu)
        self.top.bind("<Escape>", lambda _e: self.close())
        self.top.bind("<Control-c>", lambda _e: self.copy())
        self.top.bind("<Control-C>", lambda _e: self.copy())
        self.top.deiconify()
        self.top.lift()

    # ---------------- 位置與縮放 ----------------
    def size(self) -> tuple[int, int]:
        w, h = self.image.size
        return max(16, round(w * self.zoom)) + 2, max(16, round(h * self.zoom)) + 2

    def _place_initial(self, point: tuple[int, int]) -> None:
        wl, wt, wr, wb = self.work
        w, h = self.size()
        x = max(wl, min(point[0] - w // 2, wr - w))
        y = max(wt, min(point[1] - h // 2, wb - h))
        self._move_to(x, y)

    def _move_to(self, x: int, y: int) -> None:
        w, h = self.size()
        # 座標前固定用「+」：負值須寫成 +-300，否則 Tk 會當成「距離右緣」
        self.top.geometry(f"{w}x{h}+{int(x)}+{int(y)}")
        self.pos = (int(x), int(y))

    def _render(self) -> None:
        w, h = self.size()
        shown = self.image if self.zoom == 1.0 else self.image.resize(
            (w - 2, h - 2), Image.Resampling.LANCZOS if self.zoom < 1 else Image.Resampling.BICUBIC)
        self._tk_img = ImageTk.PhotoImage(shown)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._tk_img, anchor="nw")
        self.canvas.configure(width=w - 2, height=h - 2)

    def set_zoom(self, zoom: float, around: tuple[int, int] | None = None) -> None:
        """以視窗內某點為中心縮放（預設為左上角），讓指著的地方留在游標下。"""
        zoom = max(ZOOM_STEPS[0], min(ZOOM_STEPS[-1], zoom))
        if abs(zoom - self.zoom) < 1e-6 or self.closed:
            return
        ax, ay = around or (0, 0)
        ratio = zoom / self.zoom
        x, y = self.pos
        self.zoom = zoom
        self._move_to(round(x + ax - ax * ratio), round(y + ay - ay * ratio))
        self._render()

    def step_zoom(self, direction: int, around: tuple[int, int] | None = None) -> None:
        if direction > 0:
            nxt = next((z for z in ZOOM_STEPS if z > self.zoom + 1e-6), ZOOM_STEPS[-1])
        else:
            nxt = next((z for z in reversed(ZOOM_STEPS) if z < self.zoom - 1e-6), ZOOM_STEPS[0])
        self.set_zoom(nxt, around)

    def set_opacity(self, value: float) -> None:
        self.opacity = max(0.2, min(1.0, value))
        try:
            self.top.attributes("-alpha", self.opacity)
        except tk.TclError:
            pass

    # ---------------- 滑鼠操作 ----------------
    def _on_press(self, event: tk.Event) -> None:
        self.top.focus_force()  # 點過釘選圖後才收得到 Esc／Ctrl+C
        self._drag = (event.x_root, event.y_root, *self.pos)

    def _on_drag(self, event: tk.Event) -> None:
        if self._drag is None:
            return
        sx, sy, ox, oy = self._drag
        self._move_to(ox + event.x_root - sx, oy + event.y_root - sy)

    def _on_wheel(self, event: tk.Event) -> None:
        up = event.delta > 0
        if event.state & 0x0004:  # Ctrl：調整透明度
            idx = min(range(len(OPACITY_STEPS)), key=lambda i: abs(OPACITY_STEPS[i] - self.opacity))
            idx = max(0, min(len(OPACITY_STEPS) - 1, idx + (-1 if up else 1)))
            self.set_opacity(OPACITY_STEPS[idx])
            return
        self.step_zoom(1 if up else -1, (event.x, event.y))

    def _show_menu(self, event: tk.Event) -> None:
        menu = tk.Menu(self.top, tearoff=False)
        menu.add_command(label="複製圖片   Ctrl+C", command=self.copy)
        menu.add_command(label="原始大小 100%", command=lambda: self.set_zoom(1.0))
        opacity = tk.Menu(menu, tearoff=False)
        for value in OPACITY_STEPS:
            opacity.add_command(label=f"{int(value * 100)}%", command=lambda v=value: self.set_opacity(v))
        menu.add_cascade(label="透明度", menu=opacity)
        menu.add_separator()
        menu.add_command(label="關閉釘選   Esc／雙擊", command=self.close)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def copy(self) -> bool:
        ok = copy_image_to_clipboard(self.image)
        if not ok:
            logger.warning("釘選圖複製到剪貼簿失敗")
        return ok

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        if self.on_close:
            self.on_close(self)
