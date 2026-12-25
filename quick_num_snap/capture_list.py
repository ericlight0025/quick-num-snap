"""編輯視窗左側的擷圖清單：依日期分組的縮圖卡片，顯示檔名、文字摘要與標註數量。"""

from __future__ import annotations

from datetime import date, timedelta
import json
import tkinter as tk
from typing import Callable

from PIL import Image, ImageTk

from . import studio as ui
from .logging_utils import get_logger
from .storage import SavedCapture, layers_json_path_for, open_png


logger = get_logger("editor")


def framed_thumbnail(image: Image.Image, box: tuple[int, int]) -> Image.Image:
    im = image.convert("RGB")
    im.thumbnail(box, Image.Resampling.LANCZOS)
    framed = Image.new("RGB", box, (21, 21, 25))
    framed.paste(im, ((box[0] - im.width) // 2, (box[1] - im.height) // 2))
    return framed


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


def _date_group_label(dt) -> str:
    d = dt.date()
    today = date.today()
    if d == today:
        return "今天"
    if d == today - timedelta(days=1):
        return "昨天"
    return d.strftime("%m/%d")


class CaptureList:
    """卡片清單。只負責顯示與選取樣式，載入圖片、存檔等動作由編輯視窗處理。"""

    def __init__(self, parent: tk.Misc, scale: float, on_click: Callable[[int], object],
                 on_double_click: Callable[[int], object], *, before_read: Callable[[], object]) -> None:
        """before_read：從磁碟讀圖檔產生縮圖之前呼叫。"""
        self.scale = scale
        self._on_click = on_click
        self._on_double_click = on_double_click
        self._before_read = before_read
        self.captures: list[SavedCapture] = []
        self.selected: int | None = None
        self.thumb_box = int(65 * scale), int(44 * scale)
        self.canvas = tk.Canvas(parent, bg=ui.PANEL, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        ui.scrolling(self.canvas)
        self._inner = tk.Frame(self.canvas, bg=ui.PANEL)
        self._window = self.canvas.create_window(0, 0, window=self._inner, anchor="nw")
        self._inner.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self._window, width=e.width),
        )
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self._inner.bind("<MouseWheel>", self._on_wheel)
        self.entries: list[dict] = []
        self._thumb_cache: dict[tuple[str, float], tuple[ImageTk.PhotoImage, tuple[int, int]]] = {}
        self._layer_count_cache: dict[str, tuple[int, int]] = {}

    def select(self, idx: int | None) -> None:
        previous, self.selected = self.selected, idx
        self._style_card(previous)
        self._style_card(idx)

    def set_thumbnail(self, cap: SavedCapture, mtime: float, thumb: Image.Image, size: tuple[int, int]) -> None:
        """存檔後直接換上已縮好的圖，不必再讀檔。thumb 由 framed_thumbnail 產生，size 是原圖大小。"""
        path = str(cap.png_path)
        for key in [k for k in self._thumb_cache if k[0] == path]:
            del self._thumb_cache[key]
        self._thumb_cache[(path, mtime)] = (ImageTk.PhotoImage(thumb), size)

    def _get_thumbnail(self, cap: SavedCapture) -> tuple[ImageTk.PhotoImage | None, tuple[int, int]]:
        try:
            mtime = cap.png_path.stat().st_mtime
        except OSError:
            return None, (0, 0)
        key = (str(cap.png_path), mtime)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached
        self._before_read()
        try:
            with open_png(cap.png_path) as im:
                orig_size = im.size
                tk_img = ImageTk.PhotoImage(framed_thumbnail(im, self.thumb_box))
        except Exception as exc:
            logger.debug("建立縮圖失敗 %s：%s", cap.png_path, exc)
            return None, (0, 0)
        self._thumb_cache[key] = (tk_img, orig_size)
        return tk_img, orig_size

    def _cached_layer_count(self, cap: SavedCapture) -> int:
        # 依圖層檔修改時間快取，重新整理清單時不必重讀每一份 JSON。
        path = layers_json_path_for(cap.png_path.parent, cap.stem)
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            return 0
        cached = self._layer_count_cache.get(str(cap.png_path))
        if cached is not None and cached[0] == mtime:
            return cached[1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("items") if isinstance(data, dict) else data
            # 裁切範圍不是標註圖層，不計入數量
            count = sum(1 for it in items or [] if not (isinstance(it, dict) and it.get("kind") == "crop"))
        except Exception:
            count = 0
        self._layer_count_cache[str(cap.png_path)] = (mtime, count)
        return count

    def _bind_events(self, widget: tk.Misc, idx: int) -> None:
        widget.bind("<Button-1>", lambda _e, i=idx: self._on_click(i))
        widget.bind("<Double-Button-1>", lambda _e, i=idx: self._on_double_click(i))
        widget.bind("<Enter>", lambda _e, i=idx: self._set_hover(i, True))
        widget.bind("<Leave>", lambda _e, i=idx: self._set_hover(i, False))
        widget.bind("<MouseWheel>", self._on_wheel)

    def populate(self, captures: list[SavedCapture]) -> None:
        """重建整份卡片清單。只在清單內容或順序改變（重新整理）時使用，單張圖片的修改改用 update。

        captures 與呼叫端共用同一個串列，改名後直接換掉其中一項再呼叫 update 即可。
        """
        self.captures = captures
        for child in self._inner.winfo_children():
            child.destroy()
        self.entries = []
        s = self.scale

        last_group = None
        for idx, cap in enumerate(self.captures):
            group = _date_group_label(cap.created_at)
            if group != last_group:
                last_group = group
                hdr = tk.Frame(self._inner, bg=ui.PANEL, padx=int(14 * s), pady=int(8 * s))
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
                hdr.bind("<MouseWheel>", self._on_wheel)
            self.entries.append(self._build_card(idx))

        # 已不在清單上的圖片，釋放它們的縮圖與圖層數快取。
        paths = {str(cap.png_path) for cap in self.captures}
        for key in [k for k in self._thumb_cache if k[0] not in paths]:
            del self._thumb_cache[key]
        for key in [k for k in self._layer_count_cache if k not in paths]:
            del self._layer_count_cache[key]
        self._refresh_card_styles()

    def _build_card(self, idx: int) -> dict:
        s = self.scale
        card = tk.Frame(self._inner, bg=ui.PANEL, cursor="hand2")
        card.pack(fill="x", padx=int(6 * s), pady=(0, int(2 * s)))

        accent = tk.Frame(card, bg=ui.PANEL, width=int(3 * s))
        accent.pack(side="left", fill="y")

        body = tk.Frame(card, bg=ui.PANEL, padx=int(8 * s), pady=int(7 * s))
        body.pack(side="left", fill="both", expand=True)

        thumb_lbl = tk.Label(
            body,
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

        title_lbl = tk.Label(title_row, bg=ui.PANEL, fg=ui.TEXT, font=ui.font(s, 13, True), anchor="w")
        title_lbl.pack(side="left")

        sub_lbl = tk.Label(info, bg=ui.PANEL, fg=ui.MUTED, font=ui.font(s, 11), anchor="w")
        sub_lbl.pack(fill="x")

        bg_widgets = [card, body, info, title_row, title_lbl, sub_lbl]
        for w in bg_widgets + [accent, thumb_lbl]:
            self._bind_events(w, idx)
        entry = {"idx": idx, "card": card, "accent": accent, "bg": bg_widgets, "hover": False,
                 "thumb": thumb_lbl, "title_row": title_row, "title": title_lbl, "sub": sub_lbl, "pill": None}
        self._fill_card(entry)
        return entry

    def _fill_card(self, entry: dict, layer_count: int | None = None) -> None:
        """依擷圖目前的檔名、縮圖、文字與圖層數更新卡片內容。"""
        s = self.scale
        cap = self.captures[entry["idx"]]
        is_custom = not cap.stem.startswith("snap_")
        title = cap.stem if is_custom else cap.created_at.strftime("%H:%M:%S")
        if len(title) > 18:
            title = title[:18] + "…"

        thumb, orig_size = self._get_thumbnail(cap)
        snippet = pick_readable_snippet(cap.text)
        if not snippet:
            dims = f"{orig_size[0]}×{orig_size[1]}" if orig_size[0] else ""
            snippet = dims if not is_custom else f"{cap.created_at.strftime('%H:%M')}  ·  {dims}"
        elif is_custom:
            snippet = f"{cap.created_at.strftime('%H:%M')}  ·  {snippet}"
        if layer_count is None:
            layer_count = self._cached_layer_count(cap)

        entry["thumb"].configure(image=thumb if thumb is not None else "", text="" if thumb is not None else "無預覽")
        entry["title"].configure(text=title)
        entry["sub"].configure(text=snippet)

        pill = entry["pill"]
        if layer_count > 0 and pill is None:
            pill = entry["pill"] = tk.Label(entry["title_row"], bg=ui.ACCENT, fg=ui.CANVAS, font=ui.font(s, 11, True))
            pill.pack(side="right")
            self._bind_events(pill, entry["idx"])
        elif layer_count <= 0 and pill is not None:
            pill.destroy()
            pill = entry["pill"] = None
        if pill is not None:
            pill.configure(text=f" {layer_count} ")

    def update(self, idx: int | None, layer_count: int | None = None) -> None:
        """只更新一張卡片，保留其他卡片、選取狀態與捲動位置。"""
        if idx is not None and 0 <= idx < len(self.entries):
            self._fill_card(self.entries[idx], layer_count)

    def _style_card(self, idx: int | None) -> None:
        if idx is None or not (0 <= idx < len(self.entries)):
            return
        entry = self.entries[idx]
        if idx == self.selected:
            bg, accent = ui.SELECT, ui.ACCENT
        elif entry["hover"]:
            bg, accent = ui.BUTTON, ui.BUTTON
        else:
            bg, accent = ui.PANEL, ui.PANEL
        entry["accent"].configure(bg=accent)
        for w in entry["bg"]:
            w.configure(bg=bg)

    def _refresh_card_styles(self) -> None:
        for idx in range(len(self.entries)):
            self._style_card(idx)

    def _set_hover(self, idx: int, on: bool) -> None:
        if 0 <= idx < len(self.entries):
            self.entries[idx]["hover"] = on
            self._style_card(idx)

    def _on_wheel(self, event: tk.Event) -> str:
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def scroll_into_view(self, idx: int) -> None:
        if not (0 <= idx < len(self.entries)):
            return
        self._inner.update_idletasks()
        card = self.entries[idx]["card"]
        total_h = max(1, self._inner.winfo_height())
        view_h = max(1, self.canvas.winfo_height())
        top = card.winfo_y()
        bottom = top + card.winfo_height()
        cur_top = self.canvas.canvasy(0)
        if top < cur_top:
            self.canvas.yview_moveto(top / total_h)
        elif bottom > cur_top + view_h:
            self.canvas.yview_moveto(max(0.0, (bottom - view_h) / total_h))
