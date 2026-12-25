"""工具定義表與各處實作是否一致：新增工具時漏掉任何一處都會在這裡失敗。"""

from __future__ import annotations

from pathlib import Path
import typing
import unittest
from unittest.mock import MagicMock

from PIL import Image

from quick_num_snap import studio as ui
from quick_num_snap.annotator import KNOWN_KINDS, AnnotationKind, AnnotationSession, get_item_sprite
from quick_num_snap.tool_defs import BASIC_TOOLS, EXTRA_TOOLS, TOOL_BY_MODE, TOOLS, ToolMode

try:
    from tests.test_full_features import UiTestCase
except ImportError:  # 直接執行 python tests/test_tool_defs.py
    from test_full_features import UiTestCase


class TestToolDefinitions(unittest.TestCase):
    def test_table_matches_declared_types(self) -> None:
        self.assertEqual(sorted(t.mode for t in TOOLS), sorted(typing.get_args(ToolMode)))
        self.assertEqual(sorted(KNOWN_KINDS), sorted(typing.get_args(AnnotationKind)))
        # 會產生圖層的工具都要有圖層名稱；「數字」是直接打字產生的，沒有工具
        self.assertEqual({t.mode for t in TOOLS if t.layer}, set(KNOWN_KINDS) - {"number"})

    def test_keys_are_unique_letters(self) -> None:
        keys = "".join(t.keys for t in TOOLS)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(keys.isascii() and keys.isalpha() and keys.islower())

    def test_every_tool_has_its_texts(self) -> None:
        for t in TOOLS:
            with self.subTest(tool=t.mode):
                self.assertTrue(t.hint)
                self.assertTrue(t.keys)
                self.assertEqual(bool(t.short), not t.basic)
                self.assertTrue(t.saved or not t.layer)
                self.assertTrue(t.saved or not t.redacts)
                self.assertTrue(t.color or t.shape not in ("outline", "fill"))

    def test_readme_lists_every_extra_tool_key(self) -> None:
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        for t in EXTRA_TOOLS:
            self.assertIn(f"`{t.keys[0].upper()}`", readme, t.mode)

    def test_every_shape_draws_and_can_be_picked(self) -> None:
        base = Image.new("RGB", (300, 200), "#3366CC")
        for t in TOOLS:
            if not t.layer or not t.shape:
                continue
            with self.subTest(tool=t.mode):
                session = AnnotationSession()
                item = session.add_shape(t.mode, (50, 40), (150, 120))
                self.assertIsNotNone(get_item_sprite(item, base=base).getbbox())
                self.assertEqual(session.hit_test(50, 80 if not t.straight else 40), 0)


class TestToolsInWindow(UiTestCase):
    def test_every_tool_has_an_icon(self) -> None:
        for t in TOOLS:
            with self.subTest(tool=t.mode):
                photo = ui.icon(self.root, t.mode, 24)
                self.assertTrue(any(photo.tk.call(photo, "transparency", "get", x, y) in (0, False)
                                    for x in range(24) for y in range(24)))

    def test_shapes_do_not_fall_back_to_region_preview(self) -> None:
        def preview(mode: str) -> list:
            canvas = MagicMock()
            ui.draw_live_shape(canvas, mode, (0, 0), (50, 40), 4)
            return canvas.method_calls

        fallback = preview("snip")
        for t in TOOLS:
            if t.shape in ("outline", "fill", "mosaic"):
                self.assertNotEqual(preview(t.mode), fallback, t.mode)

    def test_editor_shows_every_tool(self) -> None:
        from quick_num_snap.history_window import HistoryWindow

        hw = HistoryWindow(self.root, self.cfg)
        self.assertEqual(set(hw._tool_btns), set(TOOL_BY_MODE))
        shortcuts = hw._shortcuts.cget("text")
        for t in EXTRA_TOOLS:
            self.assertIn(f"{t.keys[0].upper()} {t.short}", shortcuts)
            self.assertEqual(hw._tool_btns[t.mode].cget("text").strip(), t.keys[0].upper())
        for t in BASIC_TOOLS:
            self.assertTrue(hw._tool_btns[t.mode].cget("text").endswith(t.keys[0].upper()), t.mode)


if __name__ == "__main__":
    unittest.main()
