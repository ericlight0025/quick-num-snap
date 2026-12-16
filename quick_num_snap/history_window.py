from __future__ import annotations

import copy
import math
import os
from pathlib import Path
import tkinter as tk
from typing import Callable

from PIL import Image, ImageTk

from . import __version__, studio as ui
from .annotator import (
    AnnotationItem,
    AnnotationSession,
    ToolMode,
    get_item_sprite,
    stroke_width_for,
)
from .config import AppConfig
from .logging_utils import get_logger
from .storage import (
    SavedCapture,
    list_recent_captures,
    load_capture_layers,
    rename_capture,
    save_updated_capture_layers,
    update_capture_text,
)
from .win32_bridge import (
    copy_image_to_clipboard,
    copy_text_to_clipboard,
    get_system_dpi_scale,
    monitor_bounds,
    set_ime_enabled,
)


logger = get_logger("editor")

_NUMPAD_MAP = {
    "KP_0": "0",
    "KP_1": "1",
    "KP_2": "2",
    "KP_3": "3",
    "KP_4": "4",
    "KP_5": "5",
    "KP_6": "6",
    "KP_7": "7",
    "KP_8": "8",
    "KP_9": "9",
    "KP_Decimal": ".",
    "KP_Subtract": "-",
    "KP_Add": "+",
    "KP_Divide": "/",
}


class HistoryWindow:
    """主編輯視窗：4K/高 DPI 大畫面、分區對齊設計、F2 快速改檔名、滾輪游標中心縮放平移與可移動標號圖層。"""

    MIN_ZOOM = 0.20
    MAX_ZOOM = 5.00

    def __init__(
        self,
        root: tk.Misc,
        config: AppConfig,
        on_trigger_capture: Callable[[], None] | None = None,
        on_quit_app: Callable[[], None] | None = None,
    ) -> None:
        self.root = root
        self.config = config
        self.on_trigger_capture = on_trigger_capture
        self.on_quit_app = on_quit_app
        self._dpi_scale = self.ui_scale = get_system_dpi_scale()

        self.captures: list[SavedCapture] = []
        self._selected_capture_idx: int | None = None

        self._base_img: Image.Image | None = None
        dpi_default_scale = round(config.default_scale * max(1.0, self._dpi_scale * 0.85), 2)
        self._session = AnnotationSession(default_scale=dpi_default_scale, badge_color=config.badge_color)
        self._undo_stack: list[list[dict]] = []

        # 圖片縮放與平移狀態
        self._zoom_override: float | None = None
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._space_pan_held: bool = False
        self._pan_drag_start: tuple[int, int, float, float] | None = None

        self._disp_scale: float = 1.0
        self._off_x: float = 0.0
        self._off_y: float = 0.0
        self._scaled_base_tk: ImageTk.PhotoImage | None = None
        self._sprite_tks: list[ImageTk.PhotoImage] = []

        # 圖層與工具互動狀態
        self._tool_mode: ToolMode = "badge"
        self._tool_btns: dict[ToolMode, tk.Button] = {}
        self._active_stroke_raw: list[tuple[float, float]] = []
        self._active_stroke_preview: list[tuple[float, float]] = []

        self._mouse_canvas_pos: tuple[int, int] = (200, 150)
        self._hover_layer_idx: int | None = None
        self._selected_layer_idx: int | None = None
        self._dragging_layer_idx: int | None = None
        self._drag_moved: bool = False
        self._drag_offset_img: tuple[float, float] = (0.0, 0.0)

        # 畫布內直接敲多位數字
        self._typing_text: str = ""
        self._typing_img_pos: tuple[float, float] = (0.0, 0.0)
        self._typing_anchor_canvas: tuple[int, int] = (0, 0)

        self._front_timer: str | None = None
        self._status_timer: str | None = None
        self.win = tk.Toplevel(self.root)
        self.win.bind("<Destroy>", self._cancel_timers, add="+")
        self.win.title("Quick Num Snap")
        self._apply_default_large_geometry()
        self.win.configure(bg=ui.CANVAS)
        self._build_ui()
        self._bind_window_shortcuts()
        self.refresh_list()
        self.bring_to_front()

    def _apply_default_large_geometry(self) -> None:
        # 視窗使用主螢幕扣掉工作列後的空間；擷圖座標及標記尺寸仍使用實體像素。
        desktop = (0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight())
        left, top, right, bottom = monitor_bounds(0, 0, desktop, work_area=True)
        sw, sh = right - left, bottom - top
        dpi = self.ui_scale
        win_w = min(round(sw * 0.94), round(1460 * dpi))
        win_h = min(sh - round(58 * dpi), round(980 * dpi))
        s = self.ui_scale = min(dpi, win_w / 820, win_h / 510)
        pos_x = left + (sw - win_w) // 2
        pos_y = top + max(0, (sh - win_h - round(36 * dpi)) // 2)
        self.win.minsize(round(820 * s), round(510 * s))
        self.win.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

    def _bind_window_shortcuts(self) -> None:
        self.win.bind("<F2>", lambda _e: (self._prompt_rename(), "break")[1])
        self.win.bind("<Control-r>", lambda _e: (self._prompt_rename(), "break")[1])
        self.win.bind("<Control-R>", lambda _e: (self._prompt_rename(), "break")[1])
        self.win.bind("<Control-equal>", lambda _e: (self._step_zoom(1), "break")[1])
        self.win.bind("<Control-plus>", lambda _e: (self._step_zoom(1), "break")[1])
        self.win.bind("<Control-KP_Add>", lambda _e: (self._step_zoom(1), "break")[1])
        self.win.bind("<Control-minus>", lambda _e: (self._step_zoom(-1), "break")[1])
        self.win.bind("<Control-KP_Subtract>", lambda _e: (self._step_zoom(-1), "break")[1])
        self.win.bind("<Control-Key-0>", lambda _e: (self._reset_zoom_fit(), "break")[1])
        self.win.bind("<Control-KP_0>", lambda _e: (self._reset_zoom_fit(), "break")[1])
        # 必須寫 Key-1：Tk 會把 <Control-1> 解讀成「Ctrl＋滑鼠左鍵」
        self.win.bind("<Control-Key-1>", lambda _e: (self._set_zoom_100(), "break")[1])
        self.win.bind("<Control-KP_1>", lambda _e: (self._set_zoom_100(), "break")[1])

    def is_visible(self) -> bool:
        return bool(self.win.winfo_exists() and self.win.state() != "withdrawn")

    def _cancel_timers(self, event: tk.Event) -> None:
        if event.widget is self.win:
            for timer in (self._front_timer, self._status_timer):
                if timer:
                    self.win.after_cancel(timer)

    def bring_to_front(self) -> None:
        if not self.win.winfo_exists():
            return
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        if self._front_timer:
            self.win.after_cancel(self._front_timer)
        self._front_timer = self.win.after(260, lambda: self.win.winfo_exists() and self.win.attributes("-topmost", False))
        self.win.focus_force()
        self.editor_canvas.focus_set()

    def focus_and_select(self, target_stem: str | None = None) -> None:
        self.refresh_list(select_stem=target_stem)
        self.bring_to_front()

    def notify_ocr_updated(self, txt_path: Path, new_text: str) -> None:
        # 背景執行緒寫完後，排隊的 Tk 通知可能落後於使用者的下一次儲存。
        try:
            if txt_path.read_text(encoding="utf-8").strip() != new_text.strip():
                return
        except OSError:
            return
        for idx, cap in enumerate(self.captures):
            if cap.txt_path.resolve() == txt_path.resolve():
                untouched = self.text_box.get("1.0", "end-1c").strip() == cap.text.strip()
                cap.text = new_text
                if idx == self._selected_capture_idx and untouched:  # 不蓋掉使用者正在打的內容
                    self.text_box.delete("1.0", "end")
                    if new_text:
                        self.text_box.insert("1.0", new_text)
                    self._update_text_meta_label(new_text)
                break
        self._rebuild_listbox_labels_preserve_selection()

    def _build_ui(self) -> None:
        s = self.ui_scale
        gap = round(8 * s)

        # 操作鈕先配置，長檔名只使用剩餘空間。
        header = tk.Frame(self.win, bg=ui.PANEL, padx=gap * 2, pady=gap + 2)
        header.pack(fill="x")
        ui.symbol(header, "capture", round(25 * s)).pack(side="left")
        tk.Label(header, text="Quick Num Snap", bg=ui.PANEL, fg=ui.TEXT,
                 font=("Segoe UI", -round(16 * s), "bold")).pack(side="left", padx=gap)
        if self.on_trigger_capture:
            ui.button(header, "擷取新圖   PrtSc", self._capture_now, s, glyph="capture",
                      tone="primary").pack(side="right", padx=(gap, 0))
        ui.button(header, "暫存匣", self._open_folder, s, glyph="folder", tone="quiet").pack(side="right")
        self._file_var = tk.StringVar()
        file_label = tk.Label(header, textvariable=self._file_var, bg=ui.PANEL, fg=ui.MUTED,
                              font=ui.font(s, 12), anchor="w", cursor="hand2")
        file_label.pack(side="left", fill="x", expand=True, padx=gap)
        file_label.bind("<Button-1>", lambda _e: self._prompt_rename())
        tk.Frame(self.win, bg=ui.LINE, height=1).pack(fill="x")

        footer = tk.Frame(self.win, bg=ui.SURFACE, padx=gap, pady=2)
        footer.pack(side="bottom", fill="x")
        if self.on_quit_app:
            ui.button(footer, "結束常駐", self.on_quit_app, s, tone="quiet",
                      color=ui.MUTED).pack(side="right")
        tk.Label(footer, text=f"v{__version__}", bg=ui.SURFACE, fg=ui.MUTED,
                 font=ui.font(s, 11)).pack(side="right", padx=gap)
        self._status_var = tk.StringVar()
        self._status_lbl = tk.Label(footer, textvariable=self._status_var, bg=ui.SURFACE,
                                    font=ui.font(s, 12), anchor="w")
        self._status_lbl.pack(side="left")
        self._shortcuts = tk.Label(footer, text="數字鍵直接標記   ·   滾輪縮放   ·   空白鍵＋拖曳平移   ·   Ctrl+Z 復原",
                 bg=ui.SURFACE, fg=ui.MUTED, anchor="w", font=ui.font(s, 11))
        self._shortcuts.pack(side="left", fill="x", expand=True, padx=gap)
        tk.Frame(self.win, bg=ui.LINE, height=1).pack(side="bottom", fill="x")

        # 左側依序顯示暫存縮圖及目前圖片的圖層，兩份清單獨立捲動。
        sidebar = tk.Frame(self.win, bg=ui.PANEL, width=round(240 * s))
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Frame(self.win, bg=ui.LINE, width=1).pack(side="left", fill="y")
        left_header = tk.Frame(sidebar, bg=ui.PANEL, padx=gap + 3, pady=gap)
        left_header.pack(fill="x")
        tk.Label(left_header, text="暫存紀錄", bg=ui.PANEL, fg=ui.TEXT,
                 font=ui.font(s, 13, True)).pack(side="left")
        self._count_var = tk.StringVar()
        tk.Label(left_header, textvariable=self._count_var, bg=ui.PANEL, fg=ui.MUTED,
                 font=ui.font(s, 12)).pack(side="left", padx=3)
        ui.button(left_header, "重新整理", self.refresh_list, s, tone="quiet",
                  color=ui.MUTED).pack(side="right")

        layers = tk.Frame(sidebar, bg=ui.PANEL, height=round(194 * s))
        layers.pack(side="bottom", fill="x")
        layers.pack_propagate(False)
        tk.Frame(layers, bg=ui.LINE, height=1).pack(fill="x")
        layer_header = tk.Frame(layers, bg=ui.PANEL, padx=gap + 3, pady=gap)
        layer_header.pack(fill="x")
        ui.symbol(layer_header, "layers", round(17 * s)).pack(side="left")
        self._layer_count = tk.StringVar()
        tk.Label(layer_header, textvariable=self._layer_count, bg=ui.PANEL, fg=ui.TEXT,
                 font=ui.font(s, 13, True)).pack(side="left", padx=gap)
        ui.button(layer_header, "清空標註", self._clear_all_layers, s, tone="quiet",
                  color=ui.MUTED).pack(side="right")
        layer_body = tk.Frame(layers, bg=ui.PANEL, padx=gap, pady=2)
        layer_body.pack(fill="both", expand=True)
        self._layer_list = tk.Listbox(
            layer_body, relief="flat", bd=0, highlightthickness=0, activestyle="none",
            bg=ui.PANEL, fg=ui.TEXT, selectbackground=ui.SELECT, selectforeground=ui.TEXT,
            selectborderwidth=2, exportselection=False, font=ui.font(s, 14), cursor="hand2",
        )
        self._layer_list.pack(fill="both", expand=True)
        ui.scrolling(self._layer_list)
        self._layer_list.bind("<<ListboxSelect>>", self._select_layer)
        self._layer_indices: list[int] = []
        self._layer_rows = None

        list_frame = tk.Frame(sidebar, bg=ui.PANEL)
        list_frame.pack(fill="both", expand=True)
        self._cards_canvas = tk.Canvas(list_frame, bg=ui.PANEL, highlightthickness=0, bd=0)
        self._cards_canvas.pack(fill="both", expand=True)
        ui.scrolling(self._cards_canvas)
        self._cards_inner = tk.Frame(self._cards_canvas, bg=ui.PANEL)
        self._cards_window = self._cards_canvas.create_window(0, 0, window=self._cards_inner, anchor="nw")
        self._cards_inner.bind(
            "<Configure>",
            lambda _e: self._cards_canvas.configure(scrollregion=self._cards_canvas.bbox("all")),
        )
        self._cards_canvas.bind(
            "<Configure>",
            lambda e: self._cards_canvas.itemconfigure(self._cards_window, width=e.width),
        )
        self._cards_canvas.bind("<MouseWheel>", self._on_cards_wheel)
        self._cards_inner.bind("<MouseWheel>", self._on_cards_wheel)
        self._card_widgets: list[dict] = []
        self._thumb_cache: dict[tuple[str, float], tuple[ImageTk.PhotoImage, tuple[int, int]]] = {}

        # 將縮放與檔案資訊移到畫布下緣，避免和標註工具、複製按鈕爭用寬度。
        paned = tk.PanedWindow(self.win, orient="vertical", bg=ui.LINE, sashwidth=round(5 * s),
                               sashrelief="flat", bd=0, opaqueresize=True)
        paned.pack(fill="both", expand=True)
        img_card = tk.Frame(paned, bg=ui.CANVAS)
        toolbar = tk.Frame(img_card, bg=ui.SURFACE, padx=gap + 3, pady=gap)
        toolbar.pack(fill="x")
        self._tool_btns = ui.tools(toolbar, s, self._set_tool_mode)
        self._refresh_tool_button_styles()
        ui.button(toolbar, "複製圖片", self._copy_selected_image, s, glyph="copy").pack(side="right")
        ui.button(toolbar, "復原", self._undo_layer_edit, s, glyph="undo",
                  tone="quiet").pack(side="left", padx=gap)
        tk.Frame(img_card, bg=ui.LINE, height=1).pack(fill="x")
        zoom = tk.Frame(img_card, bg=ui.SURFACE, padx=gap, pady=2)
        zoom.pack(side="bottom", fill="x")
        ui.button(zoom, "＋", lambda: self._step_zoom(1), s, tone="quiet").pack(side="right")
        self._zoom_btn = ui.button(zoom, "適應", self._toggle_zoom_mode, s, tone="quiet")
        self._zoom_btn.pack(side="right")
        ui.button(zoom, "－", lambda: self._step_zoom(-1), s, tone="quiet").pack(side="right")
        ui.button(zoom, "改名  F2", self._prompt_rename, s, tone="quiet").pack(side="left")
        self._dimensions = tk.StringVar()
        tk.Label(zoom, textvariable=self._dimensions, bg=ui.SURFACE, fg=ui.MUTED,
                 font=ui.font(s, 12)).pack(side="left", padx=gap)
        self.editor_canvas = tk.Canvas(img_card, bg=ui.CANVAS, highlightthickness=0,
                                       bd=0, cursor="tcross", width=1, height=1)
        self.editor_canvas.pack(fill="both", expand=True)
        self.editor_canvas.bind("<Configure>", lambda _e: self._redraw_editor_canvas())
        self.editor_canvas.bind("<ButtonPress-1>", self._on_canvas_left_down)
        self.editor_canvas.bind("<B1-Motion>", self._on_canvas_left_drag)
        self.editor_canvas.bind("<ButtonRelease-1>", self._on_canvas_left_up)
        self.editor_canvas.bind("<ButtonPress-2>", self._on_pan_start)
        self.editor_canvas.bind("<B2-Motion>", self._on_pan_drag)
        self.editor_canvas.bind("<ButtonRelease-2>", self._on_pan_end)
        self.editor_canvas.bind("<ButtonPress-3>", self._on_canvas_right_down)
        self.editor_canvas.bind("<Motion>", self._on_canvas_motion)
        self.editor_canvas.bind("<MouseWheel>", self._on_canvas_wheel)
        self.editor_canvas.bind("<KeyPress>", self._on_canvas_key)
        self.editor_canvas.bind("<KeyRelease-space>", self._on_space_release)
        self.editor_canvas.bind("<FocusIn>", lambda _e: set_ime_enabled(self.editor_canvas.winfo_id(), False))
        self.editor_canvas.bind("<FocusOut>", self._on_canvas_focus_out)

        txt_card = tk.Frame(paned, bg=ui.SURFACE)
        txt_header = tk.Frame(txt_card, bg=ui.PANEL, padx=gap + 4, pady=gap)
        txt_header.pack(fill="x")
        ui.symbol(txt_header, "ocr", round(16 * s)).pack(side="left")
        tk.Label(txt_header, text="辨識文字", bg=ui.PANEL, fg=ui.TEXT,
                 font=ui.font(s, 13, True)).pack(side="left", padx=gap)
        ui.button(txt_header, "複製文字", self._copy_selected_text, s, glyph="copy").pack(side="right")
        ui.button(txt_header, "儲存修改", self._save_edited_text, s, tone="quiet").pack(side="right", padx=gap)
        self._text_meta_var = tk.StringVar()
        tk.Label(txt_header, textvariable=self._text_meta_var, bg=ui.PANEL, fg=ui.MUTED,
                 font=ui.font(s, 12)).pack(side="left")
        txt_wrap = tk.Frame(txt_card, bg=ui.SURFACE)
        txt_wrap.pack(fill="both", expand=True)
        self.text_box = ui.text_area(txt_wrap, s)
        self.text_box.bind("<FocusOut>", lambda _e: self._auto_save_text_quietly())
        self.text_box.bind("<KeyRelease>", lambda _e: self._update_text_meta_label(self.text_box.get("1.0", "end-1c")))
        paned.add(img_card, minsize=round(225 * s), stretch="always")
        paned.add(txt_card, minsize=round(105 * s), height=round(178 * s), stretch="never")

    def _sync_layers(self) -> None:
        # 清單從最上層開始，螢光筆固定墊底；滑鼠移動時不重建相同的清單。
        items = self._session.items
        rows = tuple((it.kind, it.text) for it in items)
        box = self._layer_list
        if rows != self._layer_rows:
            self._layer_rows = rows
            self._layer_indices = self._session.ordered_indices_for_render()[::-1]
            self._layer_count.set(f"圖層   {len(rows)}")
            box.delete(0, "end")
            names = {"pen": "紅筆", "highlighter": "螢光筆", "number": "數字", "badge": "序號"}
            colors = {"pen": "#FF9396", "highlighter": "#F9D86A"}
            for i in self._layer_indices:
                kind, text = rows[i]
                box.insert("end", f"  {i + 1:02}     {names.get(kind, kind)}    {text}")
                box.itemconfigure("end", fg=colors.get(kind, ui.TEXT))
            if not rows:
                box.insert("end", "  尚無標註")
                box.itemconfigure(0, fg=ui.MUTED)
        idx = self._selected_layer_idx
        selected = (self._layer_indices.index(idx),) if idx in self._layer_indices else ()
        if box.curselection() != selected:
            box.selection_clear(0, "end")
            if selected:
                box.selection_set(selected[0])
                box.see(selected[0])

    def _select_layer(self, _event: tk.Event) -> None:
        selected = self._layer_list.curselection()
        if not selected or selected[0] >= len(self._layer_indices):
            self._layer_list.selection_clear(0, "end")
            return
        # 先記住原本的圖層，再結算可能新增一層的數字輸入。
        idx = self._layer_indices[selected[0]]
        self._set_tool_mode("badge")
        self._selected_layer_idx = idx
        self._redraw_editor_canvas()
        # Windows Tk 的 Listbox 在選取事件後仍會取得焦點。待該次事件處理完畢，
        # 再將方向鍵、Delete 與 Ctrl+Z 交回畫布。
        self.editor_canvas.after_idle(self.editor_canvas.focus_set)

    def _update_text_meta_label(self, content: str) -> None:
        cleaned = (content or "").strip()
        if not cleaned:
            self._text_meta_var.set("無文字")
            return
        lines = len(cleaned.splitlines())
        chars = len(cleaned)
        self._text_meta_var.set(f"{lines} 行  ·  {chars} 字")

    # ---------------- F2 快速重新命名對話框 ----------------
    def _prompt_rename(self) -> None:
        if self._selected_capture_idx is None or not (0 <= self._selected_capture_idx < len(self.captures)):
            return
        cap = self.captures[self._selected_capture_idx]
        s = self.ui_scale
        border_px = max(1, int(round(s)))

        dlg = tk.Toplevel(self.win)
        dlg.title("重新命名圖片")
        dlg.configure(bg=ui.PANEL)
        dlg.transient(self.win)
        dlg.resizable(False, False)

        dw = int(440 * s)
        dh = int(170 * s)
        wx = self.win.winfo_rootx() + max(20, (self.win.winfo_width() - dw) // 2)
        wy = self.win.winfo_rooty() + max(20, (self.win.winfo_height() - dh) // 3)
        dlg.geometry(f"{dw}x{dh}+{wx}+{wy}")

        wrap = tk.Frame(
            dlg,
            bg=ui.PANEL,
            padx=int(20 * s),
            pady=int(16 * s),
            highlightbackground=ui.LINE,
            highlightthickness=border_px,
        )
        wrap.pack(fill="both", expand=True)

        tk.Label(
            wrap,
            text="重新命名圖片（同步更新 .png 與 .txt）",
            bg=ui.PANEL,
            fg=ui.TEXT,
            font=("Microsoft JhengHei UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, int(10 * s)))

        name_var = tk.StringVar(value=cap.stem)
        entry = tk.Entry(
            wrap,
            textvariable=name_var,
            bg=ui.SURFACE,
            fg=ui.TEXT,
            insertbackground=ui.ACCENT,
            selectbackground=ui.PRIMARY,
            selectforeground="#FFFFFF",
            relief="flat",
            highlightbackground=ui.LINE,
            highlightcolor=ui.ACCENT,
            highlightthickness=border_px,
            font=("Microsoft JhengHei UI", 10),
        )
        entry.pack(fill="x", ipady=int(5 * s))

        err_var = tk.StringVar(value="")
        btn_row = tk.Frame(wrap, bg=ui.PANEL)
        btn_row.pack(fill="x", pady=(int(12 * s), 0))

        tk.Label(
            btn_row,
            textvariable=err_var,
            bg=ui.PANEL,
            fg="#F87171",
            font=("Microsoft JhengHei UI", 9),
            anchor="w",
        ).pack(side="left")

        def _confirm() -> None:
            # 全域熱鍵與 --history 訊息不受 Tk 的 grab_set 限制。
            idx = self._selected_capture_idx
            if idx is None or idx >= len(self.captures) or self.captures[idx] is not cap:
                _cancel()
                self._flash_status("目前擷圖已變更，請重新選取後改名", is_error=True)
                return
            raw_new = name_var.get().strip()
            try:
                updated = rename_capture(cap, raw_new)
            except (ValueError, FileExistsError, OSError) as exc:
                err_var.set(str(exc))
                entry.focus_set()
                return

            self.captures[idx] = updated
            self._rebuild_listbox_labels_preserve_selection()
            self._update_file_meta_label(updated)
            dlg.destroy()
            self._flash_status(f"已重新命名為 {updated.png_path.name}", is_error=False)
            self.editor_canvas.focus_set()

        def _cancel() -> None:
            dlg.destroy()
            self.editor_canvas.focus_set()

        ui.button(btn_row, "確定 (Enter)", _confirm, s, tone="primary").pack(
            side="right", padx=(int(8 * s), 0)
        )
        ui.button(btn_row, "取消 (Esc)", _cancel, s).pack(side="right")

        entry.bind("<Return>", lambda _e: (_confirm(), "break")[1])
        entry.bind("<KP_Enter>", lambda _e: (_confirm(), "break")[1])
        dlg.bind("<Escape>", lambda _e: (_cancel(), "break")[1])

        dlg.grab_set()
        entry.focus_set()
        entry.selection_range(0, "end")

    # ---------------- 清單載入與切換 ----------------
    def refresh_list(self, select_stem: str | None = None) -> None:
        self.flush_pending_edits()
        temp_dir = self.config.resolved_temp_dir()
        self.captures = list_recent_captures(temp_dir, limit=self.config.max_temp_items)
        self._count_var.set(f"({len(self.captures)})")
        self._populate_listbox()

        if not self.captures:
            self._selected_capture_idx = None
            self._base_img = None
            self._session.clear_all()
            self._file_var.set("尚無擷圖")
            self._dimensions.set("")
            self._selected_layer_idx = None
            self._update_text_meta_label("")
            self._redraw_editor_canvas()
            self.text_box.delete("1.0", "end")
            return

        target_idx = 0
        if select_stem:
            for idx, cap in enumerate(self.captures):
                if cap.stem == select_stem:
                    target_idx = idx
                    break

        self._load_capture_into_editor(target_idx)
        self._scroll_card_into_view(target_idx)

    # ---------------- 縮圖卡片清單 ----------------
    @staticmethod
    def pick_readable_snippet(text: str, max_len: int = 22) -> str:
        """從 OCR 文字挑出第一行「讀得懂」的內容，略過工具列、圖示辨識出的亂碼短行。"""
        for raw in (text or "").splitlines():
            line = " ".join(raw.split())
            if not line:
                continue
            meaningful = sum(1 for ch in line if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
            cjk = sum(1 for ch in line if "\u4e00" <= ch <= "\u9fff")
            non_space = sum(1 for ch in line if not ch.isspace())
            if non_space == 0:
                continue
            ratio = meaningful / non_space
            long_enough = cjk >= 2 or meaningful >= 5
            if ratio >= 0.7 and long_enough:
                return line if len(line) <= max_len else line[:max_len] + "…"
        return ""

    @staticmethod
    def _date_group_label(dt) -> str:
        from datetime import date, timedelta

        d = dt.date()
        today = date.today()
        if d == today:
            return "今天"
        if d == today - timedelta(days=1):
            return "昨天"
        return d.strftime("%m/%d")

    def _get_thumbnail(self, cap: SavedCapture) -> tuple[ImageTk.PhotoImage | None, tuple[int, int]]:
        s = self.ui_scale
        try:
            mtime = cap.png_path.stat().st_mtime
        except OSError:
            return None, (0, 0)
        key = (str(cap.png_path), mtime)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached
        box_w, box_h = int(65 * s), int(44 * s)
        try:
            with Image.open(cap.png_path) as im:
                orig_size = im.size
                im = im.convert("RGB")
                im.thumbnail((box_w, box_h), Image.Resampling.LANCZOS)
                canvas_img = Image.new("RGB", (box_w, box_h), (21, 21, 25))
                canvas_img.paste(im, ((box_w - im.width) // 2, (box_h - im.height) // 2))
            tk_img = ImageTk.PhotoImage(canvas_img)
        except Exception as exc:
            logger.debug("建立縮圖失敗 %s：%s", cap.png_path, exc)
            return None, (0, 0)
        self._thumb_cache[key] = (tk_img, orig_size)
        return tk_img, orig_size

    @staticmethod
    def _count_layers(cap: SavedCapture) -> int:
        from .storage import layers_json_path_for
        import json as _json

        p = layers_json_path_for(cap.png_path.parent, cap.stem)
        if not p.exists():
            return 0
        try:
            data = _json.loads(p.read_text(encoding="utf-8"))
            items = data.get("items") if isinstance(data, dict) else data
            return len(items or [])
        except Exception:
            return 0

    def _bind_card_events(self, widget: tk.Misc, idx: int) -> None:
        widget.bind("<Button-1>", lambda _e, i=idx: self._on_card_click(i))
        widget.bind("<Double-Button-1>", lambda _e, i=idx: self._on_card_double_click(i))
        widget.bind("<Enter>", lambda _e, i=idx: self._set_card_hover(i, True))
        widget.bind("<Leave>", lambda _e, i=idx: self._set_card_hover(i, False))
        widget.bind("<MouseWheel>", self._on_cards_wheel)

    def _populate_listbox(self) -> None:
        for child in self._cards_inner.winfo_children():
            child.destroy()
        self._card_widgets = []
        s = self.ui_scale

        last_group = None
        for idx, cap in enumerate(self.captures):
            group = self._date_group_label(cap.created_at)
            if group != last_group:
                last_group = group
                hdr = tk.Frame(self._cards_inner, bg=ui.PANEL, padx=int(14 * s), pady=int(8 * s))
                hdr.pack(fill="x")
                tk.Label(
                    hdr,
                    text=group,
                    bg=ui.PANEL,
                    fg=ui.MUTED,
                    font=ui.font(s, 12, True),
                ).pack(side="left")
                tk.Frame(hdr, bg=ui.LINE, height=max(1, int(round(s)))).pack(
                    side="left", fill="x", expand=True, padx=(int(8 * s), 0), pady=(int(2 * s), 0)
                )
                hdr.bind("<MouseWheel>", self._on_cards_wheel)

            is_custom = not cap.stem.startswith("snap_")
            title = cap.stem if is_custom else cap.created_at.strftime("%H:%M:%S")
            if len(title) > 18:
                title = title[:18] + "…"

            thumb, orig_size = self._get_thumbnail(cap)
            snippet = self.pick_readable_snippet(cap.text)
            if not snippet:
                dims = f"{orig_size[0]}×{orig_size[1]}" if orig_size[0] else ""
                snippet = dims if not is_custom else f"{cap.created_at.strftime('%H:%M')}  ·  {dims}"
            elif is_custom:
                snippet = f"{cap.created_at.strftime('%H:%M')}  ·  {snippet}"
            layer_count = self._count_layers(cap)

            card = tk.Frame(self._cards_inner, bg=ui.PANEL, cursor="hand2")
            card.pack(fill="x", padx=int(6 * s), pady=(0, int(2 * s)))

            accent = tk.Frame(card, bg=ui.PANEL, width=int(3 * s))
            accent.pack(side="left", fill="y")

            body = tk.Frame(card, bg=ui.PANEL, padx=int(8 * s), pady=int(7 * s))
            body.pack(side="left", fill="both", expand=True)

            thumb_lbl = tk.Label(
                body,
                image=thumb if thumb is not None else "",
                text="" if thumb is not None else "無預覽",
                bg=ui.CANVAS,
                fg="#475569",
                bd=0,
                highlightthickness=max(1, int(round(s))),
                highlightbackground=ui.LINE,
            )
            thumb_lbl.pack(side="left")

            info = tk.Frame(body, bg=ui.PANEL, padx=int(6 * s))
            info.pack(side="left", fill="both", expand=True)

            title_row = tk.Frame(info, bg=ui.PANEL)
            title_row.pack(fill="x", pady=(int(4 * s), int(2 * s)))

            title_lbl = tk.Label(
                title_row,
                text=title,
                bg=ui.PANEL,
                fg=ui.TEXT,
                font=ui.font(s, 13, True),
                anchor="w",
            )
            title_lbl.pack(side="left")

            pill = None
            if layer_count > 0:
                pill = tk.Label(
                    title_row,
                    text=f" {layer_count} ",
                    bg=ui.ACCENT,
                    fg=ui.CANVAS,
                    font=ui.font(s, 11, True),
                )
                pill.pack(side="right")

            sub_lbl = tk.Label(
                info,
                text=snippet,
                bg=ui.PANEL,
                fg=ui.MUTED,
                font=ui.font(s, 11),
                anchor="w",
            )
            sub_lbl.pack(fill="x")

            bg_widgets = [card, body, info, title_row, title_lbl, sub_lbl]
            for w in bg_widgets + [accent, thumb_lbl] + ([pill] if pill else []):
                self._bind_card_events(w, idx)

            self._card_widgets.append({"card": card, "accent": accent, "bg": bg_widgets, "hover": False})

        self._refresh_card_styles()

    def _refresh_card_styles(self) -> None:
        for idx, entry in enumerate(self._card_widgets):
            selected = idx == self._selected_capture_idx
            if selected:
                bg, accent = ui.SELECT, ui.ACCENT
            elif entry["hover"]:
                bg, accent = ui.BUTTON, ui.BUTTON
            else:
                bg, accent = ui.PANEL, ui.PANEL
            entry["accent"].configure(bg=accent)
            for w in entry["bg"]:
                w.configure(bg=bg)

    def _set_card_hover(self, idx: int, on: bool) -> None:
        if 0 <= idx < len(self._card_widgets):
            self._card_widgets[idx]["hover"] = on
            self._refresh_card_styles()

    def flush_pending_edits(self) -> None:
        """離開目前這張圖之前，先存下打到一半的數字與尚未儲存的文字修改。"""
        if self._typing_text:
            self._commit_typing_in_editor(sync_clipboard=False)
        self._auto_save_text_quietly()

    def _on_card_click(self, idx: int) -> None:
        if idx != self._selected_capture_idx:
            self.flush_pending_edits()
            self._load_capture_into_editor(idx)
        self._refresh_card_styles()

    def _on_card_double_click(self, idx: int) -> None:
        self._on_card_click(idx)
        self._prompt_rename()

    def _on_cards_wheel(self, event: tk.Event) -> str:
        self._cards_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _scroll_card_into_view(self, idx: int) -> None:
        if not (0 <= idx < len(self._card_widgets)):
            return
        self._cards_inner.update_idletasks()
        card = self._card_widgets[idx]["card"]
        total_h = max(1, self._cards_inner.winfo_height())
        view_h = max(1, self._cards_canvas.winfo_height())
        top = card.winfo_y()
        bottom = top + card.winfo_height()
        cur_top = self._cards_canvas.canvasy(0)
        if top < cur_top:
            self._cards_canvas.yview_moveto(top / total_h)
        elif bottom > cur_top + view_h:
            self._cards_canvas.yview_moveto(max(0.0, (bottom - view_h) / total_h))

    def _rebuild_listbox_labels_preserve_selection(self) -> None:
        self._populate_listbox()

    def _load_capture_into_editor(self, idx: int) -> None:
        if not (0 <= idx < len(self.captures)):
            return
        self._typing_text = ""
        self._zoom_override = None
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._selected_capture_idx = idx
        cap = self.captures[idx]
        if getattr(self, "_card_widgets", None):
            self._refresh_card_styles()

        try:
            base_img, session = load_capture_layers(cap, default_badge_color=self.config.badge_color)
            if not session.items:
                session.current_scale = round(self.config.default_scale * max(1.0, self._dpi_scale * 0.85), 2)
            self._base_img = base_img
            self._session = session
        except Exception as exc:
            self._base_img = None
            self._session.clear_all()
            self._flash_status(f"載入失敗: {exc}", is_error=True)

        self._active_stroke_raw.clear()
        self._active_stroke_preview.clear()
        self._drag_moved = False
        self._pan_drag_start = None
        self._undo_stack.clear()
        self._hover_layer_idx = None
        self._selected_layer_idx = len(self._session.items) - 1 if self._session.items else None
        self._dragging_layer_idx = None

        self._update_file_meta_label(cap)

        self.text_box.delete("1.0", "end")
        if cap.text:
            self.text_box.insert("1.0", cap.text)
        self._update_text_meta_label(cap.text)

        self._redraw_editor_canvas()
        self.editor_canvas.focus_set()

    def _update_file_meta_label(self, cap: SavedCapture) -> None:
        dims = f"{self._base_img.width}×{self._base_img.height}" if self._base_img else ""
        self._file_var.set(cap.png_path.name)
        self._dimensions.set(f"{dims} px" if dims else "")

    # ---------------- 圖片放大縮小與平移控制 ----------------
    def _compute_fit_scale(self, cw: int, ch: int) -> float:
        if self._base_img is None:
            return 1.0
        orig_w, orig_h = self._base_img.size
        pad = int(20 * self.ui_scale)
        avail_w = max(60, cw - pad * 2)
        avail_h = max(60, ch - pad * 2)
        max_auto_zoom = min(1.6, max(1.0, self.ui_scale * 0.8))
        return min(avail_w / orig_w, avail_h / orig_h, max_auto_zoom)

    def _reset_zoom_fit(self) -> None:
        self._zoom_override = None
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._redraw_editor_canvas()
        self.editor_canvas.focus_set()

    def _set_zoom_100(self) -> None:
        self._zoom_override = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._redraw_editor_canvas()
        self.editor_canvas.focus_set()

    def _toggle_zoom_mode(self) -> None:
        if self._zoom_override is None:
            self._set_zoom_100()
        else:
            self._reset_zoom_fit()

    def _step_zoom(self, direction: int, anchor_canvas: tuple[int, int] | None = None) -> None:
        if self._base_img is None:
            return
        cw = max(120, self.editor_canvas.winfo_width())
        ch = max(120, self.editor_canvas.winfo_height())
        old_s = self._disp_scale if self._disp_scale > 0 else self._compute_fit_scale(cw, ch)
        factor = 1.18 if direction > 0 else (1.0 / 1.18)
        new_s = round(max(self.MIN_ZOOM, min(self.MAX_ZOOM, old_s * factor)), 4)

        # 以滑鼠游標（或畫布中心）為錨點縮放，放大時焦點不跑掉
        mx, my = anchor_canvas if anchor_canvas is not None else (cw // 2, ch // 2)
        ix, iy = self._canvas_to_image_coords(mx, my)
        orig_w, orig_h = self._base_img.size
        self._pan_x = mx - ix * new_s - (cw - orig_w * new_s) / 2.0
        self._pan_y = my - iy * new_s - (ch - orig_h * new_s) / 2.0

        self._zoom_override = new_s
        self._redraw_editor_canvas()

    def _on_pan_start(self, event: tk.Event) -> None:
        self.editor_canvas.focus_set()
        self._pan_drag_start = (event.x, event.y, self._pan_x, self._pan_y)
        self.editor_canvas.configure(cursor="fleur")

    def _on_pan_drag(self, event: tk.Event) -> None:
        if self._pan_drag_start is None:
            return
        sx, sy, px0, py0 = self._pan_drag_start
        self._pan_x = px0 + (event.x - sx)
        self._pan_y = py0 + (event.y - sy)
        self._redraw_editor_canvas()

    def _on_pan_end(self, _event: tk.Event) -> None:
        self._pan_drag_start = None
        self.editor_canvas.configure(cursor="tcross")

    def _on_canvas_focus_out(self, event: tk.Event) -> None:
        set_ime_enabled(self.editor_canvas.winfo_id(), True)
        self._on_space_release(event)  # 焦點離開後收不到放開空白鍵，避免卡在平移模式

    def _on_space_release(self, _event: tk.Event) -> None:
        self._space_pan_held = False
        if self._pan_drag_start is not None:
            self._pan_drag_start = None
            self.editor_canvas.configure(cursor="tcross")

    # ---------------- 座標轉換與視口裁切高速渲染 ----------------
    def _canvas_to_image_coords(self, cx: float, cy: float) -> tuple[float, float]:
        if self._disp_scale <= 0:
            return (0.0, 0.0)
        return ((cx - self._off_x) / self._disp_scale, (cy - self._off_y) / self._disp_scale)

    def _is_inside_image(self, ix: float, iy: float) -> bool:
        if self._base_img is None:
            return False
        return 0.0 <= ix <= float(self._base_img.width) and 0.0 <= iy <= float(self._base_img.height)

    def _redraw_editor_canvas(self) -> None:
        self._sync_layers()
        self.editor_canvas.delete("all")
        self._sprite_tks.clear()

        cw = max(120, self.editor_canvas.winfo_width())
        ch = max(120, self.editor_canvas.winfo_height())

        if self._base_img is None:
            self._zoom_btn.configure(text="適應")
            self.editor_canvas.create_text(
                cw // 2, ch // 2 - 16, text="擷取第一張圖片", fill=ui.TEXT,
                font=ui.font(self.ui_scale, 18, True),
            )
            self.editor_canvas.create_text(
                cw // 2, ch // 2 + 16, text="按 PrtSc 框選畫面，開始標註與辨識文字",
                fill=ui.MUTED, font=ui.font(self.ui_scale),
            )
            return

        orig_w, orig_h = self._base_img.size
        if self._zoom_override is not None:
            self._disp_scale = self._zoom_override
            pct = int(round(self._disp_scale * 100))
            self._zoom_btn.configure(text=f"{pct}%")
        else:
            self._disp_scale = self._compute_fit_scale(cw, ch)
            pct = int(round(self._disp_scale * 100))
            self._zoom_btn.configure(text=f"適應 ({pct}%)")

        s = self._disp_scale
        disp_w = orig_w * s
        disp_h = orig_h * s
        self._off_x = (cw - disp_w) / 2.0 + self._pan_x
        self._off_y = (ch - disp_h) / 2.0 + self._pan_y

        self.editor_canvas.create_rectangle(
            self._off_x - 1,
            self._off_y - 1,
            self._off_x + disp_w + 1,
            self._off_y + disp_h + 1,
            outline=ui.LINE,
            width=max(1, int(round(self.ui_scale))),
        )

        # 僅裁切並縮放畫布可見範圍（Viewport Clipping），即使 4K 圖放大到 500% 依然零延遲
        vis_cx0 = max(0.0, self._off_x)
        vis_cy0 = max(0.0, self._off_y)
        vis_cx1 = min(float(cw), self._off_x + disp_w)
        vis_cy1 = min(float(ch), self._off_y + disp_h)

        if vis_cx1 > vis_cx0 and vis_cy1 > vis_cy0:
            src_x0 = max(0, int(math.floor((vis_cx0 - self._off_x) / s)))
            src_y0 = max(0, int(math.floor((vis_cy0 - self._off_y) / s)))
            src_x1 = min(orig_w, int(math.ceil((vis_cx1 - self._off_x) / s)))
            src_y1 = min(orig_h, int(math.ceil((vis_cy1 - self._off_y) / s)))

            if src_x1 > src_x0 and src_y1 > src_y0:
                sub_img = self._base_img.crop((src_x0, src_y0, src_x1, src_y1))
                target_w = max(1, int(round((src_x1 - src_x0) * s)))
                target_h = max(1, int(round((src_y1 - src_y0) * s)))
                if (target_w, target_h) != sub_img.size:
                    resample = Image.Resampling.NEAREST if s >= 2.5 else (
                        Image.Resampling.BICUBIC if s > 1.0 else Image.Resampling.LANCZOS
                    )
                    sub_img = sub_img.resize((target_w, target_h), resample)
                self._scaled_base_tk = ImageTk.PhotoImage(sub_img)
                draw_x = int(round(self._off_x + src_x0 * s))
                draw_y = int(round(self._off_y + src_y0 * s))
                self.editor_canvas.create_image(draw_x, draw_y, image=self._scaled_base_tk, anchor="nw")

        for idx in self._session.ordered_indices_for_render():
            item = self._session.items[idx]
            cx = int(round(self._off_x + item.x * s))
            cy = int(round(self._off_y + item.y * s))

            sprite = get_item_sprite(item, hex_color=self._session.badge_color, active_typing=False)
            if abs(s - 1.0) > 0.005:
                sw = max(1, int(round(sprite.width * s)))
                sh = max(1, int(round(sprite.height * s)))
                sprite_disp = sprite.resize((sw, sh), Image.Resampling.LANCZOS)
            else:
                sprite_disp = sprite

            hw_sp = sprite_disp.width // 2
            hh_sp = sprite_disp.height // 2
            if (cx + hw_sp) < -50 or (cy + hh_sp) < -50 or (cx - hw_sp) > cw + 50 or (cy - hh_sp) > ch + 50:
                continue

            tk_sp = ImageTk.PhotoImage(sprite_disp)
            self._sprite_tks.append(tk_sp)
            self.editor_canvas.create_image(cx, cy, image=tk_sp, anchor="center")

            if idx == self._selected_layer_idx or idx == self._hover_layer_idx:
                hw = hw_sp + int(4 * self.ui_scale)
                hh = hh_sp + int(4 * self.ui_scale)
                color = "#FACC15" if idx == self._selected_layer_idx else "#38BDF8"
                self.editor_canvas.create_rectangle(
                    cx - hw,
                    cy - hh,
                    cx + hw,
                    cy + hh,
                    outline=color,
                    width=max(2, int(round(1.5 * self.ui_scale))),
                    dash=(4, 3),
                )

        if self._typing_text:
            preview = AnnotationItem(
                kind="number",
                text=self._typing_text,
                x=self._typing_img_pos[0],
                y=self._typing_img_pos[1],
                scale=self._session.current_scale,
            )
            sprite = get_item_sprite(preview, hex_color=self._session.badge_color, active_typing=True)
            if abs(s - 1.0) > 0.005:
                sw = max(1, int(round(sprite.width * s)))
                sh = max(1, int(round(sprite.height * s)))
                sprite = sprite.resize((sw, sh), Image.Resampling.LANCZOS)
            tk_sp = ImageTk.PhotoImage(sprite)
            self._sprite_tks.append(tk_sp)
            cx = int(round(self._off_x + preview.x * s))
            cy = int(round(self._off_y + preview.y * s))
            self.editor_canvas.create_image(cx, cy, image=tk_sp, anchor="center")

    # ---------------- 工具模式、圖層拖曳、筆畫繪製、縮放、方向鍵微調 ----------------
    def _set_tool_mode(self, mode: ToolMode) -> None:
        if self._typing_text:
            self._commit_typing_in_editor()
        if self._dragging_layer_idx is not None:
            self._finish_layer_drag()
        self._tool_mode = mode
        self._active_stroke_raw.clear()  # 畫到一半切換工具：放棄未完成的筆畫
        self._active_stroke_preview.clear()
        self._hover_layer_idx = None
        self._refresh_tool_button_styles()
        self._redraw_editor_canvas()
        self.editor_canvas.focus_set()

    def _refresh_tool_button_styles(self) -> None:
        ui.select_tool(self._tool_btns, self._tool_mode)

    def _invalidate_thumb_cache_for(self, png_path: Path) -> None:
        p_str = str(png_path)
        stale_keys = [k for k in self._thumb_cache if k[0] == p_str]
        for k in stale_keys:
            self._thumb_cache.pop(k, None)

    def _push_undo_snapshot(self) -> None:
        self._undo_stack.append(copy.deepcopy(self._session.to_list()))
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)

    def _persist_layers_and_sync_clipboard(self, msg: str = "已更新圖層並同步剪貼簿", *, sync_clipboard: bool = True) -> None:
        if self._selected_capture_idx is None or self._base_img is None:
            return
        cap = self.captures[self._selected_capture_idx]
        final_img = save_updated_capture_layers(cap, self._base_img, self._session)
        self._invalidate_thumb_cache_for(cap.png_path)
        self._rebuild_listbox_labels_preserve_selection()
        self._update_file_meta_label(cap)
        if not sync_clipboard:
            return
        copied = copy_image_to_clipboard(final_img)
        if copied:
            self._flash_status(msg, is_error=False)
        else:
            logger.warning("更新圖層後寫入剪貼簿失敗 (%s)", cap.stem)
            self._flash_status("圖層已存檔，但剪貼簿忙碌未同步（請點「複製圖片」重試）", is_error=True)

    def _draw_live_stroke_in_editor(self) -> None:
        self.editor_canvas.delete("live_stroke")
        if not self._active_stroke_preview:
            return
        s = self._disp_scale
        is_hl = self._tool_mode == "highlighter"
        width_px = max(2, int(round(stroke_width_for(self._tool_mode, self._session.current_scale) * s)))
        color = "#FACC15" if is_hl else "#EF4444"
        stipple = "gray50" if is_hl else ""

        pts = [(self._off_x + px * s, self._off_y + py * s) for (px, py) in self._active_stroke_preview]
        if len(pts) == 1:
            r = width_px / 2.0
            x0, y0 = pts[0]
            self.editor_canvas.create_oval(
                x0 - r, y0 - r, x0 + r, y0 + r,
                fill=color, outline="", stipple=stipple, tags="live_stroke",
            )
        else:
            flat = [coord for pt in pts for coord in pt]
            self.editor_canvas.create_line(
                *flat,
                fill=color,
                width=width_px,
                capstyle=tk.ROUND,
                joinstyle=tk.ROUND,
                stipple=stipple,
                tags="live_stroke",
            )

    def _on_canvas_motion(self, event: tk.Event) -> None:
        self._mouse_canvas_pos = (event.x, event.y)
        if self._base_img is None or self._pan_drag_start is not None:
            return

        if self._typing_text:
            dist = math.hypot(event.x - self._typing_anchor_canvas[0], event.y - self._typing_anchor_canvas[1])
            if dist > 26.0 * self.ui_scale:
                self._commit_typing_in_editor()

        if self._space_pan_held:
            self.editor_canvas.configure(cursor="hand2")
            return

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        if self._is_inside_image(ix, iy):
            if self._tool_mode in ("pen", "highlighter"):
                hit = None
                self.editor_canvas.configure(cursor="pencil" if self._tool_mode == "pen" else "tcross")
            else:
                hit = self._session.hit_test(ix, iy)
                self.editor_canvas.configure(cursor="fleur" if hit is not None else "tcross")
        else:
            hit = None
            self.editor_canvas.configure(cursor="arrow")

        if hit != self._hover_layer_idx:
            self._hover_layer_idx = hit
            self._redraw_editor_canvas()

    def _on_canvas_left_down(self, event: tk.Event) -> None:
        self.editor_canvas.focus_set()
        if self._base_img is None:
            return
        if self._space_pan_held:
            self._on_pan_start(event)
            return

        if self._typing_text:
            self._commit_typing_in_editor()

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        if not self._is_inside_image(ix, iy):
            self._selected_layer_idx = None
            self._redraw_editor_canvas()
            return

        if self._tool_mode in ("pen", "highlighter"):
            self._selected_layer_idx = None
            self._active_stroke_raw = [(ix, iy)]
            self._active_stroke_preview = [(ix, iy)]
            self._draw_live_stroke_in_editor()
            return

        hit_idx = self._session.hit_test(ix, iy)
        if hit_idx is not None:
            self._push_undo_snapshot()
            item = self._session.items[hit_idx]
            self._selected_layer_idx = hit_idx
            self._dragging_layer_idx = hit_idx
            self._drag_moved = False
            self._drag_offset_img = (item.x - ix, item.y - iy)
            self.editor_canvas.configure(cursor="fleur")
            self._redraw_editor_canvas()
        else:
            self._push_undo_snapshot()
            self._session.add_badge(ix, iy)
            self._selected_layer_idx = len(self._session.items) - 1
            self._hover_layer_idx = self._selected_layer_idx
            self.editor_canvas.configure(cursor="fleur")
            self._redraw_editor_canvas()
            self._persist_layers_and_sync_clipboard("已新增序號並複製圖片")

    def _on_canvas_left_drag(self, event: tk.Event) -> None:
        self._mouse_canvas_pos = (event.x, event.y)
        if self._pan_drag_start is not None:
            self._on_pan_drag(event)
            return
        if self._base_img is None:
            return

        if self._active_stroke_raw and self._tool_mode in ("pen", "highlighter"):
            ix, iy = self._canvas_to_image_coords(event.x, event.y)
            ix = max(0.0, min(float(self._base_img.width), ix))
            iy = max(0.0, min(float(self._base_img.height), iy))
            shift_held = (int(event.state) & 0x0001) != 0
            sx0, sy0 = self._active_stroke_raw[0]
            if shift_held:
                if abs(ix - sx0) >= abs(iy - sy0):
                    iy = sy0
                else:
                    ix = sx0
                self._active_stroke_preview = [(sx0, sy0), (ix, iy)]
            else:
                lx, ly = self._active_stroke_raw[-1]
                if (ix - lx) ** 2 + (iy - ly) ** 2 >= 2.25:
                    self._active_stroke_raw.append((ix, iy))
                self._active_stroke_preview = list(self._active_stroke_raw)
            self._draw_live_stroke_in_editor()
            return

        if self._dragging_layer_idx is None:
            return
        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        nx = max(0.0, min(float(self._base_img.width), ix + self._drag_offset_img[0]))
        ny = max(0.0, min(float(self._base_img.height), iy + self._drag_offset_img[1]))
        if 0 <= self._dragging_layer_idx < len(self._session.items):
            item = self._session.items[self._dragging_layer_idx]
            if abs(item.x - nx) > 0.3 or abs(item.y - ny) > 0.3:
                self._drag_moved = True
            item.move_to(nx, ny)
            self._redraw_editor_canvas()

    def _on_canvas_left_up(self, event: tk.Event) -> None:
        if self._pan_drag_start is not None:
            self._on_pan_end(event)
            return
        if self._active_stroke_raw and self._tool_mode in ("pen", "highlighter"):
            pts = list(self._active_stroke_preview or self._active_stroke_raw)
            self._active_stroke_raw.clear()
            self._active_stroke_preview.clear()
            self.editor_canvas.delete("live_stroke")
            self._push_undo_snapshot()
            added = self._session.add_stroke(self._tool_mode, pts)
            if added is not None:
                self._selected_layer_idx = len(self._session.items) - 1
            self._redraw_editor_canvas()
            tool_name = "螢光筆" if self._tool_mode == "highlighter" else "紅筆"
            self._persist_layers_and_sync_clipboard(f"已新增{tool_name}標記並同步剪貼簿")
            return
        self._finish_layer_drag()

    def _finish_layer_drag(self) -> None:
        if self._dragging_layer_idx is not None:
            moved = self._drag_moved
            self._dragging_layer_idx = None
            self._drag_moved = False
            if moved:
                self._persist_layers_and_sync_clipboard("已移動圖層並更新剪貼簿")
            elif self._undo_stack:
                self._undo_stack.pop()

    def _on_canvas_right_down(self, event: tk.Event) -> None:
        self.editor_canvas.focus_set()
        if self._base_img is None:
            return
        if self._typing_text:
            self._typing_text = ""
            self._redraw_editor_canvas()
            return

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        hit_idx = self._session.hit_test(ix, iy)
        if hit_idx is not None:
            self._push_undo_snapshot()
            self._session.remove_at(hit_idx)
            self._selected_layer_idx = len(self._session.items) - 1 if self._session.items else None
            self._hover_layer_idx = None
            self._redraw_editor_canvas()
            self._persist_layers_and_sync_clipboard("已刪除標號並同步剪貼簿")

    def _on_canvas_wheel(self, event: tk.Event) -> None:
        if self._base_img is None:
            return
        ctrl_held = (int(event.state) & 0x0004) != 0
        shift_held = (int(event.state) & 0x0001) != 0
        steps = 1 if event.delta > 0 else -1

        # Shift + 滾輪：快速調整目前畫筆／螢光筆／標號預設粗細
        if shift_held and not ctrl_held:
            new_sc = self._session.adjust_scale(steps, target_index=None)
            self._flash_status(f"畫筆／標號尺寸：{int(round(new_sc * 100))}%", is_error=False)
            return

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        hit_idx = None if (ctrl_held or self._typing_text) else self._session.hit_test(ix, iy)

        # 滑鼠指在既有標號或筆畫上轉滾輪 -> 調整該圖層粗細大小；指在空白處轉滾輪 -> 放大縮小整張圖片！
        if hit_idx is not None:
            self._push_undo_snapshot()
            self._session.adjust_scale(steps, target_index=hit_idx)
            self._redraw_editor_canvas()
            self._persist_layers_and_sync_clipboard("已調整圖層大小並同步剪貼簿")
            return

        self._step_zoom(steps, anchor_canvas=(event.x, event.y))

    def _on_canvas_key(self, event: tk.Event) -> str | None:
        if self._base_img is None:
            return None
        keysym = event.keysym
        ctrl_held = (int(event.state) & 0x0004) != 0
        shift_held = (int(event.state) & 0x0001) != 0

        if keysym == "F2" or (ctrl_held and keysym.lower() == "r"):
            self._prompt_rename()
            return "break"

        if ctrl_held and keysym.lower() == "z":
            self._undo_layer_edit()
            return "break"

        if ctrl_held and keysym.lower() == "c":
            self._copy_selected_image()
            return "break"

        if keysym == "space" and not self._typing_text:
            self._space_pan_held = True
            self.editor_canvas.configure(cursor="hand2")
            return "break"

        if keysym in ("Return", "KP_Enter", "space", "Tab"):
            if self._typing_text:
                self._commit_typing_in_editor()
            elif keysym in ("Return", "KP_Enter"):
                self._copy_selected_image()
            return "break"

        if keysym == "Escape":
            if self._typing_text:
                self._typing_text = ""
                self._redraw_editor_canvas()
                return "break"

        if not self._typing_text and not ctrl_held:
            low_k = keysym.lower()
            if low_k in ("b", "v"):
                self._set_tool_mode("badge")
                return "break"
            if low_k in ("p", "r"):
                self._set_tool_mode("pen")
                return "break"
            if low_k in ("h", "m"):
                self._set_tool_mode("highlighter")
                return "break"
            # Tk 8.6 回報 bracketleft／bracketright，Tk 9 直接回報 [ ]
            if keysym in ("bracketleft", "bracketright", "[", "]"):
                steps = 1 if keysym in ("bracketright", "]") else -1
                hit_idx = self._session.hit_test(*self._canvas_to_image_coords(*self._mouse_canvas_pos))
                if hit_idx is not None:
                    self._push_undo_snapshot()
                    self._session.adjust_scale(steps, target_index=hit_idx)
                    self._redraw_editor_canvas()
                    self._persist_layers_and_sync_clipboard("已調整圖層大小並同步剪貼簿")
                else:
                    sc = self._session.adjust_scale(steps)
                    self._flash_status(f"畫筆／標號尺寸：{int(round(sc * 100))}%")
                return "break"

        if not self._typing_text and self._selected_layer_idx is not None:
            if keysym in ("Left", "Right", "Up", "Down"):
                step = 10.0 if shift_held else 1.0
                dx = -step if keysym == "Left" else (step if keysym == "Right" else 0.0)
                dy = -step if keysym == "Up" else (step if keysym == "Down" else 0.0)
                self._push_undo_snapshot()
                if self._session.nudge_at(self._selected_layer_idx, dx, dy, self._base_img.width, self._base_img.height):
                    self._redraw_editor_canvas()
                    self._persist_layers_and_sync_clipboard("已微調圖層位置並同步剪貼簿")
                return "break"
            if keysym == "Delete":
                self._push_undo_snapshot()
                self._session.remove_at(self._selected_layer_idx)
                self._selected_layer_idx = len(self._session.items) - 1 if self._session.items else None
                self._redraw_editor_canvas()
                self._persist_layers_and_sync_clipboard("已刪除標號並同步剪貼簿")
                return "break"

        if keysym == "BackSpace":
            if self._typing_text:
                self._typing_text = self._typing_text[:-1]
                self._redraw_editor_canvas()
            else:
                self._undo_layer_edit()
            return "break"

        ch = _NUMPAD_MAP.get(keysym) or (event.char if event.char and len(event.char) == 1 else "")
        if not ch or ctrl_held:
            return None

        if not self._typing_text:
            if ch in AnnotationSession.ALLOWED_START_CHARS:
                ix, iy = self._canvas_to_image_coords(*self._mouse_canvas_pos)
                ix = max(16.0, min(float(self._base_img.width - 16), ix))
                iy = max(16.0, min(float(self._base_img.height - 16), iy))
                self._typing_img_pos = (ix, iy)
                self._typing_anchor_canvas = self._mouse_canvas_pos
                self._typing_text = ch
                self._redraw_editor_canvas()
                return "break"
        else:
            if ch in AnnotationSession.ALLOWED_BODY_CHARS and len(self._typing_text) < 24:
                self._typing_text += ch
                self._redraw_editor_canvas()
                return "break"

        return None

    def _commit_typing_in_editor(self, *, sync_clipboard: bool = True) -> None:
        if not self._typing_text or self._base_img is None:
            return
        txt_val = self._typing_text
        ix, iy = self._typing_img_pos
        self._typing_text = ""
        self._push_undo_snapshot()
        added = self._session.add_number_label(txt_val, ix, iy)
        if added is not None:
            self._selected_layer_idx = len(self._session.items) - 1
        self._redraw_editor_canvas()
        self._persist_layers_and_sync_clipboard("已標上數字並同步剪貼簿", sync_clipboard=sync_clipboard)

    def _undo_layer_edit(self) -> None:
        if self._active_stroke_raw:
            self._active_stroke_raw.clear()
            self._active_stroke_preview.clear()
            self.editor_canvas.delete("live_stroke")
            return
        self._dragging_layer_idx = None
        self._drag_moved = False
        self._hover_layer_idx = None
        if self._typing_text:
            self._typing_text = ""
            self._redraw_editor_canvas()
            return
        if self._undo_stack:
            prev_state = self._undo_stack.pop()
            self._session.load_list(prev_state)
            self._selected_layer_idx = len(self._session.items) - 1 if self._session.items else None
            self._redraw_editor_canvas()
            self._persist_layers_and_sync_clipboard("已復原圖層變更")
        self.editor_canvas.focus_set()

    def _clear_all_layers(self) -> None:
        if not self._session.items:
            return
        self._push_undo_snapshot()
        self._session.clear_all()
        self._selected_layer_idx = None
        self._hover_layer_idx = None
        self._redraw_editor_canvas()
        self._persist_layers_and_sync_clipboard("已清空所有標號圖層")
        self.editor_canvas.focus_set()

    # ---------------- 複製圖片 / 文字 / 開資料夾 / 觸發新擷圖 ----------------
    def _copy_selected_image(self) -> bool:
        if self._selected_capture_idx is None:
            return False
        if self._typing_text:
            self._commit_typing_in_editor()
        cap = self.captures[self._selected_capture_idx]
        try:
            if self._base_img is not None:
                final_img = self._session.render_onto_image(self._base_img)
            else:
                with Image.open(cap.png_path) as im:
                    final_img = im.convert("RGB")
            if copy_image_to_clipboard(final_img):
                self._flash_status("已複製圖片到剪貼簿", is_error=False)
                return True
            logger.warning("手動複製圖片至剪貼簿失敗 (%s)", cap.stem)
            self._flash_status("剪貼簿忙碌，複製圖片失敗（請再試一次）", is_error=True)
            return False
        except Exception as exc:
            logger.exception("複製圖片發生例外")
            self._flash_status(f"複製失敗: {exc}", is_error=True)
            return False

    def _copy_selected_text(self) -> bool:
        txt = self.text_box.get("1.0", "end-1c").strip()
        if copy_text_to_clipboard(txt):
            self._flash_status("已複製文字到剪貼簿", is_error=False)
            self.editor_canvas.focus_set()
            return True
        logger.warning("手動複製文字至剪貼簿失敗")
        self._flash_status("剪貼簿忙碌，複製文字失敗（請再試一次）", is_error=True)
        self.editor_canvas.focus_set()
        return False

    def _auto_save_text_quietly(self) -> None:
        if self._selected_capture_idx is None:
            return
        cap = self.captures[self._selected_capture_idx]
        new_txt = self.text_box.get("1.0", "end-1c").strip()
        if new_txt != cap.text.strip() and cap.png_path.exists():
            update_capture_text(cap.txt_path, new_txt)
            cap.text = new_txt
            self._update_text_meta_label(new_txt)
            self._rebuild_listbox_labels_preserve_selection()

    def _save_edited_text(self) -> None:
        if self._selected_capture_idx is None:
            return
        cap = self.captures[self._selected_capture_idx]
        new_txt = self.text_box.get("1.0", "end-1c").strip()
        update_capture_text(cap.txt_path, new_txt)
        cap.text = new_txt
        self._update_text_meta_label(new_txt)
        self._rebuild_listbox_labels_preserve_selection()
        self._flash_status("已儲存文字修改", is_error=False)

    def _open_folder(self) -> None:
        os.startfile(str(self.config.resolved_temp_dir()))

    def _capture_now(self) -> None:
        if self.on_trigger_capture:
            self.on_trigger_capture()

    def _flash_status(self, msg: str, is_error: bool = False) -> None:
        self._status_lbl.configure(fg="#F87171" if is_error else "#34D399")
        self._shortcuts.pack_forget()
        self._status_var.set(msg)
        if self._status_timer:
            self.win.after_cancel(self._status_timer)
        self._status_timer = self.win.after(2200, self._restore_shortcuts)

    def _restore_shortcuts(self) -> None:
        self._status_timer = None
        self._status_var.set("")
        self._shortcuts.pack(side="left", fill="x", expand=True, padx=round(8 * self.ui_scale))
