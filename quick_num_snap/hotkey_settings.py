"""快捷鍵設定視窗：點一下欄位再按下想要的組合鍵即可錄製，儲存後寫入 config.json 並立即生效。"""

from __future__ import annotations

from dataclasses import replace
import tkinter as tk
from typing import Callable

from . import studio as ui
from .config import AppConfig
from .win32_bridge import get_system_dpi_scale, parse_hotkey_spec


# (設定欄位, 顯示名稱)。順序就是視窗上的順序。
HOTKEY_ROWS: tuple[tuple[str, str], ...] = (
    ("backup_hotkey", "框選擷圖（PrintScreen 以外再加一組）"),
    ("window_hotkey", "擷取目前視窗"),
    ("screen_hotkey", "擷取整個螢幕"),
    ("repeat_region_hotkey", "重複上次框選範圍"),
    ("delay_hotkey", "延遲擷圖"),
)

# Tk 在 Windows 上的修飾鍵狀態位元
_SHIFT, _CTRL, _ALT = 0x0001, 0x0004, 0x20000
_MODIFIER_KEYSYMS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
                     "Win_L", "Win_R", "Super_L", "Super_R", "Meta_L", "Meta_R", "Caps_Lock", "Num_Lock"}
_NAMED = {"Pause": "Pause", "Scroll_Lock": "ScrollLock", "Insert": "Insert", "Delete": "Delete",
          "Home": "Home", "End": "End", "Prior": "PageUp", "Next": "PageDown", "space": "Space",
          "Print": "PrintScreen"}


def hotkey_from_event(keysym: str, state: int) -> str | None:
    """把 Tk 的按鍵事件轉成設定字串（例如 'Ctrl+Alt+W'）。只按修飾鍵或不支援的按鍵時回傳 None。"""
    if keysym in _MODIFIER_KEYSYMS:
        return None
    if len(keysym) == 1 and keysym.isascii() and keysym.isalnum():
        key = keysym.upper()
    elif keysym.startswith("KP_") and keysym[3:].isdigit():
        key = keysym[3:]  # 九宮格數字視同一般數字鍵
    elif keysym[:1] == "F" and keysym[1:].isdigit() and 1 <= int(keysym[1:]) <= 24:
        key = keysym
    elif keysym in _NAMED:
        key = _NAMED[keysym]
    else:
        return None
    mods = [name for bit, name in ((_CTRL, "Ctrl"), (_ALT, "Alt"), (_SHIFT, "Shift")) if state & bit]
    return "+".join([*mods, key])


def validate_hotkeys(values: dict[str, str], use_print_screen: bool) -> str | None:
    """回傳錯誤說明；沒問題時回傳 None。"""
    seen: dict[tuple[int, int], str] = {}
    labels = dict(HOTKEY_ROWS)
    if use_print_screen:
        seen[parse_hotkey_spec("PrintScreen")] = "PrintScreen 框選擷圖"  # type: ignore[index]
    for field, spec in values.items():
        spec = spec.strip()
        if not spec:
            continue
        parsed = parse_hotkey_spec(spec)
        if parsed is None:
            return f"「{labels.get(field, field)}」的按鍵 {spec} 無法使用"
        mods, vk = parsed
        is_letter_or_digit = 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A or vk == 0x20
        if is_letter_or_digit and not (mods & 0x000B):  # 沒有 Ctrl／Alt／Win（Shift 不算）
            return f"「{labels.get(field, field)}」只用 {spec} 會讓平常打字時誤觸，請加上 Ctrl 或 Alt"
        if parsed in seen:
            return f"「{labels.get(field, field)}」和「{seen[parsed]}」都用了 {spec}"
        seen[parsed] = labels.get(field, field)
    return None


class HotkeySettingsDialog:
    """
    on_save(new_config) 由主程式負責寫入 config.json 並重新註冊熱鍵，
    回傳無法註冊（被其他程式佔用）的欄位名稱清單；空清單代表全部生效，視窗自動關閉。
    """

    def __init__(
        self,
        root: tk.Misc,
        config: AppConfig,
        on_save: Callable[[AppConfig], list[str]],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.on_save = on_save
        self.on_close = on_close
        self.closed = False
        self.values: dict[str, str] = {field: getattr(config, field) or "" for field, _ in HOTKEY_ROWS}
        self.recording: str | None = None
        self._fields: dict[str, tk.Label] = {}
        s = self.scale = max(1.0, get_system_dpi_scale())

        self.win = tk.Toplevel(root)
        self.win.title("Quick Num Snap — 快捷鍵設定")
        self.win.configure(bg=ui.PANEL)
        self.win.resizable(False, False)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.cancel)
        pad = round(14 * s)

        body = tk.Frame(self.win, bg=ui.PANEL, padx=pad, pady=pad)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="點一下右邊的欄位，再按下想要的組合鍵（Esc 取消錄製、Backspace 清除）",
                 bg=ui.PANEL, fg=ui.MUTED, font=ui.font(s, 12), anchor="w").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, pad))

        self.use_print_screen = tk.BooleanVar(value=config.use_print_screen)
        tk.Checkbutton(body, text="按 PrintScreen 框選擷圖", variable=self.use_print_screen,
                       bg=ui.PANEL, fg=ui.TEXT, selectcolor=ui.SURFACE, activebackground=ui.PANEL,
                       activeforeground=ui.TEXT, font=ui.font(s, 13), anchor="w",
                       command=self._refresh).grid(row=1, column=0, columnspan=3, sticky="w")

        for i, (field, label) in enumerate(HOTKEY_ROWS, start=2):
            tk.Label(body, text=label, bg=ui.PANEL, fg=ui.TEXT, font=ui.font(s, 13),
                     anchor="w").grid(row=i, column=0, sticky="w", pady=round(4 * s))
            box = tk.Label(body, bg=ui.SURFACE, fg=ui.TEXT, font=ui.font(s, 13, True), width=18,
                           anchor="w", padx=round(8 * s), pady=round(4 * s), cursor="hand2",
                           highlightthickness=max(1, round(s)), highlightbackground=ui.LINE, takefocus=1)
            box.grid(row=i, column=1, sticky="we", padx=round(10 * s))
            box.bind("<Button-1>", lambda _e, f=field: self.start_recording(f))
            box.bind("<KeyPress>", lambda e, f=field: self._on_key(f, e))
            box.bind("<FocusOut>", lambda _e, f=field: self.recording == f and self.stop_recording())
            self._fields[field] = box
            ui.button(body, "清除", lambda f=field: self.set_value(f, ""), s, tone="quiet").grid(row=i, column=2)

        row = len(HOTKEY_ROWS) + 2
        tk.Label(body, text="延遲擷圖熱鍵的秒數", bg=ui.PANEL, fg=ui.TEXT, font=ui.font(s, 13),
                 anchor="w").grid(row=row, column=0, sticky="w", pady=round(4 * s))
        self.delay_var = tk.StringVar(value=str(config.delay_seconds()))
        self.delay_spin = tk.Spinbox(body, from_=1, to=60, textvariable=self.delay_var, width=5,
                                     font=ui.font(s, 13), bg=ui.SURFACE, fg=ui.TEXT,
                                     buttonbackground=ui.BUTTON, relief="flat")
        self.delay_spin.grid(row=row, column=1, sticky="w", padx=round(10 * s))

        self.status = tk.StringVar()
        self.status_lbl = tk.Label(body, textvariable=self.status, bg=ui.PANEL, fg="#F87171",
                                   font=ui.font(s, 12), anchor="w", justify="left",
                                   wraplength=round(560 * s))
        self.status_lbl.grid(row=row + 1, column=0, columnspan=3, sticky="w", pady=(pad, 0))

        buttons = tk.Frame(self.win, bg=ui.SURFACE, padx=pad, pady=round(10 * s))
        buttons.pack(fill="x")
        ui.button(buttons, "儲存", self.save, s, tone="primary").pack(side="right")
        ui.button(buttons, "取消", self.cancel, s).pack(side="right", padx=round(8 * s))
        ui.button(buttons, "全部清除", self.clear_all, s, tone="quiet").pack(side="left")

        self.win.bind("<Escape>", lambda _e: self.recording is None and self.cancel())
        self._refresh()
        self.win.update_idletasks()
        self.win.lift()
        self.win.focus_force()

    # ---------------- 錄製 ----------------
    def start_recording(self, field: str) -> None:
        self.recording = field
        self._refresh()
        self._fields[field].focus_set()

    def stop_recording(self) -> None:
        self.recording = None
        self._refresh()

    def _on_key(self, field: str, event: tk.Event) -> str:
        if self.recording != field:
            if event.keysym in ("Return", "space"):
                self.start_recording(field)
            return "break"
        if event.keysym == "Escape":
            self.stop_recording()
            return "break"
        if event.keysym in ("BackSpace",) and not (event.state & (_CTRL | _ALT)):
            self.set_value(field, "")
            return "break"
        spec = hotkey_from_event(event.keysym, int(event.state))
        if spec is not None:
            self.set_value(field, spec)
        return "break"

    def set_value(self, field: str, spec: str) -> None:
        self.values[field] = spec
        self.recording = None
        self.status.set("")
        self._refresh()

    def clear_all(self) -> None:
        for field in self.values:
            self.values[field] = ""
        self.recording = None
        self._refresh()

    def _refresh(self) -> None:
        for field, box in self._fields.items():
            if self.recording == field:
                box.configure(text="請按下組合鍵…", fg=ui.ACCENT, highlightbackground=ui.ACCENT)
            else:
                box.configure(text=self.values[field] or "（不使用）",
                              fg=ui.TEXT if self.values[field] else ui.MUTED, highlightbackground=ui.LINE)

    # ---------------- 儲存 ----------------
    def build_config(self) -> AppConfig | None:
        error = validate_hotkeys(self.values, self.use_print_screen.get())
        if error is None and not self.use_print_screen.get() and not self.values["backup_hotkey"].strip():
            error = "關掉 PrintScreen 時，請替「框選擷圖」設一組按鍵（或從系統匣圖示單擊擷圖也可以，但容易忘記）"
        try:
            delay = int(self.delay_var.get())
            if not 1 <= delay <= 60:
                raise ValueError
        except ValueError:
            error = error or "延遲秒數請填 1 到 60"
            delay = self.config.delay_seconds()
        if error:
            self.status.set(error)
            return None
        return replace(self.config, use_print_screen=self.use_print_screen.get(), capture_delay_sec=delay,
                       **{field: spec.strip() for field, spec in self.values.items()})

    def save(self) -> bool:
        new_cfg = self.build_config()
        if new_cfg is None:
            return False
        try:
            failed = self.on_save(new_cfg)
        except OSError as exc:
            self.status.set(f"無法寫入設定檔：{exc}")
            return False
        self.config = new_cfg
        if failed:
            labels = dict(HOTKEY_ROWS, capture="框選擷圖")
            names = "、".join(f"「{labels.get(f, f)}」" for f in failed)
            self.status.set(f"已儲存，但 {names} 的按鍵已被其他程式佔用，請換一組（功能仍可從系統匣選單使用）")
            return False
        self.close()
        return True

    def cancel(self) -> None:
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self.on_close:
            self.on_close()
