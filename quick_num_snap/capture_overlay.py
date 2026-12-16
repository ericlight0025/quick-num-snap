from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import threading
import tkinter as tk
from typing import Callable

from PIL import Image, ImageEnhance, ImageTk

from .annotator import (
    AnnotationItem,
    AnnotationSession,
    ToolMode,
    get_item_sprite,
    stroke_width_for,
)
from .config import AppConfig
from .logging_utils import get_logger
from .ocr_engine import OcrOutcome, WindowsOcrWorker
from .storage import PendingText, SavedCapture, finish_pending_text, pending_text, save_capture_pair, update_capture_text
from .win32_bridge import (
    copy_image_to_clipboard,
    copy_text_to_clipboard,
    get_system_dpi_scale,
    grab_virtual_screen,
    monitor_bounds,
    set_ime_enabled,
)


logger = get_logger("overlay")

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


@dataclass
class CaptureResult:
    saved: SavedCapture
    copied_to_clipboard: bool
    annotation_count: int
    ocr_done: threading.Event | None = None


class OcrSaveCoordinator:
    """執行緒安全協調器：消除『寫入圖片期間 OCR 剛好完成』導致兩邊都漏寫 .txt 的競態條件。"""

    def __init__(self, ocr_enabled: bool = True) -> None:
        self._lock = threading.Lock()
        self.ocr_enabled = ocr_enabled
        self.ocr_done: bool = not ocr_enabled
        self.ocr_text: str = ""
        self.user_edited: bool = False
        self._pending: PendingText | None = None

    def mark_user_edited(self) -> None:
        with self._lock:
            self.user_edited = True

    def is_done(self) -> bool:
        with self._lock:
            return self.ocr_done

    def snapshot_for_save(self, widget_text: str | None) -> str:
        with self._lock:
            if self.user_edited or (self.ocr_done and widget_text is not None):
                return (widget_text or "").strip()
            return self.ocr_text.strip() if self.ocr_done else ""

    def bind_saved_path_or_flush(
        self,
        txt_path: Path,
        initially_written_text: str,
        widget_text: str | None,
    ) -> tuple[bool, str]:
        """優先保留手動文字。若 OCR 還在執行，將工作綁定到此份檔案。"""
        with self._lock:
            if self.user_edited:
                final_text = widget_text.strip() if widget_text is not None else initially_written_text
            elif not self.ocr_done:
                self._pending = pending_text(txt_path)
                return False, initially_written_text
            else:
                final_text = self.ocr_text.strip()
            need_flush = final_text != initially_written_text

        if need_flush:
            update_capture_text(txt_path, final_text)
        return need_flush, final_text

    def on_ocr_completed(self, recognized_text: str) -> Path | None:
        with self._lock:
            self.ocr_done = True
            self.ocr_text = (recognized_text or "").strip()
            ticket, self._pending = self._pending, None
        return finish_pending_text(ticket, self.ocr_text) if ticket else None


class CaptureOverlay:
    """全螢幕凍結擷圖層：框選 → 可直接標數字/移動圖層 + 下方即時 OCR → Enter 暫存並自動回到主編輯視窗。"""

    def __init__(
        self,
        root: tk.Misc,
        config: AppConfig,
        ocr_worker: WindowsOcrWorker,
        on_complete: Callable[[CaptureResult | None], None] | None = None,
        on_late_ocr: Callable[[Path, str], None] | None = None,
    ) -> None:
        self.root = root
        self.config = config
        self.ocr_worker = ocr_worker
        self.on_complete = on_complete
        self.on_late_ocr = on_late_ocr

        self.full_img, (self.vx, self.vy, self.vw, self.vh) = grab_virtual_screen()
        self.dim_img = ImageEnhance.Brightness(self.full_img).enhance(0.42)
        self.ui_scale = get_system_dpi_scale()

        # 在 4K / 高 DPI 螢幕上自動放大預設標號尺寸，避免圓圈號碼過小
        dpi_adjusted_scale = round(config.default_scale * max(1.0, self.ui_scale * 0.85), 2)
        self.session = AnnotationSession(
            default_scale=dpi_adjusted_scale,
            badge_color=config.badge_color,
        )

        self.phase: str = "selecting"
        self._closed = False
        self._ocr_done: threading.Event | None = None
        self._copy_reset: str | None = None

        self._drag_start: tuple[int, int] | None = None
        self.region: tuple[int, int, int, int] | None = None
        self.crop_img: Image.Image | None = None

        self._mouse_pos: tuple[int, int] = (self.vw // 2, self.vh // 2)
        self._tool_mode: ToolMode = "badge"
        self._tool_btns: dict[ToolMode, tk.Button] = {}
        self._active_stroke_raw: list[tuple[float, float]] = []
        self._active_stroke_preview: list[tuple[float, float]] = []

        self._hover_item_idx: int | None = None
        self._selected_item_idx: int | None = None
        self._dragging_item_idx: int | None = None
        self._drag_offset: tuple[float, float] = (0.0, 0.0)
        self._undo_stack: list[list[dict]] = []

        self._typing_text: str = ""
        self._typing_rel_pos: tuple[float, float] = (0.0, 0.0)
        self._typing_anchor_canvas: tuple[int, int] = (0, 0)

        # F2 預先命名（空字串代表使用預設 snap_時間戳）
        self._custom_name: str = ""

        # 執行緒安全 OCR 狀態協調器
        self._ocr_coord = OcrSaveCoordinator(ocr_enabled=config.ocr_enabled)
        self._ui_applied_ocr = False
        self._ocr_displayed = ""

        self._dim_tk: ImageTk.PhotoImage | None = None
        self._live_crop_tk: ImageTk.PhotoImage | None = None
        self._annot_sprite_tks: list[ImageTk.PhotoImage] = []

        self._panel_frame: tk.Frame | None = None
        self._panel_window_id: int | None = None
        self._status_var = tk.StringVar(value="辨識文字中...")
        self._status_lbl: tk.Label | None = None
        self._hint_var = tk.StringVar(value="")
        self._ocr_text_widget: tk.Text | None = None
        self._panel_drag_offset: tuple[int, int] | None = None

        self.top = tk.Toplevel(self.root)
        self._build_window()

    def _build_window(self) -> None:
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg="#000000")
        # 座標前固定用「+」：負值須寫成 +-300，若寫成 -300 會被 Tk 當成「距離螢幕右緣 300」
        self.top.geometry(f"{self.vw}x{self.vh}+{self.vx}+{self.vy}")

        self.canvas = tk.Canvas(
            self.top,
            width=self.vw,
            height=self.vh,
            highlightthickness=0,
            bd=0,
            bg="#000000",
            cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True)

        self._dim_tk = ImageTk.PhotoImage(self.dim_img)
        self.canvas.create_image(0, 0, image=self._dim_tk, anchor="nw", tags="backdrop")

        # 依實際文字 bbox 自動包覆頂部提示框，完美適應 4K 200% DPI
        cx = self.vw // 2
        cy = max(int(44 * self.ui_scale), -self.vy + int(44 * self.ui_scale))
        txt_id = self.canvas.create_text(
            cx,
            cy,
            text="拖曳滑鼠框選擷圖範圍  ｜  Ctrl+A 全螢幕  ｜  Esc 取消",
            fill="#F0F4FF",
            font=("Microsoft JhengHei UI", 11, "bold"),
            tags="select_banner",
        )
        tb = self.canvas.bbox(txt_id)
        if tb:
            pad_x = int(20 * self.ui_scale)
            pad_y = int(10 * self.ui_scale)
            rect_id = self.canvas.create_rectangle(
                tb[0] - pad_x,
                tb[1] - pad_y,
                tb[2] + pad_x,
                tb[3] + pad_y,
                fill="#141824",
                outline="#3B4258",
                width=max(1, int(round(self.ui_scale))),
                tags="select_banner",
            )
            self.canvas.tag_lower(rect_id, txt_id)

        self.canvas.bind("<ButtonPress-1>", self._on_left_down)
        self.canvas.bind("<B1-Motion>", self._on_left_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_left_up)
        self.canvas.bind("<ButtonPress-3>", self._on_right_down)
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)

        self.canvas.bind("<KeyPress>", self._on_canvas_key)
        self.canvas.bind("<FocusIn>", lambda _e: set_ime_enabled(self.canvas.winfo_id(), False))
        self.canvas.bind("<FocusOut>", lambda _e: set_ime_enabled(self.canvas.winfo_id(), True))
        self.top.bind("<Escape>", self._on_escape)
        self.top.bind("<Control-Return>", lambda e: self._finish_and_save())

        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()
        self.canvas.focus_set()

    def _push_undo_snapshot(self) -> None:
        self._undo_stack.append(self.session.to_list())
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)

    # ---------------- 階段 1：框選區域 ----------------
    def _on_left_down(self, event: tk.Event) -> None:
        self.canvas.focus_set()
        if self.phase == "selecting":
            self._drag_start = (event.x, event.y)
            self.canvas.delete("select_banner")
            return

        if self._typing_text:
            self._commit_typing_buffer()

        if not self.region:
            return
        rx1, ry1, rx2, ry2 = self.region
        if not (rx1 <= event.x <= rx2 and ry1 <= event.y <= ry2):
            self._selected_item_idx = None
            self._redraw_annotations()
            return

        rel_x = float(event.x - rx1)
        rel_y = float(event.y - ry1)

        if self._tool_mode in ("pen", "highlighter"):
            self._selected_item_idx = None
            self._active_stroke_raw = [(rel_x, rel_y)]
            self._active_stroke_preview = [(rel_x, rel_y)]
            self._draw_live_stroke_on_canvas()
            return

        hit_idx = self.session.hit_test(rel_x, rel_y)
        if hit_idx is not None:
            item = self.session.items[hit_idx]
            self._selected_item_idx = hit_idx
            self._dragging_item_idx = hit_idx
            self._drag_offset = (item.x - rel_x, item.y - rel_y)
            self._push_undo_snapshot()
            self.canvas.configure(cursor="fleur")
            self._redraw_annotations()
            self._update_hint_bar()
        else:
            self._push_undo_snapshot()
            self.session.add_badge(rel_x, rel_y)
            self._selected_item_idx = len(self.session.items) - 1
            self._hover_item_idx = self._selected_item_idx
            self.canvas.configure(cursor="fleur")
            self._redraw_annotations()
            self._update_hint_bar()

    def _on_left_drag(self, event: tk.Event) -> None:
        self._mouse_pos = (event.x, event.y)
        if self.phase == "selecting" and self._drag_start is not None:
            sx, sy = self._drag_start
            x1, x2 = sorted((max(0, sx), min(self.vw, event.x)))
            y1, y2 = sorted((max(0, sy), min(self.vh, event.y)))
            self._draw_live_selection(x1, y1, x2, y2)
            return

        if self.phase == "annotating" and self._active_stroke_raw and self.region:
            rx1, ry1, rx2, ry2 = self.region
            w = float(rx2 - rx1)
            h = float(ry2 - ry1)
            rel_x = max(0.0, min(w, float(event.x - rx1)))
            rel_y = max(0.0, min(h, float(event.y - ry1)))
            shift_held = (int(event.state) & 0x0001) != 0
            sx0, sy0 = self._active_stroke_raw[0]
            if shift_held:
                if abs(rel_x - sx0) >= abs(rel_y - sy0):
                    rel_y = sy0
                else:
                    rel_x = sx0
                self._active_stroke_preview = [(sx0, sy0), (rel_x, rel_y)]
            else:
                lx, ly = self._active_stroke_raw[-1]
                if (rel_x - lx) ** 2 + (rel_y - ly) ** 2 >= 2.25:
                    self._active_stroke_raw.append((rel_x, rel_y))
                self._active_stroke_preview = list(self._active_stroke_raw)
            self._draw_live_stroke_on_canvas()
            return

        if self.phase == "annotating" and self._dragging_item_idx is not None and self.region:
            rx1, ry1, rx2, ry2 = self.region
            w = rx2 - rx1
            h = ry2 - ry1
            rel_x = max(0.0, min(float(w), float(event.x - rx1) + self._drag_offset[0]))
            rel_y = max(0.0, min(float(h), float(event.y - ry1) + self._drag_offset[1]))
            if 0 <= self._dragging_item_idx < len(self.session.items):
                self.session.items[self._dragging_item_idx].move_to(rel_x, rel_y)
                self._redraw_annotations()

    def _on_left_up(self, event: tk.Event) -> None:
        if self.phase == "selecting" and self._drag_start is not None:
            sx, sy = self._drag_start
            self._drag_start = None
            x1, x2 = sorted((max(0, sx), min(self.vw, event.x)))
            y1, y2 = sorted((max(0, sy), min(self.vh, event.y)))
            if (x2 - x1) < 10 or (y2 - y1) < 10:
                self.canvas.delete("selection_box")
                return
            self._enter_annotation_phase(x1, y1, x2, y2)
            return

        if self.phase == "annotating":
            if self._active_stroke_raw and self._tool_mode in ("pen", "highlighter"):
                pts = list(self._active_stroke_preview or self._active_stroke_raw)
                self._active_stroke_raw.clear()
                self._active_stroke_preview.clear()
                self.canvas.delete("live_stroke")
                self._push_undo_snapshot()
                added = self.session.add_stroke(self._tool_mode, pts)
                if added is not None:
                    self._selected_item_idx = len(self.session.items) - 1
                self._redraw_annotations()
                self._update_hint_bar()
            if self._dragging_item_idx is not None and self._undo_stack[-1:] == [self.session.to_list()]:
                self._undo_stack.pop()  # 只點選、沒有移動
            self._dragging_item_idx = None

    def _draw_live_stroke_on_canvas(self) -> None:
        self.canvas.delete("live_stroke")
        if not self.region or not self._active_stroke_preview:
            return
        rx1, ry1, _, _ = self.region
        is_hl = self._tool_mode == "highlighter"
        width_px = max(2, int(round(stroke_width_for(self._tool_mode, self.session.current_scale))))
        color = "#FACC15" if is_hl else "#EF4444"
        stipple = "gray50" if is_hl else ""

        pts = [(rx1 + px, ry1 + py) for (px, py) in self._active_stroke_preview]
        if len(pts) == 1:
            r = width_px / 2.0
            x0, y0 = pts[0]
            self.canvas.create_oval(
                x0 - r, y0 - r, x0 + r, y0 + r,
                fill=color, outline="", stipple=stipple, tags="live_stroke",
            )
        else:
            flat = [coord for pt in pts for coord in pt]
            self.canvas.create_line(
                *flat,
                fill=color,
                width=width_px,
                capstyle=tk.ROUND,
                joinstyle=tk.ROUND,
                stipple=stipple,
                tags="live_stroke",
            )

    def _draw_live_selection(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.canvas.delete("selection_box")
        if (x2 - x1) >= 2 and (y2 - y1) >= 2:
            sub = self.full_img.crop((x1, y1, x2, y2))
            self._live_crop_tk = ImageTk.PhotoImage(sub)
            self.canvas.create_image(x1, y1, image=self._live_crop_tk, anchor="nw", tags="selection_box")

        self.canvas.create_rectangle(
            x1,
            y1,
            x2,
            y2,
            outline="#FF5252",
            width=max(2, int(round(2 * self.ui_scale))),
            tags="selection_box",
        )
        size_label = f"{x2 - x1} × {y2 - y1}"
        offset_y = int(32 * self.ui_scale)
        ly = y1 - offset_y if y1 >= offset_y + 6 else y1 + int(8 * self.ui_scale)
        txt_id = self.canvas.create_text(
            x1 + int(10 * self.ui_scale),
            ly + int(12 * self.ui_scale),
            text=size_label,
            anchor="w",
            fill="#FFFFFF",
            font=("Consolas", 10, "bold"),
            tags="selection_box",
        )
        tb = self.canvas.bbox(txt_id)
        if tb:
            px_pad = int(8 * self.ui_scale)
            py_pad = int(4 * self.ui_scale)
            bg_id = self.canvas.create_rectangle(
                tb[0] - px_pad,
                tb[1] - py_pad,
                tb[2] + px_pad,
                tb[3] + py_pad,
                fill="#141824",
                outline="#FF5252",
                width=max(1, int(round(self.ui_scale))),
                tags="selection_box",
            )
            self.canvas.tag_lower(bg_id, txt_id)

    # ---------------- 階段 2：標註數字 ＋ 下方即時 OCR 文字框 ----------------
    def _enter_annotation_phase(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.phase = "annotating"
        self.region = (x1, y1, x2, y2)
        self.crop_img = self.full_img.crop((x1, y1, x2, y2))
        self.canvas.configure(cursor="tcross")
        self.canvas.delete("select_banner")
        self._draw_live_selection(x1, y1, x2, y2)

        self._mouse_pos = ((x1 + x2) // 2, (y1 + y2) // 2)
        self._build_bottom_panel(x1, y1, x2, y2)
        self._update_hint_bar()

        if self.config.ocr_enabled:
            self._ocr_done = self.ocr_worker.recognize_async(self.crop_img, self._on_ocr_finished_threadsafe)
        else:
            self._ui_applied_ocr = True
            self._status_var.set("OCR 已停用")
            self._set_ocr_box_text("")

        self.canvas.focus_set()

    def _build_bottom_panel(self, x1: int, y1: int, x2: int, y2: int) -> None:
        s = self.ui_scale
        region_w = x2 - x1
        min_w = int(880 * s)
        max_w = int(1320 * s)
        margin = int(18 * s)
        # 虛擬桌面可能有實體螢幕覆蓋不到的空洞。工具列以框選中心所在螢幕為界。
        left, top, right, bottom = monitor_bounds(
            self.vx + (x1 + x2) // 2, self.vy + (y1 + y2) // 2,
            (self.vx, self.vy, self.vx + self.vw, self.vy + self.vh),
        )
        left, top, right, bottom = left - self.vx, top - self.vy, right - self.vx, bottom - self.vy
        panel_w = min(right - left - margin * 2, max(min_w, min(max_w, region_w)))
        panel_h = min(bottom - top - margin * 2, int(305 * s), max(int(248 * s), (bottom - top) // 4))
        px = max(left + margin, min(x1, right - panel_w - margin))
        gap = int(14 * s)
        if top + margin <= y2 + gap <= bottom - margin - panel_h:
            py = y2 + gap
        elif top + margin <= y1 - gap - panel_h <= bottom - margin - panel_h:
            py = y1 - gap - panel_h
        else:
            py = bottom - panel_h - margin

        panel = tk.Frame(
            self.canvas,
            bg="#131722",
            highlightbackground="#2E3A52",
            highlightthickness=max(1, int(round(s))),
            bd=0,
        )
        self._panel_frame = panel

        # 單一對齊工具列：左側為 [序號 | 紅筆 | 螢光筆] 切換與狀態，右側為操作按鈕
        top_bar = tk.Frame(panel, bg="#181D2A", padx=int(14 * s), pady=int(9 * s))
        top_bar.pack(fill="x")
        top_bar.bind("<ButtonPress-1>", self._start_panel_drag)
        top_bar.bind("<B1-Motion>", self._do_panel_drag)
        top_bar.bind("<ButtonRelease-1>", self._stop_panel_drag)

        tool_group = tk.Frame(top_bar, bg="#111520", padx=int(2 * s), pady=int(2 * s))
        tool_group.pack(side="left", padx=(0, int(12 * s)))

        t_specs: list[tuple[ToolMode, str]] = [
            ("badge", "序號 (B)"),
            ("pen", "● 紅筆 (P)"),
            ("highlighter", "● 螢光筆 (H)"),
        ]
        self._tool_btns = {}
        for t_mode, t_label in t_specs:
            b = tk.Button(
                tool_group,
                text=t_label,
                command=lambda m=t_mode: self._set_tool_mode(m),
                relief="flat",
                bd=0,
                highlightthickness=0,
                padx=int(10 * s),
                pady=int(4 * s),
                cursor="hand2",
                font=("Microsoft JhengHei UI", 9, "bold"),
            )
            b.pack(side="left", padx=int(1 * s))
            self._tool_btns[t_mode] = b
        self._refresh_tool_button_styles()

        left_info = tk.Frame(top_bar, bg="#181D2A")
        left_info.pack(side="left", fill="y")

        status_lbl = tk.Label(
            left_info,
            textvariable=self._status_var,
            bg="#181D2A",
            fg="#93C5FD",
            font=("Microsoft JhengHei UI", 10, "bold"),
            anchor="w",
        )
        status_lbl.pack(side="left")
        self._status_lbl = status_lbl

        sep_lbl = tk.Label(
            left_info,
            text="  ·  ",
            bg="#181D2A",
            fg="#475569",
            font=("Microsoft JhengHei UI", 9),
        )
        sep_lbl.pack(side="left")

        hint_lbl = tk.Label(
            left_info,
            textvariable=self._hint_var,
            bg="#181D2A",
            fg="#94A3B8",
            font=("Microsoft JhengHei UI", 9),
            anchor="w",
        )
        hint_lbl.pack(side="left")

        for w in (left_info, status_lbl, sep_lbl, hint_lbl):
            w.bind("<ButtonPress-1>", self._start_panel_drag)
            w.bind("<B1-Motion>", self._do_panel_drag)
            w.bind("<ButtonRelease-1>", self._stop_panel_drag)

        btn_padx = int(13 * s)
        btn_pady = int(5 * s)
        btn_gap = int(8 * s)

        btn_save = tk.Button(
            top_bar,
            text="完成暫存 (Enter)",
            command=self._finish_and_save,
            bg="#2563EB",
            fg="#FFFFFF",
            activebackground="#3B82F6",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=int(16 * s),
            pady=btn_pady,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        btn_save.pack(side="right", padx=(btn_gap, 0))

        btn_cancel = tk.Button(
            top_bar,
            text="取消 (Esc)",
            command=self._cancel,
            bg="#232A3B",
            fg="#CBD5E1",
            activebackground="#313B52",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=btn_padx,
            pady=btn_pady,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        btn_cancel.pack(side="right", padx=(btn_gap, 0))

        self._btn_copy_text = tk.Button(
            top_bar,
            text="複製文字",
            command=self._copy_ocr_box_text,
            bg="#232A3B",
            fg="#E2E8F0",
            activebackground="#313B52",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=btn_padx,
            pady=btn_pady,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        self._btn_copy_text.pack(side="right", padx=(btn_gap, 0))

        btn_undo = tk.Button(
            top_bar,
            text="復原",
            command=self._undo_action,
            bg="#232A3B",
            fg="#CBD5E1",
            activebackground="#313B52",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=btn_padx,
            pady=btn_pady,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        btn_undo.pack(side="right")

        # 1px 分隔線
        tk.Frame(panel, bg="#252E42", height=max(1, int(round(s)))).pack(fill="x")

        # 下方文字區：舒適內距與 1.45x 行距
        text_container = tk.Frame(panel, bg="#0E121B", padx=int(14 * s), pady=int(10 * s))
        text_container.pack(fill="both", expand=True)

        scrollbar = tk.Scrollbar(text_container, orient="vertical")
        scrollbar.pack(side="right", fill="y")

        txt = tk.Text(
            text_container,
            wrap="word",
            bg="#0E121B",
            fg="#E2E8F0",
            insertbackground="#60A5FA",
            selectbackground="#2563EB",
            selectforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=int(6 * s),
            pady=int(4 * s),
            spacing1=int(3 * s),
            spacing2=int(4 * s),
            spacing3=int(3 * s),
            font=("Microsoft JhengHei UI", 10),
            yscrollcommand=scrollbar.set,
            undo=True,
        )
        txt.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=txt.yview)
        # 進度由狀態列顯示，文字框隨時可輸入。貼上、注音選字也可能沒有 KeyRelease。
        txt.edit_modified(False)
        txt.bind("<<Modified>>", self._on_text_widget_edited)
        txt.bind("<Control-Return>", lambda e: (self._finish_and_save(), "break")[1])
        self._ocr_text_widget = txt

        self._panel_window_id = self.canvas.create_window(
            px,
            py,
            window=panel,
            anchor="nw",
            width=panel_w,
            height=panel_h,
            tags="ocr_panel",
        )

    def _start_panel_drag(self, event: tk.Event) -> None:
        if self._panel_window_id is None:
            return
        coords = self.canvas.coords(self._panel_window_id)
        if coords:
            self._panel_drag_offset = (event.x_root - self.vx - int(coords[0]), event.y_root - self.vy - int(coords[1]))

    def _do_panel_drag(self, event: tk.Event) -> None:
        if self._panel_window_id is None or self._panel_drag_offset is None:
            return
        nx = max(0, min(self.vw - 120, (event.x_root - self.vx) - self._panel_drag_offset[0]))
        ny = max(0, min(self.vh - 60, (event.y_root - self.vy) - self._panel_drag_offset[1]))
        self.canvas.coords(self._panel_window_id, nx, ny)

    def _stop_panel_drag(self, _event: tk.Event) -> None:
        self._panel_drag_offset = None
        self.canvas.focus_set()

    def _on_text_widget_edited(self, _event: tk.Event | None) -> None:
        widget = self._ocr_text_widget
        if widget is not None and widget.get("1.0", "end-1c") != self._ocr_displayed:
            self._ocr_coord.mark_user_edited()

    def _on_ocr_finished_threadsafe(self, outcome: OcrOutcome) -> None:
        recognized = outcome.text or ""
        flushed_txt_path = self._ocr_coord.on_ocr_completed(recognized)

        if flushed_txt_path is not None:
            if self.on_late_ocr:
                try:
                    self.root.after(0, lambda: self.on_late_ocr and self.on_late_ocr(flushed_txt_path, recognized.strip()))
                except Exception as exc:
                    logger.debug("排程延遲 OCR UI 更新失敗：%s", exc)
            return

        if self._closed:
            return

        try:
            self.top.after(0, lambda: self._apply_ocr_to_ui(outcome))
        except Exception as exc:
            logger.debug("排程 OCR 顯示更新失敗：%s", exc)

    def _apply_ocr_to_ui(self, outcome: OcrOutcome) -> None:
        if self._closed:
            return
        self._on_text_widget_edited(None)
        self._ui_applied_ocr = True
        if self._status_lbl is not None:
            self._status_lbl.configure(fg="#93C5FD")
        if outcome.ok:
            if outcome.text:
                self._status_var.set(f"辨識文字（{outcome.line_count} 行）")
                if not self._ocr_coord.user_edited:
                    self._set_ocr_box_text(outcome.text)
            else:
                self._status_var.set("辨識完成（無明顯文字）")
                if not self._ocr_coord.user_edited:
                    self._set_ocr_box_text("")
        else:
            if self._status_lbl is not None:
                self._status_lbl.configure(fg="#F87171")
            self._status_var.set(f"文字辨識失敗：{outcome.error}")
            if not self._ocr_coord.user_edited:
                self._set_ocr_box_text("")

    def _set_ocr_box_text(self, value: str) -> None:
        if self._ocr_text_widget is None:
            return
        self._ocr_displayed = value
        self._ocr_text_widget.delete("1.0", "end")
        if value:
            self._ocr_text_widget.insert("1.0", value)
        self._ocr_text_widget.edit_reset()
        self._ocr_text_widget.edit_modified(False)

    def _read_widget_text_if_applied(self) -> str | None:
        self._on_text_widget_edited(None)
        if self._ocr_text_widget is not None and (self._ui_applied_ocr or self._ocr_coord.user_edited):
            return self._ocr_text_widget.get("1.0", "end-1c").strip()
        return None

    def _copy_ocr_box_text(self) -> None:
        widget_txt = self._read_widget_text_if_applied()
        txt = widget_txt if widget_txt is not None else self._ocr_coord.ocr_text.strip()
        ok = copy_text_to_clipboard(txt)
        orig = "複製文字"
        if ok:
            self._btn_copy_text.configure(text="已複製", bg="#15803D", fg="#FFFFFF")
        else:
            logger.warning("複製 OCR 文字至剪貼簿失敗")
            self._btn_copy_text.configure(text="複製失敗", bg="#B91C1C", fg="#FFFFFF")
        if self._copy_reset:
            self.top.after_cancel(self._copy_reset)
        self._copy_reset = self.top.after(
            1200,
            lambda: (not self._closed) and self._btn_copy_text.configure(text=orig, bg="#232A3B", fg="#E2E8F0"),
        )
        self.canvas.focus_set()

    def _set_tool_mode(self, mode: ToolMode) -> None:
        if self._typing_text:
            self._commit_typing_buffer()
        self._dragging_item_idx = None
        self._tool_mode = mode
        self._active_stroke_raw.clear()  # 畫到一半切換工具：放棄未完成的筆畫
        self._active_stroke_preview.clear()
        self.canvas.delete("live_stroke")
        self._hover_item_idx = None
        self._refresh_tool_button_styles()
        self._update_hint_bar()
        self._redraw_annotations()
        self.canvas.focus_set()

    def _refresh_tool_button_styles(self) -> None:
        active_styles: dict[ToolMode, tuple[str, str, str]] = {
            "badge": ("#2563EB", "#FFFFFF", "#3B82F6"),
            "pen": ("#DC2626", "#FFFFFF", "#EF4444"),
            "highlighter": ("#CA8A04", "#FEF9C3", "#EAB308"),
        }
        inactive_fg: dict[ToolMode, str] = {
            "badge": "#CBD5E1",
            "pen": "#FCA5A5",
            "highlighter": "#FDE047",
        }
        for m, btn in self._tool_btns.items():
            if m == self._tool_mode:
                bg, fg, abg = active_styles[m]
                btn.configure(bg=bg, fg=fg, activebackground=abg, activeforeground="#FFFFFF")
            else:
                btn.configure(bg="#1E2536", fg=inactive_fg[m], activebackground="#2B344A", activeforeground="#FFFFFF")

    # ---------------- 標註互動 ----------------
    def _on_mouse_move(self, event: tk.Event) -> None:
        self._mouse_pos = (event.x, event.y)
        if self.phase != "annotating" or not self.region:
            return

        if self._typing_text:
            dist = math.hypot(event.x - self._typing_anchor_canvas[0], event.y - self._typing_anchor_canvas[1])
            if dist > 26.0:
                self._commit_typing_buffer()

        rx1, ry1, rx2, ry2 = self.region
        if rx1 <= event.x <= rx2 and ry1 <= event.y <= ry2:
            if self._tool_mode in ("pen", "highlighter"):
                new_hover = None
                self.canvas.configure(cursor="pencil" if self._tool_mode == "pen" else "tcross")
            else:
                rel_x = float(event.x - rx1)
                rel_y = float(event.y - ry1)
                new_hover = self.session.hit_test(rel_x, rel_y)
                self.canvas.configure(cursor="fleur" if new_hover is not None else "tcross")
        else:
            new_hover = None
            self.canvas.configure(cursor="arrow")

        if new_hover != self._hover_item_idx:
            self._hover_item_idx = new_hover
            self._redraw_annotations()

    def _on_right_down(self, event: tk.Event) -> None:
        if self.phase != "annotating" or not self.region:
            self._cancel()
            return
        self.canvas.focus_set()
        if self._typing_text:
            self._typing_text = ""
            self._redraw_annotations()
            self._update_hint_bar()
            return

        rx1, ry1, _, _ = self.region
        rel_x = float(event.x - rx1)
        rel_y = float(event.y - ry1)
        hit_idx = self.session.hit_test(rel_x, rel_y)
        if self.session.items:
            self._push_undo_snapshot()
        if hit_idx is not None:
            self.session.remove_at(hit_idx)
            self._selected_item_idx = None
            self._hover_item_idx = None
        else:
            self.session.undo_last()
            self._selected_item_idx = len(self.session.items) - 1 if self.session.items else None
        self._redraw_annotations()
        self._update_hint_bar()

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        if self.phase != "annotating" or not self.region:
            return
        steps = 1 if event.delta > 0 else -1
        rx1, ry1, _, _ = self.region
        rel_x = float(event.x - rx1)
        rel_y = float(event.y - ry1)
        hit_idx = None if self._typing_text else self.session.hit_test(rel_x, rel_y)
        if hit_idx is None:
            hit_idx = self._selected_item_idx
        if hit_idx is not None:
            self._push_undo_snapshot()
        self.session.adjust_scale(steps, target_index=hit_idx)
        self._redraw_annotations()
        self._update_hint_bar()

    def _on_canvas_key(self, event: tk.Event) -> str | None:
        keysym = event.keysym
        ctrl_held = (int(event.state) & 0x0004) != 0
        shift_held = (int(event.state) & 0x0001) != 0

        if self.phase == "selecting":
            if ctrl_held and keysym.lower() == "a":
                self._enter_annotation_phase(0, 0, self.vw, self.vh)
                return "break"
            return None

        if keysym in ("Return", "KP_Enter"):
            self._finish_and_save()
            return "break"

        if keysym == "F2" or (ctrl_held and keysym.lower() == "r"):
            self._prompt_custom_name()
            return "break"

        if ctrl_held and keysym.lower() == "z":
            self._undo_action()
            return "break"

        if ctrl_held and keysym.lower() == "c":
            self._copy_ocr_box_text()
            return "break"

        if not self._typing_text and self._selected_item_idx is not None and self.region:
            if keysym in ("Left", "Right", "Up", "Down"):
                step = 10.0 if shift_held else 1.0
                dx = -step if keysym == "Left" else (step if keysym == "Right" else 0.0)
                dy = -step if keysym == "Up" else (step if keysym == "Down" else 0.0)
                rx1, ry1, rx2, ry2 = self.region
                self._push_undo_snapshot()
                if self.session.nudge_at(self._selected_item_idx, dx, dy, rx2 - rx1, ry2 - ry1):
                    self._redraw_annotations()
                    return "break"
            if keysym == "Delete":
                self._push_undo_snapshot()
                self.session.remove_at(self._selected_item_idx)
                self._selected_item_idx = len(self.session.items) - 1 if self.session.items else None
                self._redraw_annotations()
                self._update_hint_bar()
                return "break"

        if keysym == "BackSpace":
            if self._typing_text:
                self._typing_text = self._typing_text[:-1]
                self._redraw_annotations()
                self._update_hint_bar()
            elif self.session.items:
                self._push_undo_snapshot()
                self.session.undo_last()
                self._selected_item_idx = len(self.session.items) - 1 if self.session.items else None
                self._redraw_annotations()
                self._update_hint_bar()
            return "break"

        if keysym in ("space", "Tab"):
            if self._typing_text:
                self._commit_typing_buffer()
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
            if keysym in ("bracketleft", "bracketright", "[", "]") and self.region:
                rel_x = float(self._mouse_pos[0] - self.region[0])
                rel_y = float(self._mouse_pos[1] - self.region[1])
                steps = 1 if keysym in ("bracketright", "]") else -1
                hit_idx = self.session.hit_test(rel_x, rel_y)
                if hit_idx is not None:
                    self._push_undo_snapshot()
                self.session.adjust_scale(steps, target_index=hit_idx)
                self._redraw_annotations()
                self._update_hint_bar()
                return "break"

        ch = _NUMPAD_MAP.get(keysym) or (event.char if event.char and len(event.char) == 1 else "")
        if not ch or ctrl_held:
            return None

        if not self._typing_text:
            if ch in AnnotationSession.ALLOWED_START_CHARS and self.region:
                rx1, ry1, rx2, ry2 = self.region
                mx = max(rx1 + 14, min(rx2 - 14, self._mouse_pos[0]))
                my = max(ry1 + 14, min(ry2 - 14, self._mouse_pos[1]))
                self._typing_rel_pos = (float(mx - rx1), float(my - ry1))
                self._typing_anchor_canvas = self._mouse_pos
                self._typing_text = ch
                self._redraw_annotations()
                self._update_hint_bar()
                return "break"
        else:
            if ch in AnnotationSession.ALLOWED_BODY_CHARS and len(self._typing_text) < 24:
                self._typing_text += ch
                self._redraw_annotations()
                self._update_hint_bar()
                return "break"

        return None

    def _commit_typing_buffer(self) -> None:
        if not self._typing_text:
            return
        text_val = self._typing_text
        rx, ry = self._typing_rel_pos
        self._typing_text = ""
        self._push_undo_snapshot()
        added = self.session.add_number_label(text_val, rx, ry)
        if added is not None:
            self._selected_item_idx = len(self.session.items) - 1
        self._redraw_annotations()
        self._update_hint_bar()

    def _undo_action(self) -> None:
        if self._active_stroke_raw:
            self._active_stroke_raw.clear()
            self._active_stroke_preview.clear()
            self.canvas.delete("live_stroke")
        elif self._typing_text:
            self._typing_text = ""
        elif self._undo_stack:
            self.session.load_list(self._undo_stack.pop())
            self._hover_item_idx = None
            self._dragging_item_idx = None
            self._selected_item_idx = len(self.session.items) - 1 if self.session.items else None
        self._redraw_annotations()
        self._update_hint_bar()
        self.canvas.focus_set()

    def _update_hint_bar(self) -> None:
        nxt = self.session.next_badge_number()
        name_part = f"檔名：{self._custom_name}" if self._custom_name else "F2 命名"
        if self._typing_text:
            self._hint_var.set(f"輸入中「{self._typing_text}」 · 移開滑鼠定案")
        elif self._tool_mode == "pen":
            self._hint_var.set(f"拖曳畫紅線（按住 Shift 畫直線） · 滾輪粗細 · {name_part}")
        elif self._tool_mode == "highlighter":
            self._hint_var.set(f"拖曳畫螢光筆（按住 Shift 畫水平直線） · 滾輪粗細 · {name_part}")
        else:
            self._hint_var.set(f"左鍵標 [{nxt}] · 敲數字鍵輸入 · 按住拖曳 · {name_part}")

    def _prompt_custom_name(self) -> None:
        """擷圖當下按 F2 預先命名，按 Enter 暫存時直接使用此檔名。"""
        if self._typing_text:
            self._commit_typing_buffer()
        s = self.ui_scale
        border_px = max(1, int(round(s)))

        dlg = tk.Toplevel(self.top)
        dlg.overrideredirect(True)
        dlg.attributes("-topmost", True)
        dlg.configure(bg="#2E3A52")

        dw, dh = int(440 * s), int(120 * s)
        left, top, right, bottom = monitor_bounds(
            self.vx + self._mouse_pos[0], self.vy + self._mouse_pos[1],
            (self.vx, self.vy, self.vx + self.vw, self.vy + self.vh),
        )
        dx = left + (right - left - dw) // 2
        dy = top + (bottom - top - dh) // 3
        dlg.geometry(f"{dw}x{dh}+{dx}+{dy}")

        wrap = tk.Frame(dlg, bg="#151A25", padx=int(18 * s), pady=int(14 * s))
        wrap.pack(fill="both", expand=True, padx=border_px, pady=border_px)

        tk.Label(
            wrap,
            text="圖片檔名（Enter 確定 · Esc 取消 · 留空用預設）",
            bg="#151A25",
            fg="#E2E8F0",
            font=("Microsoft JhengHei UI", 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, int(8 * s)))

        name_var = tk.StringVar(value=self._custom_name)
        entry = tk.Entry(
            wrap,
            textvariable=name_var,
            bg="#0B0E14",
            fg="#F8FAFC",
            insertbackground="#60A5FA",
            relief="flat",
            highlightbackground="#334155",
            highlightcolor="#3B82F6",
            highlightthickness=border_px,
            font=("Microsoft JhengHei UI", 10),
        )
        entry.pack(fill="x", ipady=int(4 * s))

        def _close(apply: bool) -> None:
            if apply:
                raw = name_var.get().strip()
                if raw:
                    try:
                        from .storage import sanitize_capture_stem

                        self._custom_name = sanitize_capture_stem(raw)
                    except ValueError:
                        self._custom_name = ""
                else:
                    self._custom_name = ""
            dlg.destroy()
            self._update_hint_bar()
            self.top.focus_force()
            self.canvas.focus_set()

        entry.bind("<Return>", lambda _e: (_close(True), "break")[1])
        entry.bind("<KP_Enter>", lambda _e: (_close(True), "break")[1])
        entry.bind("<Escape>", lambda _e: (_close(False), "break")[1])
        dlg.focus_force()
        entry.focus_set()
        entry.selection_range(0, "end")

    def _redraw_annotations(self) -> None:
        self.canvas.delete("annot_item")
        self._annot_sprite_tks.clear()
        if not self.region:
            return
        rx1, ry1, _, _ = self.region

        for idx in self.session.ordered_indices_for_render():
            item = self.session.items[idx]
            sprite = get_item_sprite(item, hex_color=self.session.badge_color, active_typing=False)
            tk_img = ImageTk.PhotoImage(sprite)
            self._annot_sprite_tks.append(tk_img)
            cx = int(round(rx1 + item.x))
            cy = int(round(ry1 + item.y))
            self.canvas.create_image(cx, cy, image=tk_img, anchor="center", tags="annot_item")

            if idx == self._selected_item_idx or idx == self._hover_item_idx:
                hw = sprite.width // 2 + 3
                hh = sprite.height // 2 + 3
                outline_color = "#FACC15" if idx == self._selected_item_idx else "#38BDF8"
                self.canvas.create_rectangle(
                    cx - hw,
                    cy - hh,
                    cx + hw,
                    cy + hh,
                    outline=outline_color,
                    width=2,
                    dash=(3, 2),
                    tags="annot_item",
                )

        if self._typing_text:
            preview_item = AnnotationItem(
                kind="number",
                text=self._typing_text,
                x=self._typing_rel_pos[0],
                y=self._typing_rel_pos[1],
                scale=self.session.current_scale,
            )
            sprite = get_item_sprite(preview_item, hex_color=self.session.badge_color, active_typing=True)
            tk_img = ImageTk.PhotoImage(sprite)
            self._annot_sprite_tks.append(tk_img)
            self.canvas.create_image(
                int(round(rx1 + preview_item.x)),
                int(round(ry1 + preview_item.y)),
                image=tk_img,
                anchor="center",
                tags="annot_item",
            )

    # ---------------- 完成暫存 / 取消 ----------------
    def _on_escape(self, _event: tk.Event | None = None) -> str:
        if self.phase == "annotating" and self._typing_text:
            self._typing_text = ""
            self._redraw_annotations()
            self._update_hint_bar()
            return "break"
        self._cancel()
        return "break"

    def _finish_and_save(self) -> None:
        if self._closed or self.crop_img is None:
            return
        if self._typing_text:
            self._commit_typing_buffer()

        final_img = self.session.render_onto_image(self.crop_img)
        copied = copy_image_to_clipboard(final_img)
        if not copied:
            # 剪貼簿寫入失敗時絕不關掉畫面，保留所有已標好的號碼並明確提示重試
            logger.warning("擷圖按 Enter 時寫入剪貼簿失敗，保留標註畫面供使用者重試")
            self._status_var.set("⚠ 剪貼簿忙碌複製失敗！標號已保留，請再按一次 Enter 重試")
            if self._status_lbl is not None:
                self._status_lbl.configure(fg="#FF6B6B")
            self.canvas.focus_set()
            return

        widget_text = self._read_widget_text_if_applied()
        initial_text = self._ocr_coord.snapshot_for_save(widget_text)

        temp_dir = self.config.resolved_temp_dir()
        saved = save_capture_pair(
            image=final_img,
            text=initial_text,
            temp_dir=temp_dir,
            max_items=self.config.max_temp_items,
            raw_image=self.crop_img,
            layers=self.session.to_list(),
            badge_color=self.session.badge_color,
            custom_stem=self._custom_name or None,
        )

        # 原子性地綁定延遲路徑，或若寫圖期間 OCR 已剛好完成則立即補寫（零競態漏字）
        flushed, final_text = self._ocr_coord.bind_saved_path_or_flush(
            txt_path=saved.txt_path,
            initially_written_text=saved.text,
            widget_text=widget_text,
        )
        if flushed:
            saved.text = final_text

        result = CaptureResult(
            saved=saved,
            copied_to_clipboard=copied,
            annotation_count=len(self.session.items),
            ocr_done=self._ocr_done if not self._ocr_coord.user_edited else None,
        )
        self._close_window()
        if self.on_complete:
            self.on_complete(result)

    def _cancel(self) -> None:
        if self._closed:
            return
        self._close_window()
        if self.on_complete:
            self.on_complete(None)

    def _close_window(self) -> None:
        self._closed = True
        if self._copy_reset:
            self.top.after_cancel(self._copy_reset)
        try:
            self.top.destroy()
        except Exception:
            pass
