"""其他擷圖方式：擷取視窗／整個螢幕、重複上次框選範圍、延遲擷圖、釘選擷圖。"""

from __future__ import annotations

from pathlib import Path
import queue
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

from quick_num_snap.__main__ import QuickNumSnapApp
from quick_num_snap.capture_overlay import CaptureOverlay
from quick_num_snap.config import AppConfig, load_config
from quick_num_snap.history_window import HistoryWindow
from quick_num_snap.ocr_engine import WindowsOcrWorker
from quick_num_snap.pin_window import PinWindow
from quick_num_snap.storage import list_recent_captures, load_last_region, save_capture_pair, save_last_region

try:
    from tests.test_full_features import CTRL, UiTestCase
except ImportError:  # 直接執行 python tests/test_capture_modes.py
    from test_full_features import CTRL, UiTestCase

SCREEN = (-300, -120, 1200, 800)  # 虛擬桌面：副螢幕在主螢幕左上方，原點為負


def screen_image() -> Image.Image:
    img = Image.new("RGB", SCREEN[2:], "white")
    img.paste((10, 120, 200), (400, 200, 700, 400))  # 用來確認裁切位置正確的色塊
    return img


class TestOverlayPresetRegion(UiTestCase):
    def open(self, region) -> CaptureOverlay:
        self.results: list = []
        worker = WindowsOcrWorker()
        self.addCleanup(worker.close)
        with patch("quick_num_snap.capture_overlay.grab_virtual_screen", return_value=(screen_image(), SCREEN)):
            ov = CaptureOverlay(self.root, self.cfg, worker, on_complete=self.results.append, region=region)
        ov.top.update()
        return ov

    def test_preset_region_skips_selection_and_reports_absolute_region(self) -> None:
        # 絕對座標 (100,80)-(400,280) 在畫布上是 (400,200)-(700,400)
        ov = self.open((100, 80, 400, 280))
        self.assertEqual(ov.phase, "annotating")
        self.assertEqual(ov.region, (400, 200, 700, 400))
        self.assertEqual(ov.crop_img.getpixel((5, 5)), (10, 120, 200))
        # 畫面與按 PrintScreen 時相同：只有序號、紅筆、螢光筆
        self.assertEqual(set(ov._tool_btns), {"badge", "pen", "highlighter"})
        self.click(ov.canvas, 450, 250)
        self.key(ov.canvas, "Return")
        self.assertEqual(len(self.results), 1)
        res = self.results[0]
        self.assertEqual(res.region, (100, 80, 400, 280))
        self.assertEqual(res.annotation_count, 1)
        self.assertEqual(Image.open(res.saved.png_path).size, (300, 200))

    def test_region_is_clamped_or_ignored_when_monitors_changed(self) -> None:
        ov = self.open((-500, -500, -200, -50))  # 部分超出虛擬桌面：裁到桌面內
        self.assertEqual(ov.region, (0, 0, 100, 70))
        ov._cancel()
        ov = self.open((5000, 5000, 5400, 5300))  # 範圍整個不在了：改為一般框選
        self.assertEqual(ov.phase, "selecting")
        self.assertIsNone(ov.region)
        self.drag(ov.canvas, (50, 50), (250, 150))
        self.assertEqual(ov.region, (50, 50, 250, 150))
        self.key(ov.canvas, "Return")
        self.assertEqual(self.results[0].region, (-250, -70, -50, 30))

    def test_print_screen_without_region_still_starts_with_selection(self) -> None:
        ov = self.open(None)
        self.assertEqual(ov.phase, "selecting")
        self.assertTrue(ov.canvas.find_withtag("select_banner"))
        ov._cancel()
        self.assertEqual(self.results, [None])


class TestLastRegionStorage(unittest.TestCase):
    def test_round_trip_and_bad_files(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            folder = Path(d)
            self.assertIsNone(load_last_region(folder))
            save_last_region(folder, (-300, 10, 500, 400))
            self.assertEqual(load_last_region(folder), (-300, 10, 500, 400))
            path = folder / ".layers" / "last_region.json"
            for bad in ("not json", '{"region": [1, 2]}', '{"region": [0, 0, 3, 3]}', '{"x": 1}'):
                path.write_text(bad, encoding="utf-8")
                self.assertIsNone(load_last_region(folder), bad)
            # 不是擷圖，不能出現在暫存紀錄或被當成孤兒圖層
            self.assertEqual(list_recent_captures(folder), [])

    def test_config_defaults_bind_no_extra_hotkeys(self) -> None:
        cfg = AppConfig()
        self.assertEqual(set(cfg.command_hotkeys().values()), {""})
        self.assertTrue(cfg.use_print_screen)
        self.assertEqual(cfg.delay_seconds(), 3)
        self.assertEqual(AppConfig(capture_delay_sec=999).delay_seconds(), 60)
        self.assertEqual(AppConfig(capture_delay_sec="x").delay_seconds(), 3)  # type: ignore[arg-type]
        example = Path(__file__).resolve().parents[1] / "config.example.json"
        loaded = load_config(example)
        self.assertEqual(loaded, AppConfig())  # 範例設定檔的每一個欄位都是程式認得的預設值


class FakeTray:
    def __init__(self) -> None:
        self.countdowns: list[int | None] = []
        self.balloons: list[str] = []

    def set_countdown(self, seconds: int | None) -> None:
        self.countdowns.append(seconds)

    def show_balloon(self, _title: str, message: str) -> None:
        self.balloons.append(message)

    def stop(self) -> None:
        pass


class TestAppCaptureModes(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        cfg = AppConfig(temp_dir=str(self.dir), ocr_enabled=False, open_editor_after_capture=False)
        for target in ("quick_num_snap.capture_overlay.copy_image_to_clipboard",
                       "quick_num_snap.history_window.copy_image_to_clipboard"):
            p = patch(target, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        p = patch("quick_num_snap.capture_overlay.grab_virtual_screen", side_effect=lambda: (screen_image(), SCREEN))
        p.start()
        self.addCleanup(p.stop)
        self.app = QuickNumSnapApp(cfg, mode="tray")
        self.errors: list[BaseException] = []
        self.app.root.report_callback_exception = lambda _t, exc, _tb: self.errors.append(exc)
        self.tray = FakeTray()
        self.app._tray_host = self.tray  # type: ignore[assignment]
        self.addCleanup(self._close)

    def _close(self) -> None:
        self.assertEqual(self.errors, [])
        self.app._cleanup()
        try:
            self.app.root.destroy()
        except tk.TclError:
            pass

    def overlay(self) -> CaptureOverlay:
        ov = self.app._active_overlay
        self.assertIsNotNone(ov)
        ov.top.update()
        return ov

    def save(self, ov: CaptureOverlay) -> None:
        ov.canvas.focus_force()
        ov.canvas.event_generate("<KeyPress-Return>")
        self.app.root.update()
        self.assertIsNone(self.app._active_overlay)

    def test_window_and_screen_use_detected_rect_and_fall_back_to_selection(self) -> None:
        with patch("quick_num_snap.__main__.active_window_rect", return_value=(100, 80, 400, 280)):
            self.app.handle_command("capture_window")
        ov = self.overlay()
        self.assertEqual((ov.phase, ov.region), ("annotating", (400, 200, 700, 400)))
        ov._cancel()

        with patch("quick_num_snap.__main__.cursor_position", return_value=(-100, 0)), \
                patch("quick_num_snap.__main__.get_virtual_screen_rect", return_value=SCREEN), \
                patch("quick_num_snap.__main__.monitor_bounds", return_value=(-300, -120, 0, 600)) as mb:
            self.app.handle_command("capture_screen")
        mb.assert_called_once_with(-100, 0, (-300, -120, 900, 680))
        ov = self.overlay()
        self.assertEqual(ov.region, (0, 0, 300, 720))  # 游標所在的那一個螢幕
        ov._cancel()

        with patch("quick_num_snap.__main__.active_window_rect", return_value=None):
            self.app.handle_command("capture_window")
        ov = self.overlay()
        self.assertEqual(ov.phase, "selecting")  # 找不到視窗時照常框選，不會沒反應
        ov._cancel()

    def test_repeat_uses_last_saved_region_even_after_restart(self) -> None:
        self.app.handle_command("capture_repeat")
        ov = self.overlay()
        self.assertEqual(ov.phase, "selecting")  # 還沒擷過圖
        ov.canvas.event_generate("<ButtonPress-1>", x=50, y=60)
        ov.canvas.event_generate("<B1-Motion>", x=250, y=200, state=0x0100)
        ov.canvas.event_generate("<ButtonRelease-1>", x=250, y=200, state=0x0100)
        self.save(ov)
        self.assertEqual(load_last_region(self.dir), (-250, -60, -50, 80))

        self.app.trigger_capture()  # 一般 PrintScreen 仍從框選開始
        ov = self.overlay()
        self.assertEqual(ov.phase, "selecting")
        ov._cancel()  # 取消的擷圖不會改掉記住的範圍
        self.assertEqual(load_last_region(self.dir), (-250, -60, -50, 80))

        self.app.handle_command("capture_repeat")
        ov = self.overlay()
        self.assertEqual(ov.region, (50, 60, 250, 200))
        self.save(ov)
        self.assertEqual(len(list_recent_captures(self.dir)), 2)

    def test_delay_counts_down_on_tray_without_windows_then_opens_selection(self) -> None:
        save_capture_pair(Image.new("RGB", (40, 30), "white"), "", self.dir, custom_stem="old")
        self.app._open_editor_window()
        editor = self.app._history_win
        self.assertTrue(editor.is_visible())

        self.app.handle_command("capture_delay:2")
        self.assertTrue(self.app.is_capturing())
        self.assertFalse(editor.is_visible())  # 倒數一開始就讓開，使用者才看得到底下要打開的選單
        self.assertIsNone(self.app._active_overlay)
        self.assertEqual(self.tray.countdowns, [2])
        self.app.trigger_capture()  # 倒數中再按 PrintScreen 不會疊出第二個畫面
        self.app.handle_command("capture_delay:5")
        self.assertIsNone(self.app._active_overlay)
        self.assertEqual(self.tray.countdowns, [2])

        deadline = time.monotonic() + 5
        while self.app._active_overlay is None and time.monotonic() < deadline:
            self.app.root.update()
            time.sleep(0.02)
        ov = self.overlay()
        self.assertEqual(self.tray.countdowns, [2, 1, None])
        self.assertEqual(ov.phase, "selecting")
        ov._cancel()
        self.app.root.update()
        self.assertTrue(editor.is_visible())  # 取消後編輯視窗回來
        self.assertFalse(self.app.is_capturing())

    def test_cancel_delay_restores_icon_and_editor(self) -> None:
        self.app._open_editor_window()
        self.app.handle_command("capture_delay")  # 熱鍵：使用設定的秒數
        self.assertEqual(self.tray.countdowns, [3])
        self.app.handle_command("cancel_delay")
        self.assertEqual(self.tray.countdowns, [3, None])
        self.assertFalse(self.app.is_capturing())
        self.assertTrue(self.app._history_win.is_visible())
        time.sleep(1.1)
        self.app.root.update()
        self.assertIsNone(self.app._active_overlay)

    def test_pin_latest_capture(self) -> None:
        self.assertIsNone(self.app.pin_latest())
        self.assertEqual(len(self.tray.balloons), 1)
        save_capture_pair(Image.new("RGB", (120, 80), (200, 30, 30)), "", self.dir, custom_stem="first")
        time.sleep(0.01)
        save_capture_pair(Image.new("RGB", (160, 90), (30, 30, 200)), "", self.dir, custom_stem="second")
        self.app.handle_command("pin_latest")
        self.assertEqual(len(self.app.pins), 1)
        pin = self.app.pins[0]
        pin.top.update()
        self.assertEqual(pin.title, "second")
        self.assertEqual(pin.image.getpixel((0, 0)), (30, 30, 200))
        self.assertEqual(pin.top.attributes("-topmost"), 1)
        pin.close()
        self.assertEqual(self.app.pins, [])


class TestPinWindow(UiTestCase):
    def pin(self, size=(200, 100)) -> PinWindow:
        img = Image.new("RGB", size, (30, 160, 90))
        pin = PinWindow(self.root, img, "demo", anchor=(400, 300))
        pin.top.update()
        self.addCleanup(pin.close)
        return pin

    def test_floats_on_top_at_real_size_and_can_be_moved(self) -> None:
        pin = self.pin()
        self.assertEqual(pin.top.attributes("-topmost"), 1)
        self.assertTrue(pin.top.overrideredirect())
        self.assertEqual((pin.top.winfo_width(), pin.top.winfo_height()), (202, 102))
        x, y = pin.pos
        self.drag(pin.canvas, (20, 20), (80, 50))
        self.assertEqual(pin.pos, (x + 60, y + 30))

    def test_wheel_zoom_opacity_copy_and_close(self) -> None:
        pin = self.pin()
        self.wheel(pin.canvas, 10, 10, up=True)
        self.assertEqual(pin.zoom, 1.25)
        pin.top.update()
        self.assertEqual(pin.top.winfo_width(), 252)
        self.wheel(pin.canvas, 10, 10, up=False)
        self.wheel(pin.canvas, 10, 10, up=False)
        self.assertEqual(pin.zoom, 0.9)
        pin.set_zoom(1.0)
        self.wheel(pin.canvas, 10, 10, up=False, state=CTRL)
        self.assertEqual(pin.opacity, 0.85)
        self.wheel(pin.canvas, 10, 10, up=True, state=CTRL)
        self.assertEqual(pin.opacity, 1.0)
        with patch("quick_num_snap.pin_window.copy_image_to_clipboard",
                   side_effect=lambda v: (self.images.append(v), True)[1]):
            self.assertTrue(pin.copy())
        self.assertEqual(self.images[-1].size, (200, 100))
        closed = []
        pin.on_close = closed.append
        self.key(pin.top, "Escape")
        self.assertEqual(closed, [pin])
        self.assertTrue(pin.closed)

    def test_huge_capture_starts_scaled_to_fit_screen(self) -> None:
        with patch("quick_num_snap.pin_window.monitor_bounds", return_value=(0, 0, 1000, 600)):
            pin = self.pin(size=(4000, 3000))
        self.assertLessEqual(pin.size()[0], 800 + 2)
        self.assertLessEqual(pin.size()[1], 480 + 2)
        self.assertGreaterEqual(pin.pos[0], 0)
        self.assertGreaterEqual(pin.pos[1], 0)


class TestEditorPinAndCaptureMenu(UiTestCase):
    def open(self) -> HistoryWindow:
        save_capture_pair(Image.new("RGB", (300, 200), "white"), "", self.dir, custom_stem="cap0")
        self.commands: list[str] = []
        self.pinned: list[tuple[Image.Image, str]] = []
        hw = HistoryWindow(self.root, self.cfg, on_trigger_capture=lambda: None, on_quit_app=lambda: None,
                           on_command=self.commands.append,
                           on_pin=lambda img, stem: self.pinned.append((img, stem)))
        hw.win.update()
        self.hw = hw
        return hw

    def test_pin_button_and_ctrl_t_pin_image_with_annotations(self) -> None:
        hw = self.open()
        c = hw.editor_canvas
        x, y = hw._off_x + 100 * hw._disp_scale, hw._off_y + 100 * hw._disp_scale
        self.click(c, x, y)  # 蓋一個序號
        self.key(c, "t", state=CTRL)
        self.assertEqual(len(self.pinned), 1)
        img, stem = self.pinned[0]
        self.assertEqual(stem, "cap0")
        # 釘上去的是含標註的版本：序號圓圈畫在點擊處附近（圓心可能剛好是白色數字，所以看整塊範圍）
        changed = ImageChops.difference(img, Image.new("RGB", img.size, "white")).getbbox()
        self.assertIsNotNone(changed)
        l, t, r, b = changed
        self.assertTrue(l <= 100 <= r and t <= 100 <= b, changed)
        self.assertEqual(img.getpixel((5, 5)), (255, 255, 255))

    def test_capture_menu_offers_all_modes(self) -> None:
        hw = self.open()
        cmds = [cmd for _label, cmd in hw._capture_menu_items()]
        self.assertEqual(cmds[:3], ["capture_window", "capture_screen", "capture_repeat"])
        self.assertIn("capture_delay:3", cmds)
        self.assertIn("capture_delay:5", cmds)
        hw.config.capture_delay_sec = 7
        self.assertIn("capture_delay:7", [cmd for _label, cmd in hw._capture_menu_items()])

    def test_minimal_layout_menu_help_and_text_panel(self) -> None:
        hw = self.open()
        hw.on_quit_app = lambda: None
        posted = []
        with patch("tkinter.Menu.tk_popup", lambda menu, *_a: posted.append(
                [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                 if menu.type(i) == "command"])):
            hw._show_capture_menu()
        labels = posted[0]
        for want in ("開啟暫存匣", "擷取目前視窗", "快捷鍵設定…", "結束常駐"):
            self.assertIn(want, labels)
        # 辨識文字預設收起，可展開再收起，文字內容保留
        self.assertFalse(hw.text_box.winfo_ismapped())
        hw._toggle_text_panel()
        hw.win.update()
        self.assertTrue(hw.text_box.winfo_ismapped())
        self.assertIn("▾", hw._ocr_toggle.cget("text"))
        hw._toggle_text_panel()
        hw.win.update()
        self.assertFalse(hw.text_box.winfo_ismapped())
        # ? 叫出快捷鍵說明，再按一次關閉
        hw.editor_canvas.focus_force()
        hw.editor_canvas.event_generate("<KeyPress>", keysym="question")
        hw.win.update()
        self.assertTrue(hw._help_popup is not None and hw._help_popup.winfo_exists())
        self.assertIn("U    矩形框", hw._shortcut_help_text())
        hw.editor_canvas.event_generate("<KeyPress>", keysym="question")
        hw.win.update()
        self.assertIsNone(hw._help_popup)

    def test_new_buttons_fit_at_minimum_size(self) -> None:
        with patch("quick_num_snap.history_window.get_system_dpi_scale", return_value=1.5):
            hw = self.open()
        hw.win.geometry("%dx%d" % hw.win.minsize())
        hw._file_var.set("超長檔名" * 40)
        hw.win.update()
        hw._toggle_text_panel(True)
        hw.win.update()
        self.assert_buttons_fit(hw.win, ["擷取新圖", "更多", "復原", "清空標註",
                                         "釘選", "複製圖片", "複製文字", "儲存修改", "辨識文字", "螢光筆", "裁切"])

    def test_standalone_editor_pins_by_itself(self) -> None:
        save_capture_pair(Image.new("RGB", (60, 40), "white"), "", self.dir, custom_stem="solo")
        hw = HistoryWindow(self.root, self.cfg)
        hw.win.update()
        self.assertFalse(hasattr(hw, "_capture_menu_btn"))  # 沒有主程式時不顯示「更多擷取」
        pin = hw._pin_selected_image()
        self.assertIsInstance(pin, PinWindow)
        self.assertEqual(hw.pins, [pin])
        pin.close()
        self.assertEqual(hw.pins, [])


@unittest.skipUnless(sys.platform == "win32", "需要 Windows 的系統匣與熱鍵")
class TestTrayMenuCommands(unittest.TestCase):
    def test_menu_ids_and_hotkeys_map_to_commands_and_respect_busy(self) -> None:
        import ctypes

        from quick_num_snap.win32_bridge import (
            ID_TRAY_CANCEL_DELAY, ID_TRAY_DELAY_BASE, ID_TRAY_PIN_LATEST, ID_TRAY_REPEAT,
            ID_TRAY_SCREEN, ID_TRAY_WINDOW, WM_COMMAND, WM_HOTKEY, Win32TrayAndHotkeyHost,
        )

        busy = [False]
        q: queue.Queue[str] = queue.Queue()
        host = Win32TrayAndHotkeyHost(command_queue=q, use_print_screen=False, backup_hotkey="",
                                      is_busy_fn=lambda: busy[0])
        host.start()
        post = ctypes.windll.user32.PostMessageW

        def drain() -> list[str]:
            time.sleep(0.3)
            out = []
            while not q.empty():
                out.append(q.get_nowait())
            return out

        try:
            for cmd_id in (ID_TRAY_WINDOW, ID_TRAY_SCREEN, ID_TRAY_REPEAT, ID_TRAY_DELAY_BASE + 5, ID_TRAY_PIN_LATEST):
                post(host._hwnd, WM_COMMAND, cmd_id, 0)
            post(host._hwnd, WM_HOTKEY, 4, 0)
            self.assertEqual(drain(), ["capture_window", "capture_screen", "capture_repeat", "capture_delay:5",
                                       "pin_latest", "capture_window"])
            busy[0] = True  # 擷圖或倒數中：擷圖指令忽略，取消與釘選照常
            for cmd_id in (ID_TRAY_WINDOW, ID_TRAY_DELAY_BASE + 3, ID_TRAY_CANCEL_DELAY, ID_TRAY_PIN_LATEST):
                post(host._hwnd, WM_COMMAND, cmd_id, 0)
            post(host._hwnd, WM_HOTKEY, 6, 0)
            self.assertEqual(drain(), ["cancel_delay", "pin_latest"])
            host.set_countdown(3)  # 換圖示不可出錯
            host.set_countdown(None)
        finally:
            host.stop()


if __name__ == "__main__":
    unittest.main()
