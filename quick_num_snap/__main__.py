from __future__ import annotations

import argparse
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
import traceback
from types import TracebackType

from .capture_overlay import CaptureOverlay, CaptureResult
from .config import AppConfig, load_config
from .history_window import HistoryWindow
from .logging_utils import get_logger, setup_logging
from .ocr_engine import WindowsOcrWorker
from .win32_bridge import (
    SingleInstanceMutex,
    Win32TrayAndHotkeyHost,
    enable_per_monitor_dpi_awareness,
    replace_older_instance,
    signal_existing_instance_capture,
    signal_existing_instance_history,
)


logger = get_logger("app")


class QuickNumSnapApp:
    def __init__(self, config: AppConfig, mode: str = "tray", show_window_on_start: bool | None = None) -> None:
        self.config = config
        self.mode = mode
        self.show_window_on_start = config.show_window_on_start if show_window_on_start is None else show_window_on_start
        self.cmd_queue: queue.Queue[str] = queue.Queue()

        self.root = tk.Tk()
        self.root.withdraw()

        def _tk_exception_handler(
            exc_type: type[BaseException],
            exc_value: BaseException,
            exc_tb: TracebackType | None,
        ) -> None:
            tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            logger.error("Tkinter callback exception:\n%s", tb_str)

        self.root.report_callback_exception = _tk_exception_handler  # type: ignore[assignment]

        self.ocr_worker = WindowsOcrWorker(
            upscale_min_height=config.ocr_upscale_min_height,
            request_timeout_sec=config.ocr_timeout_sec,
        )
        if config.ocr_enabled:
            self.ocr_worker.start_background_warmup()

        self._active_overlay: CaptureOverlay | None = None
        self._capture_pending: bool = False
        self._saved_ocr: list[threading.Event] = []
        self._quit_deadline: float | None = None
        self._editor_was_visible_before_capture: bool = False
        self._history_win: HistoryWindow | None = None
        self._tray_host: Win32TrayAndHotkeyHost | None = None

    def is_capturing(self) -> bool:
        return self._active_overlay is not None or self._capture_pending

    def start(self) -> None:
        logger.info("QuickNumSnap 啟動 (mode=%s, show_on_start=%s)", self.mode, self.show_window_on_start)
        if self.mode == "once":
            self.root.after(80, self._start_capture_once)
            self.root.mainloop()
            self._cleanup()
            return

        if self.mode == "history":
            self._open_editor_window()
            if self._history_win is not None:
                self._history_win.win.protocol("WM_DELETE_WINDOW", self._quit_app)
            self.root.mainloop()
            self._cleanup()
            return

        # 預設：常駐系統匣，不主動彈出多餘視窗；雙擊系統匣或擷完圖再進入編輯視窗
        self._tray_host = Win32TrayAndHotkeyHost(
            command_queue=self.cmd_queue,
            use_print_screen=self.config.use_print_screen,
            backup_hotkey=self.config.backup_hotkey,
            is_busy_fn=self.is_capturing,
        )
        self._tray_host.start()
        logger.info("系統匣與熱鍵已啟動 (prtsc_mode=%s, backup=%r)", self._tray_host.prtsc_mode, self.config.backup_hotkey)

        if self.show_window_on_start:
            self._open_editor_window()
        else:
            hk_desc = f"PrintScreen（或 {self.config.backup_hotkey}）" if self.config.backup_hotkey else "PrintScreen"
            self._tray_host.show_balloon(
                "Quick Num Snap 已常駐系統匣",
                f"直接按 {hk_desc} 即可擷圖標號並自動產生文字。",
            )

        self.root.after(40, self._poll_commands)
        self.root.mainloop()
        self._cleanup()

    def _poll_commands(self) -> None:
        try:
            while True:
                cmd = self.cmd_queue.get_nowait()
                if cmd == "capture":
                    self.trigger_capture()
                elif cmd == "history":
                    self._open_editor_window()
                elif cmd == "open_dir":
                    os.startfile(str(self.config.resolved_temp_dir()))
                elif cmd == "exit":
                    self._quit_app()
                    return
        except queue.Empty:
            pass
        except OSError as exc:
            messagebox.showerror("Quick Num Snap", f"無法完成操作，請檢查檔案或權限。\n{exc}")
        self.root.after(40, self._poll_commands)

    def trigger_capture(self) -> None:
        if self._quit_deadline is not None or self._active_overlay is not None or self._capture_pending:
            return

        # 若編輯視窗目前開著，先暫時隱藏 150ms 再擷取螢幕，避免拍到視窗本身
        if self._history_win is not None and self._history_win.win.winfo_exists():
            # 在新圖寫入並清理舊圖之前存好舊編輯，不可覆寫新擷圖的剪貼簿。
            self._history_win.flush_pending_edits()
        if self._history_win is not None and self._history_win.is_visible():
            self._editor_was_visible_before_capture = True
            self._capture_pending = True
            self._history_win.win.withdraw()
            self.root.update_idletasks()
            self.root.after(150, self._launch_overlay_now)
        else:
            self._editor_was_visible_before_capture = False
            self._launch_overlay_now()

    def _launch_overlay_now(self) -> None:
        self._capture_pending = False
        if self._active_overlay is not None:
            return
        self._active_overlay = CaptureOverlay(
            root=self.root,
            config=self.config,
            ocr_worker=self.ocr_worker,
            on_complete=self._on_capture_done,
            on_late_ocr=self._on_late_ocr,
        )

    def _on_late_ocr(self, txt_path: Path, text: str) -> None:
        if self._history_win is not None and self._history_win.win.winfo_exists():
            self._history_win.notify_ocr_updated(txt_path, text)

    def _remember_saved_ocr(self, result: CaptureResult | None) -> None:
        self._saved_ocr = [event for event in self._saved_ocr if not event.is_set()]
        if result is not None and result.ocr_done is not None and not result.ocr_done.is_set():
            self._saved_ocr.append(result.ocr_done)

    def _on_capture_done(self, result: CaptureResult | None) -> None:
        self._active_overlay = None
        self._remember_saved_ocr(result)
        if result is not None:
            if self.config.open_editor_after_capture or self._editor_was_visible_before_capture:
                self._open_editor_window(select_stem=result.saved.stem)
        elif self._editor_was_visible_before_capture:
            self._open_editor_window()

    def _start_capture_once(self) -> None:
        def _done(res: CaptureResult | None) -> None:
            self._active_overlay = None
            self._remember_saved_ocr(res)
            if res is not None and self.config.open_editor_after_capture:
                self._open_editor_window(select_stem=res.saved.stem)
                if self._history_win is not None:
                    self._history_win.win.protocol("WM_DELETE_WINDOW", self._quit_app)
            else:
                self.root.after_idle(self._quit_app)

        self._active_overlay = CaptureOverlay(
            root=self.root,
            config=self.config,
            ocr_worker=self.ocr_worker,
            on_complete=_done,
            on_late_ocr=self._on_late_ocr,
        )

    def _open_editor_window(self, select_stem: str | None = None) -> None:
        if self._history_win is not None and self._history_win.win.winfo_exists():
            self._history_win.focus_and_select(target_stem=select_stem)
            return
        self._history_win = HistoryWindow(
            root=self.root,
            config=self.config,
            on_trigger_capture=self.trigger_capture,
            on_quit_app=self._quit_app if self.mode == "tray" else None,
        )
        if select_stem:
            self._history_win.focus_and_select(target_stem=select_stem)
        if self.mode == "tray":
            self._history_win.win.protocol("WM_DELETE_WINDOW", self._history_win.win.withdraw)

    def _quit_app(self) -> None:
        if self._quit_deadline is not None:
            return
        logger.info("QuickNumSnap 收到結束指令")
        # 等已存檔的 OCR 寫回。持續處理 Tk 事件，否則工作執行緒的 after 會卡住。
        self._quit_deadline = time.monotonic() + self.ocr_worker.startup_timeout_sec + 2 * self.ocr_worker.request_timeout_sec
        self._finish_quit()

    def _finish_quit(self) -> None:
        if any(not event.is_set() for event in self._saved_ocr):
            if self._quit_deadline is not None and time.monotonic() < self._quit_deadline:
                self.root.after(50, self._finish_quit)
                return
            logger.warning("等候已儲存擷圖的 OCR 逾時")
        self._quit_deadline = None
        if self._history_win is not None and self._history_win.win.winfo_exists():
            self._history_win.flush_pending_edits()
        if self._tray_host is not None:
            self._tray_host.stop()
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def _cleanup(self) -> None:
        self.ocr_worker.close()


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    enable_per_monitor_dpi_awareness()

    parser = argparse.ArgumentParser(description="Quick Num Snap — 極簡擷圖、可移動數字圖層與即時文字辨識暫存工具")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--tray", action="store_true", help="背景常駐系統匣並監聽 PrintScreen（預設直接縮入系統匣）")
    group.add_argument("--once", action="store_true", help="立即單次擷圖")
    group.add_argument("--history", action="store_true", help="開啟圖層編輯與暫存圖文紀錄視窗")
    group.add_argument("--open-dir", action="store_true", help="直接開啟暫存資料夾")
    parser.add_argument("--show", action="store_true", help="常駐啟動時一併顯示編輯視窗")
    parser.add_argument("--silent", action="store_true", help="常駐啟動時不彈出編輯視窗（預設）")
    args = parser.parse_args(argv)

    config = load_config()

    if args.open_dir:
        os.startfile(str(config.resolved_temp_dir()))
        return 0

    if args.once:
        app = QuickNumSnapApp(config=config, mode="once")
        app.start()
        return 0

    # 建立 mutex 與系統匣視窗之間有啟動空窗。既有 mutex 一律視為有人啟動，
    # 不因暫時找不到視窗、權限不足或訊息傳送失敗而再啟動第二份常駐程式。
    try:
        mutex = SingleInstanceMutex()
    except OSError as exc:
        messagebox.showerror("Quick Num Snap", f"無法取得啟動鎖，請確認常駐程式的執行權限。\n{exc}")
        return 1
    if mutex.already_running:
        taking_over = False
        guard = None
        try:
            guard = SingleInstanceMutex("Local\\QuickNumSnap_Starting")
            if guard.already_running:
                return 0
            deadline = time.monotonic() + 4
            while True:
                if args.history:
                    if signal_existing_instance_history():
                        return 0
                elif replace_older_instance():
                    taking_over = True
                    break
                elif signal_existing_instance_capture():
                    return 0
                if time.monotonic() >= deadline:
                    raise RuntimeError("無法連線到常駐程式，請確認執行權限或稍後重試。")
                time.sleep(0.1)
        except (RuntimeError, OSError) as exc:
            messagebox.showerror("Quick Num Snap", str(exc))
            return 1
        finally:
            if guard:
                guard.close()
            if not taking_over:
                mutex.close()

    if args.history:
        mutex.close()
        app = QuickNumSnapApp(config=config, mode="history")
        app.start()
        return 0

    show_on_start = True if args.show else (False if args.silent else config.show_window_on_start)
    try:
        app = QuickNumSnapApp(config=config, mode="tray", show_window_on_start=show_on_start)
        app.start()
    finally:
        mutex.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
