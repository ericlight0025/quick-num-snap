"""編輯器與擷圖浮窗共用的色彩、圖示及操作元件。"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from PIL import Image, ImageDraw, ImageTk

from .annotator import VIVID_TEXT_HEX, AnnotationItem, TextStyle, ToolMode, get_item_sprite

PANEL = "#25252A"
SURFACE = "#1E1E22"
CANVAS = "#151519"
LINE = "#3A3A41"
BUTTON = "#37373F"
HOVER = "#474750"
TEXT = "#F4F4F6"
MUTED = "#ADADB9"
ACCENT = "#B7A4FF"
SELECT = "#463961"
PRIMARY = "#7250D8"
INK = "#F4F0FF"


def font(scale: float, size: int = 13, bold: bool = False) -> tuple:
    # 負值指定實體像素，避免 Tk 點數與作業系統 DPI 重複放大。
    return ("Microsoft JhengHei UI", -round(size * scale), "bold" if bold else "normal")


def icon(parent: tk.Misc, name: str, size: int, color: str = TEXT) -> ImageTk.PhotoImage:
    """以 24 單位座標繪製線性圖示，不依賴額外字型或 EXE 外部資源。"""
    paths = {
        "capture": [(8, 3, 3, 3, 3, 8), (16, 3, 21, 3, 21, 8),
                    (3, 16, 3, 21, 8, 21), (16, 21, 21, 21, 21, 16),
                    (12, 7, 12, 17), (7, 12, 17, 12)],
        "badge": [(9, 10, 12, 7, 12, 17), (9, 17, 15, 17)],
        "pen": [(3, 21, 5, 15, 17, 3, 21, 7, 9, 19, 3, 21), (14, 6, 18, 10)],
        "highlighter": [(4, 15, 16, 3, 21, 8, 9, 20, 4, 15), (7, 12, 12, 17), (2, 21, 8, 21)],
        "undo": [(9, 4, 3, 10, 9, 16), (3, 10, 16, 10, 19, 12, 20, 15, 19, 18, 16, 20, 12, 20)],
        "copy": [(8, 8, 21, 8, 21, 21, 8, 21, 8, 8), (5, 16, 3, 16, 3, 3, 16, 3, 16, 5)],
        "folder": [(2, 19, 2, 5, 9, 5, 12, 8, 22, 8, 22, 19, 2, 19)],
        "layers": [(2, 8, 12, 3, 22, 8, 12, 13, 2, 8), (2, 12, 12, 17, 22, 12), (2, 16, 12, 21, 22, 16)],
        "ocr": [(3, 7, 3, 4, 21, 4, 21, 7), (12, 4, 12, 20), (8, 20, 16, 20)],
        "check": [(3, 12, 9, 18, 21, 5)],
        "grip": [],
        "rect": [(3, 5, 21, 5, 21, 19, 3, 19, 3, 5)],
        "ellipse": [],
        "arrow": [(4, 20, 19, 5), (10, 5, 19, 5, 19, 14)],
        "text": [(5, 6, 5, 4, 19, 4, 19, 6), (12, 4, 12, 20), (9, 20, 15, 20)],
        "mosaic": [],
        "crop": [(7, 2, 7, 17, 22, 17), (2, 7, 17, 7, 17, 22)],
        "snip": [(8, 3, 3, 3, 3, 8), (14, 3, 19, 3, 19, 8), (3, 14, 3, 19, 8, 19),
                 (18, 13, 18, 23), (13, 18, 23, 18)],
    }
    im = Image.new("RGBA", (120, 120))
    draw = ImageDraw.Draw(im)
    if name == "badge":
        draw.ellipse((11, 11, 109, 109), outline=color, width=10)
    if name == "ellipse":
        draw.ellipse((11, 21, 109, 99), outline=color, width=10)
    if name == "mosaic":
        for i in range(3):
            for j in range(3):
                if (i + j) % 2 == 0:
                    draw.rectangle((15 + i * 30, 15 + j * 30, 45 + i * 30, 45 + j * 30), fill=color)
        draw.rectangle((15, 15, 105, 105), outline=color, width=8)
    if name == "grip":
        for x in (45, 75):
            for y in (23, 60, 97):
                draw.ellipse((x - 8, y - 8, x + 8, y + 8), fill=color)
    for points in paths[name]:
        draw.line(tuple(v * 5 for v in points), fill=color, width=10, joint="curve")
    return ImageTk.PhotoImage(im.resize((size, size), Image.Resampling.LANCZOS), master=parent)


def symbol(parent: tk.Misc, name: str, size: int, color: str = ACCENT) -> tk.Label:
    art = icon(parent, name, size, color)
    label = tk.Label(parent, image=art, bd=0, bg=parent["bg"])
    label.art = art
    return label


def button(parent: tk.Misc, text: str, action: Callable, scale: float, *,
           glyph: str = "", tone: str = "normal", color: str = TEXT) -> tk.Button:
    bg, over = {"primary": (PRIMARY, "#8566E4"), "quiet": (parent["bg"], BUTTON),
                "normal": (BUTTON, HOVER)}[tone]
    art = icon(parent, glyph, round(16 * scale), color) if glyph else None
    # 使用原生按鈕保留鍵盤操作、焦點與 invoke 行為。
    btn = tk.Button(parent, text=(" " if glyph else "") + text, command=action, image=art,
                    compound="left", relief="flat", bd=0, highlightthickness=0,
                    bg=bg, fg=color, activebackground=over, activeforeground=TEXT,
                    padx=round(9 * scale), pady=round(6 * scale), cursor="hand2",
                    font=font(scale, 12, tone == "primary"))
    btn.art = art
    return btn


# 編輯視窗才有的進階工具：圖示＋快捷鍵，維持單列工具列寬度。名稱用於狀態列提示。
EXTRA_TOOLS: tuple[tuple[ToolMode, str, str], ...] = (
    ("rect", "U", "矩形框"), ("ellipse", "O", "圓形框"), ("arrow", "A", "箭頭"),
    ("text", "T", "文字"), ("mosaic", "X", "馬賽克"), ("crop", "C", "裁切"),
    ("snip", "N", "擷取成新圖"),
)


def tools(parent: tk.Misc, scale: float, choose: Callable) -> dict[ToolMode, tk.Button]:
    group = tk.Frame(parent, bg=CANVAS, padx=2, pady=2)
    group.pack(side="left")
    buttons = {}
    for mode, label, color in (("badge", "序號  B", INK), ("pen", "紅筆  P", "#FF9396"),
                               ("highlighter", "螢光筆  H", "#F9D86A")):
        btn = button(group, label, lambda m=mode: choose(m), scale, glyph=mode, color=color)
        btn.pack(side="left", padx=1)
        buttons[mode] = btn
    return buttons


def tool_rail(parent: tk.Misc, scale: float, choose: Callable) -> dict[ToolMode, tk.Button]:
    """畫布左側的直排工具列（矩形、圓形、箭頭、文字、馬賽克、裁切、擷取成新圖），不佔上方工具列寬度。"""
    rail = tk.Frame(parent, bg=CANVAS, padx=2, pady=2)
    rail.pack(side="left", fill="y")
    buttons = {}
    for mode, key, _name in EXTRA_TOOLS:
        btn = button(rail, key, lambda m=mode: choose(m), scale, glyph=mode,
                     color="#FF9396" if mode in ("rect", "ellipse", "arrow") else TEXT)
        btn.configure(padx=round(6 * scale), pady=round(3 * scale), anchor="w")
        btn.pack(side="top", fill="x")
        buttons[mode] = btn
    return buttons


def select_tool(buttons: dict[ToolMode, tk.Button], mode: ToolMode) -> None:
    for key, btn in buttons.items():
        btn.configure(bg=SELECT if key == mode else CANVAS,
                      activebackground="#5B4980" if key == mode else BUTTON)


def scrolling(widget: tk.Widget) -> None:
    """在內容超過可見高度時才顯示捲軸，避免空清單常駐白色捲軸。"""
    bar = tk.Scrollbar(widget.master, orient="vertical", command=widget.yview, width=12)

    def update(start: str, end: str) -> None:
        if float(start) <= 0 and float(end) >= 1:
            bar.pack_forget()
        elif not bar.winfo_manager():
            bar.pack(side="right", fill="y", before=widget)
        bar.set(start, end)

    widget.configure(yscrollcommand=update)


def text_area(parent: tk.Misc, scale: float, *, undo: bool = False) -> tk.Text:
    box = tk.Text(parent, wrap="word", bg=SURFACE, fg=TEXT, insertbackground=ACCENT,
                  selectbackground=SELECT, selectforeground=TEXT, relief="flat", bd=0,
                  highlightthickness=0, padx=round(14 * scale), pady=round(9 * scale),
                  spacing1=round(3 * scale), spacing2=round(3 * scale), spacing3=round(3 * scale),
                  font=font(scale, 14), undo=undo, width=1, height=1)
    box.pack(fill="both", expand=True)
    scrolling(box)
    return box


def text_style_picker(parent: tk.Misc, scale: float, current: TextStyle | None,
                      on_pick: Callable[[], None]) -> Callable[[], TextStyle | None]:
    """文字樣式的「簡單／鮮豔」二選一。回傳取得目前選擇的函式。"""
    chosen = current
    group = tk.Frame(parent, bg=CANVAS, padx=2, pady=2)
    group.pack(side="left")
    buttons: dict[TextStyle | None, tk.Button] = {}

    def pick(style: TextStyle | None) -> None:
        nonlocal chosen
        chosen = style
        for key, btn in buttons.items():
            btn.configure(bg=SELECT if key == style else CANVAS,
                          activebackground="#5B4980" if key == style else BUTTON)

    for style, label, color in ((None, "Aa 簡單", TEXT), ("vivid", "Aa 鮮豔", VIVID_TEXT_HEX)):
        btn = button(group, label, lambda v=style: (pick(v), on_pick()), scale, color=color)
        btn.configure(font=font(scale, 12, style == "vivid"), activeforeground=color, pady=round(4 * scale))
        btn.pack(side="left", padx=1)
        buttons[style] = btn
    pick(current)
    return lambda: chosen


class SpriteCache:
    """重複使用同一倍率下縮放好的圖層圖片，拖曳時不必每次重新縮放並建立 Tk 圖片。

    annotator 的圖層 sprite 本身有 lru_cache，同一個 sprite 物件會被重複取得。
    倍率改變時整批清除，只保留目前倍率需要的圖片。
    """

    def __init__(self, limit: int = 256) -> None:
        self._limit = limit
        self._scale = 1.0
        self._items: dict[tuple[int, int, int], tuple[Image.Image, ImageTk.PhotoImage]] = {}

    def photo(self, sprite: Image.Image, scale: float) -> ImageTk.PhotoImage:
        if scale != self._scale or len(self._items) >= self._limit:
            self._items.clear()
            self._scale = scale
        if abs(scale - 1.0) > 0.005:
            size = (max(1, round(sprite.width * scale)), max(1, round(sprite.height * scale)))
        else:
            size = sprite.size
        key = (id(sprite), *size)
        cached = self._items.get(key)
        if cached is not None and cached[0] is sprite:
            return cached[1]
        shown = sprite if size == sprite.size else sprite.resize(size, Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(shown)
        self._items[key] = (sprite, photo)
        return photo


def draw_layers(canvas: tk.Canvas, edit, origin: tuple[float, float], scale: float, cache: SpriteCache,
                *, pad: int, outline: int, dash: tuple[int, int], tag: str,
                view: tuple[int, int] | None = None) -> list[ImageTk.PhotoImage]:
    """依繪製順序畫出所有圖層、選取／滑過外框與輸入中的數字。回傳畫面使用中的 Tk 圖片。"""
    session = edit.session
    ox, oy = origin
    shown: list[ImageTk.PhotoImage] = []

    def place(item: AnnotationItem, typing: bool) -> tuple[int, int, int, int] | None:
        sprite = get_item_sprite(item, hex_color=session.badge_color, active_typing=typing,
                                 base=getattr(session, "base_image", None))
        photo = cache.photo(sprite, scale)
        cx, cy = int(round(ox + item.x * scale)), int(round(oy + item.y * scale))
        hw, hh = photo.width() // 2, photo.height() // 2
        if view and (cx + hw < -50 or cy + hh < -50 or cx - hw > view[0] + 50 or cy - hh > view[1] + 50):
            return None
        shown.append(photo)
        canvas.create_image(cx, cy, image=photo, anchor="center", tags=tag)
        return cx, cy, hw, hh

    for idx in session.ordered_indices_for_render():
        placed = place(session.items[idx], False)
        if placed and idx in (edit.selected, edit.hover):
            cx, cy, hw, hh = placed
            canvas.create_rectangle(cx - hw - pad, cy - hh - pad, cx + hw + pad, cy + hh + pad,
                                    outline="#FACC15" if idx == edit.selected else "#38BDF8",
                                    width=outline, dash=dash, tags=tag)
    preview = edit.typing_preview()
    if preview is not None:
        place(preview, True)
    return shown


def draw_live_stroke(canvas: tk.Canvas, points: list[tuple[float, float]], tool: ToolMode, width: int) -> None:
    """畫出還沒放開滑鼠的筆畫預覽。points 為畫布座標。"""
    canvas.delete("live_stroke")
    if not points:
        return
    color, stipple = ("#FACC15", "gray50") if tool == "highlighter" else ("#EF4444", "")
    if len(points) == 1:
        (x, y), r = points[0], width / 2.0
        canvas.create_oval(x - r, y - r, x + r, y + r, fill=color, outline="", stipple=stipple, tags="live_stroke")
    else:
        canvas.create_line(*[v for pt in points for v in pt], fill=color, width=width, capstyle=tk.ROUND,
                           joinstyle=tk.ROUND, stipple=stipple, tags="live_stroke")


def draw_live_shape(canvas: tk.Canvas, tool: str, a: tuple[float, float], b: tuple[float, float], width: int) -> None:
    """畫出拖曳中的矩形、圓形、箭頭、馬賽克、裁切或擷取成新圖的範圍預覽。座標為畫布座標。"""
    canvas.delete("live_stroke")
    (x0, y0), (x1, y1) = a, b
    if tool == "arrow":
        canvas.create_line(x0, y0, x1, y1, fill="#EF4444", width=width, capstyle=tk.ROUND,
                           arrow=tk.LAST, arrowshape=(width * 4, width * 4, width * 2), tags="live_stroke")
    elif tool == "ellipse":
        canvas.create_oval(x0, y0, x1, y1, outline="#EF4444", width=width, tags="live_stroke")
    elif tool == "rect":
        canvas.create_rectangle(x0, y0, x1, y1, outline="#EF4444", width=width, tags="live_stroke")
    elif tool == "mosaic":
        canvas.create_rectangle(x0, y0, x1, y1, outline=TEXT, fill="#808080", stipple="gray50",
                                dash=(4, 3), width=2, tags="live_stroke")
    else:
        canvas.create_rectangle(x0, y0, x1, y1, outline=ACCENT, width=2, dash=(6, 4), tags="live_stroke")


def draw_crop_mask(canvas: tk.Canvas, image_box: tuple[float, float, float, float],
                   crop_box: tuple[float, float, float, float], tag: str) -> None:
    """裁切範圍以外蓋上半透明暗色，並畫出裁切框。原圖保留，輸出時才裁切。"""
    ix0, iy0, ix1, iy1 = image_box
    cx0, cy0, cx1, cy1 = crop_box
    for box in ((ix0, iy0, ix1, cy0), (ix0, cy1, ix1, iy1), (ix0, cy0, cx0, cy1), (cx1, cy0, ix1, cy1)):
        if box[2] > box[0] and box[3] > box[1]:
            canvas.create_rectangle(*box, fill="#000000", outline="", stipple="gray75", tags=tag)
    canvas.create_rectangle(cx0, cy0, cx1, cy1, outline=ACCENT, width=2, dash=(6, 4), tags=tag)
