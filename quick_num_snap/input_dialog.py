"""單行文字輸入視窗：改名、文字方塊與擷圖前命名共用。Enter 確定、Esc 取消，可用輸入法打中文。"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from . import studio as ui


def ask_text(
    parent: tk.Misc,
    scale: float,
    heading: str,
    initial: str,
    done: Callable[[str | None], object],
    *,
    height: int,
    title: str | None = None,
    submit: Callable[[str], str | None] | None = None,
    extras: Callable[[tk.Frame, tk.Entry], object] | None = None,
    bounds: tuple[int, int, int, int] | None = None,
) -> tk.Toplevel:
    """開啟輸入視窗並立即返回。

    done：視窗關閉後呼叫，參數是輸入的文字；取消時是 None。
    submit：按下確定時先執行，回傳錯誤訊息就留在視窗上讓使用者修改，回傳 None 才關閉。
    extras：在按鈕那一列的左側加入其他選項。
    bounds：給擷圖浮窗用，在這個螢幕範圍內顯示無標題列、最上層的精簡視窗；省略時是一般對話框。
    """
    s = scale
    dlg = tk.Toplevel(parent)
    dlg.configure(bg=ui.PANEL)
    dw, dh = int(440 * s), int(height * s)
    if bounds is None:
        dlg.title(title or heading)
        dlg.transient(parent)
        dlg.resizable(False, False)
        x = parent.winfo_rootx() + max(20, (parent.winfo_width() - dw) // 2)
        y = parent.winfo_rooty() + max(20, (parent.winfo_height() - dh) // 3)
    else:
        dlg.overrideredirect(True)
        dlg.attributes("-topmost", True)
        left, top, right, bottom = bounds
        x, y = left + (right - left - dw) // 2, top + (bottom - top - dh) // 3
    # 座標前固定用「+」：副螢幕的負座標須寫成 +-300
    dlg.geometry(f"{dw}x{dh}+{x}+{y}")

    border = max(1, int(round(s)))
    wrap = tk.Frame(dlg, bg=ui.PANEL, padx=int(20 * s), pady=int(14 * s),
                    highlightbackground=ui.LINE, highlightthickness=border)
    wrap.pack(fill="both", expand=True)
    tk.Label(wrap, text=heading, bg=ui.PANEL, fg=ui.TEXT, font=ui.font(s, 13, True),
             anchor="w").pack(fill="x", pady=(0, int(8 * s)))
    value = tk.StringVar(dlg, value=initial)
    entry = tk.Entry(wrap, textvariable=value, bg=ui.SURFACE, fg=ui.TEXT, insertbackground=ui.ACCENT,
                     selectbackground=ui.PRIMARY, selectforeground="#FFFFFF", relief="flat",
                     highlightbackground=ui.LINE, highlightcolor=ui.ACCENT,
                     highlightthickness=border, font=ui.font(s, 14))
    entry.pack(fill="x", ipady=int(4 * s))
    error = tk.StringVar(dlg)

    def close(confirmed: bool) -> str:
        text = value.get()
        if confirmed and submit is not None:
            message = submit(text)
            if message:
                error.set(message)
                entry.focus_set()
                return "break"
        dlg.destroy()
        done(text if confirmed else None)
        return "break"

    if bounds is None:
        row = tk.Frame(wrap, bg=ui.PANEL)
        row.pack(fill="x", pady=(int(10 * s), 0))
        # 按鈕先配置，過長的錯誤訊息只使用剩餘空間。
        ui.button(row, "確定 (Enter)", lambda: close(True), s, tone="primary").pack(
            side="right", padx=(int(8 * s), 0))
        ui.button(row, "取消 (Esc)", lambda: close(False), s).pack(side="right")
        if extras is not None:
            extras(row, entry)
        tk.Label(row, textvariable=error, bg=ui.PANEL, fg="#F87171", font=ui.font(s, 12),
                 anchor="w").pack(side="left")

    entry.bind("<Return>", lambda _e: close(True))
    entry.bind("<KP_Enter>", lambda _e: close(True))
    dlg.bind("<Escape>", lambda _e: close(False))
    dlg.protocol("WM_DELETE_WINDOW", lambda: close(False))
    if bounds is None:
        dlg.grab_set()
    else:
        dlg.focus_force()
    entry.focus_set()
    entry.selection_range(0, "end")
    return dlg
