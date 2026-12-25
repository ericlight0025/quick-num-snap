from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import tkinter as tk
from typing import Callable

from PIL import Image, ImageEnhance, ImageTk

from . import studio as ui
from .annotator import AnnotationSession, ToolMode, stroke_width_for
from .config import AppConfig
from .editing import STROKE_TOOLS, AnnotationEditor, key_modifiers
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


@dataclass
class CaptureResult:
    saved: SavedCapture
    copied_to_clipboard: bool
    annotation_count: int
    ocr_done: threading.Event | None = None
    # 這次擷取的範圍（虛擬桌面實體像素 left, top, right, bottom），供「重複上次框選範圍」使用
    region: tuple[int, int, int, int] | None = None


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


def _uncovered(
    area: tuple[int, int, int, int] | None, cover: tuple[int, int, int, int] | None,
) -> list[tuple[int, int, int, int]]:
    """area 中沒有被 cover 蓋到的部分，切成最多四個互不重疊的長方形。"""
    if area is None:
        return []
    x1, y1, x2, y2 = area
    if cover is None:
        return [area]
    cx1, cy1, cx2, cy2 = max(x1, cover[0]), max(y1, cover[1]), min(x2, cover[2]), min(y2, cover[3])
    if cx1 >= cx2 or cy1 >= cy2:
        return [area]
    parts = [(x1, y1, x2, cy1), (x1, cy2, x2, y2), (x1, cy1, cx1, cy2), (cx2, cy1, x2, cy2)]
    return [p for p in parts if p[2] > p[0] and p[3] > p[1]]


class CaptureOverlay:
    """全螢幕凍結擷圖層：框選 → 可直接標數字/移動圖層 + 下方即時 OCR → Enter 暫存並自動回到主編輯視窗。"""

    def __init__(
        self,
        root: tk.Misc,
        config: AppConfig,
        ocr_worker: WindowsOcrWorker,
        on_complete: Callable[[CaptureResult | None], None] | None = None,
        on_late_ocr: Callable[[Path, str], None] | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> None:
        """region：直接使用這個範圍（虛擬桌面實體像素 left, top, right, bottom）跳過框選，
        用於擷取視窗、整個螢幕與重複上次範圍；畫面與按 PrintScreen 時完全相同。"""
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
        # 選取、拖曳、筆畫、數字輸入與復原紀錄，和編輯器共用同一套邏輯。框選後才知道範圍大小。
        self.edit = AnnotationEditor(self.session)

        self.phase: str = "selecting"
        self._closed = False
        self._ocr_done: threading.Event | None = None
        self._copy_reset: str | None = None

        self._drag_start: tuple[int, int] | None = None
        self.region: tuple[int, int, int, int] | None = None
        self.crop_img: Image.Image | None = None

        self._mouse_pos: tuple[int, int] = (self.vw // 2, self.vh // 2)
        self._tool_btns: dict[ToolMode, tk.Button] = {}

        # F2 預先命名（空字串代表使用預設 snap_時間戳）
        self._custom_name: str = ""

        # 執行緒安全 OCR 狀態協調器
        self._ocr_coord = OcrSaveCoordinator(ocr_enabled=config.ocr_enabled)
        self._ui_applied_ocr = False
        self._ocr_displayed = ""

        self._dim_tk: ImageTk.PhotoImage | None = None
        self._bright_area: tuple[int, int, int, int] | None = None  # 底圖上目前以原亮度顯示的範圍
        self._annot_sprite_tks: list[ImageTk.PhotoImage] = []
        self._sprite_cache = ui.SpriteCache()

        self._panel_frame: tk.Frame | None = None
        self._panel_window_id: int | None = None
        self._status_var = tk.StringVar(value="辨識文字中...")
        self._status_lbl: tk.Label | None = None
        self._hint_var = tk.StringVar(value="")
        self._ocr_text_widget: tk.Text | None = None
        self._panel_drag_offset: tuple[int, int] | None = None

        self.top = tk.Toplevel(self.root)
        self._build_window()
        preset = self._clamp_to_canvas(region) if region is not None else None
        if preset is not None:
            self._enter_annotation_phase(*preset)

    def _clamp_to_canvas(self, region: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
        """絕對座標轉成畫布座標並裁到目前的虛擬桌面；螢幕配置改變後範圍已不存在時回傳 None（改為一般框選）。"""
        l, t, r, b = region
        x1, y1 = max(0, l - self.vx), max(0, t - self.vy)
        x2, y2 = min(self.vw, r - self.vx), min(self.vh, b - self.vy)
        if x2 - x1 < 10 or y2 - y1 < 10:
            return None
        return x1, y1, x2, y2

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
                fill=ui.PANEL,
                outline=ui.LINE,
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

    # ---------------- 階段 1：框選區域 ----------------
    def _on_left_down(self, event: tk.Event) -> None:
        self.canvas.focus_set()
        if self.phase == "selecting":
            self._drag_start = (event.x, event.y)
            self.canvas.delete("select_banner")
            return
        if not self.region:
            return
        rx1, ry1, rx2, ry2 = self.region
        if rx1 <= event.x <= rx2 and ry1 <= event.y <= ry2:
            self.edit.press(float(event.x - rx1), float(event.y - ry1))
            if self.edit.tool == "badge":
                self.canvas.configure(cursor="fleur")
        else:
            self.edit.press_outside()
        self._refresh_annotations()

    def _on_left_drag(self, event: tk.Event) -> None:
        self._mouse_pos = (event.x, event.y)
        if self.phase == "selecting" and self._drag_start is not None:
            sx, sy = self._drag_start
            x1, x2 = sorted((max(0, sx), min(self.vw, event.x)))
            y1, y2 = sorted((max(0, sy), min(self.vh, event.y)))
            self._draw_live_selection(x1, y1, x2, y2)
            return
        if self.phase != "annotating" or not self.region:
            return
        _, shift = key_modifiers(event.state)
        if self.edit.drag_to(float(event.x - self.region[0]), float(event.y - self.region[1]), shift):
            if self.edit.stroke is not None:
                self._draw_live_stroke()  # 畫筆畫時只更新預覽線
            else:
                self._redraw_annotations()

    def _on_left_up(self, event: tk.Event) -> None:
        if self.phase == "selecting" and self._drag_start is not None:
            sx, sy = self._drag_start
            self._drag_start = None
            x1, x2 = sorted((max(0, sx), min(self.vw, event.x)))
            y1, y2 = sorted((max(0, sy), min(self.vh, event.y)))
            if (x2 - x1) < 10 or (y2 - y1) < 10:
                self.canvas.delete("selection_box")
                self._show_bright_area(None)
                return
            self._enter_annotation_phase(x1, y1, x2, y2)
            return

        if self.phase == "annotating":
            self.edit.release()
            self._refresh_annotations()

    def _show_bright_area(self, area: tuple[int, int, int, int] | None) -> None:
        """讓底圖只有 area 是原本亮度。只改寫和上次不同的長條，框選大範圍時不必每一步重做整張圖。"""
        old, self._bright_area = self._bright_area, area
        for source, strips in ((self.dim_img, _uncovered(old, area)), (self.full_img, _uncovered(area, old))):
            for strip in strips:
                photo = ImageTk.PhotoImage(source.crop(strip))
                self.canvas.tk.call(str(self._dim_tk), "copy", str(photo), "-to", strip[0], strip[1],
                                    "-compositingrule", "set")

    def _draw_live_selection(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.canvas.delete("selection_box")
        self._show_bright_area((x1, y1, x2, y2) if (x2 - x1) >= 2 and (y2 - y1) >= 2 else None)

        self.canvas.create_rectangle(
            x1,
            y1,
            x2,
            y2,
            outline=ui.ACCENT,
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
                fill=ui.PANEL,
                outline=ui.ACCENT,
                width=max(1, int(round(self.ui_scale))),
                tags="selection_box",
            )
            self.canvas.tag_lower(bg_id, txt_id)

    # ---------------- 階段 2：標註數字 ＋ 下方即時 OCR 文字框 ----------------
    def _enter_annotation_phase(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.phase = "annotating"
        self.region = (x1, y1, x2, y2)
        self.edit.width, self.edit.height = float(x2 - x1), float(y2 - y1)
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

        # 工具與 OCR 分列，避免辨識訊息或長檔名把動作按鈕推到畫面外。
        s = min(s, panel_w / 710, panel_h / 190)
        gap = round(8 * s)
        panel = tk.Frame(self.canvas, bg=ui.PANEL, highlightbackground=ui.LINE,
                         highlightthickness=max(1, round(s)))
        self._panel_frame = panel
        top_bar = tk.Frame(panel, bg=ui.PANEL, padx=gap, pady=gap)
        top_bar.pack(fill="x")
        grip = ui.symbol(top_bar, "grip", round(16 * s), ui.MUTED)
        grip.pack(side="left", padx=(0, gap))
        self._tool_btns = ui.tools(top_bar, s, self._set_tool_mode)
        self._refresh_tool_button_styles()
        ui.button(top_bar, "完成暫存   Enter", self._finish_and_save, s,
                  glyph="check", tone="primary").pack(side="right")
        ui.button(top_bar, "取消   Esc", self._cancel, s, tone="quiet").pack(side="right", padx=gap)
        ui.button(top_bar, "復原", self._undo_action, s, glyph="undo",
                  tone="quiet").pack(side="left", padx=gap)

        tk.Frame(panel, bg=ui.LINE, height=1).pack(fill="x")
        info = tk.Frame(panel, bg=ui.SURFACE, padx=gap + 3, pady=round(5 * s))
        info.pack(fill="x")
        self._btn_copy_text = ui.button(info, "複製文字", self._copy_ocr_box_text, s, glyph="copy")
        self._btn_copy_text.pack(side="right")
        ui.symbol(info, "ocr", round(16 * s)).pack(side="left")
        self._status_lbl = tk.Label(info, textvariable=self._status_var, bg=ui.SURFACE,
                                    fg=ui.ACCENT, font=ui.font(s, 13, True), anchor="w")
        self._status_lbl.pack(side="left", padx=gap)
        hint = tk.Label(info, textvariable=self._hint_var, bg=ui.SURFACE, fg=ui.MUTED,
                        font=ui.font(s, 12), anchor="w")
        hint.pack(side="left", fill="x", expand=True, padx=gap)
        for w in (top_bar, grip, info, self._status_lbl, hint):
            w.configure(cursor="fleur")
            w.bind("<ButtonPress-1>", self._start_panel_drag)
            w.bind("<B1-Motion>", self._do_panel_drag)
            w.bind("<ButtonRelease-1>", self._stop_panel_drag)

        text_container = tk.Frame(panel, bg=ui.SURFACE)
        text_container.pack(fill="both", expand=True)
        txt = ui.text_area(text_container, s, undo=True)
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
            self._status_lbl.configure(fg=ui.ACCENT)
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
        orig = " 複製文字"
        if ok:
            self._btn_copy_text.configure(text=" 已複製", bg="#177457", fg="#FFFFFF")
        else:
            logger.warning("複製 OCR 文字至剪貼簿失敗")
            self._btn_copy_text.configure(text=" 複製失敗", bg="#B91C1C", fg="#FFFFFF")
        if self._copy_reset:
            self.top.after_cancel(self._copy_reset)
        self._copy_reset = self.top.after(
            1200,
            lambda: (not self._closed) and self._btn_copy_text.configure(text=orig, bg=ui.BUTTON, fg=ui.TEXT),
        )
        self.canvas.focus_set()

    def _draw_live_stroke(self) -> None:
        stroke = self.edit.stroke
        if not self.region or stroke is None:
            self.canvas.delete("live_stroke")
            return
        rx1, ry1, _, _ = self.region
        width = max(2, int(round(stroke_width_for(self.edit.tool, self.session.current_scale))))
        ui.draw_live_stroke(self.canvas, [(rx1 + x, ry1 + y) for x, y in stroke.preview], self.edit.tool, width)

    def _set_tool_mode(self, mode: ToolMode) -> None:
        self.edit.set_tool(mode)
        self._refresh_tool_button_styles()
        self._refresh_annotations()
        self.canvas.focus_set()

    def _refresh_tool_button_styles(self) -> None:
        ui.select_tool(self._tool_btns, self.edit.tool)

    def _on_mouse_move(self, event: tk.Event) -> None:
        self._mouse_pos = (event.x, event.y)
        if self.phase != "annotating" or not self.region:
            return
        if self.edit.typing_moved_away((event.x, event.y), 26.0):
            self._refresh_annotations()

        rx1, ry1, rx2, ry2 = self.region
        if rx1 <= event.x <= rx2 and ry1 <= event.y <= ry2:
            if self.edit.tool in STROKE_TOOLS:
                new_hover = None
                self.canvas.configure(cursor="pencil" if self.edit.tool == "pen" else "tcross")
            else:
                new_hover = self.session.hit_test(float(event.x - rx1), float(event.y - ry1))
                self.canvas.configure(cursor="fleur" if new_hover is not None else "tcross")
        else:
            new_hover = None
            self.canvas.configure(cursor="arrow")

        if new_hover != self.edit.hover:
            self.edit.hover = new_hover
            self._redraw_annotations()

    def _on_right_down(self, event: tk.Event) -> None:
        if self.phase != "annotating" or not self.region:
            self._cancel()
            return
        self.canvas.focus_set()
        if not self.edit.cancel_typing():
            # 右鍵點在圖層上刪除該圖層，點在空白處刪除最後一個圖層。
            rx1, ry1, _, _ = self.region
            hit = self.session.hit_test(float(event.x - rx1), float(event.y - ry1))
            if hit is not None:
                self.edit.delete(hit, select_last=False)
            else:
                self.edit.remove_last()
        self._refresh_annotations()

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        if self.phase != "annotating" or not self.region:
            return
        rx1, ry1, _, _ = self.region
        hit = None if self.edit.typing else self.session.hit_test(float(event.x - rx1), float(event.y - ry1))
        self.edit.resize(hit if hit is not None else self.edit.selected, 1 if event.delta > 0 else -1)
        self._refresh_annotations()

    def _on_canvas_key(self, event: tk.Event) -> str | None:
        keysym = event.keysym
        ctrl, _ = key_modifiers(event.state)

        if self.phase == "selecting":
            if ctrl and keysym.lower() == "a":
                self._enter_annotation_phase(0, 0, self.vw, self.vh)
                return "break"
            return None

        if keysym in ("Return", "KP_Enter"):
            self._finish_and_save()
            return "break"
        if keysym == "F2" or (ctrl and keysym.lower() == "r"):
            self._prompt_custom_name()
            return "break"
        if ctrl and keysym.lower() == "c":
            self._copy_ocr_box_text()
            return "break"
        if not self.region:
            return None

        rx1, ry1, rx2, ry2 = self.region
        mx, my = self._mouse_pos
        typing_at = (float(max(rx1 + 14, min(rx2 - 14, mx)) - rx1), float(max(ry1 + 14, min(ry2 - 14, my)) - ry1))
        action = self.edit.handle_key(keysym, event.char, event.state, (float(mx - rx1), float(my - ry1)),
                                      typing_at, self._mouse_pos)
        if action == "tool":
            self._refresh_tool_button_styles()
        elif not action and keysym == "BackSpace":
            self.edit.remove_last()  # 沒有輸入中時，Backspace 刪除最後一個圖層
            action = "delete"
        elif not action and keysym in ("space", "Tab"):
            return "break"
        if not action:
            return None
        self._refresh_annotations()
        if action == "undo":
            self.canvas.focus_set()
        return "break"

    def _undo_action(self) -> None:
        self.edit.undo()
        self._refresh_annotations()
        self.canvas.focus_set()

    def _update_hint_bar(self) -> None:
        nxt = self.session.next_badge_number()
        name_part = f"檔名：{self._custom_name}" if self._custom_name else "F2 命名"
        if self.edit.typing is not None:
            self._hint_var.set(f"輸入中「{self.edit.typing.text}」 · 移開滑鼠定案")
        elif self.edit.tool == "pen":
            self._hint_var.set(f"拖曳畫紅線（按住 Shift 畫直線） · 滾輪粗細 · {name_part}")
        elif self.edit.tool == "highlighter":
            self._hint_var.set(f"拖曳畫螢光筆（按住 Shift 畫水平直線） · 滾輪粗細 · {name_part}")
        else:
            self._hint_var.set(f"左鍵標 [{nxt}] · 敲數字鍵輸入 · 按住拖曳 · {name_part}")

    def _prompt_custom_name(self) -> None:
        """擷圖當下按 F2 預先命名，按 Enter 暫存時直接使用此檔名。"""
        if self.edit.typing is not None:
            self.edit.commit_typing()
            self._refresh_annotations()
        s = self.ui_scale
        border_px = max(1, int(round(s)))

        dlg = tk.Toplevel(self.top)
        dlg.overrideredirect(True)
        dlg.attributes("-topmost", True)
        dlg.configure(bg=ui.LINE)

        dw, dh = int(440 * s), int(120 * s)
        left, top, right, bottom = monitor_bounds(
            self.vx + self._mouse_pos[0], self.vy + self._mouse_pos[1],
            (self.vx, self.vy, self.vx + self.vw, self.vy + self.vh),
        )
        dx = left + (right - left - dw) // 2
        dy = top + (bottom - top - dh) // 3
        dlg.geometry(f"{dw}x{dh}+{dx}+{dy}")

        wrap = tk.Frame(dlg, bg=ui.PANEL, padx=int(18 * s), pady=int(14 * s))
        wrap.pack(fill="both", expand=True, padx=border_px, pady=border_px)

        tk.Label(
            wrap,
            text="圖片檔名（Enter 確定 · Esc 取消 · 留空用預設）",
            bg=ui.PANEL,
            fg=ui.TEXT,
            font=("Microsoft JhengHei UI", 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, int(8 * s)))

        name_var = tk.StringVar(value=self._custom_name)
        entry = tk.Entry(
            wrap,
            textvariable=name_var,
            bg=ui.SURFACE,
            fg=ui.TEXT,
            insertbackground=ui.ACCENT,
            relief="flat",
            highlightbackground=ui.LINE,
            highlightcolor=ui.ACCENT,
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

    def _refresh_annotations(self) -> None:
        """圖層、筆畫預覽與提示列一起更新。"""
        self._redraw_annotations()
        self._draw_live_stroke()
        self._update_hint_bar()

    def _redraw_annotations(self) -> None:
        self.canvas.delete("annot_item")
        if not self.region:
            self._annot_sprite_tks = []
            return
        self._annot_sprite_tks = ui.draw_layers(
            self.canvas, self.edit, self.region[:2], 1.0, self._sprite_cache,
            pad=3, outline=2, dash=(3, 2), tag="annot_item",
        )
        self.canvas.tag_raise("live_stroke")

    # ---------------- 完成暫存 / 取消 ----------------
    def _on_escape(self, _event: tk.Event | None = None) -> str:
        if self.phase == "annotating" and self.edit.cancel_typing():
            self._refresh_annotations()
            return "break"
        self._cancel()
        return "break"

    def _finish_and_save(self) -> None:
        if self._closed or self.crop_img is None:
            return
        self.edit.finish_gesture()
        self._refresh_annotations()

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
            region=(self.region[0] + self.vx, self.region[1] + self.vy,
                    self.region[2] + self.vx, self.region[3] + self.vy) if self.region else None,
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
