"""視窗測試共用的工具：暫存資料夾、Tk root、攔截剪貼簿，以及模擬滑鼠與鍵盤。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image

from quick_num_snap.background_job import LatestJob
from quick_num_snap.config import AppConfig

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
            if self.wait_for_saves:
                saver.join()  # 直接呼叫視窗方法、沒經過 click／key 時，檔案也已寫好；結果仍由視窗自己收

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

    @staticmethod
    def find(w: tk.Misc, cls: type) -> tk.Misc:
        stack = [w]
        while stack:
            cur = stack.pop()
            if isinstance(cur, cls):
                return cur
            stack.extend(cur.winfo_children())
        raise AssertionError(f"找不到 {cls}")
