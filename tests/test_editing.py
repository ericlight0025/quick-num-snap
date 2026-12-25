"""共用標註操作（editing.AnnotationEditor）的純 Python 測試，不需要 Tk 或 Windows，可在任何平台執行。"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import signal
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image

try:
    import resource  # 只有 Linux／macOS 有，用來模擬寫到一半磁碟就滿了
except ImportError:
    resource = None

from quick_num_snap.annotator import AnnotationSession
from quick_num_snap.editing import EXTRA_TOOL_KEYS, UNDO_LIMIT, AnnotationEditor, bracket_steps, typed_char
from quick_num_snap import storage
from quick_num_snap.storage import (
    layers_json_path_for,
    list_recent_captures,
    load_capture_layers,
    rename_capture,
    save_capture_pair,
    save_updated_capture_layers,
)

SHIFT, CTRL = 0x0001, 0x0004


def new_editor(w: float = 600, h: float = 300) -> AnnotationEditor:
    return AnnotationEditor(AnnotationSession(), w, h)


def positions(ed: AnnotationEditor) -> list[tuple[float, float]]:
    return [(round(i.x, 2), round(i.y, 2)) for i in ed.session.items]


class TestDragAndUndoHistory(unittest.TestCase):
    def test_tiny_steps_still_count_as_one_move(self) -> None:
        """Bug 1：500% 時滑鼠每移動 1 像素只有 0.2 圖片像素，累積後仍是一次修改。"""
        ed = new_editor()
        ed.press(100, 100)
        rev = ed.revision
        ed.press(100, 100)
        for i in range(1, 21):
            ed.drag_to(100 + i * 0.2, 100)
        ed.release()
        self.assertEqual(positions(ed), [(104.0, 100.0)])
        self.assertEqual((ed.revision, ed.last_change, ed.undo_count), (rev + 1, "move", 2))
        ed.undo()
        self.assertEqual(positions(ed), [(100.0, 100.0)])

    def test_click_without_move_keeps_full_history(self) -> None:
        """Bug 2：紀錄已滿時單純點選不可擠掉最舊一筆。"""
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        for _ in range(UNDO_LIMIT - 1):
            ed.handle_key("Right", "", 0, (0, 0), (0, 0), (0, 0))
        self.assertEqual(ed.undo_count, UNDO_LIMIT)
        rev = ed.revision
        ed.press(149, 100)
        ed.release()
        self.assertEqual((ed.undo_count, ed.revision), (UNDO_LIMIT, rev))
        for _ in range(UNDO_LIMIT):
            ed.undo()
        self.assertEqual(ed.session.items, [])

    def test_drag_back_to_origin_is_not_an_edit(self) -> None:
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        rev = ed.revision
        ed.press(100, 100)
        for x in (110, 130, 115, 100):
            ed.drag_to(x, 100)
        ed.release()
        self.assertEqual((ed.revision, ed.undo_count), (rev, 1))

    def test_more_than_limit_edits_keep_latest_fifty(self) -> None:
        ed = new_editor()
        ed.press(10, 10)
        ed.release()
        for _ in range(60):
            ed.handle_key("Right", "", 0, (0, 0), (0, 0), (0, 0))
        self.assertEqual(ed.undo_count, UNDO_LIMIT)
        for _ in range(UNDO_LIMIT + 5):
            ed.undo()
        # 61 筆修改只留最後 50 筆：最多回到第 11 筆修改之後（往右 10 像素）
        self.assertEqual(positions(ed), [(20.0, 10.0)])
        self.assertEqual(ed.undo_count, 0)

    def test_snapshots_do_not_share_mutable_objects(self) -> None:
        ed = new_editor()
        ed.tool = "pen"
        ed.press(10, 10)
        for x in range(12, 60, 4):
            ed.drag_to(x, 10)
        ed.release()
        ed.tool = "badge"
        ed.press(200, 200)
        ed.release()
        stroke = ed.session.items[0]
        original = list(stroke.points or [])
        stroke.move_by(30, 30)  # 直接改動目前圖層，不可影響已存的快照
        stroke.points.append((1.0, 1.0))
        ed.undo()
        self.assertEqual(ed.session.items[0].points, original)

    def test_limit_scale_and_clamped_nudge_do_not_consume_history(self) -> None:
        ed = new_editor()
        ed.press(0, 0)
        ed.release()
        for _ in range(40):
            ed.resize(0, 1)
        count = ed.undo_count
        ed.resize(0, 1)  # 已到上限
        ed.handle_key("Left", "", 0, (0, 0), (0, 0), (0, 0))  # 已在左邊界
        self.assertEqual(ed.undo_count, count)

    def test_default_scale_change_is_not_an_edit(self) -> None:
        ed = new_editor()
        rev = ed.revision
        ed.handle_key("bracketright", "", 0, (5, 5), (0, 0), (0, 0))
        self.assertEqual((ed.revision, ed.undo_count), (rev, 0))
        self.assertGreater(ed.session.current_scale, 1.0)


class TestGestureInterruptions(unittest.TestCase):
    def test_switch_tool_while_dragging_commits_move_once(self) -> None:
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        ed.press(100, 100)
        ed.drag_to(150, 120)
        ed.set_tool("pen")
        self.assertIsNone(ed.drag)
        self.assertEqual((ed.undo_count, ed.last_change), (2, "move"))
        ed.drag_to(300, 300)  # 之後的移動不再拖動圖層
        ed.release()
        self.assertEqual(positions(ed), [(150.0, 120.0)])

    def test_switch_tool_while_drawing_discards_stroke(self) -> None:
        ed = new_editor()
        ed.set_tool("pen")
        ed.press(10, 10)
        ed.drag_to(80, 10)
        ed.set_tool("badge")
        ed.release()
        self.assertEqual((ed.session.items, ed.undo_count), ([], 0))

    def test_delete_while_dragging_ends_drag_first(self) -> None:
        ed = new_editor()
        for x in (100, 200):
            ed.press(x, 100)
            ed.release()
        ed.press(100, 100)
        ed.drag_to(120, 100)
        ed.handle_key("Delete", "", 0, (0, 0), (0, 0), (0, 0))
        ed.drag_to(400, 200)  # 舊版會改拖到另一個圖層
        ed.release()
        self.assertEqual(positions(ed), [(200.0, 100.0)])
        ed.undo()
        ed.undo()
        self.assertEqual(positions(ed), [(100.0, 100.0), (200.0, 100.0)])

    def test_missed_release_is_settled_by_next_press(self) -> None:
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        ed.press(100, 100)
        ed.drag_to(130, 100)  # 在視窗外放開，沒有收到 ButtonRelease
        ed.press(400, 200)
        self.assertEqual(positions(ed), [(130.0, 100.0), (400.0, 200.0)])
        self.assertEqual(ed.undo_count, 3)

    def test_drag_is_clamped_to_image(self) -> None:
        ed = new_editor(200, 100)
        ed.press(50, 50)
        ed.release()
        ed.press(50, 50)
        ed.drag_to(-500, 900)
        ed.release()
        self.assertEqual(positions(ed), [(0.0, 100.0)])

    def test_shift_draws_straight_line(self) -> None:
        ed = new_editor()
        ed.set_tool("highlighter")
        ed.press(10, 50)
        ed.drag_to(60, 54, shift=True)
        ed.drag_to(120, 58, shift=True)
        ed.release()
        pts = ed.session.items[0].points or []
        self.assertEqual((pts[0], pts[-1]), ((10.0, 50.0), (120.0, 50.0)))
        self.assertEqual(ed.last_change, "highlighter")

    def test_undo_in_each_state(self) -> None:
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        # 筆畫中：只取消筆畫
        ed.set_tool("pen")
        ed.press(10, 10)
        ed.drag_to(40, 10)
        ed.undo()
        ed.drag_to(80, 10)
        ed.release()
        self.assertEqual((len(ed.session.items), ed.undo_count), (1, 1))
        # 輸入數字中：只取消輸入
        ed.set_tool("badge")
        ed.type_char("7", (50, 50), (0, 0))
        ed.undo()
        self.assertEqual((ed.typing, len(ed.session.items), ed.undo_count), (None, 1, 1))
        # 拖曳中：放回原位，不消耗紀錄
        ed.press(100, 100)
        ed.drag_to(160, 100)
        ed.undo()
        ed.drag_to(200, 100)
        ed.release()
        self.assertEqual((positions(ed), ed.undo_count), ([(100.0, 100.0)], 1))
        # 一般狀態：還原上一筆
        ed.undo()
        self.assertEqual(ed.session.items, [])
        ed.undo()  # 沒有紀錄時不出錯
        self.assertEqual(ed.last_change, "undo")


class TestNumberInput(unittest.TestCase):
    def keys(self, ed: AnnotationEditor, *keys: tuple[str, str]) -> list[str]:
        return [ed.handle_key(k, c, 0, (0, 0), (40, 30), (0, 0)) for k, c in keys]

    def test_multi_digit_commit_backspace_and_limits(self) -> None:
        ed = new_editor()
        self.keys(ed, ("1", "1"), ("2", "2"), ("comma", ","), ("KP_5", ""), ("0", "0"), ("9", "9"),
                  ("BackSpace", "\b"), ("0", "0"))
        self.assertEqual(ed.typing.text, "12,500")
        self.assertEqual(ed.typing_preview().text, "12,500")
        self.assertEqual(self.keys(ed, ("space", " ")), ["number"])
        self.assertEqual([(i.kind, i.text, i.x, i.y) for i in ed.session.items], [("number", "12,500", 40, 30)])
        self.assertEqual(self.keys(ed, ("a", "a"), (".", ".")), ["", ""])  # 不可用 . 開頭
        self.keys(ed, ("9", "9"), *[("8", "8")] * 30)
        self.assertEqual(len(ed.typing.text), 24)

    def test_cancel_and_backspace_to_empty(self) -> None:
        ed = new_editor()
        self.keys(ed, ("4", "4"), ("2", "2"))
        self.assertTrue(ed.cancel_typing())
        self.keys(ed, ("5", "5"), ("BackSpace", "\b"))
        self.assertIsNone(ed.typing)
        self.assertEqual((ed.session.items, ed.undo_count), ([], 0))

    def test_tool_keys_are_digits_while_typing(self) -> None:
        ed = new_editor()
        self.keys(ed, ("1", "1"), ("p", "p"))
        self.assertEqual((ed.tool, ed.typing.text), ("badge", "1"))
        ed.set_tool("pen")  # 輸入中切換工具：先定案
        self.assertEqual([i.text for i in ed.session.items], ["1"])

    def test_moving_mouse_away_commits(self) -> None:
        ed = new_editor()
        ed.type_char("3", (40, 30), (100, 100))
        self.assertFalse(ed.typing_moved_away((110, 110), 26))
        self.assertTrue(ed.typing_moved_away((140, 100), 26))
        self.assertEqual([i.text for i in ed.session.items], ["3"])


class TestSharedShortcuts(unittest.TestCase):
    def test_key_helpers(self) -> None:
        self.assertEqual([bracket_steps(k) for k in ("bracketright", "]", "bracketleft", "[", "a")], [1, 1, -1, -1, 0])
        self.assertEqual([typed_char(k, c) for k, c in (("KP_7", ""), ("KP_Divide", ""), ("x", "x"), ("F2", ""))],
                         ["7", "/", "x", ""])

    def test_tool_keys_and_ctrl(self) -> None:
        ed = new_editor()
        for key, tool in (("p", "pen"), ("H", "highlighter"), ("v", "badge"), ("R", "pen"), ("m", "highlighter")):
            self.assertEqual(ed.handle_key(key, key, 0, (0, 0), (0, 0), (0, 0)), "tool")
            self.assertEqual(ed.tool, tool)
        self.assertEqual(ed.handle_key("b", "\x02", CTRL, (0, 0), (0, 0), (0, 0)), "")
        self.assertEqual(ed.tool, "highlighter")
        self.assertEqual(ed.handle_key("1", "1", CTRL, (0, 0), (0, 0), (0, 0)), "")
        self.assertIsNone(ed.typing)

    def test_bracket_targets_pointed_layer_and_shift_arrows(self) -> None:
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        before = ed.session.items[0].scale
        self.assertEqual(ed.handle_key("bracketright", "]", 0, (100, 100), (0, 0), (0, 0)), "resize")
        self.assertGreater(ed.session.items[0].scale, before)
        ed.handle_key("Down", "", SHIFT, (0, 0), (0, 0), (0, 0))
        self.assertEqual(positions(ed), [(100.0, 110.0)])
        self.assertEqual(ed.handle_key("z", "\x1a", CTRL, (0, 0), (0, 0), (0, 0)), "undo")
        self.assertEqual(positions(ed), [(100.0, 100.0)])


class TestImageIsolation(unittest.TestCase):
    def test_loading_another_image_resets_state_but_keeps_tool(self) -> None:
        ed = new_editor()
        ed.press(100, 100)
        ed.release()
        ed.press(100, 100)
        ed.drag_to(130, 100)
        ed.set_tool("pen")
        ed.press(10, 10)
        other = AnnotationSession()
        other.add_badge(5, 5)
        ed.load(other, 50, 50)
        self.assertEqual((ed.undo_count, ed.stroke, ed.drag, ed.typing, ed.selected, ed.tool),
                         (0, None, None, None, 0, "pen"))
        ed.undo()
        self.assertEqual(len(other.items), 1)


class TestLegacyLayerFiles(unittest.TestCase):
    def test_old_layer_json_formats_still_load_and_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            saved = save_capture_pair(Image.new("RGB", (200, 100), "white"), "", folder, custom_stem="old")
            json_path = layers_json_path_for(folder, "old")
            # 舊版沒有歸屬紀錄檔
            (folder / ".layers" / "old.owner.json").unlink()
            # 最早的格式：直接是圖層清單；沒有 color、scale，數字章沒有 kind
            json_path.write_text(json.dumps([
                {"text": "1", "x": 20, "y": 20, "kind": "badge", "badge_num": 1},
                {"text": "88", "x": 60, "y": 40},
                {"kind": "pen", "points": [[10, 80], [90, 80]]},
                {"kind": "badge", "text": "  "},
            ]), encoding="utf-8")
            cap = list_recent_captures(folder)[0]
            base, session = load_capture_layers(cap)
            self.assertEqual([(i.kind, i.text) for i in session.items], [("badge", "1"), ("number", "88"), ("pen", "")])
            self.assertEqual(session.items[2].x, 50.0)

            ed = AnnotationEditor(session, *base.size)
            ed.press(150, 50)
            ed.release()
            save_updated_capture_layers(saved, base, ed.session)
            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual((data["version"], len(data["items"])), (1, 4))
            self.assertEqual(data["items"][1], {"kind": "number", "text": "88", "x": 60.0, "y": 40.0,
                                                "scale": 1.0, "badge_num": None})
            self.assertEqual(len(load_capture_layers(cap)[1].items), 4)


class TestDamagedFiles(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cap = save_capture_pair(Image.new("RGB", (200, 100), "white"), "", self.dir)

    def load(self, items: object) -> AnnotationSession:
        layers_json_path_for(self.dir, self.cap.stem).write_text(json.dumps({"items": items}), encoding="utf-8")
        storage._record_owned(self.cap.png_path)
        return load_capture_layers(self.cap)[1]

    def test_broken_layers_are_skipped_and_counted(self) -> None:
        nan, inf = float("nan"), float("inf")
        session = self.load([
            {"kind": "badge", "text": "1", "x": 20, "y": 20},
            {"kind": "badge", "text": "2", "x": nan, "y": 20},
            {"kind": "badge", "text": "3", "x": "abc", "y": 20},
            {"kind": "badge", "text": "4", "x": 20, "y": 20, "scale": inf},
            {"kind": "solid", "points": [[0, 0], [inf, 5]]},
            {"kind": "mosaic", "points": [[0, 0]]},
            {"kind": "crop", "points": [[0, 0], [inf, inf]]},
            {"kind": "future-tool"},
            "oops",
        ])
        self.assertEqual([i.text for i in session.items], ["1"])
        self.assertEqual(session.skipped_layers, 7)
        self.assertEqual(self.load({"a": 1}).skipped_layers, 1)
        self.assertEqual(self.load(5).skipped_layers, 1)

    def test_huge_coordinates_stay_near_the_image(self) -> None:
        far = [[-60000, -60000], [60000, 60000]]
        base = Image.new("RGB", (200, 100), "white")
        for kind in ("pen", "highlighter", "rect", "ellipse", "arrow", "line", "solid", "hlrect", "mosaic"):
            session = self.load([{"kind": kind, "points": far}])
            self.assertEqual(session.items[0].points, [(-100.0, -50.0), (300.0, 150.0)], kind)
            self.assertEqual(session.render_onto_image(base).size, (200, 100))
        outside = self.load([{"kind": "pen", "points": [[9000, 9000]]}, {"kind": "text", "text": "x" * 5000, "x": 9000}])
        self.assertEqual(outside.render_onto_image(base).size, (200, 100))
        self.assertEqual(len(outside.items[1].text), 1000)

    def test_valid_layers_are_not_changed(self) -> None:
        """中心在圖片角落、和圖片一樣大的方框是正常操作的極限，載入後座標不變。"""
        ed = new_editor(200, 100)
        ed.set_tool("solid")
        ed.press(0, 0)
        ed.drag_to(200, 100)
        ed.release()
        ed.nudge(100, 50)
        before = ed.session.to_list()
        self.assertEqual(before[0]["points"], [[100.0, 50.0], [300.0, 150.0]])
        self.assertEqual(self.load(before).to_list(), before)

    def test_other_formats_named_png_are_rejected(self) -> None:
        for fmt in ("TIFF", "GIF", "EPS", "BMP"):
            Image.new("RGB", (20, 20)).save(self.cap.png_path, format=fmt)
            with self.assertRaises(OSError, msg=fmt), storage.open_png(self.cap.png_path):
                pass


class TestAnnotationTools(unittest.TestCase):
    """矩形框、圓形框、箭頭、文字方塊、馬賽克與裁切（編輯視窗專用工具）的共用邏輯。"""

    def drag(self, ed: AnnotationEditor, a, b, shift: bool = False) -> None:
        ed.press(*a)
        ed.drag_to(*b, shift=shift)
        ed.release()

    def test_overlay_editor_keeps_only_basic_tool_keys(self) -> None:
        basic = new_editor()
        for key in EXTRA_TOOL_KEYS:
            self.assertEqual(basic.handle_key(key, key, 0, (0, 0), (0, 0), (0, 0)), "")
        self.assertEqual(basic.tool, "badge")
        full = AnnotationEditor(AnnotationSession(), 600, 300, extra_tools=True)
        for key, tool in EXTRA_TOOL_KEYS.items():
            self.assertEqual(full.handle_key(key.upper(), key.upper(), 0, (0, 0), (0, 0), (0, 0)), "tool")
            self.assertEqual(full.tool, tool)
        # 既有快捷鍵沒有被新工具搶走
        self.assertFalse(set(EXTRA_TOOL_KEYS) & set("bvprhm"))
        full.set_tool("snip")
        full.handle_key("c", "c", CTRL, (0, 0), (0, 0), (0, 0))
        self.assertEqual(full.tool, "snip")

    def test_shapes_create_move_hit_resize_and_undo(self) -> None:
        ed = new_editor()
        for tool, a, b in (("rect", (100, 50), (200, 150)), ("ellipse", (300, 50), (400, 150)),
                           ("arrow", (50, 250), (250, 200))):
            ed.set_tool(tool)
            rev = ed.revision
            self.drag(ed, a, b)
            self.assertEqual((ed.revision, ed.last_change), (rev + 1, tool))
        kinds = [i.kind for i in ed.session.items]
        self.assertEqual(kinds, ["rect", "ellipse", "arrow"])
        s = ed.session
        self.assertEqual(s.hit_test(100, 100), 0)  # 矩形邊框
        self.assertIsNone(s.hit_test(150, 100))  # 中空內部不算點到
        self.assertEqual(s.hit_test(350, 50), 1)  # 圓形上緣
        self.assertIsNone(s.hit_test(350, 100))
        self.assertEqual(s.hit_test(150, 225), 2)  # 箭頭線段中點
        # 以序號工具拖曳移動圖形，端點一起平移；一次拖曳一筆紀錄
        ed.set_tool("badge")
        undo_before = ed.undo_count
        self.drag(ed, (100, 100), (130, 110))
        self.assertEqual(s.items[0].points, [(130.0, 60.0), (230.0, 160.0)])
        self.assertEqual(ed.undo_count, undo_before + 1)
        scale = s.items[2].scale
        ed.resize(2, 1)
        self.assertGreater(s.items[2].scale, scale)
        ed.undo()
        ed.undo()
        self.assertEqual(s.items[0].points, [(100.0, 50.0), (200.0, 150.0)])

    def test_shift_and_tiny_drags(self) -> None:
        ed = new_editor()
        ed.set_tool("rect")
        self.drag(ed, (100, 100), (160, 130), shift=True)
        (ax, ay), (bx, by) = ed.session.items[0].points
        self.assertEqual((bx - ax, by - ay), (30.0, 30.0))
        ed.set_tool("arrow")
        self.drag(ed, (100, 100), (200, 108), shift=True)
        self.assertAlmostEqual(ed.session.items[1].points[1][1], 100.0, places=1)
        count, rev = len(ed.session.items), ed.revision
        for tool in ("rect", "ellipse", "arrow", "mosaic", "solid", "hlrect", "line"):
            ed.set_tool(tool)
            self.drag(ed, (300, 100), (302, 101))
        self.assertEqual((len(ed.session.items), ed.revision), (count, rev))
        # 拖曳中按復原或切換工具：放棄這次圖形
        ed.set_tool("rect")
        ed.press(10, 10)
        ed.drag_to(80, 80)
        ed.undo()
        ed.release()
        ed.press(10, 10)
        ed.drag_to(80, 80)
        ed.set_tool("ellipse")
        ed.release()
        self.assertEqual(len(ed.session.items), count)
        # 拖出圖片外會被限制在圖片內
        ed.set_tool("rect")
        self.drag(ed, (500, 200), (900, 900))
        self.assertEqual(ed.session.items[-1].points[1], (600.0, 300.0))

    def test_solid_covers_and_highlight_box_shows_content(self) -> None:
        base = Image.new("RGB", (200, 100), "white")
        base.paste((0, 0, 0), (40, 30, 50, 40))
        ed = new_editor(200, 100)
        ed.set_tool("hlrect")
        self.drag(ed, (20.4, 10.4), (80.4, 60.4))
        out = ed.session.render_onto_image(base)
        r, g, b = out.getpixel((60, 50))
        self.assertTrue(r > 240 and g > 235 and b < 200, (r, g, b))  # 白底變黃
        self.assertLess(max(out.getpixel((45, 35))), 120)  # 底下的黑字仍是深色
        self.assertEqual([out.getpixel(p) == (255, 255, 255) for p in ((19, 30), (20, 30), (79, 30), (80, 30))],
                         [True, False, False, True])

        ed.set_tool("solid")
        self.drag(ed, (30, 20), (60, 45))
        out = ed.session.render_onto_image(base)
        inside = {out.getpixel((x, y)) for x in range(30, 60) for y in range(20, 45)}
        self.assertEqual(inside, {(0, 0, 0)})  # 整塊蓋滿，邊緣也不透出原內容
        self.assertNotEqual(out.getpixel((29, 30)), (0, 0, 0))
        # 醒目提示方框和螢光筆一樣墊在下面，不會蓋住先畫的序號
        ed.session.items.reverse()
        self.assertEqual(ed.session.ordered_indices_for_render(), [1, 0])

    def test_filled_boxes_hit_resize_and_undo(self) -> None:
        for tool in ("solid", "hlrect"):
            ed = new_editor()
            s = ed.session
            ed.set_tool(tool)
            self.drag(ed, (100, 50), (200, 150))
            self.assertEqual(s.hit_test(150, 100), 0)  # 填滿的方框點內部就能選取
            before, scale = s.to_list(), s.current_scale
            ed.resize(0, 1)
            self.assertEqual(s.items[0].points, [(98.0, 48.0), (202.0, 152.0)])
            self.assertEqual(s.current_scale, scale)
            ed.resize(0, -1)
            self.assertEqual(s.to_list(), before)
            for _ in range(60):
                ed.resize(0, -1)
            (ax, _ay), (bx, _by) = s.items[0].points
            self.assertGreaterEqual(bx - ax, 4)
            ed.undo()
            self.assertGreater(s.items[0].points[1][0] - s.items[0].points[0][0], bx - ax)

    def test_line_has_no_arrow_head_and_locks_angle(self) -> None:
        base = Image.new("RGB", (600, 300), "white")
        ed = new_editor()
        ed.set_tool("line")
        self.drag(ed, (100, 100), (200, 108), shift=True)
        self.assertAlmostEqual(ed.session.items[0].points[1][1], 100.0, places=1)
        out = ed.session.render_onto_image(base)
        self.assertNotEqual(out.getpixel((150, 100)), (255, 255, 255))
        self.assertEqual(out.getpixel((190, 106)), (255, 255, 255))  # 箭頭才會在末端加寬
        self.assertEqual(ed.session.hit_test(150, 102), 0)
        self.assertIsNone(ed.session.hit_test(150, 130))
        self.drag(ed, (300, 200), (400, 200))  # 水平線高度為 0 也能畫
        self.assertEqual(len(ed.session.items), 2)

    def test_text_box_add_edit_delete(self) -> None:
        ed = AnnotationEditor(AnnotationSession(), 600, 300, extra_tools=True)
        ed.set_tool("text")
        ed.press(120, 80)
        ed.release()
        self.assertEqual(ed.text_request, (120, 80))
        self.assertEqual(ed.session.items, [])
        self.assertFalse(ed.add_text("   ", 120, 80))
        self.assertTrue(ed.add_text("  登入  按鈕\n在這 ", 120, 80))
        item = ed.session.items[0]
        self.assertEqual((item.kind, item.text, ed.last_change), ("text", "登入 按鈕 在這", "text"))
        self.assertEqual(ed.session.hit_test(120, 80), 0)
        ed.press(120, 80)  # 文字工具點在既有文字上：選取並可拖曳，不會再開輸入框
        self.assertIsNone(ed.text_request)
        ed.drag_to(150, 90)
        ed.release()
        self.assertEqual((item.x, item.y), (150, 90))
        self.assertTrue(ed.set_text(0, "改過"))
        self.assertEqual(item.text, "改過")
        self.assertTrue(ed.set_text(0, ""))
        self.assertEqual(ed.session.items, [])
        ed.undo()
        self.assertEqual(ed.session.items[0].text, "改過")
        # 數字鍵快速標記仍然有效，文字工具不會吃掉數字
        ed.handle_key("5", "5", 0, (0, 0), (300, 200), (0, 0))
        ed.commit_typing()
        self.assertEqual(ed.session.items[-1].kind, "number")

    def test_mosaic_pixelates_only_its_area(self) -> None:
        base = Image.new("RGB", (200, 100), "white")
        for x in range(200):
            for y in range(100):
                if (x + y) % 2:
                    base.putpixel((x, y), (0, 0, 0))
        ed = new_editor(200, 100)
        ed.session.base_image = base
        ed.set_tool("mosaic")
        self.drag(ed, (20.4, 10.4), (80.4, 50.4))
        item = ed.session.items[0]
        self.assertEqual(item.points, [(20.0, 10.0), (80.0, 50.0)])
        out = ed.session.render_onto_image(base)
        block = [out.getpixel((x, y)) for x in range(20, 30) for y in range(10, 20)]
        self.assertEqual(len(set(block)), 1)  # 同一格馬賽克顏色一致，原本的棋盤格被抹掉
        self.assertNotIn(block[0], ((0, 0, 0), (255, 255, 255)))
        self.assertEqual(out.getpixel((100, 70)), base.getpixel((100, 70)))
        self.assertEqual(out.getpixel((19, 10)), base.getpixel((19, 10)))
        # 馬賽克固定在最底層，後畫的紅框不會被蓋掉
        ed.set_tool("rect")
        self.drag(ed, (0, 0), (100, 60))
        self.assertEqual(ed.session.ordered_indices_for_render()[0], 0)
        # 沒有底圖時（例如點選判定）也不會出錯
        ed.session.base_image = None
        self.assertEqual(ed.session.hit_test(50, 30), 0)

    def test_snip_only_requests_a_region(self) -> None:
        ed = AnnotationEditor(AnnotationSession(), 600, 300, extra_tools=True)
        ed.set_tool("snip")
        self.drag(ed, (400, 250), (100, 50))
        self.assertEqual(ed.snip_request, (100, 50, 400, 250))
        self.assertEqual((ed.revision, ed.undo_count, ed.session.to_list()), (0, 0, []))
        self.drag(ed, (100, 50), (103, 52))  # 單點一下不擷取
        self.assertIsNone(ed.snip_request)
        ed.press(10, 10)
        ed.drag_to(200, 200)
        ed.finish_gesture()  # 拖到一半切換圖片：放棄
        self.assertIsNone(ed.snip_request)

    def eraser(self) -> AnnotationEditor:
        ed = AnnotationEditor(AnnotationSession(), 600, 300, extra_tools=True)
        for x in (100, 200, 300):
            ed.session.add_stroke("pen", [(x, 50), (x, 250)])
        ed.set_tool("eraser")
        return ed

    def test_eraser_click_removes_one_whole_annotation(self) -> None:
        ed = self.eraser()
        self.drag(ed, (150, 150), (150, 150))  # 點空白處：不算修改
        self.assertEqual((ed.revision, ed.undo_count, len(ed.session.items)), (0, 0, 3))
        self.drag(ed, (200, 60), (200, 60))
        self.assertEqual([i.x for i in ed.session.items], [100, 300])
        self.assertEqual((ed.last_change, ed.undo_count, ed.selected), ("erase", 1, None))
        ed.undo()
        self.assertEqual([i.x for i in ed.session.items], [100, 200, 300])

    def test_eraser_fast_drag_is_one_undo_step(self) -> None:
        ed = self.eraser()
        ed.press(20, 150)
        self.assertTrue(ed.drag_to(250, 150))  # 一次移動跨過兩筆，中間沒有取樣點
        self.assertFalse(ed.drag_to(260, 150))
        self.assertEqual((ed.revision, len(ed.session.items)), (0, 1))  # 放開才算一次修改
        ed.release()
        self.assertEqual((ed.revision, ed.undo_count, [i.x for i in ed.session.items]), (1, 1, [300]))
        ed.undo()
        self.assertEqual(len(ed.session.items), 3)

    def test_eraser_click_keeps_what_is_underneath(self) -> None:
        ed = AnnotationEditor(AnnotationSession(), 600, 300, extra_tools=True)
        ed.session.add_shape("mosaic", (50, 50), (300, 250))
        ed.session.add_stroke("pen", [(100, 100), (200, 100)])
        ed.set_tool("eraser")
        self.drag(ed, (150, 100), (156, 103))  # 點擊時手抖，底下的馬賽克要留著
        self.assertEqual([i.kind for i in ed.session.items], ["mosaic"])
        self.drag(ed, (20, 100), (100, 100))  # 從外面拖進去才擦掉
        self.assertEqual(ed.session.items, [])
        # 拖過兩筆交叉的線，兩筆都擦掉
        ed.session.add_stroke("pen", [(100, 50), (200, 150)])
        ed.session.add_stroke("pen", [(200, 50), (100, 150)])
        self.drag(ed, (150, 20), (150, 100))
        self.assertEqual(ed.session.items, [])

    def test_eraser_interrupted_and_keeps_crop(self) -> None:
        ed = self.eraser()
        ed.session.set_crop((10, 10, 400, 280), 600, 300)
        ed.press(100, 150)
        ed.drag_to(210, 150)
        ed.undo()  # 擦到一半按復原：全部放回，不留紀錄
        ed.drag_to(400, 150)
        ed.release()
        self.assertEqual((len(ed.session.items), ed.revision, ed.undo_count), (3, 0, 0))
        ed.press(100, 150)
        ed.set_tool("badge")  # 擦到一半切換工具：已擦掉的照樣算一次修改
        self.assertEqual((len(ed.session.items), ed.undo_count), (2, 1))
        self.assertEqual(ed.session.crop, (10, 10, 400, 280))

    def test_crop_is_undoable_and_kept_out_of_layers(self) -> None:
        base = Image.new("RGB", (600, 300), "white")
        ed = new_editor()
        ed.set_tool("crop")
        self.drag(ed, (500, 250), (100.4, 50.6))
        self.assertEqual((ed.session.crop, ed.last_change), ((100, 51, 500, 250), "crop"))
        self.assertEqual(ed.session.items, [])
        self.assertEqual(ed.session.render_onto_image(base).size, (400, 199))
        self.drag(ed, (300, 100), (302, 101))  # 單點一下取消裁切
        self.assertIsNone(ed.session.crop)
        ed.undo()
        self.assertEqual(ed.session.crop, (100, 51, 500, 250))
        ed.clear()  # 清空標註不會取消裁切
        self.assertEqual(ed.session.crop, (100, 51, 500, 250))
        ed.set_tool("crop")
        self.drag(ed, (0, 0), (900, 900))
        self.assertEqual(ed.session.crop, (0, 0, 600, 300))

    def test_vivid_text_style(self) -> None:
        ed = new_editor()
        ed.add_text("重點", 100, 80)
        self.assertNotIn("style", ed.session.to_list()[0])  # 簡單樣式的存檔格式與舊版相同
        self.assertTrue(ed.set_text(0, "重點", "vivid"))  # 只換樣式也算一次修改，可以復原
        self.assertFalse(ed.set_text(0, "重點", "vivid"))
        ed.undo()
        self.assertIsNone(ed.session.items[0].style)

        ed.add_text("Aa", 300, 150, style="vivid")
        saved = ed.session.to_list()
        again = AnnotationSession()
        again.load_list(saved + [{"kind": "text", "text": "x", "style": "未知"}, {"kind": "number", "text": "1", "style": "vivid"}])
        self.assertEqual([i.style for i in again.items], [None, "vivid", None, None])
        self.assertEqual(again.to_list()[:2], saved)
        self.assertEqual(again.hit_test(300, 150), 1)

        # 深淺背景都看得到亮橘字與白邊，而且沒有底框（圖層角落仍是背景）
        x0, y0, x1, y1 = (int(v) for v in again.get_item_bounds(1))
        for bg in ("black", "white"):
            out = again.render_onto_image(Image.new("RGB", (600, 300), bg))
            colors = {c for _n, c in out.crop((x0, y0, x1, y1)).getcolors(100000)}
            self.assertIn((255, 82, 16), colors)
            self.assertIn((255, 255, 255), colors)
            self.assertEqual(out.getpixel((x0, y0)), out.getpixel((599, 299)))

    def test_new_layers_round_trip_and_old_versions_skip_them(self) -> None:
        base = Image.new("RGB", (600, 300), "white")
        with tempfile.TemporaryDirectory() as tmp:
            ed = new_editor()
            for tool, a, b in (("rect", (10, 10), (90, 60)), ("ellipse", (100, 10), (190, 60)),
                               ("arrow", (200, 10), (290, 60)), ("mosaic", (300, 10), (390, 60)),
                               ("solid", (400, 10), (490, 60)), ("hlrect", (10, 200), (90, 250)),
                               ("line", (100, 200), (190, 250)), ("crop", (5, 5), (500, 280))):
                ed.set_tool(tool)
                self.drag(ed, a, b)
            ed.add_text("說明文字", 50, 150)
            ed.set_tool("badge")
            ed.press(450, 150)
            ed.release()
            saved = save_capture_pair(image=ed.session.render_onto_image(base), text="", temp_dir=Path(tmp),
                                      raw_image=base, layers=ed.session.to_list(), custom_stem="tools")
            self.assertEqual(Image.open(saved.png_path).size, (495, 275))
            raw = json.loads(layers_json_path_for(Path(tmp), "tools").read_text(encoding="utf-8"))
            self.assertEqual([i["kind"] for i in raw["items"]],
                             ["rect", "ellipse", "arrow", "mosaic", "solid", "hlrect", "line", "text", "badge", "crop"])
            img, session = load_capture_layers(saved)
            self.assertEqual(img.size, (600, 300))  # 原圖完整保留，裁切可以再改
            self.assertEqual(session.to_list(), ed.session.to_list())
            self.assertEqual(session.crop, (5, 5, 500, 280))
            again = save_updated_capture_layers(saved, img, session)
            self.assertEqual(again.size, (495, 275))

            # 模擬舊版 1.x 的讀檔規則：圖形與裁切沒有文字而被略過，文字方塊顯示成數字標籤，不會崩潰。
            def old_load(items: list[dict]) -> list[str]:
                kept = []
                for r in items:
                    if r.get("kind") in ("pen", "highlighter") and r.get("points"):
                        kept.append(r["kind"])
                    elif str(r.get("text", "")).strip():
                        kept.append(r["kind"])
                return kept

            self.assertEqual(old_load(raw["items"]), ["text", "badge"])

    def test_malformed_new_layer_entries_are_ignored(self) -> None:
        s = AnnotationSession()
        s.load_list([
            {"kind": "rect", "points": [[1, 1]]},
            {"kind": "arrow"},
            {"kind": "crop", "points": "bad"},
            {"kind": "crop", "points": [[10, 10], [10, 50]]},
            {"kind": "ellipse", "points": [[0, 0], [20, 10]], "scale": 1.2},
            {"kind": "text", "text": ""},
        ])
        self.assertEqual([i.kind for i in s.items], ["ellipse"])
        self.assertIsNone(s.crop)
        self.assertEqual((s.items[0].x, s.items[0].y), (10.0, 5.0))


class TestSaveFailureKeepsOriginal(unittest.TestCase):
    """存檔中途失敗（磁碟滿、檔案被鎖）時，原圖與圖層都要和存檔前一樣，而且排除問題後可以再存一次。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.base = Image.effect_noise((900, 700), 90).convert("RGB")  # 雜訊壓不小，檔案約 1.4 MB
        self.cap = save_capture_pair(image=self.base, text="", temp_dir=self.dir)

    def files(self) -> dict[str, bytes]:
        """所有檔案的內容；歸屬紀錄會跟著更新，不算在內。"""
        return {p.relative_to(self.dir).as_posix(): p.read_bytes()
                for p in self.dir.rglob("*") if p.is_file() and not p.name.endswith(".owner.json")}

    def edited(self) -> AnnotationSession:
        session = AnnotationSession()
        session.add_badge(100, 100)
        return session

    def assert_can_save_again(self, session: AnnotationSession) -> None:
        save_updated_capture_layers(self.cap, self.base, session)
        base, reloaded = load_capture_layers(self.cap)
        self.assertEqual(base.tobytes(), self.base.tobytes())
        self.assertEqual(reloaded.to_list(), session.to_list())
        with Image.open(self.cap.png_path) as saved:
            self.assertEqual(saved.convert("RGB").tobytes(), session.render_onto_image(self.base).tobytes())

    @unittest.skipUnless(resource, "需要 resource 模組")
    def test_disk_full_half_way_through_writing(self) -> None:
        self.addCleanup(signal.signal, signal.SIGXFSZ, signal.signal(signal.SIGXFSZ, signal.SIG_IGN))
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        for name, session in (("沒有標號", AnnotationSession()), ("有標號", self.edited())):
            with self.subTest(name):
                before = self.files()
                resource.setrlimit(resource.RLIMIT_FSIZE, (400_000, hard))
                try:
                    with self.assertRaises(OSError):
                        save_updated_capture_layers(self.cap, self.base, session)
                finally:
                    resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
                self.assertEqual(self.files(), before)
        self.assert_can_save_again(self.edited())

    def test_write_failure_at_any_file_changes_nothing(self) -> None:
        for count in range(3):  # 依序是主圖、底圖、圖層設定
            with self.subTest(written=count):
                before = self.files()
                full = [None] * count + [OSError(errno.ENOSPC, "磁碟已滿")]
                with patch.object(storage.os, "fsync", side_effect=full), self.assertRaisesRegex(OSError, "磁碟已滿"):
                    save_updated_capture_layers(self.cap, self.base, self.edited())
                self.assertEqual(self.files(), before)
        self.assert_can_save_again(self.edited())

    def test_locked_picture_changes_nothing(self) -> None:
        save_updated_capture_layers(self.cap, self.base, self.edited())
        before = self.files()
        more = self.edited()
        more.add_badge(300, 300)
        with patch.object(storage.os, "replace", side_effect=PermissionError("檔案被鎖")), self.assertRaises(OSError):
            save_updated_capture_layers(self.cap, self.base, more)
        self.assertEqual(self.files(), before)
        self.assert_can_save_again(more)

    def test_failure_after_picture_was_replaced_can_be_saved_again(self) -> None:
        real, calls = os.replace, []

        def lock_second(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise PermissionError("檔案被鎖")
            real(source, target)

        with patch.object(storage.os, "replace", side_effect=lock_second), self.assertRaises(OSError):
            save_updated_capture_layers(self.cap, self.base, self.edited())
        with Image.open(self.cap.png_path) as im:
            im.load()  # 主圖不論新舊都要是完整的
        self.assert_can_save_again(self.edited())  # 不可被當成「外部修改過」而拒絕

    @unittest.skipUnless(os.name == "nt", "只有 Windows 有建立時間")
    def test_renamed_captures_keep_their_order_after_editing(self) -> None:
        older = rename_capture(self.cap, "較舊的")
        time.sleep(0.05)
        rename_capture(save_capture_pair(image=self.base, text="", temp_dir=self.dir), "較新的")
        created = older.png_path.stat().st_ctime_ns
        time.sleep(0.05)
        save_updated_capture_layers(older, self.base, self.edited())
        self.assertEqual(older.png_path.stat().st_ctime_ns, created)
        self.assertEqual([c.stem for c in list_recent_captures(self.dir)], ["較新的", "較舊的"])
        # 同名檔案剛換掉時，NTFS 會自己沿用建立時間；換一個檔名才證明是程式設定的
        copy = self.dir / "copy"
        with copy.open("wb") as f:
            storage._keep_creation_time(older.png_path, f)
        self.assertEqual(copy.stat().st_ctime_ns, created)


if __name__ == "__main__":
    unittest.main()
