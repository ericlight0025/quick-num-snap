from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tkinter as tk
from tkinter import colorchooser
from typing import Callable

from PIL import Image, ImageTk

from . import __version__, studio as ui
from .annotator import (
    DEFAULT_STROKE_COLORS, AnnotationSession, TextStyle, ToolMode, normalize_hex_color, stroke_width_for,
)
from .background_job import LatestJob
from .config import AppConfig
from .editing import ARROW_KEYS, DRAW_TOOLS, STROKE_TOOLS, AnnotationEditor, key_modifiers
from .logging_utils import get_logger
from .pin_window import PinWindow
from .storage import (
    SavedCapture,
    list_recent_captures,
    load_capture_layers,
    open_png,
    rename_capture,
    save_capture_pair,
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

# 每種有效修改存檔後顯示的訊息
_SAVED_MESSAGES = {
    "badge": "已新增序號並複製圖片",
    "number": "已標上數字並同步剪貼簿",
    "pen": "已新增畫筆標記並同步剪貼簿",
    "highlighter": "已新增螢光筆標記並同步剪貼簿",
    "rect": "已新增矩形框並同步剪貼簿",
    "ellipse": "已新增圓形框並同步剪貼簿",
    "solid": "已新增實心方框並同步剪貼簿",
    "hlrect": "已新增醒目提示方框並同步剪貼簿",
    "arrow": "已新增箭頭並同步剪貼簿",
    "line": "已新增線條並同步剪貼簿",
    "text": "已更新文字方塊並同步剪貼簿",
    "mosaic": "已加上馬賽克並同步剪貼簿",
    "crop": "已更新裁切範圍並同步剪貼簿",
    "move": "已移動圖層並更新剪貼簿",
    "nudge": "已微調圖層位置並同步剪貼簿",
    "resize": "已調整圖層大小並同步剪貼簿",
    "erase": "已擦除標註並同步剪貼簿",
    "delete": "已刪除標號並同步剪貼簿",
    "clear": "已清空所有標號圖層",
    "color": "已更換筆畫顏色並同步剪貼簿",
    "undo": "已復原圖層變更",
}

# 遮住內容的修改：提醒使用者只有輸出的圖片被遮，配對的文字檔與復原用的原圖仍是完整內容。
_REDACTING_CHANGES = ("mosaic", "solid", "crop")
_REDACT_REMINDER = "　注意：.txt 與 .layers 原圖仍有完整內容，請只分享圖片"
_REMINDER_MS = 6000
_STATUS_MS = 2200
_SAVE_POLL_MS = 30

# 切換工具時在狀態列顯示的操作說明
_TOOL_HINTS = {
    "badge": "序號：點空白處依序標號，按住圖層可拖曳移動",
    "pen": "畫筆：拖曳畫線，按住 Shift 畫直線，圖片下方可換顏色",
    "highlighter": "螢光筆：拖曳標記，按住 Shift 畫直線，圖片下方可換顏色",
    "rect": "矩形框：拖曳框出重點，按住 Shift 畫正方形",
    "ellipse": "圓形框：拖曳圈出重點，按住 Shift 畫正圓",
    "solid": "實心方框：拖曳蓋上不透明黑色方塊，按住 Shift 畫正方形",
    "hlrect": "醒目提示方框：拖曳蓋上半透明黃色，底下的字仍看得到，按住 Shift 畫正方形",
    "arrow": "箭頭：從起點拖到目標，按住 Shift 鎖定 45 度",
    "line": "線條：拖曳畫直線，按住 Shift 鎖定 45 度",
    "text": "文字：點空白處輸入說明文字（可打中文），可選簡單或鮮豔樣式，雙擊文字可修改",
    "mosaic": "馬賽克：拖曳蓋住要遮的個資",
    "crop": "裁切：拖曳選出要保留的範圍，單點一下取消裁切，Ctrl+Z 可復原",
    "snip": "擷取成新圖：在圖片上拖曳框選，放開後另存成新的一張，原圖不變",
    "eraser": "橡皮擦：點一下或拖過標註，整筆擦掉，Ctrl+Z 可復原",
    "pan": "移動畫面：按住拖曳或按方向鍵移動圖片，不會改到標註；滾輪縮放，Ctrl+0 回到適應視窗",
}


def _thumbnail_image(image: Image.Image, box: tuple[int, int]) -> Image.Image:
    im = image.convert("RGB")
    im.thumbnail(box, Image.Resampling.LANCZOS)
    framed = Image.new("RGB", box, (21, 21, 25))
    framed.paste(im, ((box[0] - im.width) // 2, (box[1] - im.height) // 2))
    return framed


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
        on_command: Callable[[str], None] | None = None,
        on_pin: Callable[[Image.Image, str], object] | None = None,
        on_colors_changed: Callable[[], None] | None = None,
        on_new_image: Callable[[SavedCapture, Image.Image], None] | None = None,
    ) -> None:
        self.root = root
        self.config = config
        self.on_trigger_capture = on_trigger_capture
        self.on_quit_app = on_quit_app
        self.on_command = on_command  # 其他擷圖方式：capture_window / capture_screen / capture_repeat / capture_delay:秒
        self.on_pin = on_pin
        self.on_colors_changed = on_colors_changed  # 畫筆顏色已更新到 config，由主程式寫入設定檔
        self.on_new_image = on_new_image  # 從圖片擷取出新的一張後，由主程式辨識文字
        self.pins: list[PinWindow] = []  # 沒有主程式代管時（單獨開編輯器）自己保存
        self._dpi_scale = self.ui_scale = get_system_dpi_scale()

        self.captures: list[SavedCapture] = []
        self._selected_capture_idx: int | None = None

        self._base_img: Image.Image | None = None
        self._default_scale = round(config.default_scale * max(1.0, self._dpi_scale * 0.85), 2)
        # 選取、拖曳、筆畫、數字輸入與復原紀錄，和擷圖浮窗共用同一套邏輯。
        self._edit = AnnotationEditor(AnnotationSession(self._default_scale, config.badge_color), extra_tools=True)
        self._edit.stroke_colors = config.stroke_colors()
        self._saved_revision = self._edit.revision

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
        self._base_view_img: Image.Image | None = None
        self._base_view: tuple | None = None
        self._sprite_tks: list[ImageTk.PhotoImage] = []
        self._sprite_cache = ui.SpriteCache()

        self._tool_btns: dict[ToolMode, tk.Button] = {}
        self._mouse_canvas_pos: tuple[int, int] = (200, 150)
        self._text_dialog: tk.Toplevel | None = None
        self._text_style: TextStyle | None = None  # 上次新增文字用的樣式，下一個沿用

        self._front_timer: str | None = None
        self._status_timer: str | None = None
        self._save_timer: str | None = None
        self._saver = LatestJob("LayerSave")
        self.win = tk.Toplevel(self.root)
        self.win.bind("<Destroy>", self._cancel_timers, add="+")
        self.win.title("Quick Num Snap")
        self._apply_default_large_geometry()
        self.win.configure(bg=ui.CANVAS)
        self._build_ui()
        self._bind_window_shortcuts()
        self.refresh_list()
        self.bring_to_front()

    @property
    def _session(self) -> AnnotationSession:
        return self._edit.session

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
            for timer in (self._front_timer, self._status_timer, self._save_timer):
                if timer:
                    self.win.after_cancel(timer)
            self._saver.join()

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
                self._update_card(idx)
                break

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
        if self.on_command:
            self._capture_menu_btn = ui.button(header, "更多擷取 ▾", self._show_capture_menu, s, tone="quiet")
            self._capture_menu_btn.pack(side="right", padx=(gap, 0))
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
        self._shortcuts = tk.Label(footer, text="數字鍵直接標記   ·   G 移動畫面 U 框 O 圓 F 實心 Y 醒目 A 箭頭 L 線條 T 文字 X 馬賽克 C 裁切 N 擷取成新圖   ·   滾輪縮放   ·   Ctrl+Z 復原",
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
        self._layer_count_cache: dict[str, tuple[int, int]] = {}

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
        ui.button(toolbar, "釘選", self._pin_selected_image, s, tone="quiet").pack(side="right", padx=gap)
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
        self._swatches = ui.ColorSwatches(zoom, s, self._choose_color, self._choose_custom_color)
        self._dimensions_lbl = tk.Label(zoom, textvariable=self._dimensions, bg=ui.SURFACE, fg=ui.MUTED,
                                        font=ui.font(s, 12))
        self._dimensions_lbl.pack(side="left", padx=gap)
        for kind, color in self._edit.stroke_colors.items():
            ui.set_tool_color(self._tool_btns[kind], kind, color)
        self._tool_btns.update(ui.tool_rail(img_card, s, self._set_tool_mode))
        self._refresh_tool_button_styles()
        tk.Frame(img_card, bg=ui.LINE, width=1).pack(side="left", fill="y")
        self.editor_canvas = tk.Canvas(img_card, bg=ui.CANVAS, highlightthickness=0,
                                       bd=0, cursor="tcross", width=1, height=1)
        self.editor_canvas.pack(fill="both", expand=True)
        self.editor_canvas.bind("<Configure>", lambda _e: self._redraw_editor_canvas())
        self.editor_canvas.bind("<ButtonPress-1>", self._on_canvas_left_down)
        self.editor_canvas.bind("<B1-Motion>", self._on_canvas_left_drag)
        self.editor_canvas.bind("<ButtonRelease-1>", self._on_canvas_left_up)
        self.editor_canvas.bind("<Double-Button-1>", self._on_canvas_double_click)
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
        rows = tuple((it.kind, it.text, it.color) for it in items)
        box = self._layer_list
        if rows != self._layer_rows:
            self._layer_rows = rows
            self._layer_indices = self._session.ordered_indices_for_render()[::-1]
            self._layer_count.set(f"圖層   {len(rows)}")
            box.delete(0, "end")
            names = {"number": "數字", "badge": "序號",
                     "rect": "矩形", "ellipse": "圓形", "solid": "實心方框",
                     "hlrect": "醒目提示", "arrow": "箭頭", "line": "線條", "text": "文字", "mosaic": "馬賽克"}
            colors = {"rect": "#FF9396", "ellipse": "#FF9396",
                      "arrow": "#FF9396", "line": "#FF9396", "hlrect": "#F9D86A"}
            for i in self._layer_indices:
                kind, text, color = rows[i]
                name, fg = names.get(kind, kind), colors.get(kind, ui.TEXT)
                if kind in STROKE_TOOLS:
                    color = normalize_hex_color(color) or DEFAULT_STROKE_COLORS[kind]
                    name, fg = ui.stroke_name(kind, color), ui.stroke_tint(kind, color)
                box.insert("end", f"  {i + 1:02}     {name}    {text}")
                box.itemconfigure("end", fg=fg)
            if not rows:
                box.insert("end", "  尚無標註")
                box.itemconfigure(0, fg=ui.MUTED)
        idx = self._edit.selected
        selected = (self._layer_indices.index(idx),) if idx in self._layer_indices else ()
        if box.curselection() != selected:
            box.selection_clear(0, "end")
            if selected:
                box.selection_set(selected[0])
                box.see(selected[0])
        self._swatches.show(self._edit.color_target())

    def _select_layer(self, _event: tk.Event) -> None:
        selected = self._layer_list.curselection()
        if not selected or selected[0] >= len(self._layer_indices):
            self._layer_list.selection_clear(0, "end")
            return
        # 先記住原本的圖層，再結算可能新增一層的數字輸入。
        idx = self._layer_indices[selected[0]]
        self._set_tool_mode("badge")
        self._edit.selected = idx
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
            self._saver.wait()  # 改名會移動檔案，先等背景存檔寫完
            try:
                updated = rename_capture(cap, raw_new)
            except (ValueError, FileExistsError, OSError) as exc:
                err_var.set(str(exc))
                entry.focus_set()
                return

            self.captures[idx] = updated
            self._update_card(idx)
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
            self._edit.load(AnnotationSession(self._default_scale, self.config.badge_color), 0, 0)
            self._saved_revision = self._edit.revision
            self._file_var.set("尚無擷圖")
            self._dimensions.set("")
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

    def _thumb_box(self) -> tuple[int, int]:
        return int(65 * self.ui_scale), int(44 * self.ui_scale)

    def _get_thumbnail(self, cap: SavedCapture) -> tuple[ImageTk.PhotoImage | None, tuple[int, int]]:
        try:
            mtime = cap.png_path.stat().st_mtime
        except OSError:
            return None, (0, 0)
        key = (str(cap.png_path), mtime)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached
        self._saver.join()  # Windows 上讀到一半的檔案不能被取代，會讓背景存檔失敗
        try:
            with open_png(cap.png_path) as im:
                orig_size = im.size
                tk_img = ImageTk.PhotoImage(_thumbnail_image(im, self._thumb_box()))
        except Exception as exc:
            logger.debug("建立縮圖失敗 %s：%s", cap.png_path, exc)
            return None, (0, 0)
        self._thumb_cache[key] = (tk_img, orig_size)
        return tk_img, orig_size

    def _cached_layer_count(self, cap: SavedCapture) -> int:
        # 依圖層檔修改時間快取，重新整理清單時不必重讀每一份 JSON。
        from .storage import layers_json_path_for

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

    def _bind_card_events(self, widget: tk.Misc, idx: int) -> None:
        widget.bind("<Button-1>", lambda _e, i=idx: self._on_card_click(i))
        widget.bind("<Double-Button-1>", lambda _e, i=idx: self._on_card_double_click(i))
        widget.bind("<Enter>", lambda _e, i=idx: self._set_card_hover(i, True))
        widget.bind("<Leave>", lambda _e, i=idx: self._set_card_hover(i, False))
        widget.bind("<MouseWheel>", self._on_cards_wheel)

    def _populate_listbox(self) -> None:
        """重建整份卡片清單。只在清單內容或順序改變（重新整理）時使用，單張圖片的修改改用 _update_card。"""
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
            self._card_widgets.append(self._build_card(idx))

        # 已不在清單上的圖片，釋放它們的縮圖與圖層數快取。
        paths = {str(cap.png_path) for cap in self.captures}
        for key in [k for k in self._thumb_cache if k[0] not in paths]:
            del self._thumb_cache[key]
        for key in [k for k in self._layer_count_cache if k not in paths]:
            del self._layer_count_cache[key]
        self._refresh_card_styles()

    def _build_card(self, idx: int) -> dict:
        s = self.ui_scale
        card = tk.Frame(self._cards_inner, bg=ui.PANEL, cursor="hand2")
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
            self._bind_card_events(w, idx)
        entry = {"idx": idx, "card": card, "accent": accent, "bg": bg_widgets, "hover": False,
                 "thumb": thumb_lbl, "title_row": title_row, "title": title_lbl, "sub": sub_lbl, "pill": None}
        self._fill_card(entry)
        return entry

    def _fill_card(self, entry: dict, layer_count: int | None = None) -> None:
        """依擷圖目前的檔名、縮圖、文字與圖層數更新卡片內容。"""
        s = self.ui_scale
        cap = self.captures[entry["idx"]]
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
        if layer_count is None:
            layer_count = self._cached_layer_count(cap)

        entry["thumb"].configure(image=thumb if thumb is not None else "", text="" if thumb is not None else "無預覽")
        entry["title"].configure(text=title)
        entry["sub"].configure(text=snippet)

        pill = entry["pill"]
        if layer_count > 0 and pill is None:
            pill = entry["pill"] = tk.Label(entry["title_row"], bg=ui.ACCENT, fg=ui.CANVAS, font=ui.font(s, 11, True))
            pill.pack(side="right")
            self._bind_card_events(pill, entry["idx"])
        elif layer_count <= 0 and pill is not None:
            pill.destroy()
            pill = entry["pill"] = None
        if pill is not None:
            pill.configure(text=f" {layer_count} ")

    def _update_card(self, idx: int | None, layer_count: int | None = None) -> None:
        """只更新一張卡片，保留其他卡片、選取狀態與捲動位置。"""
        if idx is not None and 0 <= idx < len(self._card_widgets):
            self._fill_card(self._card_widgets[idx], layer_count)

    def _style_card(self, idx: int | None) -> None:
        if idx is None or not (0 <= idx < len(self._card_widgets)):
            return
        entry = self._card_widgets[idx]
        if idx == self._selected_capture_idx:
            bg, accent = ui.SELECT, ui.ACCENT
        elif entry["hover"]:
            bg, accent = ui.BUTTON, ui.BUTTON
        else:
            bg, accent = ui.PANEL, ui.PANEL
        entry["accent"].configure(bg=accent)
        for w in entry["bg"]:
            w.configure(bg=bg)

    def _refresh_card_styles(self) -> None:
        for idx in range(len(self._card_widgets)):
            self._style_card(idx)

    def _set_card_hover(self, idx: int, on: bool) -> None:
        if 0 <= idx < len(self._card_widgets):
            self._card_widgets[idx]["hover"] = on
            self._style_card(idx)

    def flush_pending_edits(self) -> None:
        """離開目前這張圖之前，先存下打到一半的數字、未放開的拖曳與尚未儲存的文字修改。"""
        self._edit.finish_gesture()
        # 剪貼簿可能已放著新擷圖，結算舊圖時不覆寫。
        self._apply(sync_clipboard=False)
        self._saver.wait()  # 接下來會換圖、改檔或結束程式，要先確定已寫入
        self._auto_save_text_quietly()

    def _on_card_click(self, idx: int) -> None:
        if idx != self._selected_capture_idx:
            self.flush_pending_edits()
            self._load_capture_into_editor(idx)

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

    def _load_capture_into_editor(self, idx: int) -> None:
        if not (0 <= idx < len(self.captures)):
            return
        self._zoom_override = None
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._pan_drag_start = None
        previous, self._selected_capture_idx = self._selected_capture_idx, idx
        cap = self.captures[idx]
        self._style_card(previous)
        self._style_card(idx)

        try:
            base_img, session = load_capture_layers(cap, default_badge_color=self.config.badge_color)
            if not session.items:
                session.current_scale = self._default_scale
            if session.skipped_layers:
                self._flash_status(f"圖層檔損壞，略過 {session.skipped_layers} 個標註；若原本有遮蔽內容，請重新加上",
                                   is_error=True, duration_ms=_REMINDER_MS)
        except Exception as exc:
            base_img, session = None, AnnotationSession(self._default_scale, self.config.badge_color)
            self._flash_status(f"載入失敗: {exc}", is_error=True)
        self._base_img = base_img
        session.base_image = base_img  # 畫面上的馬賽克取樣自原圖
        # 換圖時重設選取、進行中的操作與復原紀錄，避免不同圖片互相影響。
        self._edit.load(session, *(base_img.size if base_img is not None else (0, 0)))
        self._saved_revision = self._edit.revision

        self._update_file_meta_label(cap)

        self.text_box.delete("1.0", "end")
        if cap.text:
            self.text_box.insert("1.0", cap.text)
        self._update_text_meta_label(cap.text)

        self._redraw_editor_canvas()
        self.editor_canvas.focus_set()

    def _update_file_meta_label(self, cap: SavedCapture) -> None:
        dims = f"{self._base_img.width}×{self._base_img.height}" if self._base_img else ""
        crop = self._session.crop if self._base_img is not None else None
        if crop is not None:
            dims = f"裁切後 {crop[2] - crop[0]}×{crop[3] - crop[1]}（原圖 {dims}）"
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
        self._reset_cursor()

    def _reset_cursor(self) -> None:
        self.editor_canvas.configure(cursor="hand2" if self._edit.tool == "pan" else "tcross")

    def _on_canvas_focus_out(self, event: tk.Event) -> None:
        set_ime_enabled(self.editor_canvas.winfo_id(), True)
        self._on_space_release(event)  # 焦點離開後收不到放開空白鍵，避免卡在平移模式

    def _on_space_release(self, _event: tk.Event) -> None:
        self._space_pan_held = False
        if self._pan_drag_start is not None:
            self._pan_drag_start = None
            self._reset_cursor()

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

        cw = max(120, self.editor_canvas.winfo_width())
        ch = max(120, self.editor_canvas.winfo_height())

        if self._base_img is None:
            self._sprite_tks = []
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
                target_w = max(1, int(round((src_x1 - src_x0) * s)))
                target_h = max(1, int(round((src_y1 - src_y0) * s)))
                # 拖曳圖層或滑過時畫面範圍不變，沿用上次縮放好的底圖。
                view = (s, src_x0, src_y0, src_x1, src_y1, target_w, target_h)
                if self._base_view_img is not self._base_img or self._base_view != view:
                    sub_img = self._base_img.crop((src_x0, src_y0, src_x1, src_y1))
                    if (target_w, target_h) != sub_img.size:
                        resample = Image.Resampling.NEAREST if s >= 2.5 else (
                            Image.Resampling.BICUBIC if s > 1.0 else Image.Resampling.LANCZOS
                        )
                        sub_img = sub_img.resize((target_w, target_h), resample)
                    self._scaled_base_tk = ImageTk.PhotoImage(sub_img)
                    self._base_view_img, self._base_view = self._base_img, view
                draw_x = int(round(self._off_x + src_x0 * s))
                draw_y = int(round(self._off_y + src_y0 * s))
                self.editor_canvas.create_image(draw_x, draw_y, image=self._scaled_base_tk, anchor="nw")

        self._sprite_tks = ui.draw_layers(
            self.editor_canvas, self._edit, (self._off_x, self._off_y), s, self._sprite_cache,
            pad=int(4 * self.ui_scale), outline=max(2, int(round(1.5 * self.ui_scale))), dash=(4, 3),
            tag="layer", view=(cw, ch),
        )
        crop = self._session.crop
        if crop is not None:
            ui.draw_crop_mask(self.editor_canvas, (self._off_x, self._off_y, self._off_x + disp_w, self._off_y + disp_h),
                              (self._off_x + crop[0] * s, self._off_y + crop[1] * s,
                               self._off_x + crop[2] * s, self._off_y + crop[3] * s), "layer")
        self._draw_live_stroke_in_editor()

    # ---------------- 工具模式、圖層拖曳、筆畫繪製、縮放、方向鍵微調 ----------------
    def _set_tool_mode(self, mode: ToolMode) -> None:
        self._edit.set_tool(mode)
        self._reset_cursor()
        self._refresh_tool_button_styles()
        self._apply()
        self._show_tool_hint()
        self.editor_canvas.focus_set()

    def _show_tool_hint(self) -> None:
        hint = _TOOL_HINTS.get(self._edit.tool)
        if hint:
            self._flash_status(hint)

    def _refresh_tool_button_styles(self) -> None:
        ui.select_tool(self._tool_btns, self._edit.tool)

    def _choose_color(self, color: str) -> None:
        """使用畫筆時換之後的筆色並記住；選取既有筆畫時只改那一筆。"""
        self._edit.set_color(color)
        kind = self._edit.tool
        if kind in STROKE_TOOLS:
            ui.set_tool_color(self._tool_btns[kind], kind, color)
            setattr(self.config, f"{kind}_color", color)
            if self.on_colors_changed is not None:
                self.on_colors_changed()
            self._flash_status(f"{ui.stroke_name(kind, color)}顏色：{ui.color_name(kind, color)}")
        self._apply()
        self.editor_canvas.focus_set()

    def _choose_custom_color(self) -> None:
        target = self._edit.color_target()
        if target is None:
            return
        _rgb, picked = colorchooser.askcolor(color=target[1], parent=self.win, title="自訂畫筆顏色")
        color = normalize_hex_color(picked)
        if color is not None:
            self._choose_color(color)
        self.editor_canvas.focus_set()

    def _invalidate_thumb_cache_for(self, png_path: Path) -> None:
        p_str = str(png_path)
        stale_keys = [k for k in self._thumb_cache if k[0] == p_str]
        for k in stale_keys:
            self._thumb_cache.pop(k, None)

    def _apply(self, *, sync_clipboard: bool = True) -> None:
        """重畫畫布；共用編輯邏輯有新的有效修改時才存檔並同步剪貼簿，每個事件最多一次。"""
        self._redraw_editor_canvas()
        if self._edit.revision != self._saved_revision:
            self._saved_revision = self._edit.revision
            msg = _SAVED_MESSAGES.get(self._edit.last_change, "已更新圖層並同步剪貼簿")
            change = self._edit.last_change
            # 取消裁切也算 crop，這時沒有遮住任何東西，不必提醒。
            redacted = change in _REDACTING_CHANGES and (change != "crop" or self._session.crop is not None)
            self._persist_layers_and_sync_clipboard(msg + (_REDACT_REMINDER if redacted else ""),
                                                    sync_clipboard=sync_clipboard,
                                                    duration_ms=_REMINDER_MS if redacted else _STATUS_MS)

    def _persist_layers_and_sync_clipboard(self, msg: str = "已更新圖層並同步剪貼簿", *, sync_clipboard: bool = True,
                                           duration_ms: int = _STATUS_MS) -> None:
        if self._selected_capture_idx is None or self._base_img is None:
            return
        cap, base = self.captures[self._selected_capture_idx], self._base_img
        # 合成與剪貼簿在這裡完成，馬上按 Ctrl+V 就是最新的圖；最花時間的 PNG 壓縮與寫檔交給背景。
        # 圖層用副本，存檔期間可以繼續編輯。連續修改時，還沒開始寫的舊版會直接被新版取代。
        final_img = self._session.render_onto_image(base)
        layers = self._session.snapshot()
        box = self._thumb_box()

        def _save() -> tuple[float, Image.Image]:
            save_updated_capture_layers(cap, base, layers, final_img)
            return cap.png_path.stat().st_mtime, _thumbnail_image(final_img, box)

        self._saver.submit(_save, lambda result, exc: self._on_layers_saved(cap, len(layers.items),
                                                                             final_img.size, result, exc))
        if self._save_timer is None:
            self._save_timer = self.win.after(_SAVE_POLL_MS, self._poll_saves)
        self._update_file_meta_label(cap)
        if not sync_clipboard:
            return
        copied = copy_image_to_clipboard(final_img)
        if copied:
            self._flash_status(msg, is_error=False, duration_ms=duration_ms)
        else:
            logger.warning("更新圖層後寫入剪貼簿失敗 (%s)", cap.stem)
            self._flash_status("剪貼簿忙碌未同步（請點「複製圖片」重試），圖層仍會存檔", is_error=True)

    def _poll_saves(self) -> None:
        self._save_timer = self.win.after(_SAVE_POLL_MS, self._poll_saves) if self._saver.deliver() else None

    def _on_layers_saved(self, cap: SavedCapture, layer_count: int, size: tuple[int, int],
                         result: tuple[float, Image.Image] | None, exc: Exception | None) -> None:
        if exc is not None or result is None:  # 磁碟已滿、檔案被鎖或被外部改掉：畫面保留修改，明確告知未存檔
            logger.error("儲存圖層失敗 (%s)", cap.stem, exc_info=exc)
            self._flash_status(f"圖層未能存檔：{exc}", is_error=True)
            return
        if self._saver.busy:
            return  # 後面還有更新的版本正在寫入同一個檔案，等它完成再更新卡片
        mtime, thumb = result
        self._invalidate_thumb_cache_for(cap.png_path)
        self._thumb_cache[(str(cap.png_path), mtime)] = (ImageTk.PhotoImage(thumb), size)
        self._update_card(next((i for i, c in enumerate(self.captures) if c is cap), None), layer_count)

    def _draw_live_stroke_in_editor(self) -> None:
        stroke = self._edit.stroke
        s = self._disp_scale
        shape = self._edit.shape
        if shape is not None:
            width = max(2, int(round(stroke_width_for("pen", self._session.current_scale) * s)))
            a = (self._off_x + shape.start[0] * s, self._off_y + shape.start[1] * s)
            b = (self._off_x + shape.end[0] * s, self._off_y + shape.end[1] * s)
            ui.draw_live_shape(self.editor_canvas, self._edit.tool, a, b, width)
            return
        if stroke is None:
            self.editor_canvas.delete("live_stroke")
            return
        width = max(2, int(round(stroke_width_for(self._edit.tool, self._session.current_scale) * s)))
        pts = [(self._off_x + x * s, self._off_y + y * s) for x, y in stroke.preview]
        ui.draw_live_stroke(self.editor_canvas, pts, self._edit.tool, width,
                            self._edit.stroke_colors.get(self._edit.tool))

    def _on_canvas_motion(self, event: tk.Event) -> None:
        self._mouse_canvas_pos = (event.x, event.y)
        if self._base_img is None or self._pan_drag_start is not None:
            return

        if self._edit.typing_moved_away((event.x, event.y), 26.0 * self.ui_scale):
            self._apply()

        if self._space_pan_held or self._edit.tool == "pan":
            self.editor_canvas.configure(cursor="hand2")
            return

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        if self._is_inside_image(ix, iy):
            if self._edit.tool in DRAW_TOOLS:
                hit = None
                self.editor_canvas.configure(cursor="pencil" if self._edit.tool == "pen" else "tcross")
            else:
                hit = self._session.hit_test(ix, iy)
                over = "X_cursor" if self._edit.tool == "eraser" else "fleur"
                self.editor_canvas.configure(cursor=over if hit is not None else "tcross")
        else:
            hit = None
            self.editor_canvas.configure(cursor="arrow")

        if hit != self._edit.hover:
            self._edit.hover = hit
            self._redraw_editor_canvas()

    def _on_canvas_left_down(self, event: tk.Event) -> None:
        self.editor_canvas.focus_set()
        if self._base_img is None:
            return
        if self._space_pan_held or self._edit.tool == "pan":
            self._on_pan_start(event)
            return

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        if self._is_inside_image(ix, iy):
            self._edit.press(ix, iy)
            if self._edit.drag is not None:
                self.editor_canvas.configure(cursor="fleur")
        else:
            self._edit.press_outside()
        self._apply()
        request = self._edit.text_request
        if request is not None:
            self._edit.text_request = None

            def add(text: str, style: TextStyle | None) -> None:
                self._text_style = style
                self._edit.add_text(text, *request, style=style)

            self._prompt_text("新增文字方塊", "", self._text_style, add)

    def _on_canvas_double_click(self, event: tk.Event) -> None:
        """雙擊文字方塊修改內容（橡皮擦與移動畫面以外的工具皆可）。

        Tk 的雙擊會取代第二次按下的事件，所以先照一般按下處理，行為和單擊相同。
        """
        self._on_canvas_left_down(event)
        if self._base_img is None or self._space_pan_held or self._text_dialog_open() or self._edit.tool in ("eraser", "pan"):
            return
        hit = self._session.hit_test(*self._canvas_to_image_coords(event.x, event.y))
        if hit is None or self._session.items[hit].kind != "text":
            return
        self._edit.finish_gesture()
        self._edit.text_request = None
        item = self._session.items[hit]
        self._prompt_text("修改文字方塊（清空即刪除）", item.text, item.style,
                          lambda text, style, it=item: self._edit.set_text(self._session.items.index(it), text, style)
                          if it in self._session.items else False)

    def _text_dialog_open(self) -> bool:
        dlg = self._text_dialog
        try:
            return dlg is not None and bool(dlg.winfo_exists())
        except tk.TclError:
            return False

    def _prompt_text(self, title: str, initial: str, style: TextStyle | None,
                     on_ok: Callable[[str, TextStyle | None], object]) -> None:
        """文字方塊輸入框：可用輸入法打中文，並選擇簡單或鮮豔樣式；Enter 確定、Esc 取消。"""
        s = self.ui_scale
        border_px = max(1, int(round(s)))
        cap_idx = self._selected_capture_idx
        dlg = tk.Toplevel(self.win)
        dlg.title(title)
        dlg.configure(bg=ui.PANEL)
        dlg.transient(self.win)
        dlg.resizable(False, False)
        dw, dh = int(440 * s), int(150 * s)
        wx = self.win.winfo_rootx() + max(20, (self.win.winfo_width() - dw) // 2)
        wy = self.win.winfo_rooty() + max(20, (self.win.winfo_height() - dh) // 3)
        dlg.geometry(f"{dw}x{dh}+{wx}+{wy}")
        wrap = tk.Frame(dlg, bg=ui.PANEL, padx=int(20 * s), pady=int(14 * s),
                        highlightbackground=ui.LINE, highlightthickness=border_px)
        wrap.pack(fill="both", expand=True)
        tk.Label(wrap, text=title, bg=ui.PANEL, fg=ui.TEXT, font=ui.font(s, 13, True),
                 anchor="w").pack(fill="x", pady=(0, int(8 * s)))
        value = tk.StringVar(value=initial)
        entry = tk.Entry(wrap, textvariable=value, bg=ui.SURFACE, fg=ui.TEXT, insertbackground=ui.ACCENT,
                         selectbackground=ui.PRIMARY, selectforeground="#FFFFFF", relief="flat",
                         highlightbackground=ui.LINE, highlightcolor=ui.ACCENT,
                         highlightthickness=border_px, font=ui.font(s, 14))
        entry.pack(fill="x", ipady=int(4 * s))
        row = tk.Frame(wrap, bg=ui.PANEL)
        row.pack(fill="x", pady=(int(10 * s), 0))
        chosen_style = ui.text_style_picker(row, s, style, entry.focus_set)

        def close(apply: bool) -> None:
            text = value.get()
            dlg.destroy()
            # 輸入期間切換到別張擷圖時，不把文字加到另一張圖上。
            if apply and cap_idx == self._selected_capture_idx and self._base_img is not None:
                on_ok(text, chosen_style())
                self._apply()
            self.editor_canvas.focus_set()

        ui.button(row, "確定 (Enter)", lambda: close(True), s, tone="primary").pack(side="right", padx=(int(8 * s), 0))
        ui.button(row, "取消 (Esc)", lambda: close(False), s).pack(side="right")
        entry.bind("<Return>", lambda _e: (close(True), "break")[1])
        entry.bind("<KP_Enter>", lambda _e: (close(True), "break")[1])
        dlg.bind("<Escape>", lambda _e: (close(False), "break")[1])
        dlg.protocol("WM_DELETE_WINDOW", lambda: close(False))
        self._text_dialog = dlg
        dlg.grab_set()
        entry.focus_set()
        entry.selection_range(0, "end")

    def _on_canvas_left_drag(self, event: tk.Event) -> None:
        self._mouse_canvas_pos = (event.x, event.y)
        if self._pan_drag_start is not None:
            self._on_pan_drag(event)
            return
        if self._base_img is None:
            return
        _, shift = key_modifiers(event.state)
        if self._edit.drag_to(*self._canvas_to_image_coords(event.x, event.y), shift):
            if self._edit.stroke is not None or self._edit.shape is not None:
                self._draw_live_stroke_in_editor()  # 畫筆畫或圖形時只更新預覽
            else:
                self._redraw_editor_canvas()

    def _on_canvas_left_up(self, event: tk.Event) -> None:
        if self._pan_drag_start is not None:
            self._on_pan_end(event)
            return
        # 存檔與否只看放開時圖層是否真的和按下時不同，不受縮放倍率或移動速度影響。
        self._edit.release()
        self._apply()
        region, self._edit.snip_request = self._edit.snip_request, None
        if region is not None:
            self._snip_to_new_capture(region)

    def _snip_to_new_capture(self, region: tuple[int, int, int, int]) -> None:
        """把目前圖片的框選範圍（含標註）另存成新的一張並切換過去；原圖與它的圖層都不變。"""
        if self._base_img is None:
            return
        image = self._session.render_region(self._base_img, region)
        if image is None:
            self._flash_status("框選範圍在裁切範圍外，沒有擷取", is_error=True)
            return
        self._saver.wait()  # 新增一張可能會清理最舊的擷圖，先讓目前這張寫完
        try:
            saved = save_capture_pair(image, "", self.config.resolved_temp_dir(), max_items=self.config.max_temp_items)
        except OSError as exc:
            logger.exception("擷取成新圖存檔失敗")
            self._flash_status(f"新圖未能存檔：{exc}", is_error=True)
            return
        copied = copy_image_to_clipboard(image)
        self._edit.set_tool("badge")  # 換到新圖後直接標註，避免又從新圖再擷取一次
        self._refresh_tool_button_styles()
        self.refresh_list(select_stem=saved.stem)
        if self.on_new_image:
            self.on_new_image(saved, image)
        if copied:
            self._flash_status(f"已擷取成新圖並複製（{image.width}×{image.height}），原圖保留在左側清單")
        else:
            logger.warning("擷取成新圖後寫入剪貼簿失敗 (%s)", saved.stem)
            self._flash_status("新圖已存檔，但剪貼簿忙碌未同步（請點「複製圖片」重試）", is_error=True)

    def _on_canvas_right_down(self, event: tk.Event) -> None:
        self.editor_canvas.focus_set()
        if self._base_img is None or self._edit.tool == "pan":
            return
        if self._edit.cancel_typing():
            self._redraw_editor_canvas()
            return
        hit_idx = self._session.hit_test(*self._canvas_to_image_coords(event.x, event.y))
        if hit_idx is not None:
            self._edit.delete(hit_idx)
            self._apply()

    def _on_canvas_wheel(self, event: tk.Event) -> None:
        if self._base_img is None:
            return
        ctrl_held, shift_held = key_modifiers(event.state)
        steps = 1 if event.delta > 0 else -1
        if self._edit.tool == "pan":  # 移動畫面時滾輪一律縮放圖片，不調整標註大小
            self._step_zoom(steps, anchor_canvas=(event.x, event.y))
            return

        # Shift + 滾輪：快速調整目前畫筆／螢光筆／標號預設粗細
        if shift_held and not ctrl_held:
            new_sc = self._edit.resize(None, steps)
            self._flash_status(f"畫筆／標號尺寸：{int(round(new_sc * 100))}%", is_error=False)
            return

        ix, iy = self._canvas_to_image_coords(event.x, event.y)
        hit_idx = None if (ctrl_held or self._edit.typing) else self._session.hit_test(ix, iy)

        # 滑鼠指在既有標號或筆畫上轉滾輪 -> 調整該圖層粗細大小；指在空白處轉滾輪 -> 放大縮小整張圖片！
        if hit_idx is not None:
            self._edit.resize(hit_idx, steps)
            self._apply()
            return

        self._step_zoom(steps, anchor_canvas=(event.x, event.y))

    def _on_canvas_key(self, event: tk.Event) -> str | None:
        if self._base_img is None:
            return None
        keysym = event.keysym
        ctrl_held, shift_held = key_modifiers(event.state)
        typing = self._edit.typing is not None

        if keysym == "F2" or (ctrl_held and keysym.lower() == "r"):
            self._prompt_rename()
            return "break"
        if ctrl_held and keysym.lower() == "c":
            self._copy_selected_image()
            return "break"
        if ctrl_held and keysym.lower() == "t":
            self._pin_selected_image()
            return "break"
        if keysym == "space" and not typing:
            self._space_pan_held = True
            self.editor_canvas.configure(cursor="hand2")
            return "break"
        if keysym in ("Return", "KP_Enter"):
            if typing:
                self._edit.commit_typing()
                self._apply()
            else:
                self._copy_selected_image()
            return "break"
        if keysym == "Escape" and self._edit.cancel_typing():
            self._redraw_editor_canvas()
            return "break"

        if self._edit.tool == "pan":
            if keysym in ARROW_KEYS:
                step = (160 if shift_held else 40) * self.ui_scale
                ux, uy = ARROW_KEYS[keysym]
                self._pan_x += ux * step
                self._pan_y += uy * step
                self._redraw_editor_canvas()
                return "break"
            if keysym == "BackSpace":
                return "break"  # 移動畫面時不復原標註，要復原請按 Ctrl+Z

        w, h = self._base_img.size
        ix, iy = self._canvas_to_image_coords(*self._mouse_canvas_pos)
        typing_at = (max(16.0, min(float(w - 16), ix)), max(16.0, min(float(h - 16), iy)))
        action = self._edit.handle_key(keysym, event.char, event.state, (ix, iy), typing_at, self._mouse_canvas_pos)
        if action == "tool":
            self._reset_cursor()
            self._refresh_tool_button_styles()
            self._apply()
            self._show_tool_hint()
            return "break"
        elif action == "default_scale":
            self._flash_status(f"畫筆／標號尺寸：{int(round(self._session.current_scale * 100))}%")
        elif not action and keysym == "BackSpace":
            self._edit.undo()  # 沒有輸入中時，Backspace 等同復原
            action = "undo"
        elif not action and keysym == "Tab":
            return "break"
        if not action:
            return None
        self._apply()
        return "break"

    def _undo_layer_edit(self) -> None:
        self._edit.undo()
        self._apply()
        self.editor_canvas.focus_set()

    def _clear_all_layers(self) -> None:
        self._edit.clear()
        self._apply()
        self.editor_canvas.focus_set()

    # ---------------- 複製圖片 / 文字 / 開資料夾 / 觸發新擷圖 ----------------
    def _copy_selected_image(self) -> bool:
        if self._selected_capture_idx is None:
            return False
        if self._edit.typing is not None:
            self._edit.commit_typing()
            self._apply(sync_clipboard=False)  # 下面會再複製一次，不必重複寫入剪貼簿
        cap = self.captures[self._selected_capture_idx]
        try:
            if self._base_img is not None:
                final_img = self._session.render_onto_image(self._base_img)
            else:
                with open_png(cap.png_path) as im:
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

    def _rendered_selected_image(self) -> Image.Image | None:
        if self._selected_capture_idx is None:
            return None
        cap = self.captures[self._selected_capture_idx]
        if self._base_img is not None:
            return self._session.render_onto_image(self._base_img)
        with open_png(cap.png_path) as im:
            return im.convert("RGB")

    def _pin_selected_image(self) -> PinWindow | None:
        """把目前這張（含標註）釘在桌面最上層，切到其他軟體時可以對照著看。"""
        if self._selected_capture_idx is None:
            return None
        if self._edit.typing is not None:
            self._edit.commit_typing()
            self._apply()
        cap = self.captures[self._selected_capture_idx]
        try:
            image = self._rendered_selected_image()
        except OSError as exc:
            self._flash_status(f"釘選失敗: {exc}", is_error=True)
            return None
        if image is None:
            return None
        if self.on_pin:
            pin = self.on_pin(image, cap.stem)
        else:
            pin = PinWindow(self.root, image, cap.stem,
                            on_close=lambda p: p in self.pins and self.pins.remove(p))
            self.pins.append(pin)
        self._flash_status("已釘選到桌面最上層（雙擊或 Esc 關閉，滾輪縮放）")
        return pin if isinstance(pin, PinWindow) else None

    def _capture_menu_items(self) -> list[tuple[str, str]]:
        delay = self.config.delay_seconds()
        delays = sorted({3, 5, 10, delay})
        return [("擷取目前視窗", "capture_window"), ("擷取整個螢幕", "capture_screen"),
                ("重複上次框選範圍", "capture_repeat")] + \
               [(f"{sec} 秒後擷圖（抓選單）", f"capture_delay:{sec}") for sec in delays]

    def _show_capture_menu(self) -> None:
        if not self.on_command:
            return
        menu = tk.Menu(self.win, tearoff=False)
        for label, cmd in self._capture_menu_items():
            menu.add_command(label=label, command=lambda c=cmd: self.on_command and self.on_command(c))
        menu.add_separator()
        menu.add_command(label="快捷鍵設定…", command=lambda: self.on_command and self.on_command("hotkey_settings"))
        btn = self._capture_menu_btn
        try:
            menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
        finally:
            menu.grab_release()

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
            self._update_card(self._selected_capture_idx)

    def _save_edited_text(self) -> None:
        if self._selected_capture_idx is None:
            return
        cap = self.captures[self._selected_capture_idx]
        new_txt = self.text_box.get("1.0", "end-1c").strip()
        update_capture_text(cap.txt_path, new_txt)
        cap.text = new_txt
        self._update_text_meta_label(new_txt)
        self._update_card(self._selected_capture_idx)
        self._flash_status("已儲存文字修改", is_error=False)

    def _open_folder(self) -> None:
        os.startfile(str(self.config.resolved_temp_dir()))

    def _capture_now(self) -> None:
        if self.on_trigger_capture:
            self.on_trigger_capture()

    def _flash_status(self, msg: str, is_error: bool = False, duration_ms: int = _STATUS_MS) -> None:
        self._status_lbl.configure(fg="#F87171" if is_error else "#34D399")
        self._shortcuts.pack_forget()
        self._status_var.set(msg)
        if self._status_timer:
            self.win.after_cancel(self._status_timer)
        self._status_timer = self.win.after(duration_ms, self._restore_shortcuts)

    def _restore_shortcuts(self) -> None:
        self._status_timer = None
        self._status_var.set("")
        self._shortcuts.pack(side="left", fill="x", expand=True, padx=round(8 * self.ui_scale))
