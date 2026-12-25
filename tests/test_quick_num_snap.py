from __future__ import annotations

from datetime import datetime
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from quick_num_snap.annotator import AnnotationSession
from quick_num_snap.capture_list import pick_readable_snippet
from quick_num_snap.capture_overlay import CaptureOverlay, OcrSaveCoordinator
from quick_num_snap.config import AppConfig
from quick_num_snap.history_window import HistoryWindow
from quick_num_snap.logging_utils import get_logger, setup_logging, shutdown_logging
from quick_num_snap.ocr_engine import WindowsOcrWorker, join_ocr_words, reconstruct_ocr_lines
from quick_num_snap.storage import (
    layers_json_path_for,
    list_recent_captures,
    load_capture_layers,
    raw_image_path_for,
    save_capture_pair,
    save_updated_capture_layers,
    update_capture_text,
)
from quick_num_snap.win32_bridge import (
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    Win32TrayAndHotkeyHost,
    parse_hotkey_spec,
)


class TestSafetyRegression(unittest.TestCase):
    """以真實暫存檔測試晚到的回呼、改名與清理，不讀取使用者的 captures。"""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.image = Image.new("RGB", (120, 80), "red")

    def save(self, name, text="", **options):
        return save_capture_pair(self.image, text, self.folder, custom_stem=name, **options)

    def pending(self, cap):
        coord = OcrSaveCoordinator()
        coord.bind_saved_path_or_flush(cap.txt_path, "", None)
        return coord

    def test_saved_user_text_wins_even_if_cleared(self):
        for name, text in (("A", "已校正"), ("B", "")):
            cap = self.save(name)
            coord = self.pending(cap)
            update_capture_text(cap.txt_path, text)
            self.assertIsNone(coord.on_ocr_completed("晚到"))
            self.assertEqual(cap.txt_path.read_text(encoding="utf-8"), text)

    def test_pending_ocr_tracks_multiple_renames_and_name_reuse(self):
        from quick_num_snap.storage import rename_capture

        cap = self.save("A")
        coord = self.pending(cap)
        moved = rename_capture(rename_capture(cap, "B"), "C")
        other = self.save("A", "不同的圖片")
        self.assertEqual(coord.on_ocr_completed("原圖內容"), moved.txt_path)
        self.assertEqual(moved.txt_path.read_text(encoding="utf-8"), "原圖內容")
        self.assertEqual(other.txt_path.read_text(encoding="utf-8"), "不同的圖片")

    def test_rename_failure_rolls_back_and_keeps_ocr_target(self):
        from quick_num_snap.storage import rename_capture

        cap = self.save("A")
        coord = self.pending(cap)
        original = Path.rename

        def locked(source, dest):
            if source == cap.txt_path:
                raise PermissionError("文字檔被鎖定")
            return original(source, dest)

        with patch.object(Path, "rename", locked), self.assertRaises(PermissionError):
            rename_capture(cap, "B")
        self.assertFalse((self.folder / "B.png").exists())
        self.assertTrue(cap.png_path.is_file())
        self.assertEqual(coord.on_ocr_completed("原圖內容"), cap.txt_path)

    def test_rename_during_ocr_write_keeps_pair_together(self):
        import quick_num_snap.storage as storage
        from concurrent.futures import ThreadPoolExecutor

        cap = self.save("A")
        coord = self.pending(cap)
        entered, resume = threading.Event(), threading.Event()
        original = storage.update_capture_text

        def pause_before_write(path, text):
            entered.set()
            self.assertTrue(resume.wait(5))
            original(path, text)

        with patch.object(storage, "update_capture_text", pause_before_write), ThreadPoolExecutor(2) as pool:
            writer = pool.submit(coord.on_ocr_completed, "辨識完成")
            self.assertTrue(entered.wait(5))
            rename = pool.submit(storage.rename_capture, cap, "B")
            resume.set()
            writer.result(timeout=5)
            moved = rename.result(timeout=5)
        self.assertFalse(cap.txt_path.exists())
        self.assertEqual(moved.txt_path.read_text(encoding="utf-8"), "辨識完成")

    def test_cleanup_preserves_foreign_files_and_cancels_ocr(self):
        foreign = self.folder / "snap_20000101_000000_000.png"
        self.image.save(foreign)
        foreign.with_suffix(".txt").write_text("private")
        (self.folder / "latest.txt").write_text("mine")
        self.image.save(self.folder / "photo.png")
        old = self.save("snap_20200101_000000_000")
        coord = self.pending(old)
        self.save("snap_20210101_000000_000", max_items=1)
        self.assertIsNone(coord.on_ocr_completed("已清理"))
        self.assertFalse(old.png_path.exists() or old.txt_path.exists())
        self.assertTrue(foreign.exists())
        self.assertEqual(foreign.with_suffix(".txt").read_text(), "private")
        self.assertEqual((self.folder / "latest.txt").read_text(), "mine")
        list_recent_captures(self.folder)
        self.assertFalse((self.folder / "photo.txt").exists())

    def test_replaced_photo_not_pruned_and_orphan_layers_not_reused(self):
        from quick_num_snap.storage import rename_capture

        cap = self.save("snap_20200101_000000_000")
        Image.new("RGB", (80, 60), "blue").save(cap.png_path)
        self.save("snap_20210101_000000_000", max_items=1)
        self.assertTrue(cap.png_path.exists())
        self.image.save(raw_image_path_for(self.folder, "舊圖"))
        other = self.save("舊圖")
        self.assertNotEqual(other.stem, "舊圖")
        with self.assertRaises(FileExistsError):
            rename_capture(other, "舊圖")

    def test_legacy_latest_and_history_survive_upgrade(self):
        legacy = self.folder / "snap_20200101_000000_000.png"
        self.image.save(legacy)
        legacy.with_suffix(".txt").write_text("legacy")
        (self.folder / "latest.txt").write_text("legacy")
        self.save("new", "new", max_items=1)
        self.assertEqual((self.folder / "latest.txt").read_text(), "new")
        self.assertEqual(len(list_recent_captures(self.folder)), 2)

    def test_hit_order_matches_render_order(self):
        session = AnnotationSession()
        session.add_badge(50, 50)
        session.add_stroke("highlighter", [(10, 50), (90, 50)])
        self.assertEqual(session.hit_test(50, 50), session.ordered_indices_for_render()[-1])

    def test_missing_release_recovers_and_respects_modifiers(self):
        from quick_num_snap import win32_bridge as bridge

        state = bridge._PrintScreenState()
        with patch.object(bridge, "user32") as api:
            api.GetAsyncKeyState.return_value = 0
            api.PostMessageW.return_value = 1
            self.assertTrue(state.handle(1, bridge.WM_KEYDOWN, 1))
            self.assertTrue(state.handle(1, bridge.WM_KEYDOWN, 200))
            self.assertEqual(api.PostMessageW.call_count, 1)
            self.assertTrue(state.handle(1, bridge.WM_KEYDOWN, 2000))
            self.assertEqual(api.PostMessageW.call_count, 2)
            self.assertTrue(state.handle(1, 0x101, 2010))
            for modifier in bridge.VK_MODIFIERS:
                api.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key == modifier else 0
                self.assertFalse(state.handle(1, bridge.WM_KEYDOWN, 3000))
                self.assertFalse(state.handle(1, 0x101, 3010))

    def test_blocked_ipc_and_old_editor_never_report_success(self):
        from quick_num_snap import win32_bridge as bridge

        with patch.object(bridge, "user32") as api, patch.object(bridge, "_resident_has_editor", return_value=True):
            api.FindWindowW.return_value = 1
            api.PostMessageW.return_value = 0
            self.assertFalse(bridge.signal_existing_instance_capture())
            self.assertFalse(bridge.signal_existing_instance_history())
            api.PostMessageW.reset_mock()
            api.SendMessageTimeoutW.return_value = 1
            with self.assertRaises(RuntimeError):
                bridge.replace_older_instance()
            api.PostMessageW.assert_not_called()

    def test_existing_mutex_does_not_start_second_tray(self):
        from quick_num_snap import __main__ as app
        from unittest.mock import Mock

        existing, guard = Mock(already_running=True), Mock(already_running=False)
        with (patch.object(app, "SingleInstanceMutex", side_effect=[existing, guard]),
              patch.object(app, "setup_logging"), patch.object(app, "enable_per_monitor_dpi_awareness"),
              patch.object(app, "load_config", return_value=AppConfig()),
              patch.object(app, "replace_older_instance", return_value=False),
              patch.object(app, "signal_existing_instance_capture", side_effect=[False, True]),
              patch.object(app, "QuickNumSnapApp") as launch):
            self.assertEqual(app.main([]), 0)
            launch.assert_not_called()
            existing.close.assert_called_once()
            guard.close.assert_called_once()

    def test_once_waits_for_pending_ocr_before_shutdown(self):
        from quick_num_snap import __main__ as app
        from quick_num_snap.capture_overlay import CaptureResult
        from unittest.mock import Mock

        config = AppConfig(ocr_enabled=False, open_editor_after_capture=False)
        root = Mock()
        with patch.object(app.tk, "Tk", return_value=root), patch.object(app, "CaptureOverlay") as overlay:
            instance = app.QuickNumSnapApp(config, mode="once")
            self.addCleanup(instance._cleanup)
            instance._start_capture_once()
            saved = self.save("A")
            done = threading.Event()
            overlay.call_args.kwargs["on_complete"](CaptureResult(saved, True, 0, done))
            root.after_idle.call_args.args[0]()
            root.destroy.assert_not_called()
            update_capture_text(saved.txt_path, "辨識完成")
            done.set()
            root.after.call_args.args[1]()
            root.destroy.assert_called_once()
            self.assertEqual(saved.txt_path.read_text(encoding="utf-8"), "辨識完成")

    def test_ocr_queue_timeout_does_not_write_screenshot(self):
        worker = WindowsOcrWorker()
        self.addCleanup(worker.close)
        with worker._req_lock, patch("quick_num_snap.ocr_engine.tempfile.NamedTemporaryFile") as create:
            self.assertFalse(worker.recognize_image(self.image, timeout_sec=0.2).ok)
            create.assert_not_called()


class TestVersion(unittest.TestCase):
    def test_version_numbers_match(self) -> None:
        """合併到 main 時依 pyproject.toml 的版號發佈、升級時依 __version__ 判斷新舊，兩者不可脫節。"""
        from quick_num_snap import __version__

        pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'\nversion = "{__version__}"\n', pyproject)


class TestAnnotatorAndLayers(unittest.TestCase):
    def test_badge_numbering_gap_fill_and_nudge(self) -> None:
        session = AnnotationSession(default_scale=1.0)
        b1 = session.add_badge(50, 50)
        b2 = session.add_badge(100, 50)
        b3 = session.add_badge(150, 50)
        self.assertEqual([b1.text, b2.text, b3.text], ["1", "2", "3"])

        hit = session.hit_test(100, 50)
        self.assertEqual(hit, 1)
        session.remove_at(hit)
        self.assertEqual(session.next_badge_number(), 2)

        b2_new = session.add_badge(105, 55)
        self.assertEqual(b2_new.text, "2")
        self.assertEqual(session.next_badge_number(), 4)

        # 方向鍵微調邊界與位移驗證
        self.assertTrue(session.nudge_at(0, -10.0, 5.0, 300.0, 200.0))
        self.assertEqual((session.items[0].x, session.items[0].y), (40.0, 55.0))

    def test_multi_digit_label_and_render(self) -> None:
        session = AnnotationSession(default_scale=1.2)
        session.add_badge(40, 40)
        lbl = session.add_number_label("12,500", 160, 80)
        self.assertIsNotNone(lbl)
        base = Image.new("RGB", (260, 140), (30, 34, 45))
        rendered = session.render_onto_image(base)
        self.assertEqual(rendered.size, (260, 140))
        self.assertNotEqual(rendered.getpixel((40, 40)), (30, 34, 45))
        self.assertNotEqual(rendered.getpixel((160, 80)), (30, 34, 45))

    def test_pen_and_highlighter_strokes_hollow_hit_uniform_alpha_and_move(self) -> None:
        session = AnnotationSession(default_scale=1.0)
        # 畫一個中空紅框 (40,40)-(160,160)
        pen_box = [(40.0, 40.0), (160.0, 40.0), (160.0, 160.0), (40.0, 160.0), (40.0, 40.0)]
        pen_item = session.add_stroke("pen", pen_box)
        self.assertIsNotNone(pen_item)

        # 點在紅框線上應命中；點在中空框正中央 (100, 100) 不應誤命中（方便在紅圈內繼續蓋序號章）
        self.assertEqual(session.hit_test(100.0, 40.0), 0)
        self.assertIsNone(session.hit_test(100.0, 100.0))

        # 畫一條來回折返的螢光筆，驗證半透明不遮字且折返處不會疊色變深
        hl_pts = [(30.0, 100.0), (200.0, 100.0), (90.0, 100.0)]
        hl_item = session.add_stroke("highlighter", hl_pts)
        self.assertIsNotNone(hl_item)

        # Z-order：螢光筆雖較晚畫，渲染順序仍應排在紅筆底層
        self.assertEqual(session.ordered_indices_for_render(), [1, 0])

        base = Image.new("RGB", (240, 200), (255, 255, 255))
        # 在螢光筆路徑下方放一塊純黑文字像素，確認渲染後不是純黃也不是純白（文字仍清晰可見）
        for bx in range(70, 80):
            for by in range(96, 104):
                base.putpixel((bx, by), (0, 0, 0))

        rendered = session.render_onto_image(base)
        hl_on_white_single = rendered.getpixel((180, 100))  # 未折返區段
        hl_on_white_overlap = rendered.getpixel((120, 100))  # 折返重疊區段
        hl_on_black_text = rendered.getpixel((75, 100))

        # 折返重疊區與單次區顏色一致（無疊色黑塊），且白底變亮黃、黑字仍深色可讀
        self.assertEqual(hl_on_white_single, hl_on_white_overlap)
        self.assertEqual(hl_on_white_single[0], 255)
        self.assertLess(hl_on_white_single[2], 200)
        self.assertLess(hl_on_black_text[0], 140)

        # 平移筆畫並序列化讀回驗證
        session.nudge_at(0, 15.0, 10.0, 240.0, 200.0)
        self.assertEqual(session.hit_test(115.0, 50.0), 0)
        reloaded = AnnotationSession()
        reloaded.load_list(session.to_list())
        self.assertEqual(len(reloaded.items), 2)
        self.assertEqual(reloaded.items[0].kind, "pen")
        self.assertEqual(reloaded.items[1].kind, "highlighter")
        self.assertEqual(reloaded.hit_test(115.0, 50.0), 0)

    def test_readable_snippet_skips_gibberish(self) -> None:
        raw = "ZUZb/| d/ö —C¯t¯\n↑\n訂單編號 ORD-2026-8891"
        self.assertEqual(pick_readable_snippet(raw), "訂單編號 ORD-2026-8891")


class TestPenToolsInteraction(unittest.TestCase):
    """以真實滑鼠／鍵盤事件走完整流程：選工具 → 拖曳 → 存檔，確認紅筆與螢光筆真的畫得出來。"""

    @staticmethod
    def _drag(canvas: tk.Canvas, start: tuple[int, int], end: tuple[int, int], shift: bool = False) -> None:
        state = 0x0100 | (0x0001 if shift else 0)
        canvas.event_generate("<ButtonPress-1>", x=start[0], y=start[1])
        for i in range(1, 11):
            x = start[0] + (end[0] - start[0]) * i // 10
            y = start[1] + (end[1] - start[1]) * i // 10
            canvas.event_generate("<B1-Motion>", x=x, y=y, state=state)
        canvas.event_generate("<ButtonRelease-1>", x=end[0], y=end[1], state=state)
        canvas.update()

    def test_overlay_buttons_draw_and_save_strokes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(temp_dir=str(tmp), ocr_enabled=False)
            root = tk.Tk()
            root.withdraw()
            worker = WindowsOcrWorker()
            results: list = []
            fake_screen = Image.new("RGB", (900, 700), (255, 255, 255))
            try:
                with patch("quick_num_snap.capture_overlay.grab_virtual_screen", return_value=(fake_screen, (0, 0, 900, 700))):
                    overlay = CaptureOverlay(root=root, config=cfg, ocr_worker=worker, on_complete=results.append)
                overlay.top.update()
                self._drag(overlay.canvas, (50, 50), (650, 350))
                self.assertEqual(overlay.phase, "annotating")

                overlay._tool_btns["pen"].invoke()
                self._drag(overlay.canvas, (100, 100), (400, 130))
                overlay._tool_btns["highlighter"].invoke()
                self._drag(overlay.canvas, (100, 200), (400, 220), shift=True)

                self.assertEqual([it.kind for it in overlay.session.items], ["pen", "highlighter"])
                pts = overlay.session.items[1].points or []
                self.assertEqual(pts[0][1], pts[-1][1])  # Shift 拉出水平直線

                with patch("quick_num_snap.capture_overlay.copy_image_to_clipboard", return_value=True):
                    overlay._finish_and_save()
                self.assertEqual(len(results), 1)
                with Image.open(results[0].saved.png_path) as saved:
                    red = saved.convert("RGB").getpixel((200, 65))
                    yellow = saved.convert("RGB").getpixel((200, 150))
                self.assertGreater(red[0], red[1] + 100)
                self.assertGreater(yellow[0], yellow[2] + 50)
                _, reloaded = load_capture_layers(results[0].saved)
                self.assertEqual([it.kind for it in reloaded.items], ["pen", "highlighter"])
            finally:
                worker.close()
                root.destroy()

    def test_editor_buttons_draw_and_persist_strokes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            save_capture_pair(image=Image.new("RGB", (500, 300), (255, 255, 255)), text="", temp_dir=Path(tmp))
            root = tk.Tk()
            root.withdraw()
            try:
                with patch("quick_num_snap.history_window.copy_image_to_clipboard", return_value=True):
                    hw = HistoryWindow(root=root, config=AppConfig(temp_dir=str(tmp)))
                    hw.win.update()
                    canvas = hw.editor_canvas
                    cx, cy = canvas.winfo_width() // 2, canvas.winfo_height() // 2
                    for mode in ("pen", "highlighter"):
                        hw._tool_btns[mode].invoke()
                        self._drag(canvas, (cx - 50, cy), (cx + 50, cy + 10))
                    hw._saver.wait()
                    _, reloaded = load_capture_layers(hw.captures[0])
                    self.assertEqual([it.kind for it in reloaded.items], ["pen", "highlighter"])
                    hw.win.destroy()
            finally:
                root.destroy()


class TestStorageAndRaceFixes(unittest.TestCase):
    def test_unannotated_capture_skips_duplicate_raw_png_until_edited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            base_img = Image.new("RGB", (160, 100), (20, 40, 60))

            # 0 個標號時不應寫入多餘的 .raw.png 與 .layers.json
            cap = save_capture_pair(image=base_img, text="測試文字", temp_dir=temp_dir, layers=[])
            self.assertTrue(cap.png_path.exists())
            self.assertTrue(cap.txt_path.exists())
            self.assertFalse(raw_image_path_for(temp_dir, cap.stem).exists())
            self.assertFalse(layers_json_path_for(temp_dir, cap.stem).exists())

            # 進入編輯模式加上標號並移動後，才建立 .raw.png 與 .layers.json 並可完整讀回
            loaded_base, session = load_capture_layers(cap)
            session.add_badge(30, 35)
            session.add_number_label("8080", 95, 60)
            session.nudge_at(0, 12.0, 0.0, 160, 100)
            save_updated_capture_layers(cap, loaded_base, session)

            self.assertTrue(raw_image_path_for(temp_dir, cap.stem).exists())
            self.assertTrue(layers_json_path_for(temp_dir, cap.stem).exists())

            _, reloaded = load_capture_layers(cap)
            self.assertEqual(len(reloaded.items), 2)
            self.assertEqual(reloaded.items[0].x, 42.0)
            self.assertEqual(reloaded.items[1].text, "8080")

            # 清空標號後自動回收多餘的底圖與 JSON
            reloaded.clear_all()
            save_updated_capture_layers(cap, loaded_base, reloaded)
            self.assertFalse(raw_image_path_for(temp_dir, cap.stem).exists())
            self.assertFalse(layers_json_path_for(temp_dir, cap.stem).exists())

    def test_latest_txt_strictly_tracks_newest_capture_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            img = Image.new("RGB", (100, 60), (10, 20, 30))

            cap_old = save_capture_pair(
                image=img,
                text="第一張舊圖文字",
                temp_dir=temp_dir,
                now=datetime(2026, 12, 8, 0, 10, 0),
            )
            cap_new = save_capture_pair(
                image=img,
                text="第二張最新圖文字",
                temp_dir=temp_dir,
                now=datetime(2026, 12, 8, 0, 20, 0),
            )
            self.assertEqual((temp_dir / "latest.txt").read_text(encoding="utf-8"), "第二張最新圖文字")

            # 修改舊圖文字或舊圖延遲完成 OCR，絕不能覆寫 latest.txt
            update_capture_text(cap_old.txt_path, "舊圖事後修改文字")
            self.assertEqual(cap_old.txt_path.read_text(encoding="utf-8"), "舊圖事後修改文字")
            self.assertEqual((temp_dir / "latest.txt").read_text(encoding="utf-8"), "第二張最新圖文字")

            # 修改最新圖文字時，latest.txt 應同步更新
            update_capture_text(cap_new.txt_path, "最新圖更新後文字")
            self.assertEqual((temp_dir / "latest.txt").read_text(encoding="utf-8"), "最新圖更新後文字")

    def test_ocr_save_race_during_image_write_never_drops_text(self) -> None:
        """重現並驗證審查報告第 1 項高風險競態：寫圖片期間 OCR 完成，文字絕不漏存。"""
        with tempfile.TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            img = Image.new("RGB", (120, 80), (15, 25, 35))

            # 情境 A：儲存先 snapshot 空字串 -> 寫圖期間 OCR 完成 -> bind_saved_path_or_flush 立即補寫
            coord_a = OcrSaveCoordinator(ocr_enabled=True)
            initial_a = coord_a.snapshot_for_save("")
            self.assertEqual(initial_a, "")
            saved_a = save_capture_pair(image=img, text=initial_a, temp_dir=temp_dir, now=datetime(2026, 12, 8, 1, 0, 0))

            # 模擬在 bind_saved_path_or_flush 之前 OCR 執行緒剛好完成
            late_path_a = coord_a.on_ocr_completed("寫圖期間完成的競態文字 12345")
            self.assertIsNone(late_path_a)

            flushed_a, final_a = coord_a.bind_saved_path_or_flush(saved_a.txt_path, saved_a.text, None)
            self.assertTrue(flushed_a)
            self.assertEqual(final_a, "寫圖期間完成的競態文字 12345")
            self.assertEqual(saved_a.txt_path.read_text(encoding="utf-8"), "寫圖期間完成的競態文字 12345")

            # 情境 B：儲存已完成並 bind -> 稍後 OCR 才完成 -> 由 OCR 執行緒立即補寫
            coord_b = OcrSaveCoordinator(ocr_enabled=True)
            initial_b = coord_b.snapshot_for_save("")
            saved_b = save_capture_pair(image=img, text=initial_b, temp_dir=temp_dir, now=datetime(2026, 12, 8, 1, 1, 0))
            flushed_b, _ = coord_b.bind_saved_path_or_flush(saved_b.txt_path, saved_b.text, None)
            self.assertFalse(flushed_b)

            late_path_b = coord_b.on_ocr_completed("儲存後才完成的非同步文字 67890")
            self.assertEqual(late_path_b, saved_b.txt_path)
            self.assertEqual(saved_b.txt_path.read_text(encoding="utf-8"), "儲存後才完成的非同步文字 67890")
            self.assertEqual((temp_dir / "latest.txt").read_text(encoding="utf-8"), "儲存後才完成的非同步文字 67890")


class TestRenameAndZoom(unittest.TestCase):
    def test_rename_moves_png_txt_and_layers_together(self) -> None:
        from quick_num_snap.storage import rename_capture, sanitize_capture_stem

        self.assertEqual(sanitize_capture_stem("  報價單:v2.png "), "報價單_v2")
        with self.assertRaises(ValueError):
            sanitize_capture_stem("   ")

        with tempfile.TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            img = Image.new("RGB", (120, 80), (40, 40, 40))
            cap = save_capture_pair(
                image=img,
                text="改名測試",
                temp_dir=temp_dir,
                layers=[{"kind": "badge", "text": "1", "x": 20, "y": 20, "scale": 1.0, "badge_num": 1}],
            )
            other = save_capture_pair(image=img, text="另一張", temp_dir=temp_dir, custom_stem="已存在")
            self.assertEqual(other.stem, "已存在")

            renamed = rename_capture(cap, "訂單畫面")
            self.assertEqual(renamed.stem, "訂單畫面")
            self.assertTrue(renamed.png_path.exists())
            self.assertEqual(renamed.txt_path.read_text(encoding="utf-8"), "改名測試")
            self.assertTrue(raw_image_path_for(temp_dir, "訂單畫面").exists())
            self.assertTrue(layers_json_path_for(temp_dir, "訂單畫面").exists())
            self.assertFalse(cap.png_path.exists())
            self.assertFalse(raw_image_path_for(temp_dir, cap.stem).exists())

            # 改名後仍出現在清單，且圖層可讀回
            stems = [c.stem for c in list_recent_captures(temp_dir)]
            self.assertIn("訂單畫面", stems)
            _, sess = load_capture_layers(renamed)
            self.assertEqual(len(sess.items), 1)

            # 撞名時拒絕覆蓋
            with self.assertRaises(FileExistsError):
                rename_capture(renamed, "已存在")

    def test_editor_wheel_zoom_keeps_cursor_anchor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Image.new("RGB", (400, 300), (60, 60, 60))
            save_capture_pair(image=img, text="", temp_dir=Path(tmp))
            root = tk.Tk()
            root.withdraw()
            try:
                hw = HistoryWindow(root=root, config=AppConfig(temp_dir=str(tmp)))
                hw.win.update()
                anchor = (hw.editor_canvas.winfo_width() // 2 + 30, hw.editor_canvas.winfo_height() // 2 + 20)
                before_img_pt = hw._canvas_to_image_coords(*anchor)
                before_scale = hw._disp_scale

                hw._step_zoom(1, anchor_canvas=anchor)
                self.assertGreater(hw._disp_scale, before_scale)
                after_img_pt = hw._canvas_to_image_coords(*anchor)
                self.assertAlmostEqual(before_img_pt[0], after_img_pt[0], delta=0.6)
                self.assertAlmostEqual(before_img_pt[1], after_img_pt[1], delta=0.6)

                hw._reset_zoom_fit()
                self.assertIsNone(hw._zoom_override)
                self.assertEqual((hw._pan_x, hw._pan_y), (0.0, 0.0))
                hw.win.destroy()
            finally:
                root.destroy()


class TestOcrTimeoutAndEngine(unittest.TestCase):
    def test_hung_ocr_worker_times_out_and_close_never_deadlocks(self) -> None:
        """驗證審查報告第 2 項高風險問題：子程序卡死時有逾時與 stderr 收集，且 close() 可瞬間強制終止不死鎖。"""
        hung_script = (
            "import sys, time; "
            "sys.stdout.write('{\"status\":\"ready\"}\\n'); sys.stdout.flush(); "
            "sys.stderr.write('simulated_winrt_hang\\n'); sys.stderr.flush(); "
            "sys.stdin.readline(); "
            "time.sleep(60)"
        )
        worker = WindowsOcrWorker(
            request_timeout_sec=0.35,
            startup_timeout_sec=3.0,
            worker_cmd_override=[sys.executable, "-u", "-c", hung_script],
        )
        img = Image.new("RGB", (80, 40), (0, 0, 0))

        # 1. 單次請求逾時驗證
        t0 = time.perf_counter()
        res = worker.recognize_image(img, timeout_sec=0.35)
        elapsed = time.perf_counter() - t0
        self.assertFalse(res.ok)
        self.assertLess(elapsed, 2.5)
        self.assertIn("逾時", res.error)
        self.assertIn("simulated_winrt_hang", res.error)

        # 2. 請求阻塞期間呼叫 close() 必須瞬間解鎖，絕不卡住
        done_evt = threading.Event()

        def _long_req() -> None:
            worker.recognize_image(img, timeout_sec=30.0)
            done_evt.set()

        th = threading.Thread(target=_long_req, daemon=True)
        th.start()
        time.sleep(0.25)  # 確保執行緒已進入等待子程序 stdout 階段

        t_close = time.perf_counter()
        worker.close()
        close_elapsed = time.perf_counter() - t_close
        self.assertLess(close_elapsed, 1.2)
        self.assertTrue(done_evt.wait(timeout=1.5))

    def test_join_ocr_words_and_live_windows_ocr(self) -> None:
        words = [
            {"t": "訂", "x": 10, "y": 10, "w": 20, "h": 22},
            {"t": "單", "x": 31, "y": 10, "w": 20, "h": 22},
            {"t": ":", "x": 52, "y": 10, "w": 6, "h": 22},
            {"t": "ORD", "x": 66, "y": 10, "w": 42, "h": 22},
            {"t": "一", "x": 109, "y": 10, "w": 12, "h": 22},
            {"t": "2026", "x": 122, "y": 10, "w": 45, "h": 22},
        ]
        self.assertEqual(join_ocr_words(words), "訂單: ORD-2026")

        num_words = [
            {"t": "12", "x": 10, "y": 10, "w": 22, "h": 22},
            {"t": ",", "x": 33, "y": 10, "w": 5, "h": 22},
            {"t": "500", "x": 39, "y": 10, "w": 32, "h": 22},
        ]
        self.assertEqual(reconstruct_ocr_lines([num_words]), "12,500")

        worker = WindowsOcrWorker(upscale_min_height=720)
        try:
            img = Image.new("RGB", (500, 130), (20, 24, 33))
            draw = ImageDraw.Draw(img)
            font = ImageFont.truetype(r"C:\Windows\Fonts\msjh.ttc", 24)
            draw.text((20, 20), "測試文字辨識 Port 8080", fill=(245, 248, 255), font=font)
            draw.text((20, 72), "應付金額 12500 元", fill=(255, 220, 120), font=font)
            res = worker.recognize_image(img)
            self.assertTrue(res.ok, msg=res.error)
            self.assertIn("8080", res.text)
            self.assertIn("12500", res.text)
        finally:
            worker.close()


class TestClipboardErrorReportingAndLogging(unittest.TestCase):
    def test_history_window_reports_clipboard_failure_honestly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            img = Image.new("RGB", (100, 80), (50, 60, 70))
            save_capture_pair(image=img, text="測試剪貼簿失敗回報", temp_dir=temp_dir)

            cfg = AppConfig(temp_dir=str(temp_dir))
            root = tk.Tk()
            root.withdraw()
            try:
                hw = HistoryWindow(root=root, config=cfg)
                with patch("quick_num_snap.history_window.copy_image_to_clipboard", return_value=False):
                    ok_img = hw._copy_selected_image()
                    self.assertFalse(ok_img)
                    self.assertIn("失敗", hw._status_var.get())

                with patch("quick_num_snap.history_window.copy_text_to_clipboard", return_value=False):
                    ok_txt = hw._copy_selected_text()
                    self.assertFalse(ok_txt)
                    self.assertIn("失敗", hw._status_var.get())
                hw.win.destroy()
            finally:
                root.destroy()

    def test_overlay_stays_open_when_enter_clipboard_copy_fails(self) -> None:
        """驗證圖片建議第 1 項：按 Enter 時若剪貼簿寫入失敗，必須留在編輯畫面並保留標號提示重試。"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(temp_dir=str(tmp), ocr_enabled=False)
            root = tk.Tk()
            root.withdraw()
            worker = WindowsOcrWorker()
            fake_screen = Image.new("RGB", (400, 300), (20, 30, 40))
            try:
                with patch("quick_num_snap.capture_overlay.grab_virtual_screen", return_value=(fake_screen, (0, 0, 400, 300))):
                    overlay = CaptureOverlay(root=root, config=cfg, ocr_worker=worker)
                    overlay._enter_annotation_phase(20, 20, 220, 180)
                    overlay.session.add_badge(40, 40)

                    with patch("quick_num_snap.capture_overlay.copy_image_to_clipboard", return_value=False):
                        overlay._finish_and_save()
                        # 視窗不能關閉，且標號依然保留，也不應誤寫暫存檔後關窗
                        self.assertFalse(overlay._closed)
                        self.assertEqual(len(overlay.session.items), 1)
                        self.assertIn("重試", overlay._status_var.get())

                    overlay._close_window()
            finally:
                worker.close()
                root.destroy()

    def test_logging_writes_to_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            shutdown_logging()
            log_path = setup_logging(Path(tmp))
            try:
                get_logger("test").warning("unit_test_log_entry_123")
                for h in get_logger().handlers:
                    h.flush()
                self.assertTrue(log_path.exists())
                self.assertIn("unit_test_log_entry_123", log_path.read_text(encoding="utf-8"))
            finally:
                shutdown_logging()

    def test_win32_hotkey_and_tray_lifecycle(self) -> None:
        self.assertEqual(parse_hotkey_spec("Ctrl+Shift+S"), (MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, ord("S")))
        q: queue.Queue[str] = queue.Queue()
        host = Win32TrayAndHotkeyHost(command_queue=q, use_print_screen=True, backup_hotkey="")
        host.start()
        try:
            self.assertIn(host.prtsc_mode, ("hotkey", "ll_hook"))
        finally:
            host.stop()

    def test_tray_double_click_opens_editor_without_capturing(self) -> None:
        """Windows 雙擊的實際訊息順序是 DOWN, UP, DBLCLK, UP；不可因第一個 UP 就先觸發擷圖。"""
        import ctypes

        from quick_num_snap.win32_bridge import WM_LBUTTONDBLCLK, WM_LBUTTONUP, WM_TRAYICON

        def _drain(q: queue.Queue[str]) -> list[str]:
            out = []
            while not q.empty():
                out.append(q.get_nowait())
            return out

        q: queue.Queue[str] = queue.Queue()
        host = Win32TrayAndHotkeyHost(command_queue=q, use_print_screen=False, backup_hotkey="")
        host.start()
        post = ctypes.windll.user32.PostMessageW
        wait_sec = ctypes.windll.user32.GetDoubleClickTime() / 1000 + 0.4
        try:
            for code in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                post(host._hwnd, WM_TRAYICON, 1, code)
                time.sleep(0.08)
            time.sleep(wait_sec)
            self.assertEqual(_drain(q), ["history"])

            post(host._hwnd, WM_TRAYICON, 1, WM_LBUTTONUP)
            time.sleep(wait_sec)
            self.assertEqual(_drain(q), ["capture"])
        finally:
            host.stop()

    def test_real_print_screen_key_captures_exactly_once(self) -> None:
        """Windows 11 會用 PrintScreen 開剪取工具；必須由本程式收到，且熱鍵與 Hook 不可重複觸發。"""
        import ctypes

        keybd_event = ctypes.windll.user32.keybd_event
        q: queue.Queue[str] = queue.Queue()
        host = Win32TrayAndHotkeyHost(command_queue=q, use_print_screen=True, backup_hotkey="")
        host.start()
        try:
            self.assertEqual(host.prtsc_mode, "ll_hook")
            for expected in (1, 2):
                keybd_event(0x2C, 0, 0, 0)
                time.sleep(0.05)
                keybd_event(0x2C, 0, 0x0002, 0)
                time.sleep(0.6)
                self.assertEqual(q.qsize(), expected)
        finally:
            host.stop()

    def test_only_newer_version_replaces_resident_instance(self) -> None:
        import ctypes

        from quick_num_snap.win32_bridge import APP_VERSION_CODE, replace_older_instance

        if ctypes.windll.user32.FindWindowW("QuickNumSnapTrayWndClass", "QuickNumSnap_TrayHost_v1"):
            self.skipTest("本機正有 Quick Num Snap 常駐，避免把它關掉")
        self.assertFalse(replace_older_instance())  # 沒有常駐程式

        q: queue.Queue[str] = queue.Queue()
        host = Win32TrayAndHotkeyHost(command_queue=q, use_print_screen=False, backup_hotkey="")
        host.start()
        try:
            for version in (APP_VERSION_CODE, APP_VERSION_CODE - 1):  # 同版或較舊：不可把常駐中的關掉
                self.assertFalse(replace_older_instance(my_version=version))
            self.assertTrue(q.empty())

            seen: list[str] = []
            # 代替主程式：收到 exit 就結束常駐
            app = threading.Thread(target=lambda: (seen.append(q.get(timeout=5)), host.stop()))
            app.start()
            self.assertTrue(replace_older_instance(my_version=APP_VERSION_CODE + 1))
            app.join(timeout=5)
            self.assertEqual(seen, ["exit"])
        finally:
            host.stop()


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None) -> unittest.TestSuite:
    # 共用編輯邏輯的純 Python 測試放在 test_editing.py，可在非 Windows 平台單獨執行；
    # 這裡一併載入，既有的測試指令與 GitHub Actions 不必修改就會執行。
    try:
        from tests import test_editing
    except ImportError:  # 直接執行 python tests/test_quick_num_snap.py
        import test_editing
    tests.addTests(loader.loadTestsFromModule(test_editing))
    return tests


if __name__ == "__main__":
    unittest.main()
