"""對「打包好的 EXE」做實機驗收：用真的滑鼠、鍵盤、剪貼簿與系統匣訊息操作一遍。

用法（只能在有桌面的 Windows 執行，過程中會接管滑鼠鍵盤，請先結束已常駐的 Quick Num Snap）：
    python tests/smoke_exe.py dist/QuickNumSnap.exe [截圖輸出資料夾] [舊版 EXE]

有提供舊版 EXE 時，會多驗收「舊版還常駐著就直接開新版」的升級情境。

存在的理由：v1.1.0 的 EXE 比紅筆／螢光筆功能更早打包，光檢查「EXE 有沒有在」抓不到這種問題。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable

from PIL import Image, ImageGrab

user32 = ctypes.windll.user32
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
user32.GetForegroundWindow.restype = wintypes.HWND

VK_ENTER, VK_ESC, VK_PRINTSCREEN = 0x0D, 0x1B, 0x2C
MOUSE_DOWN, MOUSE_UP, KEY_UP = 0x0002, 0x0004, 0x0002
WM_CLOSE, WM_COMMAND, WM_TRAYICON = 0x0010, 0x0111, 0x0414
WM_LBUTTONUP, WM_LBUTTONDBLCLK, ID_TRAY_EXIT = 0x0202, 0x0203, 1004

# 在固定位置顯示已知文字，讓 OCR 有明確的標準答案
TEXT_WINDOW = """
import ctypes, tkinter as tk
ctypes.windll.user32.SetProcessDPIAware()
r = tk.Tk(); r.overrideredirect(True); r.attributes('-topmost', True)
r.geometry('620x260+90+90'); r.configure(bg='white')
tk.Label(r, text='ORDER 12500\\nPORT 8080', bg='white', fg='black', font=('Segoe UI', 30)).pack(expand=True)
r.mainloop()
"""


def press(*vks: int) -> None:
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.05)
        user32.keybd_event(vk, 0, KEY_UP, 0)
        time.sleep(0.3)


def drag(x1: int, y1: int, x2: int, y2: int, steps: int = 20) -> None:
    user32.SetCursorPos(x1, y1)
    time.sleep(0.15)
    user32.mouse_event(MOUSE_DOWN, 0, 0, 0, 0)
    for i in range(1, steps + 1):
        user32.SetCursorPos(x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps)
        time.sleep(0.02)
    user32.mouse_event(MOUSE_UP, 0, 0, 0, 0)
    time.sleep(0.4)


def check(name: str, ok: object, detail: object = "") -> None:
    print("PASS" if ok else "FAIL", name, detail, flush=True)
    if not ok:
        raise SystemExit(f"FAIL：{name} {detail}")


def wait_until(cond: Callable[[], object], timeout_sec: float = 20.0) -> object:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        value = cond()
        if value:
            return value
        time.sleep(0.2)
    return None


def describe(hwnd: int | None) -> tuple[str, str, tuple[int, int]]:
    class_name, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
    rect = wintypes.RECT()
    h = wintypes.HWND(hwnd)
    user32.GetClassNameW(h, class_name, 64)
    user32.GetWindowTextW(h, title, 64)
    user32.GetWindowRect(h, ctypes.byref(rect))
    return class_name.value, title.value, (rect.right - rect.left, rect.bottom - rect.top)


def visible_windows() -> list[int]:
    found: list[int] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _collect(hwnd: int, _param: int) -> bool:
        if user32.IsWindowVisible(wintypes.HWND(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(proto(_collect), 0)
    return found


def overlay_hwnd() -> int | None:
    """擷圖畫面＝覆蓋整個螢幕的 Tk 視窗。"""
    screen = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
    for hwnd in visible_windows():
        class_name, _, (w, h) = describe(hwnd)
        if class_name == "TkTopLevel" and w >= screen[0] and h >= screen[1]:
            return hwnd
    return None


def overlay_open() -> bool:
    return overlay_hwnd() is not None


def overlay_has_focus() -> bool:
    """沒拿到焦點的話，使用者按的 P／H／Enter 會跑到別的程式。"""
    hwnd = overlay_hwnd()
    return hwnd is not None and hwnd == user32.GetForegroundWindow()


def window_report() -> str:
    return f"前景={describe(user32.GetForegroundWindow())} 可見={[describe(h) for h in visible_windows()]}"


def editor_hwnd() -> int | None:
    hwnd = user32.FindWindowW("TkTopLevel", "Quick Num Snap")
    return hwnd if hwnd and user32.IsWindowVisible(wintypes.HWND(hwnd)) else None


def tray_hwnd() -> int | None:
    return user32.FindWindowW("QuickNumSnapTrayWndClass", None)


def kinds_of(layers: Path) -> list[str]:
    return [it["kind"] for it in json.loads(layers.read_text(encoding="utf-8"))["items"]]


def kill(proc: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    time.sleep(1.0)


class Smoke:
    def __init__(self, exe: Path, work: Path, shots: Path | None) -> None:
        self.exe, self.work, self.shots = exe, work, shots
        self.captures = work / "captures"

    def shot(self, name: str) -> None:
        if self.shots:
            ImageGrab.grab().save(self.shots / f"{name}.png")

    def layer_files(self) -> set[Path]:
        return set((self.captures / ".layers").glob("*.layers.json"))

    def run_once_mode(self) -> None:
        """單次擷圖：四種標註工具。"""
        proc = subprocess.Popen([str(self.exe), "--once"], cwd=self.work)
        try:
            check("--once 出現擷圖畫面", wait_until(overlay_open, 60))
            time.sleep(1.0)
            drag(100, 100, 700, 340)
            time.sleep(1.0)
            press(ord("P"))
            drag(150, 160, 600, 170)
            press(ord("H"))
            drag(150, 240, 600, 250)
            press(ord("B"))
            drag(650, 140, 650, 140)
            user32.SetCursorPos(400, 310)
            time.sleep(0.3)
            press(ord("8"), ord("0"))
            self.shot("once_overlay")
            press(VK_ENTER)
            layers = wait_until(self.layer_files)
            check("Enter 後存下標註", layers)
            time.sleep(0.5)
            kinds = kinds_of(next(iter(layers)))
            check("紅筆、螢光筆、序號、數字都在", kinds == ["pen", "highlighter", "badge", "number"], kinds)
            check("自動開啟編輯視窗", wait_until(editor_hwnd))
            time.sleep(1.0)
            self.shot("once_editor")
        finally:
            kill(proc)

    def run_tray_mode(self) -> None:
        """常駐：PrintScreen、OCR、剪貼簿、系統匣雙擊、第二次啟動、結束。"""
        before = self.layer_files()
        text_win = subprocess.Popen([sys.executable, "-c", TEXT_WINDOW])
        proc = subprocess.Popen([str(self.exe)], cwd=self.work)
        try:
            check("常駐系統匣", wait_until(tray_hwnd, 60))
            time.sleep(4.0)  # 等 OCR 預熱與提示
            press(VK_PRINTSCREEN)
            opened = wait_until(overlay_open, 10)
            check("PrintScreen 叫出擷圖畫面", opened, "" if opened else window_report())
            focused = wait_until(overlay_has_focus, 3)
            check("擷圖畫面取得鍵盤焦點", focused, "" if focused else window_report())
            time.sleep(1.0)
            press(VK_ESC)
            check("Esc 取消擷圖", wait_until(lambda: not overlay_open()))

            press(VK_PRINTSCREEN)
            check("可以再次擷圖", wait_until(overlay_open))
            time.sleep(1.0)
            drag(100, 100, 700, 340)
            time.sleep(5.0)
            drag(650, 140, 650, 140)
            self.shot("tray_overlay")
            press(VK_ENTER)
            new = wait_until(lambda: self.layer_files() - before)
            check("擷圖已存檔", new)
            time.sleep(1.5)
            stem = next(iter(new)).name.removesuffix(".layers.json")
            png = self.captures / f"{stem}.png"
            with Image.open(png) as im:
                size = im.size
            check("圖片尺寸與選取範圍一致", size == (600, 240), size)
            clip = ImageGrab.grabclipboard()
            check("圖片已進剪貼簿", isinstance(clip, Image.Image) and clip.size == size, clip)
            text = wait_until(lambda: (self.captures / f"{stem}.txt").read_text(encoding="utf-8"), 10) or ""
            check("OCR 辨識出 12500 與 8080", "12500" in text and "8080" in text, repr(text))
            latest = (self.captures / "latest.txt").read_text(encoding="utf-8")
            check("latest.txt 是最新這張", latest == text)

            hwnd = wait_until(editor_hwnd)
            check("自動開啟編輯視窗", hwnd)
            time.sleep(1.0)
            self.shot("tray_editor")
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            check("關閉編輯視窗後仍常駐", wait_until(lambda: not editor_hwnd()) and proc.poll() is None)

            for code in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                user32.PostMessageW(tray_hwnd(), WM_TRAYICON, 1, code)
                time.sleep(0.08)
            time.sleep(2.0)
            check("雙擊系統匣開啟編輯視窗、不誤觸擷圖", editor_hwnd() and not overlay_open())

            user32.PostMessageW(editor_hwnd(), WM_CLOSE, 0, 0)
            wait_until(lambda: not editor_hwnd())
            subprocess.run([str(self.exe), "--history"], cwd=self.work, timeout=60, check=False)
            check("第二次啟動會沿用常駐程式", wait_until(editor_hwnd))

            user32.PostMessageW(editor_hwnd(), WM_CLOSE, 0, 0)
            wait_until(lambda: not editor_hwnd())
            subprocess.run([str(self.exe)], cwd=self.work, timeout=60, check=False)
            check("常駐中再開一次同版 EXE 會直接擷圖", wait_until(overlay_open) and proc.poll() is None)
            wait_until(overlay_has_focus, 3)
            press(VK_ESC)
            wait_until(lambda: not overlay_open())

            user32.PostMessageW(tray_hwnd(), WM_COMMAND, ID_TRAY_EXIT, 0)
            check("系統匣選單可正常結束", wait_until(lambda: proc.poll() is not None), proc.poll())
        finally:
            kill(text_win)
            kill(proc)

    def run_upgrade(self, old_exe: Path) -> None:
        """升級：使用者通常不會先結束舊版，就直接雙擊剛下載的新版。"""
        before = self.layer_files()
        old_dir = self.work / "old"
        old_dir.mkdir()
        old = subprocess.Popen([shutil.copy2(old_exe, old_dir / old_exe.name)], cwd=old_dir)
        new = None
        try:
            check("舊版常駐中", wait_until(tray_hwnd, 60))
            time.sleep(4.0)
            new = subprocess.Popen([str(self.exe)], cwd=self.work)
            took_over = wait_until(lambda: old.poll() is not None and tray_hwnd(), 40)
            self.shot("upgrade")
            check("新版接手常駐、舊版自動結束", took_over and new.poll() is None, (old.poll(), new.poll()))
            time.sleep(4.0)
            press(VK_PRINTSCREEN)
            check("升級後可擷圖", wait_until(overlay_open))
            time.sleep(1.0)
            drag(100, 100, 700, 340)
            time.sleep(1.0)
            press(ord("P"))
            drag(150, 160, 600, 170)
            press(VK_ENTER)
            layers = wait_until(lambda: self.layer_files() - before)
            check("升級後有存檔", layers)
            time.sleep(0.5)
            kinds = kinds_of(next(iter(layers)))
            check("升級後紅筆可用", kinds == ["pen"], kinds)
        finally:
            for proc in (old, new):
                if proc is not None:
                    kill(proc)


def main() -> int:
    exe = Path(sys.argv[1]).resolve()
    shots = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
    old_exe = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    user32.SetProcessDPIAware()

    # 複製到乾淨資料夾執行，避免讀到或弄髒使用者自己的 captures/
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp).resolve()
        local_exe = work / exe.name
        shutil.copy2(exe, local_exe)
        smoke = Smoke(local_exe, work, shots)
        try:
            smoke.run_once_mode()
            smoke.run_tray_mode()
            if old_exe is not None and old_exe.exists():
                smoke.run_upgrade(old_exe)
            else:
                print("SKIP 升級情境：沒有提供舊版 EXE")
        finally:
            smoke.shot("last")
            for log in (work / "logs").glob("*.log"):
                print(f"----- {log.name} -----\n" + log.read_text(encoding="utf-8", errors="replace")[-4000:])
    print("PASS：EXE 全部功能驗收通過")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
