"""快捷鍵設定：錄製按鍵、檢查衝突、寫入 config.json，並在常駐中立即重新註冊熱鍵。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from quick_num_snap.__main__ import QuickNumSnapApp
from quick_num_snap.config import AppConfig, load_config, save_config
from quick_num_snap.hotkey_settings import HotkeySettingsDialog, hotkey_from_event, validate_hotkeys
from quick_num_snap.win32_bridge import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, parse_hotkey_spec

try:
    from tests.test_full_features import UiTestCase
except ImportError:  # 直接執行 python tests/test_hotkey_settings.py
    from test_full_features import UiTestCase

SHIFT, CTRL, ALT = 0x0001, 0x0004, 0x20000


class TestHotkeyParsing(unittest.TestCase):
    def test_event_to_spec(self) -> None:
        self.assertEqual(hotkey_from_event("w", CTRL | ALT), "Ctrl+Alt+W")
        self.assertEqual(hotkey_from_event("W", CTRL | SHIFT), "Ctrl+Shift+W")
        self.assertEqual(hotkey_from_event("F9", 0), "F9")
        self.assertEqual(hotkey_from_event("F13", CTRL), "Ctrl+F13")
        self.assertEqual(hotkey_from_event("KP_5", CTRL), "Ctrl+5")
        self.assertEqual(hotkey_from_event("Prior", ALT), "Alt+PageUp")
        self.assertEqual(hotkey_from_event("Pause", 0), "Pause")
        for only_modifier in ("Control_L", "Alt_R", "Shift_L"):
            self.assertIsNone(hotkey_from_event(only_modifier, CTRL))
        self.assertIsNone(hotkey_from_event("comma", CTRL))  # 不支援的按鍵不錄

    def test_every_recordable_key_can_be_registered(self) -> None:
        for spec in ("Ctrl+Alt+W", "Ctrl+5", "F24", "Alt+PageUp", "Pause", "Ctrl+Shift+ScrollLock", "Ctrl+Space"):
            self.assertIsNotNone(parse_hotkey_spec(spec), spec)
        self.assertEqual(parse_hotkey_spec("Ctrl+Alt+W"), (MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, ord("W")))
        self.assertIsNone(parse_hotkey_spec("F25"))

    def test_validation(self) -> None:
        ok = {"backup_hotkey": "", "window_hotkey": "Ctrl+Alt+W", "screen_hotkey": "F9"}
        self.assertIsNone(validate_hotkeys(ok, use_print_screen=True))
        self.assertIn("誤觸", validate_hotkeys({"window_hotkey": "W"}, True))
        self.assertIn("誤觸", validate_hotkeys({"window_hotkey": "Shift+5"}, True))
        dup = validate_hotkeys({"window_hotkey": "Ctrl+Alt+W", "screen_hotkey": "alt+ctrl+w"}, True)
        self.assertIn("都用了", dup)
        self.assertIn("PrintScreen", validate_hotkeys({"screen_hotkey": "PrintScreen"}, True))
        self.assertIsNone(validate_hotkeys({"screen_hotkey": "PrintScreen"}, False))
        self.assertIn("無法使用", validate_hotkeys({"screen_hotkey": "Ctrl+?"}, True))


class TestSaveConfig(unittest.TestCase):
    def test_keeps_unknown_keys_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"window_hotkey": "F1", "my_note": "keep me"}), encoding="utf-8")
            cfg = AppConfig(window_hotkey="Ctrl+Alt+W", use_print_screen=False, backup_hotkey="F9")
            save_config(cfg, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["my_note"], "keep me")
            self.assertEqual(load_config(path), cfg)
            self.assertEqual([p.name for p in Path(d).iterdir()], ["config.json"])  # 沒留下暫存檔

    def test_broken_file_is_replaced(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            path = Path(d) / "config.json"
            path.write_text("{ broken", encoding="utf-8")
            save_config(AppConfig(screen_hotkey="F8"), path)
            self.assertEqual(load_config(path).screen_hotkey, "F8")

    def test_wrong_types_fall_back_per_field(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({
                "max_temp_items": None, "default_scale": "big", "temp_dir": 5, "backup_hotkey": 5,
                "ocr_enabled": "no", "ocr_timeout_sec": float("nan"), "ocr_upscale_min_height": True,
                "badge_color": [], "window_hotkey": "F1",
            }), encoding="utf-8")
            self.assertEqual(load_config(path), AppConfig(window_hotkey="F1"))
            path.write_text(json.dumps({"max_temp_items": "500", "default_scale": 2}), encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual((cfg.max_temp_items, cfg.default_scale), (500, 2.0))  # 不可退回 100 而多清掉舊擷圖

    def test_saving_colors_leaves_other_settings_alone(self) -> None:
        fields = ("pen_color", "highlighter_color")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"window_hotkey": "F1"}), encoding="utf-8")
            save_config(AppConfig(pen_color="#3B82F6", window_hotkey="F9"), path, only=fields)
            self.assertEqual(load_config(path).window_hotkey, "F1")
            self.assertEqual(load_config(path).stroke_colors(), {"pen": "#3B82F6", "highlighter": "#FFEB3B"})
            path.write_text("{ broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                save_config(AppConfig(), path, only=fields)
            self.assertEqual(path.read_text(encoding="utf-8"), "{ broken")  # 手動編輯到一半的設定不會被蓋掉
        self.assertEqual(AppConfig(pen_color="blue", highlighter_color=None).stroke_colors(),
                         {"pen": "#EF4444", "highlighter": "#FFEB3B"})


class TestHotkeyDialog(UiTestCase):
    def open(self, cfg: AppConfig | None = None, failed: list[str] | None = None) -> HotkeySettingsDialog:
        self.saved: list[AppConfig] = []

        def on_save(new_cfg: AppConfig) -> list[str]:
            self.saved.append(new_cfg)
            return list(failed or [])

        dlg = HotkeySettingsDialog(self.root, cfg or self.cfg, on_save=on_save)
        dlg.win.update()
        self.addCleanup(dlg.close)
        return dlg

    def record(self, dlg: HotkeySettingsDialog, field: str, keysym: str, state: int = 0) -> None:
        box = dlg._fields[field]
        box.event_generate("<Button-1>", x=5, y=5)
        box.focus_force()
        box.update()
        self.assertEqual(box.cget("text"), "請按下組合鍵…")
        box.event_generate(f"<KeyPress-{keysym}>", state=state)
        self.root.update()

    def test_record_clear_and_save(self) -> None:
        dlg = self.open()
        self.record(dlg, "window_hotkey", "w", CTRL | ALT)
        self.assertEqual(dlg._fields["window_hotkey"].cget("text"), "Ctrl+Alt+W")
        self.record(dlg, "delay_hotkey", "F8")
        self.record(dlg, "screen_hotkey", "Escape")  # Esc 只取消錄製
        self.assertEqual(dlg.values["screen_hotkey"], "")
        self.record(dlg, "delay_hotkey", "BackSpace")  # Backspace 清除
        self.assertEqual(dlg.values["delay_hotkey"], "")
        self.record(dlg, "delay_hotkey", "F8")
        dlg.delay_var.set("5")
        self.assertTrue(dlg.save())
        self.assertTrue(dlg.closed)
        new = self.saved[0]
        self.assertEqual((new.window_hotkey, new.delay_hotkey, new.capture_delay_sec), ("Ctrl+Alt+W", "F8", 5))
        self.assertEqual(new.temp_dir, self.cfg.temp_dir)  # 其他設定不受影響
        self.assertEqual(self.cfg.window_hotkey, "")  # 原設定物件交給主程式更新

    def test_invalid_choices_are_explained_and_not_saved(self) -> None:
        dlg = self.open()
        self.record(dlg, "window_hotkey", "w")  # 單一字母
        self.assertFalse(dlg.save())
        self.assertIn("誤觸", dlg.status.get())
        self.record(dlg, "window_hotkey", "F9")
        self.record(dlg, "screen_hotkey", "F9")
        self.assertFalse(dlg.save())
        self.assertIn("都用了", dlg.status.get())
        dlg.set_value("screen_hotkey", "")
        dlg.use_print_screen.set(False)
        self.assertFalse(dlg.save())
        self.assertIn("PrintScreen", dlg.status.get())
        dlg.set_value("backup_hotkey", "Ctrl+Shift+F9")
        dlg.delay_var.set("abc")
        self.assertFalse(dlg.save())
        self.assertIn("秒數", dlg.status.get())
        dlg.delay_var.set("3")
        self.assertTrue(dlg.save())
        self.assertFalse(self.saved[0].use_print_screen)
        self.assertEqual(self.saved[0].backup_hotkey, "Ctrl+Shift+F9")

    def test_taken_hotkey_keeps_dialog_open_with_reason(self) -> None:
        dlg = self.open(failed=["window_hotkey"])
        self.record(dlg, "window_hotkey", "w", CTRL | ALT)
        self.assertFalse(dlg.save())
        self.assertFalse(dlg.closed)
        self.assertIn("擷取目前視窗", dlg.status.get())
        self.assertIn("佔用", dlg.status.get())

    def test_shows_current_settings_and_buttons_fit(self) -> None:
        cfg = AppConfig(temp_dir=str(self.dir), screen_hotkey="Ctrl+Alt+S", use_print_screen=False,
                        backup_hotkey="F9", capture_delay_sec=7)
        with patch("quick_num_snap.hotkey_settings.get_system_dpi_scale", return_value=1.5):
            dlg = self.open(cfg)
        self.assertEqual(dlg._fields["screen_hotkey"].cget("text"), "Ctrl+Alt+S")
        self.assertEqual(dlg._fields["window_hotkey"].cget("text"), "（不使用）")
        self.assertFalse(dlg.use_print_screen.get())
        self.assertEqual(dlg.delay_var.get(), "7")
        self.assert_buttons_fit(dlg.win, ["儲存", "取消", "全部清除", "清除"])


class FakeHost:
    instances: list["FakeHost"] = []
    taken: tuple[str, ...] = ()

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.prtsc_mode = "ll_hook"
        self.failed_hotkeys = [cmd for cmd, spec in kwargs["command_hotkeys"].items() if spec in self.taken]
        self.stopped = False
        FakeHost.instances.append(self)

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True

    def show_balloon(self, *_args) -> None:
        pass

    def set_countdown(self, _seconds) -> None:
        pass


class TestAppAppliesHotkeysLive(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.config_path = self.dir / "config.json"
        for target, value in (("quick_num_snap.config.DEFAULT_CONFIG_PATH", self.config_path),
                              ("quick_num_snap.__main__.Win32TrayAndHotkeyHost", FakeHost)):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        FakeHost.instances = []
        FakeHost.taken = ()
        self.app = QuickNumSnapApp(AppConfig(temp_dir=str(self.dir), ocr_enabled=False), mode="tray")
        self.app._start_tray_host()
        self.addCleanup(self._close)

    def _close(self) -> None:
        self.app._cleanup()
        try:
            self.app.root.destroy()
        except tk.TclError:
            pass

    def test_saving_rewrites_config_and_reregisters_without_restart(self) -> None:
        FakeHost.taken = ("F7",)
        old_host = self.app._tray_host
        new = AppConfig(temp_dir=str(self.dir), ocr_enabled=False, window_hotkey="Ctrl+Alt+W",
                        repeat_region_hotkey="F7", use_print_screen=False, backup_hotkey="F9")
        failed = self.app.apply_hotkey_settings(new)
        self.assertEqual(failed, ["repeat_region_hotkey"])
        self.assertTrue(old_host.stopped)
        host = self.app._tray_host
        self.assertIsNot(host, old_host)
        self.assertEqual(host.kwargs["command_hotkeys"]["capture_window"], "Ctrl+Alt+W")
        self.assertEqual((host.kwargs["use_print_screen"], host.kwargs["backup_hotkey"]), (False, "F9"))
        self.assertEqual(load_config(self.config_path).window_hotkey, "Ctrl+Alt+W")
        self.assertEqual(self.app.config.window_hotkey, "Ctrl+Alt+W")  # 編輯視窗共用的設定也更新了

    def test_command_opens_a_single_dialog(self) -> None:
        self.app.handle_command("hotkey_settings")
        first = self.app._hotkey_dialog
        self.assertTrue(self.app.is_capturing())  # 錄製時按到現有熱鍵不會跳出擷圖畫面
        self.app.handle_command("hotkey_settings")
        self.assertIs(self.app._hotkey_dialog, first)
        first.close()
        self.app.handle_command("hotkey_settings")
        self.assertIsNot(self.app._hotkey_dialog, first)
        self.app._hotkey_dialog.close()
        self.assertFalse(self.app.is_capturing())


@unittest.skipUnless(sys.platform == "win32", "需要 Windows 的 RegisterHotKey")
class TestRealHotkeyRegistration(unittest.TestCase):
    def test_taken_hotkey_is_reported_and_settings_menu_item_works(self) -> None:
        import ctypes
        import queue
        import time

        from quick_num_snap.win32_bridge import ID_TRAY_HOTKEY_SETTINGS, WM_COMMAND, Win32TrayAndHotkeyHost
        from quick_num_snap.win32_bridge import parse_hotkey_spec as parse

        user32 = ctypes.windll.user32
        taken, free = "Ctrl+Alt+Shift+F23", "Ctrl+Alt+Shift+F22"  # 幾乎不會有人用的組合
        mods, vk = parse(taken)
        self.assertTrue(user32.RegisterHotKey(None, 0xBEEF, mods, vk))  # 模擬「被其他程式佔用」
        q: queue.Queue[str] = queue.Queue()
        host = Win32TrayAndHotkeyHost(command_queue=q, use_print_screen=False, backup_hotkey=taken,
                                      command_hotkeys={"capture_window": free, "capture_screen": taken})
        host.start()
        try:
            self.assertEqual(sorted(host.failed_hotkeys), ["capture", "capture_screen"])
            user32.PostMessageW(host._hwnd, WM_COMMAND, ID_TRAY_HOTKEY_SETTINGS, 0)
            time.sleep(0.3)
            self.assertEqual(q.get_nowait(), "hotkey_settings")
        finally:
            host.stop()
            user32.UnregisterHotKey(None, 0xBEEF)


if __name__ == "__main__":
    unittest.main()
