"""共用標註操作（editing.AnnotationEditor）的純 Python 測試，不需要 Tk 或 Windows，可在任何平台執行。"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from quick_num_snap.annotator import AnnotationSession
from quick_num_snap.editing import UNDO_LIMIT, AnnotationEditor, bracket_steps, typed_char
from quick_num_snap.storage import (
    layers_json_path_for,
    list_recent_captures,
    load_capture_layers,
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


if __name__ == "__main__":
    unittest.main()
