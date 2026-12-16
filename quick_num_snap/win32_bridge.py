from __future__ import annotations

import ctypes
from ctypes import wintypes
import io
import queue
import threading
import time
from typing import Callable

from PIL import Image, ImageDraw, ImageFont, ImageGrab

from . import __version__


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
shell32 = ctypes.windll.shell32
imm32 = ctypes.windll.imm32

# --- 64-bit 安全型別宣告 ---
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
imm32.ImmAssociateContextEx.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.DWORD]
imm32.ImmAssociateContextEx.restype = wintypes.BOOL
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.UnregisterClassW.restype = wintypes.BOOL
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wintypes.BOOL
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    WPARAM,
    LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
user32.SendMessageTimeoutW.restype = LRESULT
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HICON
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    ctypes.c_void_p,
]
user32.TrackPopupMenu.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.DestroyMenu.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, WPARAM, LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL

# 常數定義
GMEM_MOVEABLE = 0x0002
CF_DIB = 8
CF_UNICODETEXT = 13

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_TRIGGER_CAPTURE = WM_USER + 21
WM_OPEN_HISTORY = WM_USER + 22
WM_QUERY_VERSION = WM_USER + 23  # 回傳 APP_VERSION_CODE；1.1.0 以前不認得此訊息，會回傳 0

WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_TIMER = 0x0113
WM_RBUTTONUP = 0x0205
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104

WH_KEYBOARD_LL = 13
VK_SNAPSHOT = 0x2C
VK_CONTROL = 0x11
VK_MODIFIERS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, 左右 Win
VK_SHIFT = 0x10

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x0000
MF_POPUP = 0x0010
MF_SEPARATOR = 0x0800

ID_TRAY_CAPTURE = 1001
ID_TRAY_HISTORY = 1002
ID_TRAY_OPEN_DIR = 1003
ID_TRAY_EXIT = 1004
ID_TRAY_WINDOW = 1005
ID_TRAY_SCREEN = 1006
ID_TRAY_REPEAT = 1007
ID_TRAY_PIN_LATEST = 1008
ID_TRAY_CANCEL_DELAY = 1009
ID_TRAY_HOTKEY_SETTINGS = 1010
ID_TRAY_DELAY_BASE = 1100  # 1100 + 秒數：延遲擷圖
TRAY_DELAY_CHOICES = (3, 5, 10)
TIMER_TRAY_SINGLE_CLICK = 1

HOTKEY_ID_PRTSC = 1
HOTKEY_ID_CTRL_PRTSC = 2
HOTKEY_ID_BACKUP = 3
# 額外擷圖方式的選用熱鍵（預設全部不綁定）。WM_HOTKEY 的 wParam 是註冊時的編號。
HOTKEY_ID_COMMANDS = {4: "capture_window", 5: "capture_screen", 6: "capture_repeat", 7: "capture_delay"}

# 擷圖類指令：擷圖進行中（含延遲倒數）一律忽略，避免疊出第二個擷圖畫面。
CAPTURE_COMMANDS = ("capture", "capture_window", "capture_screen", "capture_repeat", "capture_delay")

ERROR_ALREADY_EXISTS = 183
SMTO_ABORTIFHUNG = 0x0002


def _version_code(version: str) -> int:
    major, minor, patch = (int(part) for part in version.split("."))
    return major * 1_000_000 + minor * 1_000 + patch


APP_VERSION_CODE = _version_code(__version__)


def enable_per_monitor_dpi_awareness() -> None:
    """開啟 Windows Per-Monitor DPI Awareness V2，確保雙螢幕與 125%/150%/200% 縮放 1:1 不偏移。"""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def get_system_dpi_scale() -> float:
    """取得系統 DPI 縮放倍率（例如 1080p 100% -> 1.0；4K 200% 192 DPI -> 2.0）。"""
    try:
        dpi = int(user32.GetDpiForSystem())
        if dpi > 0:
            return max(1.0, min(3.5, dpi / 96.0))
    except Exception:
        pass
    return 1.0


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if vw <= 0 or vh <= 0:
        vw = int(user32.GetSystemMetrics(0))
        vh = int(user32.GetSystemMetrics(1))
    return vx, vy, vw, vh


def grab_virtual_screen() -> tuple[Image.Image, tuple[int, int, int, int]]:
    rect = get_virtual_screen_rect()
    try:
        img = ImageGrab.grab(all_screens=True)
    except TypeError:
        img = ImageGrab.grab()
    return img.convert("RGB"), rect


def monitor_bounds(
    x: int, y: int, desktop: tuple[int, int, int, int], *, work_area: bool = False
) -> tuple[int, int, int, int]:
    """回傳最接近指定實體像素的螢幕範圍，並裁到目前的虛擬桌面。"""
    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    handle = user32.MonitorFromPoint(wintypes.POINT(x, y), 2)
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    if handle and user32.GetMonitorInfoW(handle, ctypes.byref(info)):
        rect = info.work if work_area else info.monitor
        l, t = max(desktop[0], rect.left), max(desktop[1], rect.top)
        r, b = min(desktop[2], rect.right), min(desktop[3], rect.bottom)
        if r > l and b > t:
            return l, t, r, b
    return desktop


def cursor_position() -> tuple[int, int] | None:
    """滑鼠游標的實體像素座標（虛擬桌面座標系）。"""
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


# 這些是系統殼層的視窗（工作列、桌面、通知區溢位、開始功能表），擷取「目前視窗」時要略過。
_SHELL_WINDOW_CLASSES = frozenset({
    "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland", "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow",
})


def _window_frame_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """視窗在畫面上看得到的範圍（實體像素）。DWM 範圍不含 Windows 10/11 的隱形縮放邊框。"""
    rect = wintypes.RECT()
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        # DWMWA_EXTENDED_FRAME_BOUNDS = 9；本程式開了 Per-Monitor DPI V2，回傳的就是實體像素
        ok = dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0
    except Exception:
        ok = False
    if not ok:
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
    if rect.right - rect.left < 10 or rect.bottom - rect.top < 10:
        return None
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _is_capturable_window(hwnd: int, own_pid: int) -> bool:
    h = wintypes.HWND(hwnd)
    if not user32.IsWindowVisible(h) or user32.IsIconic(h):
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    if pid.value == own_pid:
        return False  # 本程式自己的編輯器、釘選圖與系統匣視窗
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    if user32.GetWindowLongW(h, -20) & 0x00000080:  # GWL_EXSTYLE / WS_EX_TOOLWINDOW
        return False
    name = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, name, len(name))
    if name.value in _SHELL_WINDOW_CLASSES:
        return False
    cloaked = wintypes.DWORD()
    try:
        # DWMWA_CLOAKED = 14：其他虛擬桌面或背景 UWP 視窗
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 \
                and cloaked.value:
            return False
    except Exception:
        pass
    return True


def active_window_rect() -> tuple[int, int, int, int] | None:
    """
    要擷取的「目前視窗」範圍（實體像素，left, top, right, bottom）。
    用熱鍵觸發時就是前景視窗；從系統匣選單觸發時前景是工作列，改取 Z 順序最上面的一般應用程式視窗。
    找不到時回傳 None，由呼叫端改用一般框選。
    """
    own_pid = int(kernel32.GetCurrentProcessId())
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetTopWindow.argtypes = [wintypes.HWND]
    user32.GetTopWindow.restype = wintypes.HWND
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND

    fg = user32.GetForegroundWindow()
    if fg:
        fg = user32.GetAncestor(fg, 2) or fg  # GA_ROOT
        if _is_capturable_window(fg, own_pid):
            return _window_frame_rect(fg)
    hwnd = user32.GetTopWindow(None)
    for _ in range(4096):  # 防呆：Z 順序在走訪期間變動也不會無限迴圈
        if not hwnd:
            break
        if _is_capturable_window(hwnd, own_pid):
            rect = _window_frame_rect(hwnd)
            if rect is not None:
                return rect
        hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT
    return None


def set_ime_enabled(hwnd: int, enabled: bool) -> None:
    """開關視窗的輸入法。注音等輸入法開著時，數字與 P／H／B 快捷鍵會被吃掉，因此畫布取得焦點時要關閉。"""
    iace_default = 0x0010
    # Tk 的鍵盤焦點落在畫布與最外層視窗之間的某一層，因此從畫布往上每一層都要設定
    target: int | None = hwnd
    while target:
        imm32.ImmAssociateContextEx(target, None, iace_default if enabled else 0)
        target = user32.GetParent(target)


def _open_clipboard_with_retry(retries: int = 6, delay_sec: float = 0.02) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay_sec)
    return False


def copy_image_to_clipboard(image: Image.Image) -> bool:
    """將 PIL.Image 以標準 CF_DIB 寫入 Windows 剪貼簿，可直接 Ctrl+V 貼到任何軟體。"""
    rgb = image.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="BMP")
    dib_bytes = buf.getvalue()[14:]  # 去掉 14-byte BITMAPFILEHEADER 即為 CF_DIB

    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_bytes))
    if not h_mem:
        return False

    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return False

    try:
        ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
    finally:
        kernel32.GlobalUnlock(h_mem)

    if not _open_clipboard_with_retry():
        kernel32.GlobalFree(h_mem)
        return False

    try:
        user32.EmptyClipboard()
        res = user32.SetClipboardData(CF_DIB, h_mem)
        if not res:
            kernel32.GlobalFree(h_mem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def copy_text_to_clipboard(text: str) -> bool:
    """將 UTF-16LE 文字寫入 Windows 剪貼簿。"""
    encoded = (text or "").replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\x00\x00"
    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not h_mem:
        return False

    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return False

    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        kernel32.GlobalUnlock(h_mem)

    if not _open_clipboard_with_retry():
        kernel32.GlobalFree(h_mem)
        return False

    try:
        user32.EmptyClipboard()
        res = user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        if not res:
            kernel32.GlobalFree(h_mem)
            return False
        return True
    finally:
        user32.CloseClipboard()


_kernel32_err = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32_err.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32_err.CreateMutexW.restype = wintypes.HANDLE
_kernel32_err.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32_err.CloseHandle.restype = wintypes.BOOL


class SingleInstanceMutex:
    def __init__(self, name: str = "Local\\QuickNumSnap_Singleton_v1") -> None:
        self.name = name
        ctypes.set_last_error(0)
        self.handle = _kernel32_err.CreateMutexW(None, False, name)
        error = ctypes.get_last_error()
        if not self.handle:
            raise ctypes.WinError(error)
        self.already_running = error == ERROR_ALREADY_EXISTS

    def close(self) -> None:
        if self.handle:
            _kernel32_err.CloseHandle(self.handle)
            self.handle = None


def signal_existing_instance_capture(window_title: str = "QuickNumSnap_TrayHost_v1") -> bool:
    hwnd = user32.FindWindowW("QuickNumSnapTrayWndClass", window_title)
    if hwnd:
        return bool(user32.PostMessageW(hwnd, WM_TRIGGER_CAPTURE, 0, 0))
    return False


def _resident_has_editor(hwnd: int) -> bool:
    """舊版不會回報編輯狀態。只要同程序有標註或編輯視窗，就不代替使用者結束。"""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return True
    found = False
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, LPARAM)

    @callback
    def check(other, _):
        nonlocal found
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(other, ctypes.byref(owner))
        if owner.value == pid.value and other != hwnd:
            title = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(wintypes.HWND(other), title, len(title))
            # 常駐版按 X 只會隱藏編輯器，仍可能留著打到一半的數字。
            if user32.IsWindowVisible(wintypes.HWND(other)) or title.value == "Quick Num Snap":
                found = True
                return False
        return True

    return not user32.EnumWindows(check, 0) or found


def replace_older_instance(
    my_version: int = APP_VERSION_CODE,
    window_title: str = "QuickNumSnap_TrayHost_v1",
    timeout_sec: float = 10.0,
) -> bool:
    """
    若常駐中的是舊版，請它正常結束並等它離開，讓剛開啟的新版接手；回傳是否已可接手。
    少了這一步，使用者下載新版後直接雙擊，叫出來的仍會是還留在系統匣的舊版。
    """
    hwnd = user32.FindWindowW("QuickNumSnapTrayWndClass", window_title)
    if not hwnd:
        return False
    running_version = ctypes.c_size_t(0)
    answered = user32.SendMessageTimeoutW(
        hwnd, WM_QUERY_VERSION, 0, 0, SMTO_ABORTIFHUNG, 2000, ctypes.byref(running_version)
    )
    if not answered or running_version.value >= my_version:
        return False

    if _resident_has_editor(hwnd):
        raise RuntimeError("舊版仍有編輯或擷圖視窗。請先儲存，從系統匣結束舊版，再開啟新版。")
    if not user32.PostMessageW(hwnd, WM_COMMAND, ID_TRAY_EXIT, 0):
        raise RuntimeError("無法通知舊版結束，請確認兩個程式的執行權限。")
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not user32.FindWindowW("QuickNumSnapTrayWndClass", window_title):
            return True
        time.sleep(0.05)
    raise RuntimeError("等候舊版結束逾時，請稍後再試。")


def signal_existing_instance_history(window_title: str = "QuickNumSnap_TrayHost_v1") -> bool:
    hwnd = user32.FindWindowW("QuickNumSnapTrayWndClass", window_title)
    if hwnd:
        return bool(user32.PostMessageW(hwnd, WM_OPEN_HISTORY, 0, 0))
    return False


# --- Win32 結構體（Tray Icon / Window Class / Keyboard Hook）---
class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class BITMAPV5HEADER(ctypes.Structure):
    _fields_ = [
        ("bV5Size", wintypes.DWORD),
        ("bV5Width", wintypes.LONG),
        ("bV5Height", wintypes.LONG),
        ("bV5Planes", wintypes.WORD),
        ("bV5BitCount", wintypes.WORD),
        ("bV5Compression", wintypes.DWORD),
        ("bV5SizeImage", wintypes.DWORD),
        ("bV5XPelsPerMeter", wintypes.LONG),
        ("bV5YPelsPerMeter", wintypes.LONG),
        ("bV5ClrUsed", wintypes.DWORD),
        ("bV5ClrImportant", wintypes.DWORD),
        ("bV5RedMask", wintypes.DWORD),
        ("bV5GreenMask", wintypes.DWORD),
        ("bV5BlueMask", wintypes.DWORD),
        ("bV5AlphaMask", wintypes.DWORD),
        ("bV5CSType", wintypes.DWORD),
        ("bV5Endpoints", ctypes.c_byte * 36),
        ("bV5GammaRed", wintypes.DWORD),
        ("bV5GammaGreen", wintypes.DWORD),
        ("bV5GammaBlue", wintypes.DWORD),
        ("bV5Intent", wintypes.DWORD),
        ("bV5ProfileData", wintypes.DWORD),
        ("bV5ProfileSize", wintypes.DWORD),
        ("bV5Reserved", wintypes.DWORD),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


def _create_tray_hicon(label: str = "1") -> wintypes.HICON:
    """動態繪製鮮明紅底白字圓角系統匣圖示（平時是『1』，延遲擷圖時顯示倒數秒數），失敗時退回系統預設圖示。"""
    try:
        size = 32
        hi = 128
        img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((8, 8, hi - 8, hi - 8), radius=28, fill=(229, 57, 53, 255), outline=(255, 255, 255, 255), width=8)
        try:
            f = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", 76 if len(label) < 2 else 58)
        except Exception:
            f = ImageFont.load_default()
        bbox = d.textbbox((0, 0), label, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text(((hi - tw) / 2 - bbox[0], (hi - th) / 2 - bbox[1]), label, font=f, fill=(255, 255, 255, 255))
        small = img.resize((size, size), Image.Resampling.LANCZOS)

        # RGBA -> BGRA
        r, g, b, a = small.split()
        bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()

        bmi = BITMAPV5HEADER()
    except Exception:
        return user32.LoadIconW(None, ctypes.c_void_p(32512))

    try:
        bmi.bV5Size = ctypes.sizeof(BITMAPV5HEADER)
        bmi.bV5Width = size
        bmi.bV5Height = -size  # top-down
        bmi.bV5Planes = 1
        bmi.bV5BitCount = 32
        bmi.bV5Compression = 3  # BI_BITFIELDS
        bmi.bV5RedMask = 0x00FF0000
        bmi.bV5GreenMask = 0x0000FF00
        bmi.bV5BlueMask = 0x000000FF
        bmi.bV5AlphaMask = 0xFF000000

        hdc = user32.GetDC(None)
        bits_ptr = ctypes.c_void_p()
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(BITMAPV5HEADER),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        hbm_color = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        user32.ReleaseDC(None, hdc)

        if not hbm_color or not bits_ptr.value:
            return user32.LoadIconW(None, ctypes.c_void_p(32512))

        ctypes.memmove(bits_ptr.value, bgra, len(bgra))
        gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
        gdi32.CreateBitmap.restype = wintypes.HBITMAP
        hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)

        ii = ICONINFO()
        ii.fIcon = True
        ii.hbmMask = hbm_mask
        ii.hbmColor = hbm_color

        user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
        user32.CreateIconIndirect.restype = wintypes.HICON
        hicon = user32.CreateIconIndirect(ctypes.byref(ii))

        gdi32.DeleteObject(hbm_color)
        gdi32.DeleteObject(hbm_mask)
        if hicon:
            return hicon
    except Exception:
        pass
    return user32.LoadIconW(None, ctypes.c_void_p(32512))


def parse_hotkey_spec(spec: str) -> tuple[int, int] | None:
    """解析例如 'Ctrl+Shift+S'、'F9' 為 (modifiers, vk_code)。"""
    if not spec or not spec.strip():
        return None
    parts = [p.strip().upper() for p in spec.split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    key_part = parts[-1]
    for mod in parts[:-1]:
        if mod in {"CTRL", "CONTROL"}:
            mods |= MOD_CONTROL
        elif mod == "ALT":
            mods |= MOD_ALT
        elif mod == "SHIFT":
            mods |= MOD_SHIFT
        elif mod in {"WIN", "WINDOWS"}:
            mods |= MOD_WIN

    if len(key_part) == 1 and "A" <= key_part <= "Z":
        return mods, ord(key_part)
    if len(key_part) == 1 and "0" <= key_part <= "9":
        return mods, ord(key_part)
    if key_part.startswith("F") and key_part[1:].isdigit():
        fn = int(key_part[1:])
        if 1 <= fn <= 24:
            return mods, 0x70 + (fn - 1)
    if key_part in {"PRTSC", "PRINTSCREEN", "SNAPSHOT"}:
        return mods, VK_SNAPSHOT
    if key_part in NAMED_KEYS:
        return mods, NAMED_KEYS[key_part]
    return None


# 快捷鍵設定可錄製的其他按鍵（名稱一律大寫比對）
NAMED_KEYS = {
    "PAUSE": 0x13, "SCROLLLOCK": 0x91, "INSERT": 0x2D, "DELETE": 0x2E, "HOME": 0x24, "END": 0x23,
    "PAGEUP": 0x21, "PAGEDOWN": 0x22, "SPACE": 0x20,
}


class _PrintScreenState:
    """只在 PrintScreen 事件更新狀態。持續的自動重複會刷新時間，漏收放開事件可自行恢復。"""

    def __init__(self) -> None:
        self.last_down: int | None = None

    def handle(self, hwnd: int, message: int, timestamp: int) -> bool:
        if message in (WM_KEYDOWN, WM_SYSKEYDOWN):
            # 鍵盤事件時間為 32 位元毫秒，跨越回捲點仍可正確計算。
            if self.last_down is not None and ((timestamp - self.last_down) & 0xFFFFFFFF) <= 1500:
                self.last_down = timestamp
                return True
            self.last_down = None
            if any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in VK_MODIFIERS):
                return False
            if user32.PostMessageW(hwnd, WM_TRIGGER_CAPTURE, 0, 0):
                self.last_down = timestamp
                return True
        elif self.last_down is not None:
            self.last_down = None
            return True
        return False


class Win32TrayAndHotkeyHost:
    """獨立 Win32 訊息執行緒：負責常駐右下角系統匣與全域 PrintScreen 熱鍵攔截。"""

    def __init__(
        self,
        command_queue: queue.Queue[str],
        use_print_screen: bool = True,
        backup_hotkey: str = "Ctrl+Shift+S",
        is_busy_fn: Callable[[], bool] | None = None,
        command_hotkeys: dict[str, str] | None = None,
    ) -> None:
        self.command_queue = command_queue
        self.use_print_screen = use_print_screen
        self.backup_hotkey = backup_hotkey
        self.is_busy_fn = is_busy_fn or (lambda: False)
        # 指令名稱 → 熱鍵字串，例如 {"capture_window": "Ctrl+Alt+W"}；空字串代表不綁定
        self.command_hotkeys = dict(command_hotkeys or {})
        self.failed_hotkeys: list[str] = []
        self._countdown: int | None = None
        self._icon_cache: dict[str, wintypes.HICON] = {}

        self._hwnd: wintypes.HWND | None = None
        self._hicon: wintypes.HICON | None = None
        self._hook_handle: wintypes.HHOOK | None = None
        self._wndproc_ref: WNDPROC | None = None
        self._hookproc_ref: HOOKPROC | None = None
        self._nid: NOTIFYICONDATAW | None = None
        self._thread: threading.Thread | None = None
        self._started_event = threading.Event()
        self.prtsc_mode: str = "disabled"

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="Win32TrayHost")
        self._thread.start()
        self._started_event.wait(timeout=2.5)

    def _emit(self, cmd: str) -> None:
        if cmd.split(":")[0] in CAPTURE_COMMANDS and self.is_busy_fn():
            return
        self.command_queue.put(cmd)

    def _icon(self, label: str) -> wintypes.HICON:
        if label not in self._icon_cache:
            self._icon_cache[label] = _create_tray_hicon(label)
        return self._icon_cache[label]

    def set_countdown(self, seconds: int | None) -> None:
        """延遲擷圖倒數時把系統匣圖示換成剩餘秒數；None 恢復原本圖示。不開任何視窗，才不會關掉使用者打開的選單。"""
        self._countdown = seconds
        if not self._hwnd or not self._nid:
            return
        try:
            label = "1" if seconds is None else str(seconds)
            self._nid.uFlags = NIF_ICON | NIF_TIP
            self._nid.hIcon = self._icon(label)
            tip = self._default_tip() if seconds is None else f"Quick Num Snap — {seconds} 秒後擷圖（右鍵可取消）"
            self._nid.szTip = tip[:127]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def _default_tip(self) -> str:
        keys = self._capture_label().strip() or "系統匣圖示"
        return f"Quick Num Snap — 按 {keys} 擷圖標號+文字辨識"

    def _capture_label(self) -> str:
        keys = ["PrintScreen"] if self.use_print_screen else []
        if self.backup_hotkey.strip() and "capture" not in self.failed_hotkeys:
            keys.append(self.backup_hotkey.strip())
        return f"\t{'／'.join(keys)}" if keys else ""

    def _hotkey_label(self, cmd: str) -> str:
        spec = (self.command_hotkeys.get(cmd) or "").strip()
        return f"\t{spec}" if spec and cmd not in self.failed_hotkeys else ""

    def show_balloon(self, title: str, message: str) -> None:
        if not self._hwnd or not self._nid:
            return
        try:
            self._nid.uFlags = NIF_INFO
            self._nid.szInfoTitle = title[:63]
            self._nid.szInfo = message[:255]
            self._nid.dwInfoFlags = 0x00000001  # NIIF_INFO
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def _show_context_menu(self, hwnd: wintypes.HWND) -> None:
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_CAPTURE, "立即擷圖" + self._capture_label())
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_WINDOW, "擷取目前視窗" + self._hotkey_label("capture_window"))
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_SCREEN, "擷取整個螢幕" + self._hotkey_label("capture_screen"))
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_REPEAT, "重複上次框選範圍" + self._hotkey_label("capture_repeat"))
            if self._countdown is not None:
                user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_CANCEL_DELAY, f"取消延遲擷圖（剩 {self._countdown} 秒）")
            else:
                delay_menu = user32.CreatePopupMenu()
                if delay_menu:
                    for sec in TRAY_DELAY_CHOICES:
                        user32.AppendMenuW(delay_menu, MF_STRING, ID_TRAY_DELAY_BASE + sec, f"{sec} 秒後擷圖")
                    # 子選單隨主選單一起由 DestroyMenu 釋放
                    user32.AppendMenuW(hmenu, MF_POPUP, delay_menu, "延遲擷圖（方便抓選單）")
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_PIN_LATEST, "釘選最新擷圖到桌面最上層")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_HISTORY, "檢視暫存圖文紀錄")
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_HOTKEY_SETTINGS, "快捷鍵設定…")
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_OPEN_DIR, "開啟暫存資料夾 (captures)")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, ID_TRAY_EXIT, "結束 Quick Num Snap")

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(
                hmenu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            user32.PostMessageW(hwnd, 0, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)

    def _run_loop(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        class_name = "QuickNumSnapTrayWndClass"
        window_title = "QuickNumSnap_TrayHost_v1"

        # 雙擊的訊息順序是 DOWN, UP, DBLCLK, UP：單擊需等過雙擊時限才算數，雙擊後的 UP 也要忽略
        ignore_next_up = False

        def _wnd_proc(hwnd: wintypes.HWND, msg: int, wparam: int, lparam: int) -> int:
            nonlocal ignore_next_up
            if msg == WM_HOTKEY:
                self._emit(HOTKEY_ID_COMMANDS.get(int(wparam), "capture"))
                return 0
            if msg == WM_TRIGGER_CAPTURE:
                self._emit("capture")
                return 0
            if msg == WM_OPEN_HISTORY:
                self._emit("history")
                return 0
            if msg == WM_QUERY_VERSION:
                return APP_VERSION_CODE
            if msg == WM_TRAYICON:
                event_code = lparam & 0xFFFF
                if event_code == WM_LBUTTONUP:
                    if ignore_next_up:
                        ignore_next_up = False
                    else:
                        user32.SetTimer(hwnd, TIMER_TRAY_SINGLE_CLICK, user32.GetDoubleClickTime(), None)
                elif event_code == WM_LBUTTONDBLCLK:
                    user32.KillTimer(hwnd, TIMER_TRAY_SINGLE_CLICK)
                    ignore_next_up = True
                    self._emit("history")
                elif event_code == WM_RBUTTONUP:
                    self._show_context_menu(hwnd)
                return 0
            if msg == WM_TIMER and wparam == TIMER_TRAY_SINGLE_CLICK:
                user32.KillTimer(hwnd, TIMER_TRAY_SINGLE_CLICK)
                self._emit("capture")
                return 0
            if msg == WM_COMMAND:
                cmd_id = wparam & 0xFFFF
                simple = {ID_TRAY_CAPTURE: "capture", ID_TRAY_WINDOW: "capture_window",
                          ID_TRAY_SCREEN: "capture_screen", ID_TRAY_REPEAT: "capture_repeat",
                          ID_TRAY_PIN_LATEST: "pin_latest", ID_TRAY_CANCEL_DELAY: "cancel_delay",
                          ID_TRAY_HOTKEY_SETTINGS: "hotkey_settings"}
                if cmd_id in simple:
                    self._emit(simple[cmd_id])
                elif ID_TRAY_DELAY_BASE < cmd_id <= ID_TRAY_DELAY_BASE + 60:
                    self._emit(f"capture_delay:{cmd_id - ID_TRAY_DELAY_BASE}")
                elif cmd_id == ID_TRAY_HISTORY:
                    self._emit("history")
                elif cmd_id == ID_TRAY_OPEN_DIR:
                    self._emit("open_dir")
                elif cmd_id == ID_TRAY_EXIT:
                    self._emit("exit")
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0,
            class_name,
            window_title,
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinst,
            None,
        )
        self._hwnd = hwnd
        self._hicon = self._icon("1")

        # 加入右下角系統匣圖示
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = self._default_tip()[:127]
        self._nid = nid
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

        # Windows 11 預設會用 PrintScreen 開「剪取工具」，且 RegisterHotKey 仍回報成功，按鍵卻收不到。
        # 因此優先用低階鍵盤 Hook 在系統之前攔下單獨的 PrintScreen；
        # 熱鍵仍一併註冊，涵蓋 Hook 收不到按鍵的情況（例如前景是系統管理員視窗）。
        if self.use_print_screen:
            ok_prtsc = bool(user32.RegisterHotKey(hwnd, HOTKEY_ID_PRTSC, MOD_NOREPEAT, VK_SNAPSHOT))
            state = _PrintScreenState()

            def _ll_kb_proc(n_code: int, wparam: int, lparam: int) -> int:
                if n_code >= 0:
                    kb = KBDLLHOOKSTRUCT.from_address(lparam)
                    if kb.vkCode == VK_SNAPSHOT and state.handle(hwnd, wparam, kb.time):
                        return 1
                return user32.CallNextHookEx(self._hook_handle, n_code, wparam, lparam)

            self._hookproc_ref = HOOKPROC(_ll_kb_proc)
            self._hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hookproc_ref, hinst, 0)
            self.prtsc_mode = "ll_hook" if self._hook_handle else ("hotkey" if ok_prtsc else "unavailable")

        parsed_backup = parse_hotkey_spec(self.backup_hotkey)
        if parsed_backup:
            b_mods, b_vk = parsed_backup
            if not user32.RegisterHotKey(hwnd, HOTKEY_ID_BACKUP, b_mods, b_vk):
                self.failed_hotkeys.append("capture")
        for hk_id, cmd in HOTKEY_ID_COMMANDS.items():
            parsed = parse_hotkey_spec(self.command_hotkeys.get(cmd, ""))
            if parsed and not user32.RegisterHotKey(hwnd, hk_id, parsed[0], parsed[1]):
                self.failed_hotkeys.append(cmd)  # 已被其他程式佔用：選單不顯示這組熱鍵

        self._started_event.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        # 清理資源
        if self._hook_handle:
            user32.UnhookWindowsHookEx(self._hook_handle)
            self._hook_handle = None
        user32.UnregisterHotKey(hwnd, HOTKEY_ID_PRTSC)
        user32.UnregisterHotKey(hwnd, HOTKEY_ID_CTRL_PRTSC)
        user32.UnregisterHotKey(hwnd, HOTKEY_ID_BACKUP)
        for hk_id in HOTKEY_ID_COMMANDS:
            user32.UnregisterHotKey(hwnd, hk_id)
        if self._nid:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
        # 不解除註冊的話，同一程序再次啟動會沿用這次的（已失效的）視窗程序
        user32.UnregisterClassW(class_name, hinst)

    def stop(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            if self._thread is not None:
                self._thread.join(timeout=2.0)  # 等圖示、熱鍵與鍵盤 Hook 都清乾淨
