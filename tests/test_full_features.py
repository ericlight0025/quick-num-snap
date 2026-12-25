"""逐項驗收 README 列出的操作功能：以真實滑鼠／鍵盤事件驅動擷圖畫面與編輯視窗。"""

from __future__ import annotations

import gc
from pathlib import Path
import sys
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, ImageTk

from quick_num_snap import studio as ui
from quick_num_snap.background_job import LatestJob
from quick_num_snap.capture_overlay import CaptureOverlay, _uncovered
from quick_num_snap.config import AppConfig
from quick_num_snap.history_window import HistoryWindow
from quick_num_snap.ocr_engine import OcrOutcome, WindowsOcrWorker
from quick_num_snap.storage import list_recent_captures, load_capture_layers, save_capture_pair
from quick_num_snap.tool_defs import EXTRA_TOOLS

SHIFT, CTRL, BUTTON1, BUTTON2 = 0x0001, 0x0004, 0x0100, 0x0200


class UiTestCase(unittest.TestCase):
    """共用：暫存資料夾、Tk root、攔截剪貼簿，並把 Tk callback 內的例外視為測試失敗。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cfg = AppConfig(temp_dir=str(self.dir), ocr_enabled=False)
        self.images: list[Image.Image] = []
        self.texts: list[str] = []
        for mod in ("capture_overlay", "history_window"):
            for name, sink in (("copy_image_to_clipboard", self.images), ("copy_text_to_clipboard", self.texts)):
                p = patch(f"quick_num_snap.{mod}.{name}", side_effect=lambda v, s=sink: (s.append(v), True)[1])
                p.start()
                self.addCleanup(p.stop)
        # 編輯視窗在背景存檔。操作後先等它寫完，測試才能直接檢查檔案；要測「存檔途中」時設為 False。
        self.wait_for_saves = True
        self._savers: set[LatestJob] = set()
        submit = LatestJob.submit

        def _tracked(saver: LatestJob, *args) -> None:
            self._savers.add(saver)
            submit(saver, *args)

        p = patch.object(LatestJob, "submit", _tracked)
        p.start()
        self.addCleanup(p.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.errors: list[BaseException] = []
        self.root.report_callback_exception = lambda _t, exc, _tb: self.errors.append(exc)
        self.addCleanup(lambda: self.assertEqual(self.errors, []))
        self.addCleanup(self._destroy_root)

    def assert_buttons_fit(self, parent: tk.Widget, expected: list[str]) -> None:
        # 檢查實際配置大小，不能只驗證按鈕物件存在或可 invoke。
        pending = [parent]
        found = set()
        while pending:
            w = pending.pop()
            pending.extend(w.winfo_children())
            if isinstance(w, tk.Button):
                for label in expected:
                    if label in w.cget("text"):
                        found.add(label)
                        self.assertTrue(w.winfo_ismapped(), label)
                        self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth(), label)
                        self.assertGreaterEqual(w.winfo_height(), w.winfo_reqheight(), label)
                        self.assertLessEqual(w.winfo_rootx() + w.winfo_width(),
                                             parent.winfo_rootx() + parent.winfo_width(), label)
        self.assertEqual(found, set(expected))

    def _destroy_root(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass  # 測試「結束常駐」時程式已自行關閉

    def settle(self) -> None:
        self.root.update()
        if self.wait_for_saves:
            for saver in self._savers:
                saver.wait()

    def click(self, w: tk.Misc, x: float, y: float, button: int = 1) -> None:
        self.drag(w, (x, y), (x, y), button=button)

    def drag(self, w: tk.Misc, a: tuple[float, float], b: tuple[float, float], button: int = 1, state: int = 0) -> None:
        held = {1: BUTTON1, 2: BUTTON2, 3: 0x0400}[button] | state
        w.event_generate("<Motion>", x=int(a[0]), y=int(a[1]))
        w.event_generate(f"<ButtonPress-{button}>", x=int(a[0]), y=int(a[1]), state=state)
        if a != b:
            for i in range(1, 9):
                x, y = a[0] + (b[0] - a[0]) * i / 8, a[1] + (b[1] - a[1]) * i / 8
                w.event_generate(f"<B{button}-Motion>", x=int(x), y=int(y), state=held)
        if w.winfo_exists():  # 右鍵取消會立即關閉擷圖畫面
            w.event_generate(f"<ButtonRelease-{button}>", x=int(b[0]), y=int(b[1]), state=held)
        self.settle()

    def key(self, w: tk.Misc, *keys: str, state: int = 0) -> None:
        w.focus_force()
        w.update()
        for k in keys:
            w.event_generate(f"<KeyPress-{k}>", state=state)
            if w.winfo_exists():  # Enter／Esc 可能已關閉視窗
                w.event_generate(f"<KeyRelease-{k}>", state=state)
        self.settle()

    def wheel(self, w: tk.Misc, x: float, y: float, up: bool = True, state: int = 0) -> None:
        w.event_generate("<MouseWheel>", x=int(x), y=int(y), delta=120 if up else -120, state=state)
        w.update()
        self.settle()


class TestOverlayFeatures(UiTestCase):
    """擷圖當下的畫面。選取範圍固定為 (50,50)-(650,350)。"""

    def open(self, select: bool = True, worker: WindowsOcrWorker | None = None) -> CaptureOverlay:
        self.results: list = []
        self.worker = worker or WindowsOcrWorker()
        self.addCleanup(self.worker.close)
        screen = Image.new("RGB", (900, 700), "white")
        with patch("quick_num_snap.capture_overlay.grab_virtual_screen", return_value=(screen, (0, 0, 900, 700))):
            ov = CaptureOverlay(self.root, self.cfg, self.worker, on_complete=self.results.append)
        ov.top.update()
        if select:
            self.drag(ov.canvas, (50, 50), (650, 350))
            self.assertEqual(ov.region, (50, 50, 650, 350))
        return ov

    def test_long_hint_preserves_capture_and_ocr_controls(self) -> None:
        with patch("quick_num_snap.capture_overlay.get_system_dpi_scale", return_value=1.5):
            ov = self.open()
        ov._custom_name = "很長的檔名" * 20
        ov._update_hint_bar()
        ov._status_var.set("辨識結果" * 50)
        self.root.update()
        self.assert_buttons_fit(ov._panel_frame, ["復原", "完成暫存", "取消", "複製文字", "螢光筆"])
        ov._cancel()

    def test_capture_toolbar_stays_simple(self) -> None:
        """按 PrintScreen 的擷圖畫面只保留序號、紅筆、螢光筆；編輯器專用工具的快捷鍵在這裡無效。"""
        ov = self.open()
        self.assertEqual(set(ov._tool_btns), {"badge", "pen", "highlighter"})
        for key in ("u", "o", "a", "t", "x", "c"):
            self.key(ov.canvas, key)
            self.assertEqual(ov.edit.tool, "badge")
        ov._cancel()

    def test_live_selection_shows_exact_bright_area(self) -> None:
        """框選時只改寫有變動的部分；不論怎麼拉，範圍內都是原亮度、範圍外都是變暗。"""
        screen = Image.merge("RGB", [Image.linear_gradient("L").resize((320, 240)).rotate(a) for a in (0, 90, 180)])
        with patch("quick_num_snap.capture_overlay.grab_virtual_screen", return_value=(screen, (0, 0, 320, 240))):
            ov = CaptureOverlay(self.root, self.cfg, WindowsOcrWorker())

        def expect(area) -> None:
            want = ov.dim_img.copy()
            if area:
                want.paste(screen.crop(area), area[:2])
            shown = ImageTk.getimage(ov._dim_tk).convert("RGB")
            self.assertIsNone(ImageChops.difference(shown, want).getbbox(), area)

        for area in ((50, 50, 60, 60), (50, 50, 300, 200), (50, 50, 120, 230), (20, 10, 50, 50), (200, 100, 310, 220),
                     (0, 0, 320, 240), (100, 80, 180, 160)):
            ov._draw_live_selection(*area)
            expect(area)
        ov._draw_live_selection(5, 5, 6, 6)
        expect(None)
        self.drag(ov.canvas, (100, 100), (104, 104))  # 太小的框選會取消，亮的部分也要還原
        self.assertEqual(ov.phase, "selecting")
        expect(None)
        ov._cancel()

    def test_uncovered_strips(self) -> None:
        self.assertEqual(_uncovered(None, (0, 0, 9, 9)), [])
        self.assertEqual(_uncovered((0, 0, 9, 9), None), [(0, 0, 9, 9)])
        self.assertEqual(_uncovered((0, 0, 9, 9), (0, 0, 9, 9)), [])
        self.assertEqual(_uncovered((0, 0, 12, 9), (0, 0, 10, 9)), [(10, 0, 12, 9)])

    def test_selection_reverse_drag_tiny_and_ctrl_a(self) -> None:
        ov = self.open(select=False)
        self.drag(ov.canvas, (100, 100), (104, 103))
        self.assertEqual(ov.phase, "selecting")  # 太小視為誤觸
        self.drag(ov.canvas, (400, 300), (100, 80))
        self.assertEqual(ov.region, (100, 80, 400, 300))
        ov._cancel()
        ov = self.open(select=False)
        self.key(ov.canvas, "a", state=CTRL)
        self.assertEqual(ov.region, (0, 0, 900, 700))
        ov._cancel()

    def test_window_covers_monitors_left_of_and_above_primary(self) -> None:
        """副螢幕在主螢幕左邊／上方時虛擬桌面原點是負的，擷圖畫面仍須準確蓋住。"""
        worker = WindowsOcrWorker()
        self.addCleanup(worker.close)
        screen = Image.new("RGB", (900, 700), "white")
        with patch("quick_num_snap.capture_overlay.grab_virtual_screen", return_value=(screen, (-300, -120, 900, 700))):
            ov = CaptureOverlay(self.root, self.cfg, worker)
        ov.top.update()
        self.assertEqual((ov.top.winfo_rootx(), ov.top.winfo_rooty()), (-300, -120))
        ov._cancel()

    def test_switching_tool_mid_stroke_discards_unfinished_stroke(self) -> None:
        ov = self.open()
        c = ov.canvas
        self.key(c, "p")
        c.event_generate("<ButtonPress-1>", x=100, y=100)
        c.event_generate("<B1-Motion>", x=150, y=150, state=BUTTON1)
        self.key(c, "b")
        c.event_generate("<ButtonRelease-1>", x=150, y=150, state=BUTTON1)
        self.click(c, 300, 300)
        self.drag(c, (300, 300), (350, 320))
        self.assertEqual([(i.kind, i.x, i.y) for i in ov.session.items], [("badge", 300, 270)])
        ov._cancel()

    def test_escape_and_right_click_cancel_without_saving(self) -> None:
        ov = self.open()
        self.key(ov.canvas, "Escape")
        self.assertEqual(self.results, [None])
        ov = self.open(select=False)
        self.click(ov.canvas, 200, 200, button=3)
        self.assertEqual(self.results, [None])
        self.assertEqual(list(self.dir.glob("*.png")), [])

    def test_badges_fill_gap_move_nudge_scale_delete_undo(self) -> None:
        ov = self.open()
        c, items = ov.canvas, ov.session.items
        for x in (150, 250, 350):
            self.click(c, x, 150)
        self.assertEqual([i.text for i in items], ["1", "2", "3"])
        self.click(c, 250, 150, button=3)
        self.click(c, 250, 250)
        self.assertEqual([i.text for i in items], ["1", "3", "2"])

        self.drag(c, (250, 250), (300, 280))
        self.assertEqual((items[2].x, items[2].y), (250, 230))
        self.key(c, "Right")
        self.key(c, "Down", state=SHIFT)
        self.assertEqual((items[2].x, items[2].y), (251, 240))

        before = items[2].scale
        self.wheel(c, 301, 290)
        self.assertGreater(items[2].scale, before)
        self.wheel(c, 301, 290, up=False)
        self.assertAlmostEqual(items[2].scale, before)

        self.key(c, "Delete")
        self.assertEqual([i.text for i in items], ["1", "3"])
        # 復原要能一步步救回：刪除 → 縮放／微調／移動 → 新增
        self.key(c, "z", state=CTRL)
        self.assertEqual([i.text for i in ov.session.items], ["1", "3", "2"])
        for _ in range(5):  # 縮小、放大、Shift+下、右、拖曳
            self.key(c, "z", state=CTRL)
        self.assertEqual((ov.session.items[2].x, ov.session.items[2].y), (200, 200))
        self.key(c, "z", "z", state=CTRL)  # 撤回新增的 2，再撤回先前的右鍵刪除
        self.assertEqual([i.text for i in ov.session.items], ["1", "2", "3"])
        ov._cancel()

    def test_click_without_move_keeps_full_undo_history(self) -> None:
        """Bug 2：復原紀錄已滿 50 筆時，單純點選圖層不可擠掉最舊的一筆。"""
        ov = self.open()
        c = ov.canvas
        self.click(c, 150, 150)  # 第 1 筆：新增序號
        for _ in range(49):  # 第 2～50 筆：微調
            self.key(c, "Right")
        self.assertEqual(ov.session.items[0].x, 149)
        self.click(c, 199, 150)  # 只點選、不移動
        for _ in range(50):
            self.key(c, "z", state=CTRL)
        self.assertEqual(ov.session.items, [])
        ov._cancel()

    def test_bracket_keys_resize_pointed_layer(self) -> None:
        """README：指在圖層上轉滾輪（或按 [ ]）調整粗細大小。"""
        ov = self.open()
        self.click(ov.canvas, 200, 200)
        before = ov.session.items[0].scale
        self.key(ov.canvas, "bracketright")
        self.assertGreater(ov.session.items[0].scale, before)
        self.key(ov.canvas, "bracketleft")
        self.assertAlmostEqual(ov.session.items[0].scale, before)
        ov._cancel()

    def test_typing_numbers_commit_edit_and_cancel(self) -> None:
        ov = self.open()
        c = ov.canvas
        c.event_generate("<Motion>", x=200, y=200)
        self.key(c, "1", "2", "comma", "5", "0", "9", "BackSpace", "0", "space")
        c.event_generate("<Motion>", x=400, y=200)
        self.key(c, "8", "0")
        c.event_generate("<Motion>", x=500, y=300)  # 移開滑鼠即定案
        c.update()
        self.assertEqual([(i.kind, i.text) for i in ov.session.items], [("number", "12,500"), ("number", "80")])
        self.key(c, "7", "Escape")
        self.assertFalse(ov._closed)  # 輸入中按 Esc 只取消輸入
        self.assertEqual(len(ov.session.items), 2)
        ov._cancel()

    def test_strokes_can_be_moved_scaled_and_deleted(self) -> None:
        ov = self.open()
        c = ov.canvas
        for k, y in (("p", 120), ("h", 220)):
            self.key(c, k)
            self.drag(c, (100, y), (300, y))
        self.key(c, "b")
        for i, y in ((0, 120), (1, 220)):
            it = ov.session.items[i]
            x0, y0, s0 = it.x, it.y, it.scale
            self.drag(c, (200, y), (220, y + 10))
            self.assertEqual((it.x - x0, it.y - y0), (20, 10))
            self.wheel(c, 220, y + 10)
            self.assertGreater(it.scale, s0)
        self.click(c, 220, 130, button=3)
        self.assertEqual([i.kind for i in ov.session.items], ["highlighter"])
        ov._cancel()

    def test_enter_saves_pair_layers_latest_and_clipboard(self) -> None:
        ov = self.open()
        self.click(ov.canvas, 150, 150)
        self.key(ov.canvas, "Return")
        saved = self.results[0].saved
        self.assertTrue(saved.png_path.exists() and saved.txt_path.exists())
        self.assertTrue((self.dir / "latest.txt").exists())
        self.assertEqual(self.images[0].size, (600, 300))
        self.assertEqual(len(load_capture_layers(saved)[1].items), 1)

    def test_f2_prename(self) -> None:
        ov = self.open()
        self.key(ov.canvas, "F2")
        dlg = [w for w in ov.top.winfo_children() if isinstance(w, tk.Toplevel)][0]
        entry = self.find(dlg, tk.Entry)
        entry.delete(0, "end")
        entry.insert(0, "報價:單")
        self.key(entry, "Return")
        self.key(ov.canvas, "Return")
        self.assertEqual(self.results[0].saved.stem, "報價_單")

    def test_f2_prename_escape_keeps_name_and_overlay(self) -> None:
        ov = self.open()
        ov._custom_name = "原本"
        self.key(ov.canvas, "F2")
        dlg = [w for w in ov.top.winfo_children() if isinstance(w, tk.Toplevel)][0]
        entry = self.find(dlg, tk.Entry)
        entry.delete(0, "end")
        self.key(entry, "Escape")
        self.assertFalse(dlg.winfo_exists())
        self.assertTrue(ov.top.winfo_exists())  # Esc 只關輸入框，不取消擷圖
        self.assertEqual(ov._custom_name, "原本")

    @staticmethod
    def find(w: tk.Misc, cls: type) -> tk.Misc:
        stack = [w]
        while stack:
            cur = stack.pop()
            if isinstance(cur, cls):
                return cur
            stack.extend(cur.winfo_children())
        raise AssertionError(f"找不到 {cls}")

    def test_ocr_text_shown_edited_copied_and_saved(self) -> None:
        self.cfg.ocr_enabled = True
        worker = WindowsOcrWorker()
        with patch.object(worker, "recognize_async", side_effect=lambda _img, cb: cb(OcrOutcome(True, "訂單 12500", 5, 1))):
            ov = self.open(worker=worker)
        ov.top.update()
        box = ov._ocr_text_widget
        self.assertEqual(box.get("1.0", "end-1c"), "訂單 12500")
        ov._copy_ocr_box_text()
        self.assertEqual(self.texts, ["訂單 12500"])
        box.insert("end", " 已付")
        self.key(box, "Right")  # 一般打字會帶有按鍵事件，程式據此得知使用者改過
        ov._finish_and_save()
        self.assertEqual(self.results[0].saved.txt_path.read_text(encoding="utf-8"), "訂單 12500 已付")


    def test_user_typing_before_ocr_is_preserved_without_key_release(self):
        self.cfg.ocr_enabled = True
        worker = WindowsOcrWorker()
        with patch.object(worker, "recognize_async") as recognize:
            ov = self.open(worker=worker)
        ov._ocr_text_widget.insert("1.0", "手動輸入")
        recognize.call_args.args[1](OcrOutcome(True, "機器辨識", 2, 1))
        self.root.update()
        self.assertEqual(ov._ocr_text_widget.get("1.0", "end-1c"), "手動輸入")
        ov._finish_and_save()
        self.assertEqual(self.results[0].saved.txt_path.read_text(encoding="utf-8"), "手動輸入")

    def test_panel_stays_on_shorter_secondary_monitor(self):
        ov = self.open(select=False)
        ov.vw, ov.vh, ov.ui_scale = 5760, 2160, 1.5
        with patch("quick_num_snap.capture_overlay.monitor_bounds", return_value=(3840, 0, 5760, 1080)):
            ov._build_bottom_panel(3900, 500, 4100, 1070)
        x, y = ov.canvas.coords(ov._panel_window_id)
        self.assertGreaterEqual(x, 3840)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(y + int(ov.canvas.itemcget(ov._panel_window_id, "height")), 1080)
        ov._cancel()


@unittest.skipUnless(sys.platform == "win32", "需要 Windows 輸入法 API")
class TestImeOnWindows(UiTestCase):
    """直接問 Windows：目前取得鍵盤焦點的視窗到底有沒有掛著輸入法。"""

    def assert_ime(self, widget: tk.Misc, expected: bool) -> None:
        import ctypes
        from ctypes import wintypes

        imm, user = ctypes.windll.imm32, ctypes.windll.user32
        user.GetFocus.restype = wintypes.HWND
        imm.ImmGetContext.argtypes, imm.ImmGetContext.restype = [wintypes.HWND], ctypes.c_void_p
        widget.focus_force()
        self.root.update()
        focus = user.GetFocus()
        self.assertTrue(focus)
        self.assertEqual(bool(imm.ImmGetContext(focus)), expected)

    def test_editor(self) -> None:
        save_capture_pair(Image.new("RGB", (200, 120), "white"), "", self.dir)
        hw = HistoryWindow(self.root, self.cfg)
        for widget, expected in ((hw.text_box, True), (hw.editor_canvas, False), (hw.text_box, True)):
            self.assert_ime(widget, expected)

    def test_overlay(self) -> None:
        ov = TestOverlayFeatures.open(self)  # type: ignore[arg-type]
        for widget, expected in ((ov.canvas, False), (ov._ocr_text_widget, True), (ov.canvas, False)):
            self.assert_ime(widget, expected)
        ov._cancel()


class TestEditorSafety(UiTestCase):
    def open_editor(self) -> HistoryWindow:
        win = HistoryWindow(self.root, self.cfg)
        self.root.update()
        return win

    def test_redacting_reminds_that_text_and_original_remain(self) -> None:
        save_capture_pair(Image.new("RGB", (400, 300), "white"), "secret", self.dir)
        win = self.open_editor()
        for tool, reminded in (("mosaic", True), ("solid", True), ("crop", True), ("rect", False)):
            win._edit.set_tool(tool)
            win._edit.press(20, 20)
            win._edit.drag_to(200, 150)
            win._edit.release()
            win._apply()
            self.assertEqual(".txt" in win._status_var.get(), reminded, tool)
        win._edit.set_tool("crop")
        win._edit.press(20, 20)  # 單點一下取消裁切
        win._edit.release()
        win._apply()
        self.assertIsNone(win._session.crop)
        self.assertNotIn(".txt", win._status_var.get())

    def test_damaged_layers_do_not_block_the_editor(self) -> None:
        layers = [{"kind": "badge", "text": "1", "x": float("nan"), "y": 1}, {"kind": "solid", "points": [[0, 0], [60000, 60000]]}]
        save_capture_pair(Image.new("RGB", (400, 300), "white"), "", self.dir, layers=layers)
        win = self.open_editor()
        self.assertIsNotNone(win._base_img)
        self.assertEqual([i.kind for i in win._session.items], ["solid"])
        self.assertIn("略過 1 個標註", win._status_var.get())


class TestEditorFeatures(UiTestCase):
    def open(self, texts: tuple[str, ...] = ("文字內容",)) -> HistoryWindow:
        for i, t in enumerate(texts):
            save_capture_pair(Image.new("RGB", (500, 300), "white"), t, self.dir, custom_stem=f"cap{i}")
        hw = HistoryWindow(self.root, self.cfg)
        hw.win.update()
        self.hw, self.c = hw, hw.editor_canvas
        return hw

    def at(self, ix: float, iy: float) -> tuple[float, float]:
        h = self.hw
        return (h._off_x + ix * h._disp_scale, h._off_y + iy * h._disp_scale)

    def on_disk(self) -> list[str]:
        cap = self.hw.captures[self.hw._selected_capture_idx]
        return [i.text or i.kind for i in load_capture_layers(cap)[1].items]

    def test_compact_layout_respects_work_area_and_long_names(self) -> None:
        with patch("quick_num_snap.history_window.monitor_bounds", return_value=(0, 0, 1024, 720)), \
                patch("quick_num_snap.history_window.get_system_dpi_scale", return_value=1.5):
            hw = HistoryWindow(self.root, self.cfg, on_trigger_capture=lambda: None, on_quit_app=lambda: None)
        hw._file_var.set("超長檔名" * 40)
        hw.win.update()
        self.assertLessEqual(hw.win.winfo_rootx() + hw.win.winfo_width(), 1024)
        self.assertLessEqual(hw.win.winfo_rooty() + hw.win.winfo_height(), 720)
        hw.win.geometry("%dx%d" % hw.win.minsize())
        hw.win.update()
        self.assert_buttons_fit(hw.win, ["擷取新圖", "暫存匣", "結束常駐", "復原", "清空標註",
                                         "複製圖片", "複製文字", "儲存修改", "改名", "螢光筆"])
        self.assertGreater(hw.editor_canvas.winfo_height(), 100)
        self.assertGreater(hw.text_box.winfo_height(), 30)

    def pick(self, color: str) -> None:
        sw = self.hw._swatches
        btn = sw.buttons[sw.colors.index(color)]
        self.assertTrue(btn.winfo_ismapped())
        btn.event_generate("<Enter>")  # Tk 按鈕要先收到滑鼠移入才會觸發
        self.click(btn, 5, 5)

    def stroke_colors_on_disk(self) -> list[str | None]:
        cap = self.hw.captures[self.hw._selected_capture_idx]
        return [i.color for i in load_capture_layers(cap)[1].items if i.is_stroke()]

    def test_stroke_colors_apply_to_new_strokes_and_are_remembered(self) -> None:
        saved: list[tuple[str, str]] = []
        hw = self.open()
        hw.on_colors_changed = lambda: saved.append((self.cfg.pen_color, self.cfg.highlighter_color))
        self.assertFalse(hw._swatches.frame.winfo_ismapped())  # 序號模式沒有可換色的對象
        hw._tool_btns["pen"].invoke()
        self.drag(self.c, self.at(60, 60), self.at(200, 60))
        self.pick("#3B82F6")
        self.assertEqual(self.stroke_colors_on_disk(), ["#EF4444"])  # 剛畫好的那一筆不受影響
        self.assertIn("畫筆", hw._tool_btns["pen"].cget("text"))
        self.drag(self.c, self.at(60, 100), self.at(200, 100))
        hw._tool_btns["highlighter"].invoke()
        self.root.update()
        self.pick("#4ADE80")
        self.drag(self.c, self.at(60, 200), self.at(200, 200))
        self.assertEqual(self.stroke_colors_on_disk(), ["#EF4444", "#3B82F6", "#4ADE80"])
        self.assertEqual(saved, [("#3B82F6", "#FFEB3B"), ("#3B82F6", "#4ADE80")])
        self.assertEqual(self.images[-1].getpixel((130, 100)), (64, 133, 246))  # 輸出圖片真的是藍線
        r, g, b = self.images[-1].getpixel((130, 200))
        self.assertTrue(g > r and g > b, (r, g, b))
        hw._tool_btns["rect"].invoke()
        self.root.update()
        self.assertFalse(hw._swatches.frame.winfo_ismapped())
        hw.win.destroy()
        again = HistoryWindow(self.root, self.cfg)
        self.assertEqual(again._edit.stroke_colors, {"pen": "#3B82F6", "highlighter": "#4ADE80"})

    def test_recolor_selected_stroke_custom_color_and_undo(self) -> None:
        hw = self.open()
        hw._tool_btns["pen"].invoke()
        self.drag(self.c, self.at(60, 60), self.at(200, 60))
        hw._tool_btns["badge"].invoke()
        self.click(self.c, *self.at(130, 60))
        self.pick("#22C55E")
        self.assertEqual(self.stroke_colors_on_disk(), ["#22C55E"])
        self.assertEqual(self.cfg.pen_color, "#EF4444")  # 只改這一筆，不改之後的筆色
        self.assertEqual(self.root.focus_get(), self.c)
        with patch("quick_num_snap.history_window.colorchooser.askcolor", return_value=((18, 52, 86), "#123456")):
            hw._swatches.more.invoke()
        self.assertEqual(self.stroke_colors_on_disk(), ["#123456"])
        self.assertEqual(hw._swatches.colors[-1], "#123456")
        with patch("quick_num_snap.history_window.colorchooser.askcolor", return_value=(None, None)):
            hw._swatches.more.invoke()
        self.assertEqual(self.stroke_colors_on_disk(), ["#123456"])
        self.key(self.c, "z", "z", state=CTRL)
        self.assertEqual(self.stroke_colors_on_disk(), ["#EF4444"])

    def test_swatches_fit_in_minimum_window(self) -> None:
        with patch("quick_num_snap.history_window.monitor_bounds", return_value=(0, 0, 1024, 720)), \
                patch("quick_num_snap.history_window.get_system_dpi_scale", return_value=1.5):
            hw = self.open()
        hw.win.geometry("%dx%d" % hw.win.minsize())
        hw._edit.stroke_colors["pen"] = "#123456"
        hw._tool_btns["pen"].invoke()
        hw.win.update()
        self.assert_buttons_fit(hw._swatches.frame.master, ["＋", "－", "適應", "改名", "自訂"])

    def test_capture_overlay_keeps_default_colors(self) -> None:
        self.cfg.pen_color, self.cfg.highlighter_color = "#3B82F6", "#4ADE80"
        ov = TestOverlayFeatures.open(self)  # type: ignore[arg-type]
        for tool in ("pen", "highlighter"):
            ov._tool_btns[tool].invoke()
            self.drag(ov.canvas, (100, 100), (300, 100))
        self.assertEqual([i.color for i in ov.session.items], ["#EF4444", "#FFEB3B"])
        ov._cancel()

    def test_layer_list_uses_paint_order_and_survives_undo_and_switch(self) -> None:
        hw = self.open(("甲", "乙"))
        self.click(self.c, *self.at(120, 120))
        hw._tool_btns["highlighter"].invoke()
        self.drag(self.c, self.at(60, 120), self.at(200, 120))
        self.assertEqual(self.on_disk(), ["1", "highlighter"])
        box = hw._layer_list
        self.assertIn("序號", box.get(0))
        self.assertIn("螢光筆", box.get(1))
        x, y, width, height = box.bbox(0)
        self.click(box, x + width // 2, y + height // 2)
        self.assertEqual(hw._edit.selected, 0)
        self.assertEqual(self.root.focus_get(), self.c)
        self.key(self.c, "Delete")
        self.assertEqual(self.on_disk(), ["highlighter"])
        self.key(self.c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["1", "highlighter"])
        self.assertEqual(box.size(), 2)
        hw._on_card_click(1)
        self.assertEqual(hw._layer_indices, [])
        self.assertEqual(box.curselection(), ())
        self.assertIn("尚無標註", box.get(0))

    def test_every_edit_persists_and_syncs_clipboard(self) -> None:
        hw, c = self.open(), self.c
        self.click(c, *self.at(100, 100))
        self.click(c, *self.at(200, 100))
        self.assertEqual(self.on_disk(), ["1", "2"])
        self.assertEqual(len(self.images), 2)

        x0 = hw._session.items[1].x
        self.drag(c, self.at(200, 100), self.at(260, 160))
        self.assertGreater(hw._session.items[1].x, x0 + 50)
        x1 = hw._session.items[1].x
        self.key(c, "Left", state=SHIFT)
        self.assertAlmostEqual(hw._session.items[1].x, x1 - 10)

        s0 = hw._session.items[1].scale
        self.wheel(c, *self.at(hw._session.items[1].x, hw._session.items[1].y))
        self.assertGreater(hw._session.items[1].scale, s0)

        self.key(c, "Delete")
        self.assertEqual(self.on_disk(), ["1"])
        self.key(c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["1", "2"])
        hw._clear_all_layers()
        self.assertEqual(self.on_disk(), [])
        hw._undo_layer_edit()
        self.assertEqual(self.on_disk(), ["1", "2"])
        self.click(c, *self.at(100, 100), button=3)
        self.assertEqual(self.on_disk(), ["2"])

    def center_on(self, zoom: float, ix: float, iy: float) -> None:
        """把指定的圖片座標放大後移到畫布中央。"""
        hw = self.hw
        hw._zoom_override, hw._pan_x, hw._pan_y = zoom, 0.0, 0.0
        hw._redraw_editor_canvas()
        cx, cy = self.at(ix, iy)
        hw._pan_x += self.c.winfo_width() // 2 - cx
        hw._pan_y += self.c.winfo_height() // 2 - cy
        hw._redraw_editor_canvas()

    def disk_xy(self) -> tuple[float, float]:
        item = load_capture_layers(self.hw.captures[self.hw._selected_capture_idx])[1].items[0]
        return item.x, item.y

    def test_drag_saves_at_every_zoom_and_speed(self) -> None:
        """Bug 1：放大 500% 時每次只移動 1 個畫面像素，單次位移小於 0.3，放開後仍須存檔並可復原。"""
        hw, c = self.open(), self.c
        for zoom in (0.5, 1.0, 2.5, 5.0):
            for slow in (True, False):
                with self.subTest(zoom=zoom, slow=slow):
                    hw._reset_zoom_fit()
                    self.click(c, *self.at(250, 150))
                    x0, y0 = self.disk_xy()
                    self.center_on(zoom, x0, y0)
                    sx, sy = map(int, self.at(x0, y0))
                    copies = len(self.images)
                    c.event_generate("<ButtonPress-1>", x=sx, y=sy)
                    for i in (range(1, 21) if slow else (20,)):
                        c.event_generate("<B1-Motion>", x=sx + i, y=sy, state=BUTTON1)
                    c.event_generate("<ButtonRelease-1>", x=sx + 20, y=sy, state=BUTTON1)
                    self.root.update()
                    self.assertAlmostEqual(self.disk_xy()[0], x0 + 20 / zoom, delta=0.6)
                    self.assertEqual(len(self.images), copies + 1)  # 移動後同步剪貼簿一次
                    self.key(c, "z", state=CTRL)
                    self.assertEqual(self.disk_xy(), (x0, y0))
                    hw._clear_all_layers()

    def test_drag_back_to_origin_is_not_an_edit(self) -> None:
        hw, c = self.open(), self.c
        self.click(c, *self.at(250, 150))
        self.center_on(5.0, *self.disk_xy())
        before, copies = self.disk_xy(), len(self.images)
        png = hw.captures[0].png_path
        mtime = png.stat().st_mtime_ns
        sx, sy = map(int, self.at(*before))
        c.event_generate("<ButtonPress-1>", x=sx, y=sy)
        for i in list(range(1, 21)) + list(range(19, -1, -1)):
            c.event_generate("<B1-Motion>", x=sx + i, y=sy, state=BUTTON1)
        c.event_generate("<ButtonRelease-1>", x=sx, y=sy, state=BUTTON1)
        self.root.update()
        self.assertEqual((self.disk_xy(), len(self.images), png.stat().st_mtime_ns), (before, copies, mtime))
        self.key(c, "z", state=CTRL)  # 沒有產生無效紀錄，復原直接撤回新增的序號
        self.assertEqual(self.on_disk(), [])

    def test_click_without_move_keeps_full_undo_history(self) -> None:
        """Bug 2：復原紀錄已滿 50 筆時，單純點選圖層不可擠掉最舊的一筆，也不應存檔。"""
        hw, c = self.open(), self.c
        hw._set_zoom_100()
        self.click(c, *self.at(100, 100))  # 第 1 筆：新增序號
        x0, y0 = self.disk_xy()
        for _ in range(49):  # 第 2～50 筆：微調
            self.key(c, "Right")
        self.assertEqual(self.disk_xy(), (x0 + 49, y0))
        copies = len(self.images)
        self.click(c, *self.at(x0 + 49, y0))  # 只點選、不移動
        self.assertEqual(len(self.images), copies)
        for _ in range(50):
            self.key(c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), [])

    def test_overlay_and_editor_apply_same_edits(self) -> None:
        """同一串操作在擷圖浮窗與編輯器（100%）必須得到相同的圖層與復原結果。"""
        hw = self.open()
        save_capture_pair(Image.new("RGB", (600, 300), "white"), "", self.dir, custom_stem="same")
        hw.refresh_list(select_stem="same")
        hw._set_zoom_100()
        worker = WindowsOcrWorker()
        self.addCleanup(worker.close)
        with patch("quick_num_snap.capture_overlay.grab_virtual_screen",
                   return_value=(Image.new("RGB", (900, 700), "white"), (0, 0, 900, 700))):
            ov = CaptureOverlay(self.root, self.cfg, worker)
        ov.top.update()
        self.drag(ov.canvas, (50, 50), (650, 350))
        ox, oy = int(round(hw._off_x)), int(round(hw._off_y))
        hw._pan_x += ox - hw._off_x  # 讓畫布原點落在整數像素，兩邊座標才能一一對應
        hw._pan_y += oy - hw._off_y
        hw._redraw_editor_canvas()

        results = []
        for canvas, origin, edit in ((ov.canvas, (50, 50), ov.edit), (self.c, (hw._off_x, hw._off_y), hw._edit)):
            def pt(x: int, y: int) -> tuple[float, float]:
                return origin[0] + x, origin[1] + y
            self.click(canvas, *pt(100, 100))
            self.click(canvas, *pt(200, 100))
            self.drag(canvas, pt(200, 100), pt(260, 160))
            self.key(canvas, "Right")
            self.wheel(canvas, *pt(261, 160))
            canvas.event_generate("<Motion>", x=int(pt(400, 200)[0]), y=int(pt(400, 200)[1]))
            self.key(canvas, "1", "2", "space")
            self.key(canvas, "p")
            self.drag(canvas, pt(50, 250), pt(300, 250))
            self.key(canvas, "b")
            self.key(canvas, "Delete")
            self.key(canvas, "z", state=CTRL)
            self.key(canvas, "z", state=CTRL)
            results.append((edit.session.to_list(), edit.undo_count, edit.selected))
        self.assertEqual(results[0], results[1])
        self.assertEqual([i["kind"] for i in results[0][0]], ["badge", "badge", "number"])
        ov._cancel()

    def test_editing_keeps_card_scroll_and_selection(self) -> None:
        hw = self.open(tuple(f"第{i}張" for i in range(30)))
        hw._on_card_click(20)
        hw._cards.canvas.yview_moveto(0.5)
        self.root.update()
        cards = [e["card"] for e in hw._cards.entries]
        view = hw._cards.canvas.yview()
        self.click(self.c, *self.at(100, 100))
        hw.text_box.insert("end", "補充")
        hw._save_edited_text()
        self.root.update()
        self.assertEqual([e["card"] for e in hw._cards.entries], cards)  # 沒有重建卡片
        self.assertEqual(hw._cards.canvas.yview(), view)
        self.assertEqual(hw._selected_capture_idx, 20)
        entry = hw._cards.entries[20]
        self.assertEqual(entry["card"].cget("bg"), ui.SELECT)
        self.assertEqual(entry["pill"].cget("text"), " 1 ")
        self.assertIn("補充", entry["sub"].cget("text"))
        self.key(self.c, "z", state=CTRL)
        self.assertIsNone(hw._cards.entries[20]["pill"])

    def test_late_ocr_for_other_capture_does_not_touch_current_edits(self) -> None:
        hw = self.open(("", ""))
        current = hw.captures[hw._selected_capture_idx]
        other_idx = 1 - hw._selected_capture_idx
        other = hw.captures[other_idx]
        self.click(self.c, *self.at(100, 100))
        hw.text_box.insert("1.0", "正在輸入")
        other.txt_path.write_text("晚到的辨識結果", encoding="utf-8")  # OCR 背景執行緒寫入
        hw.notify_ocr_updated(other.txt_path, "晚到的辨識結果")
        self.assertEqual(hw.text_box.get("1.0", "end-1c"), "正在輸入")
        self.assertIn("晚到的辨識結果", hw._cards.entries[other_idx]["sub"].cget("text"))
        self.assertEqual(self.on_disk(), ["1"])
        hw.flush_pending_edits()
        self.assertEqual(current.txt_path.read_text(encoding="utf-8"), "正在輸入")

    def test_save_failure_is_reported_and_clipboard_failure_keeps_file(self) -> None:
        hw = self.open()
        with patch("quick_num_snap.history_window.save_updated_capture_layers", side_effect=OSError("磁碟已滿")):
            self.click(self.c, *self.at(100, 100))
        self.assertIn("未能存檔", hw._status_var.get())
        self.assertIn("磁碟已滿", hw._status_var.get())
        self.assertEqual(self.on_disk(), [])
        self.assertEqual(len(self.images), 1)  # 剪貼簿不等存檔；存檔失敗時至少還能貼上最新的圖
        with patch("quick_num_snap.history_window.copy_image_to_clipboard", return_value=False):
            self.click(self.c, *self.at(200, 100))
        self.assertIn("剪貼簿忙碌", hw._status_var.get())
        self.assertEqual(self.on_disk(), ["1", "2"])  # 存檔包含先前未存成功的修改

    def test_switching_capture_mid_drag_saves_move_to_original_image(self) -> None:
        hw = self.open(("甲", "乙"))
        first = hw.captures[hw._selected_capture_idx]
        self.click(self.c, *self.at(100, 100))
        x, y = map(int, self.at(100, 100))
        self.c.event_generate("<ButtonPress-1>", x=x, y=y)
        self.c.event_generate("<B1-Motion>", x=x + 40, y=y, state=BUTTON1)
        hw._on_card_click(1 - hw._selected_capture_idx)  # 拖曳中切換圖片
        self.c.event_generate("<B1-Motion>", x=x + 80, y=y, state=BUTTON1)
        self.c.event_generate("<ButtonRelease-1>", x=x + 80, y=y, state=BUTTON1)
        self.root.update()
        moved = load_capture_layers(first)[1].items[0]
        self.assertAlmostEqual(moved.x, 100 + 40 / hw._disp_scale, delta=1)
        self.assertEqual(self.on_disk(), [])  # 另一張圖不受影響
        self.key(self.c, "z", state=CTRL)  # 新圖片沒有前一張的復原紀錄
        self.assertEqual(len(load_capture_layers(first)[1].items), 1)

    def test_edit_after_rename_writes_new_name_only(self) -> None:
        from quick_num_snap.storage import rename_capture

        hw = self.open(("文字",))
        old = hw.captures[0]
        hw.captures[0] = rename_capture(old, "改名後")
        self.click(self.c, *self.at(100, 100))
        self.assertFalse(old.png_path.exists())
        self.assertEqual([c.stem for c in list_recent_captures(self.dir)], ["改名後"])
        self.assertEqual(self.on_disk(), ["1"])
        self.assertIn("改名後", hw._cards.entries[0]["title"].cget("text"))

    def test_typing_number_in_editor(self) -> None:
        self.open()
        x, y = self.at(150, 150)
        self.c.event_generate("<Motion>", x=int(x), y=int(y))
        self.key(self.c, "8", "0", "8", "0", "Return")
        self.assertEqual(self.on_disk(), ["8080"])

    def test_bracket_keys_resize_pointed_layer(self) -> None:
        hw = self.open()
        self.click(self.c, *self.at(100, 100))
        before = hw._session.items[0].scale
        self.key(self.c, "bracketright")
        self.assertGreater(hw._session.items[0].scale, before)
        self.assertGreater(load_capture_layers(hw.captures[0])[1].items[0].scale, before)

    def test_zoom_pan_and_shortcuts(self) -> None:
        hw, c = self.open(), self.c
        s0 = hw._disp_scale
        self.wheel(c, *self.at(250, 150))
        self.assertGreater(hw._disp_scale, s0)
        self.key(c, "0", state=CTRL)
        self.assertAlmostEqual(hw._disp_scale, s0)
        hw._step_zoom(1)  # 先離開 100%，才驗得出 Ctrl+1 真的有作用
        self.key(c, "1", state=CTRL)
        self.assertEqual(hw._disp_scale, 1.0)
        self.key(c, "equal", state=CTRL)
        self.assertGreater(hw._disp_scale, 1.0)
        for _ in range(30):
            hw._step_zoom(1)
        self.assertEqual(hw._disp_scale, hw.MAX_ZOOM)
        for _ in range(40):
            hw._step_zoom(-1)
        self.assertEqual(hw._disp_scale, hw.MIN_ZOOM)
        hw._set_zoom_100()

        self.drag(c, (200, 100), (230, 120), button=2)
        self.assertEqual((hw._pan_x, hw._pan_y), (30, 20))
        c.focus_force()
        c.event_generate("<KeyPress-space>")
        self.drag(c, (200, 100), (210, 100))
        c.event_generate("<KeyRelease-space>")
        self.assertEqual((hw._pan_x, hw._pan_y), (40, 20))
        self.assertEqual(hw._session.items, [])  # 平移不應誤蓋序號

    def test_rename_dialog(self) -> None:
        hw = self.open(("a", "b"))
        for name, ok in (("cap0", False), ("新檔名", True)):
            hw._load_capture_into_editor([x.stem for x in hw.captures].index("cap1"))
            self.key(self.c, "F2")
            dlg = [w for w in hw.win.winfo_children() if isinstance(w, tk.Toplevel)][0]
            entry = TestOverlayFeatures.find(dlg, tk.Entry)
            entry.delete(0, "end")
            entry.insert(0, name)
            self.key(entry, "Return")
            self.assertEqual(bool(dlg.winfo_exists()), not ok)
            if not ok:  # 檔名重複：留在視窗上顯示原因，按鈕不會被訊息擠掉
                dlg.update()
                self.assert_buttons_fit(dlg, ["確定", "取消"])
                row = dlg.winfo_children()[0].winfo_children()[-1]
                self.assertTrue([w for w in row.winfo_children() if type(w) is tk.Label and w.cget("text")])
                self.key(entry, "Escape")
                self.assertFalse(dlg.winfo_exists())
                self.assertEqual(self.root.focus_get(), self.c)
        self.assertEqual({x.stem for x in list_recent_captures(self.dir)}, {"cap0", "新檔名"})

    def test_copy_and_save_text_buttons(self) -> None:
        hw = self.open()
        hw.text_box.insert("end", " 修改")
        hw._save_edited_text()
        hw._copy_selected_text()
        self.assertEqual(hw.captures[0].txt_path.read_text(encoding="utf-8"), "文字內容 修改")
        self.assertEqual(self.texts, ["文字內容 修改"])
        self.assertTrue(hw._copy_selected_image())

    def test_unsaved_text_survives_switching_capture_and_refresh(self) -> None:
        hw = self.open(("甲", "乙"))
        first = hw.captures[hw._selected_capture_idx]
        original = first.text
        hw.text_box.focus_force()
        hw.win.update()
        hw.text_box.insert("end", "已修改")
        hw._on_card_click(1 - hw._selected_capture_idx)
        hw.win.update()
        self.assertEqual(first.txt_path.read_text(encoding="utf-8"), original + "已修改")

        second = hw.captures[hw._selected_capture_idx]
        other = second.text
        hw.text_box.focus_force()
        hw.win.update()
        hw.text_box.insert("end", "也改了")
        hw.refresh_list()
        hw.win.update()
        self.assertEqual(second.txt_path.read_text(encoding="utf-8"), other + "也改了")

    def test_typing_number_not_lost_when_switching_capture(self) -> None:
        hw = self.open(("甲", "乙"))
        first = hw.captures[hw._selected_capture_idx]
        x, y = self.at(150, 150)
        self.c.event_generate("<Motion>", x=int(x), y=int(y))
        self.key(self.c, "4", "2")
        hw._on_card_click(1 - hw._selected_capture_idx)
        self.assertEqual([i.text for i in load_capture_layers(first)[1].items], ["42"])

    def test_space_pan_does_not_stick_after_losing_focus(self) -> None:
        hw, c = self.open(), self.c
        c.focus_force()
        hw.win.update()
        c.event_generate("<KeyPress-space>")
        hw.text_box.focus_force()  # 放開空白鍵時焦點已在別處，收不到 KeyRelease
        hw.win.update()
        self.click(c, *self.at(100, 100))
        self.assertEqual(self.on_disk(), ["1"])

    def test_late_ocr_follows_rename_and_keeps_user_edits(self) -> None:
        from quick_num_snap.capture_overlay import OcrSaveCoordinator
        from quick_num_snap.storage import rename_capture

        hw = self.open(("",))
        cap = hw.captures[0]
        coord = OcrSaveCoordinator(ocr_enabled=True)
        coord.bind_saved_path_or_flush(cap.txt_path, "", None)
        hw.captures[0] = rename_capture(cap, "新名字")
        path = coord.on_ocr_completed("晚到的文字")
        self.assertEqual((self.dir / "新名字.txt").read_text(encoding="utf-8"), "晚到的文字")
        self.assertFalse(cap.txt_path.exists())
        hw.notify_ocr_updated(path, "晚到的文字")
        self.assertEqual(hw.text_box.get("1.0", "end-1c"), "晚到的文字")

        hw.text_box.insert("end", "＋手動補充")
        hw.notify_ocr_updated(path, "又一次辨識")
        self.assertEqual(hw.text_box.get("1.0", "end-1c"), "晚到的文字＋手動補充")

    def test_ime_is_off_on_canvas_and_on_in_text_box(self) -> None:
        """注音輸入法開著時 1 會變成 ㄅ、P 會變成 ㄣ；畫布上必須關閉輸入法，文字框則要能打中文。"""
        hw = self.open()
        with patch("quick_num_snap.history_window.set_ime_enabled") as ime:
            hw.text_box.focus_force()
            hw.win.update()
            self.assertEqual(ime.call_args.args[1], True)
            self.c.focus_force()
            hw.win.update()
            self.assertEqual(ime.call_args.args[1], False)

    def test_quit_saves_unsaved_text(self) -> None:
        from quick_num_snap.__main__ import QuickNumSnapApp

        save_capture_pair(Image.new("RGB", (200, 120), "white"), "原文", self.dir, custom_stem="cap")
        with patch("quick_num_snap.__main__.tk.Tk", return_value=self.root):
            app = QuickNumSnapApp(self.cfg, mode="history")
        app._open_editor_window()
        hw = app._history_win
        hw.win.update()
        hw.text_box.insert("end", "補充")
        app._quit_app()
        app._cleanup()
        self.assertEqual((self.dir / "cap.txt").read_text(encoding="utf-8"), "原文補充")


    def test_stale_rename_dialog_cannot_overwrite_another_capture(self):
        hw = self.open(("甲", "乙"))
        hw._on_card_click(1)
        hw._prompt_rename()
        dlg = next(w for w in hw.win.winfo_children() if isinstance(w, tk.Toplevel))
        entry = TestOverlayFeatures.find(dlg, tk.Entry)
        entry.delete(0, "end")
        entry.insert(0, "新圖")
        hw.focus_and_select()
        self.key(entry, "Return")
        hw.flush_pending_edits()
        self.assertEqual({c.stem: c.text for c in list_recent_captures(self.dir)}, {"cap0": "甲", "cap1": "乙"})

    def test_flush_never_replaces_clipboard_with_previous_image(self):
        hw = self.open()
        self.key(self.c, "4", "2")
        hw.flush_pending_edits()
        self.assertEqual(self.on_disk(), ["42"])
        self.assertEqual(self.images, [])

    def _slow_save(self) -> tuple[threading.Event, threading.Event, list[int]]:
        """讓存檔停在半途：回傳（已開始、放行、每次寫入的圖層數）。"""
        from quick_num_snap.history_window import save_updated_capture_layers as real

        started, release, written = threading.Event(), threading.Event(), []

        def _save(cap, base, session, rendered=None):
            started.set()
            release.wait(10)
            written.append(len(session.items))
            return real(cap, base, session, rendered)

        p = patch("quick_num_snap.history_window.save_updated_capture_layers", side_effect=_save)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(release.set)
        self.wait_for_saves = False
        return started, release, written

    def test_editing_continues_while_saving_and_last_version_wins(self) -> None:
        hw = self.open()
        started, release, written = self._slow_save()
        self.click(self.c, *self.at(50, 50))
        self.assertTrue(started.wait(5))
        for x in (150, 250, 350):  # 第一次存檔還卡著，照樣可以繼續標
            self.click(self.c, *self.at(x, 50))
        self.assertEqual(len(hw._session.items), 4)
        self.assertEqual(len(self.images), 4)  # 剪貼簿不等存檔
        self.assertEqual(written, [])
        release.set()
        hw._saver.wait()
        self.assertEqual(written, [1, 4])  # 中間兩版直接被最後一版取代，副本也不受後來的編輯影響
        self.assertEqual(self.on_disk(), ["1", "2", "3", "4"])
        self.assertEqual(hw._cards.entries[0]["pill"].cget("text"), " 4 ")
        with Image.open(hw.captures[0].png_path) as im:
            self.assertIsNone(ImageChops.difference(im.convert("RGB"), self.images[-1]).getbbox())

    def test_switching_image_or_renaming_waits_for_background_save(self) -> None:
        hw = self.open(("甲", "乙"))
        first = hw._selected_capture_idx
        started, release, _ = self._slow_save()
        self.click(self.c, *self.at(50, 50))
        self.assertTrue(started.wait(5))
        threading.Timer(0.2, release.set).start()
        hw._on_card_click(1 - first)
        self.assertEqual(hw._session.items, [])
        self.assertEqual(len(load_capture_layers(hw.captures[first])[1].items), 1)
        hw._on_card_click(first)
        self.assertEqual(len(hw._session.items), 1)

        started.clear()
        release.clear()
        self.click(self.c, *self.at(150, 50))
        self.assertTrue(started.wait(5))
        hw._prompt_rename()
        dlg = next(w for w in hw.win.winfo_children() if isinstance(w, tk.Toplevel))
        entry = TestOverlayFeatures.find(dlg, tk.Entry)
        entry.delete(0, "end")
        entry.insert(0, "改名後")
        threading.Timer(0.2, release.set).start()
        self.key(entry, "Return")
        renamed = hw.captures[first]
        self.assertEqual(renamed.stem, "改名後")
        self.assertEqual(len(load_capture_layers(renamed)[1].items), 2)

    def test_no_garbage_collection_in_background_thread(self) -> None:
        """背景回收到 Tk 圖片會等主執行緒，主執行緒又在等背景存檔：兩邊互等會讓編輯視窗卡死。"""
        saver, seen = LatestJob("test"), []
        self.assertTrue(gc.isenabled())
        for _ in range(20):
            saver.submit(lambda: seen.append(gc.isenabled()), lambda _r, exc: self.assertIsNone(exc))
        saver.wait()
        self.assertTrue(seen)
        self.assertFalse(any(seen))
        self.assertTrue(gc.isenabled())

    def test_background_save_result_appears_without_further_input(self) -> None:
        hw = self.open()
        self.wait_for_saves = False
        self.click(self.c, *self.at(50, 50))
        done = tk.BooleanVar(self.root, False)

        def _check(left: int = 200) -> None:
            if hw._cards.entries[0]["pill"] is not None or not left:
                done.set(True)
            else:
                self.root.after(20, _check, left - 1)

        _check()
        self.root.wait_variable(done)
        self.assertEqual(hw._cards.entries[0]["pill"].cget("text"), " 1 ")
        self.root.after(80, lambda: done.set(True))
        self.root.wait_variable(done)
        self.assertIsNone(hw._save_timer)  # 沒有存檔時不持續輪詢

    def test_undo_during_stroke_or_drag_and_after_reload(self):
        hw = self.open()
        self.click(self.c, *self.at(120, 100))
        hw.refresh_list()
        self.key(self.c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["1"])
        for mode in ("p", "b"):
            self.key(self.c, mode)
            x, y = map(int, self.at(120, 100))
            self.c.event_generate("<ButtonPress-1>", x=x, y=y)
            self.c.event_generate("<B1-Motion>", x=x + 20, y=y, state=BUTTON1)
            self.key(self.c, "z", state=CTRL)
            self.c.event_generate("<B1-Motion>", x=x + 40, y=y, state=BUTTON1)
            self.c.event_generate("<ButtonRelease-1>", x=x + 40, y=y, state=BUTTON1)
            self.assertEqual(self.on_disk(), ["1"])
            self.assertAlmostEqual(hw._session.items[0].x, 120, delta=2)


    def test_eraser_click_drag_save_and_undo(self) -> None:
        hw, c = self.open(), self.c
        self.key(c, "u")
        self.drag(c, self.at(50, 50), self.at(150, 120))
        self.key(c, "b")
        for x in (250, 350):
            self.click(c, *self.at(x, 100))
        hw._edit.add_text("說明", 250, 220)
        hw._apply()
        self.assertEqual(self.on_disk(), ["rect", "1", "2", "說明"])
        plain = Image.new("RGB", (500, 300), "white")

        self.key(c, "e")
        self.assertEqual(hw._edit.tool, "eraser")
        self.assertEqual(hw._tool_btns["eraser"].cget("bg"), ui.SELECT)
        x, y = map(int, self.at(250, 220))
        c.event_generate("<Motion>", x=x, y=y)
        self.assertEqual((hw._edit.hover, str(c.cget("cursor"))), (3, "X_cursor"))
        self.click(c, x, y)
        self.click(c, x, y)  # 連點不會跳出文字輸入框
        self.assertFalse(hw._text_dialog_open())
        self.assertEqual(self.on_disk(), ["rect", "1", "2"])
        copies = len(self.images)
        self.drag(c, self.at(20, 100), self.at(400, 100))
        self.assertEqual(self.on_disk(), [])
        self.assertEqual(len(self.images), copies + 1)  # 一次拖曳只存檔並複製一次
        self.assertEqual(self.images[-1].tobytes(), plain.tobytes())
        self.key(c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["rect", "1", "2"])

    def test_pan_tool_moves_view_without_editing(self) -> None:
        hw, c = self.open(), self.c
        self.click(c, *self.at(120, 100))
        hw._edit.add_text("說明", 250, 200)
        hw._apply()
        before, copies, undo = hw._session.to_list(), len(self.images), hw._edit.undo_count

        self.key(c, "g")
        self.assertEqual((hw._edit.tool, hw._edit.selected, str(c.cget("cursor"))), ("pan", None, "hand2"))
        self.assertEqual(hw._tool_btns["pan"].cget("bg"), ui.SELECT)
        # 從標註上、空白處、圖片外開始拖曳，都只移動畫面
        for start in (self.at(120, 100), self.at(400, 250), (3, 3)):
            x, y = hw._off_x, hw._off_y
            self.drag(c, start, (int(start[0]) + 60, int(start[1]) + 35))
            self.assertAlmostEqual(hw._off_x - x, 60, delta=1)
            self.assertAlmostEqual(hw._off_y - y, 35, delta=1)
            self.assertEqual(str(c.cget("cursor")), "hand2")
        for name, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            x, y = hw._off_x, hw._off_y
            self.key(c, name)
            self.assertEqual((round(hw._off_x - x), round(hw._off_y - y)),
                             (round(dx * 40 * hw.ui_scale), round(dy * 40 * hw.ui_scale)))
        # 其他會改到標註的操作全部沒有作用
        self.click(c, *self.at(120, 100), button=3)
        self.click(c, *self.at(250, 200))
        self.click(c, *self.at(250, 200))
        self.assertFalse(hw._text_dialog_open())
        self.key(c, "Delete", "BackSpace", "5", "bracketright")
        scale = hw._disp_scale
        x, y = map(int, self.at(120, 100))
        c.event_generate("<MouseWheel>", x=x, y=y, delta=120)
        self.assertGreater(hw._disp_scale, scale)
        self.assertIsNone(hw._edit.typing)
        self.assertEqual((hw._session.to_list(), len(self.images), hw._edit.undo_count), (before, copies, undo))

        # 換圖後也不會選取圖層；Ctrl+Z 仍可用，切回序號就能繼續標註
        hw._load_capture_into_editor(0)
        self.assertIsNone(hw._edit.selected)
        self.key(c, "b")
        self.click(c, *self.at(350, 100))
        self.assertEqual(self.on_disk(), ["1", "說明", "2"])
        self.key(c, "g")
        self.key(c, "z", state=CTRL)
        self.assertEqual((self.on_disk(), hw._edit.selected), (["1", "說明"], None))

    def test_tool_rail_fits_at_minimum_size(self) -> None:
        for dpi in (1.0, 1.5):
            with self.subTest(dpi=dpi), \
                    patch("quick_num_snap.history_window.monitor_bounds", return_value=(0, 0, 1024, 720)), \
                    patch("quick_num_snap.history_window.get_system_dpi_scale", return_value=dpi):
                hw = HistoryWindow(self.root, self.cfg)
                hw.win.geometry("%dx%d" % hw.win.minsize())
                hw.win.update()
                bottom = hw.editor_canvas.winfo_rooty() + hw.editor_canvas.winfo_height()
                for mode in (tool.mode for tool in EXTRA_TOOLS):
                    btn = hw._tool_btns[mode]
                    self.assertTrue(btn.winfo_ismapped(), mode)
                    self.assertLessEqual(btn.winfo_rooty() + btn.winfo_height(), bottom + 2, mode)
                btn = hw._tool_btns["rect"]
                btn.invoke()
                self.assertEqual(hw._edit.tool, "rect")
                self.assertEqual(btn.cget("bg"), ui.SELECT)
                hw.win.destroy()

    def test_shapes_mosaic_and_crop_save_and_undo(self) -> None:
        hw, c = self.open(), self.c
        for key, a, b in (("u", (50, 50), (150, 120)), ("o", (200, 50), (300, 120)),
                          ("a", (50, 200), (200, 160)), ("x", (320, 150), (420, 250))):
            self.key(c, key)
            self.drag(c, self.at(*a), self.at(*b))
        self.assertEqual(self.on_disk(), ["rect", "ellipse", "arrow", "mosaic"])
        self.assertEqual(len(self.images), 4)
        self.assertIn("矩形", hw._layer_list.get(2))  # 清單由最上層開始，馬賽克墊底
        self.assertIn("馬賽克", hw._layer_list.get("end"))
        # 序號工具可以抓起矩形框拖曳移動
        self.key(c, "b")
        x0 = hw._session.items[0].points[0][0]
        self.drag(c, self.at(50, 85), self.at(70, 85))
        self.assertAlmostEqual(load_capture_layers(hw.captures[0])[1].items[0].points[0][0], x0 + 20, delta=1)
        self.key(c, "z", state=CTRL)
        self.assertAlmostEqual(hw._session.items[0].points[0][0], x0, delta=0.01)

        self.key(c, "c")
        self.drag(c, self.at(40, 30), self.at(440, 280))
        cap = hw.captures[0]
        # 畫布座標換算回圖片座標時，依視窗大小可能差 1 像素，輸出尺寸以實際裁切範圍為準。
        x0, y0, x1, y1 = hw._session.crop
        size = (x1 - x0, y1 - y0)
        for got, want in zip(size, (400, 250)):
            self.assertAlmostEqual(got, want, delta=1)
        with Image.open(cap.png_path) as im:
            self.assertEqual(im.size, size)
        self.assertEqual(self.images[-1].size, size)
        self.assertIn(f"裁切後 {size[0]}×{size[1]}", hw._dimensions.get())
        self.assertEqual(load_capture_layers(cap)[0].size, (500, 300))  # 原圖保留
        self.key(c, "z", state=CTRL)
        with Image.open(cap.png_path) as im:
            self.assertEqual(im.size, (500, 300))
        self.assertIsNone(hw._session.crop)
        self.key(c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["rect", "ellipse", "arrow"])

    def test_text_dialog_picks_simple_or_vivid_style(self) -> None:
        hw, c = self.open(), self.c

        def dialog() -> tuple[tk.Entry, dict[str, tk.Button]]:
            hw._text_dialog.update()
            self.assert_buttons_fit(hw._text_dialog, ["簡單", "鮮豔", "確定", "取消"])
            entry, buttons, pending = None, {}, [hw._text_dialog]
            while pending:
                w = pending.pop()
                pending.extend(w.winfo_children())
                if isinstance(w, tk.Entry):
                    entry = w
                elif isinstance(w, tk.Button):
                    buttons[w.cget("text")] = w
            return entry, buttons

        def styles() -> list[str | None]:
            return [i.style for i in load_capture_layers(hw.captures[0])[1].items]

        self.key(c, "t")
        self.click(c, *self.at(120, 80))
        entry, buttons = dialog()
        self.assertEqual(buttons["Aa 簡單"].cget("bg"), ui.SELECT)  # 預設維持原本的樣式
        entry.insert(0, "重點")
        buttons["Aa 鮮豔"].invoke()
        self.assertEqual(entry.get(), "重點")
        buttons["確定 (Enter)"].invoke()
        self.assertEqual(styles(), ["vivid"])

        # 下一個文字沿用上次的樣式；按取消不會改變
        self.click(c, *self.at(300, 200))
        _entry, buttons = dialog()
        self.assertEqual(buttons["Aa 鮮豔"].cget("bg"), ui.SELECT)
        buttons["Aa 簡單"].invoke()
        buttons["取消 (Esc)"].invoke()
        self.assertEqual((styles(), hw._text_style), (["vivid"], "vivid"))

        # 雙擊既有文字可以換樣式，Ctrl+Z 復原
        for _ in range(2):
            self.click(c, *self.at(120, 80))
        _entry, buttons = dialog()
        buttons["Aa 簡單"].invoke()
        buttons["確定 (Enter)"].invoke()
        self.assertEqual(styles(), [None])
        self.key(c, "z", state=CTRL)
        self.assertEqual(styles(), ["vivid"])

    def test_filled_boxes_and_line_save_from_editor(self) -> None:
        hw, c = self.open(), self.c
        for key, a, b in (("f", (50, 50), (150, 120)), ("y", (200, 50), (300, 120)), ("l", (50, 200), (200, 160))):
            self.key(c, key)
            self.drag(c, self.at(*a), self.at(*b))
        self.assertEqual(self.on_disk(), ["solid", "hlrect", "line"])
        self.assertEqual(self.images[-1].getpixel((100, 85)), (0, 0, 0))
        self.assertIn("醒目提示", hw._layer_list.get("end"))
        self.key(c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["solid", "hlrect"])

    def test_snip_saves_region_as_new_capture_and_keeps_original(self) -> None:
        hw, c = self.open(), self.c
        got = []
        hw.on_new_image = lambda saved, image: got.append((saved.stem, image.size))
        self.key(c, "x")
        self.drag(c, self.at(100, 100), self.at(200, 200))
        source = hw.captures[0]
        before = (source.png_path.read_bytes(), hw._session.to_list())
        mosaic_px = self.images[-1].getpixel((150, 150))

        self.key(c, "n")
        self.drag(c, self.at(80, 60), self.at(280, 210))
        self.assertEqual(len(hw.captures), 2)
        new = hw.captures[hw._selected_capture_idx]
        self.assertNotEqual(new.stem, source.stem)
        with Image.open(new.png_path) as im:
            size = im.size
            self.assertEqual(im.getpixel((70, 90)), mosaic_px)
        for value, want in zip(size, (200, 150)):
            self.assertAlmostEqual(value, want, delta=2)
        self.assertEqual(self.images[-1].size, size)
        self.assertEqual(got, [(new.stem, size)])
        self.assertEqual((hw._edit.tool, hw._session.items), ("badge", []))
        self.assertEqual(source.png_path.read_bytes(), before[0])
        self.assertEqual(load_capture_layers(source)[1].to_list(), before[1])

    def test_snip_respects_existing_crop(self) -> None:
        hw, c = self.open(), self.c
        self.key(c, "c")
        self.drag(c, self.at(200, 100), self.at(400, 250))
        x0, y0, _x1, _y1 = hw._session.crop
        self.key(c, "n")
        self.drag(c, self.at(20, 20), self.at(100, 80))  # 完全在裁切範圍外
        self.assertEqual(len(hw.captures), 1)
        self.drag(c, self.at(100, 50), self.at(300, 200))
        self.assertEqual(len(hw.captures), 2)
        self.assertAlmostEqual(hw._base_img.width, 300 - x0, delta=2)
        self.assertAlmostEqual(hw._base_img.height, 200 - y0, delta=2)

    def test_snip_text_is_recognized_into_new_capture(self) -> None:
        from quick_num_snap.__main__ import QuickNumSnapApp

        self.cfg.ocr_enabled = True
        with patch.object(WindowsOcrWorker, "start_background_warmup"), \
                patch.object(WindowsOcrWorker, "recognize_image",
                             return_value=OcrOutcome(ok=True, text="新圖文字", elapsed_ms=1, line_count=1)):
            with patch("quick_num_snap.__main__.tk.Tk", return_value=self.root):
                app = QuickNumSnapApp(self.cfg)
            self.root.report_callback_exception = lambda _t, exc, _tb: self.errors.append(exc)
            self.addCleanup(app._cleanup)
            save_capture_pair(Image.new("RGB", (500, 300), "white"), "原圖文字", self.dir)
            app._open_editor_window()
            hw = app._history_win
            self.root.update()
            hw._snip_to_new_capture((50, 50, 250, 200))

            def wait(left: int = 100) -> None:  # 背景執行緒要在 mainloop 執行中才能排程畫面更新
                if left and not app._saved_ocr[-1].is_set():
                    self.root.after(50, wait, left - 1)
                else:
                    self.root.after(50, self.root.quit)

            wait()
            self.root.mainloop()
        self.assertEqual([cap.text for cap in list_recent_captures(self.dir)], ["新圖文字", "原圖文字"])
        self.assertEqual(hw.text_box.get("1.0", "end-1c"), "新圖文字")

    def test_text_box_dialog_add_and_edit(self) -> None:
        hw, c = self.open(), self.c
        self.key(c, "t")
        self.click(c, *self.at(150, 100))
        dlg = hw._text_dialog
        self.assertTrue(dlg.winfo_exists())
        entry = next(w for w in dlg.winfo_children()[0].winfo_children() if isinstance(w, tk.Entry))
        entry.insert(0, "點這裡登入")
        self.key(entry, "Return")
        self.assertFalse(dlg.winfo_exists())
        self.assertEqual(self.on_disk(), ["點這裡登入"])
        self.assertEqual(hw._session.items[0].kind, "text")
        self.assertEqual(self.root.focus_get(), c)

        # 雙擊修改；Esc 取消不改動
        x, y = map(int, self.at(150, 100))
        self.click(c, x, y)  # 兩次快速點擊，由 Tk 判定為雙擊
        self.click(c, x, y)
        dlg = hw._text_dialog
        entry = next(w for w in dlg.winfo_children()[0].winfo_children() if isinstance(w, tk.Entry))
        self.assertEqual(entry.get(), "點這裡登入")
        self.key(entry, "Escape")
        self.assertEqual(self.on_disk(), ["點這裡登入"])
        self.click(c, x, y)  # 兩次快速點擊，由 Tk 判定為雙擊
        self.click(c, x, y)
        entry = next(w for w in hw._text_dialog.winfo_children()[0].winfo_children() if isinstance(w, tk.Entry))
        entry.delete(0, "end")
        entry.insert(0, "改成這段")
        self.key(entry, "Return")
        self.assertEqual(self.on_disk(), ["改成這段"])
        self.key(c, "z", state=CTRL)
        self.assertEqual(self.on_disk(), ["點這裡登入"])

    def test_text_dialog_does_not_write_to_another_capture(self) -> None:
        hw, c = self.open(("甲", "乙")), self.c
        self.key(c, "t")
        self.click(c, *self.at(150, 100))
        dlg = hw._text_dialog
        entry = next(w for w in dlg.winfo_children()[0].winfo_children() if isinstance(w, tk.Entry))
        entry.insert(0, "不該出現")
        hw._on_card_click(1)
        self.key(entry, "Return")
        self.assertEqual(self.on_disk(), [])
        hw._on_card_click(0)
        self.assertEqual(self.on_disk(), [])


if __name__ == "__main__":
    unittest.main()
