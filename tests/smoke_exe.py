"""對「打包好的 EXE」做實機驗收：真的用滑鼠畫紅筆與螢光筆，再檢查存檔內容。

用法（只能在有桌面的 Windows 執行，過程中會接管滑鼠鍵盤）：
    python tests/smoke_exe.py dist/QuickNumSnap.exe [截圖輸出資料夾]

存在的理由：v1.1.0 的 EXE 比紅筆／螢光筆功能更早打包，光檢查「EXE 有沒有在」抓不到這種問題。
"""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import ImageGrab

user32 = ctypes.windll.user32
VK_CODES = {"P": 0x50, "H": 0x48, "ENTER": 0x0D}
MOUSE_DOWN, MOUSE_UP, KEY_UP = 0x0002, 0x0004, 0x0002


def press(key: str) -> None:
    vk = VK_CODES[key]
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(vk, 0, KEY_UP, 0)
    time.sleep(0.4)


def drag(x1: int, y1: int, x2: int, y2: int, steps: int = 20) -> None:
    user32.SetCursorPos(x1, y1)
    time.sleep(0.15)
    user32.mouse_event(MOUSE_DOWN, 0, 0, 0, 0)
    for i in range(1, steps + 1):
        user32.SetCursorPos(x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps)
        time.sleep(0.02)
    user32.mouse_event(MOUSE_UP, 0, 0, 0, 0)
    time.sleep(0.4)


def wait_for_overlay(timeout_sec: float = 60.0) -> None:
    """擷圖層會把整個桌面壓暗；以前景視窗覆蓋全螢幕作為已就緒的判斷。"""
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    rect = (ctypes.c_long * 4)()
    class_name = ctypes.create_unicode_buffer(64)
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        hwnd = user32.GetForegroundWindow()
        user32.GetClassNameW(hwnd, class_name, 64)
        if class_name.value == "TkTopLevel" and user32.GetWindowRect(hwnd, rect):
            if rect[2] - rect[0] >= sw and rect[3] - rect[1] >= sh:
                time.sleep(1.0)
                return
        time.sleep(0.2)
    raise SystemExit("FAIL：EXE 啟動後沒有出現擷圖畫面")


def main() -> int:
    exe = Path(sys.argv[1]).resolve()
    shots = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    user32.SetProcessDPIAware()

    # 複製到乾淨資料夾執行，避免讀到或弄髒使用者自己的 captures/
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        local_exe = Path(tmp) / exe.name
        shutil.copy2(exe, local_exe)
        proc = subprocess.Popen([str(local_exe), "--once"], cwd=tmp)
        try:
            wait_for_overlay()
            drag(100, 100, 700, 340)  # 框選擷圖範圍
            time.sleep(1.0)
            press("P")
            drag(150, 160, 600, 170)
            press("H")
            drag(150, 240, 600, 250)
            if shots:
                ImageGrab.grab().save(shots / "overlay.png")
            press("ENTER")

            layers: list[Path] = []
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not layers:
                layers = list((Path(tmp) / "captures" / ".layers").glob("*.layers.json"))
                time.sleep(0.3)
            time.sleep(1.5)
            if shots:
                ImageGrab.grab().save(shots / "editor.png")
                for png in (Path(tmp) / "captures").glob("*.png"):
                    shutil.copy2(png, shots / "saved_capture.png")
                for log in (Path(tmp) / "logs").glob("*.log"):
                    shutil.copy2(log, shots / log.name)
            if not layers:
                raise SystemExit("FAIL：按 Enter 後沒有產生任何標註圖層")
            kinds = [it["kind"] for it in json.loads(layers[0].read_text(encoding="utf-8"))["items"]]
        finally:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
            time.sleep(1.0)

    print("EXE 存下的圖層：", kinds)
    if kinds != ["pen", "highlighter"]:
        raise SystemExit("FAIL：預期剛好一筆紅筆與一筆螢光筆")
    print("PASS：EXE 的紅筆與螢光筆都可以使用")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
