"""擷圖浮窗與編輯器共用的標註操作（不依賴 Tkinter，可在任何平台單獨測試）。

座標一律使用圖片座標：擷圖浮窗以框選區域左上角為原點，編輯器以原圖左上角為原點。
視窗只負責座標轉換、畫面繪製，以及有效修改之後各自的處理（例如編輯器存檔並同步剪貼簿）。

復原紀錄只在「操作前後的圖層真的不同」時才新增，因此單純點選、拖回原點、
已到上限的縮放都不會消耗紀錄；一次完整拖曳或筆畫只會產生一筆紀錄。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

from .annotator import (
    DEFAULT_STROKE_COLORS, AnnotationItem, AnnotationSession, TextStyle, ToolMode, normalize_hex_color,
)

UNDO_LIMIT = 50
STROKE_TOOLS = ("pen", "highlighter")
# 拖曳兩點即完成的工具：各種方框、圓形框、箭頭、線條、馬賽克、裁切範圍，以及擷取成新圖的範圍。
SHAPE_TOOLS = ("rect", "ellipse", "arrow", "mosaic", "crop", "snip", "solid", "hlrect", "line")
LINE_TOOLS = ("arrow", "line")  # 以長度而非寬高判斷，Shift 鎖定 45 度
# 按住拖曳一定是畫新東西（不會抓起既有圖層）的工具
DRAW_TOOLS = STROKE_TOOLS + SHAPE_TOOLS
MAX_TYPING_LEN = 24
MAX_TEXT_LEN = 200
MIN_SHAPE_SIZE = 4.0
MIN_CROP_SIZE = 8.0
ERASE_STEP = 5.0  # 橡皮擦拖曳時每隔幾像素檢查一次，小於最細筆畫的點選範圍，快速拖過也不會漏掉

_NUMPAD = {
    "KP_0": "0", "KP_1": "1", "KP_2": "2", "KP_3": "3", "KP_4": "4",
    "KP_5": "5", "KP_6": "6", "KP_7": "7", "KP_8": "8", "KP_9": "9",
    "KP_Decimal": ".", "KP_Subtract": "-", "KP_Add": "+", "KP_Divide": "/",
}
_TOOL_KEYS: dict[str, ToolMode] = {
    "b": "badge", "v": "badge", "p": "pen", "r": "pen", "h": "highlighter", "m": "highlighter",
}
# 只在編輯視窗啟用的進階工具快捷鍵（擷圖畫面維持精簡）。字母避開既有的 B V P R H M 與 Ctrl 組合鍵。
EXTRA_TOOL_KEYS: dict[str, ToolMode] = {
    "u": "rect", "o": "ellipse", "a": "arrow", "t": "text", "x": "mosaic", "c": "crop",
    "n": "snip", "f": "solid", "y": "hlrect", "l": "line", "e": "eraser",
    "g": "pan",
}
ARROW_KEYS = {"Left": (-1.0, 0.0), "Right": (1.0, 0.0), "Up": (0.0, -1.0), "Down": (0.0, 1.0)}


def key_modifiers(state: int) -> tuple[bool, bool]:
    """回傳 (Ctrl, Shift) 是否按住。"""
    return (int(state) & 0x0004) != 0, (int(state) & 0x0001) != 0


def typed_char(keysym: str, char: str) -> str:
    return _NUMPAD.get(keysym) or (char if char and len(char) == 1 else "")


def bracket_steps(keysym: str) -> int:
    # Tk 8.6 回報 bracketleft／bracketright，Tk 9 直接回報 [ ]
    if keysym in ("bracketright", "]"):
        return 1
    if keysym in ("bracketleft", "["):
        return -1
    return 0


@dataclass
class StrokeState:
    """畫到一半的筆畫。points 是實際取樣點，preview 是畫面上顯示的線（Shift 時為直線）。"""

    points: list[tuple[float, float]]
    preview: list[tuple[float, float]]


@dataclass
class ShapeState:
    """拖曳中的圖形或裁切範圍。end 已套用 Shift 限制（正方形、正圓或 45 度的箭頭與線條）。"""

    start: tuple[float, float]
    end: tuple[float, float]


@dataclass
class DragState:
    index: int
    offset: tuple[float, float]
    before: list[dict]  # 按下滑鼠時的圖層快照，放開時與目前比較決定是否算一次修改


@dataclass
class EraseState:
    """橡皮擦按住期間的狀態。under 是滑鼠底下尚未擦除的圖層，要先離開再碰到才會擦掉。"""

    before: list[dict]
    last: tuple[float, float]
    under: list[AnnotationItem]


@dataclass
class NumberInput:
    text: str
    pos: tuple[float, float]  # 圖片座標
    anchor: tuple[float, float]  # 開始輸入時的滑鼠位置（呼叫端座標），移開太遠就定案


class AnnotationEditor:
    """一張圖片上的標註互動狀態：工具、選取、拖曳、筆畫、數字輸入與復原紀錄。

    stroke、drag、erasing、typing 為 None 代表沒有進行中的操作。revision 每次有效修改加一，
    last_change 記錄最後一次修改的種類，呼叫端據此決定是否存檔及顯示的訊息。
    """

    def __init__(
        self,
        session: AnnotationSession,
        width: float = 0.0,
        height: float = 0.0,
        *,
        extra_tools: bool = False,
    ) -> None:
        self.tool: ToolMode = "badge"
        # 之後新畫筆畫的顏色。擷圖浮窗固定用預設的紅與黃，只有編輯視窗會更換。
        self.stroke_colors: dict[str, str] = dict(DEFAULT_STROKE_COLORS)
        self.revision = 0
        self.last_change = ""
        self.tool_keys: dict[str, ToolMode] = {**_TOOL_KEYS, **(EXTRA_TOOL_KEYS if extra_tools else {})}
        self.load(session, width, height)

    def load(self, session: AnnotationSession, width: float, height: float) -> None:
        """換成另一張圖片：清除選取、進行中的操作及復原紀錄，保留目前工具。"""
        self.session = session
        self.width, self.height = float(width), float(height)
        self._select_last()
        self.hover: int | None = None
        self.stroke: StrokeState | None = None
        self.shape: ShapeState | None = None
        self.drag: DragState | None = None
        self.erasing: EraseState | None = None
        self.typing: NumberInput | None = None
        # 文字工具點在空白處時記下位置，由視窗開輸入框，輸入完呼叫 add_text。
        self.text_request: tuple[float, float] | None = None
        # 擷取成新圖工具拉好範圍時記下 (x0, y0, x1, y1)，由視窗存成新的一張；目前這張不變。
        self.snip_request: tuple[int, int, int, int] | None = None
        self._undo: deque[list[dict]] = deque(maxlen=UNDO_LIMIT)

    @property
    def undo_count(self) -> int:
        return len(self._undo)

    # ---------------- 內部共用 ----------------
    def _commit(self, before: list[dict], change: str) -> bool:
        # to_list() 每次都建立新的 dict 與座標串列，快照之間不共用可變物件，不必 deepcopy。
        if self.session.to_list() == before:
            return False
        self._undo.append(before)
        self.revision += 1
        self.last_change = change
        return True

    def _select_last(self) -> None:
        items = self.session.items
        # 移動畫面工具不選取任何圖層，畫面上也不出現選取框。
        self.selected: int | None = len(items) - 1 if items and self.tool != "pan" else None

    def _clamp(self, x: float, y: float) -> tuple[float, float]:
        return max(0.0, min(self.width, x)), max(0.0, min(self.height, y))

    # ---------------- 滑鼠手勢 ----------------
    def press(self, x: float, y: float) -> None:
        """在圖片範圍內按下左鍵：開始筆畫、選取並準備拖曳既有圖層，或新增序號。"""
        self.finish_gesture()
        self.text_request = self.snip_request = None
        if self.tool == "pan":  # 只移動畫面，由視窗處理
            return
        if self.tool in STROKE_TOOLS:
            self.selected = None
            self.stroke = StrokeState([(x, y)], [(x, y)])
            return
        if self.tool in SHAPE_TOOLS:
            self.selected = None
            start = self._clamp(x, y)
            self.shape = ShapeState(start, start)
            return
        if self.tool == "eraser":
            self.selected = self.hover = None
            self.erasing = EraseState(self.session.to_list(), (x, y), [])
            hits = self.session.hits_at(x, y)
            # 單點只擦最上面那一筆；疊在底下的（例如馬賽克）不會因手抖一起消失。
            self.erasing.under = [self.session.items[i] for i in hits[1:]]
            if hits:
                self.session.remove_at(hits[0])
            return
        hit = self.session.hit_test(x, y)
        if hit is not None:
            item = self.session.items[hit]
            self.selected = hit
            self.drag = DragState(hit, (item.x - x, item.y - y), self.session.to_list())
            return
        if self.tool == "text":
            self.selected = None
            self.text_request = (x, y)
            return
        before = self.session.to_list()
        self.session.add_badge(x, y)
        self._select_last()
        self.hover = self.selected
        self._commit(before, "badge")

    def press_outside(self) -> None:
        self.finish_gesture()
        self.selected = None

    def drag_to(self, x: float, y: float, shift: bool = False) -> bool:
        """滑鼠按住移動。回傳畫面是否需要更新。"""
        if self.erasing is not None:
            return self._erase_to(x, y)
        if self.shape is not None:
            self.shape.end = self._constrain(self.shape.start, self._clamp(x, y), shift)
            return True
        if self.stroke is not None:
            x, y = self._clamp(x, y)
            pts = self.stroke.points
            sx, sy = pts[0]
            if shift:
                if abs(x - sx) >= abs(y - sy):
                    y = sy
                else:
                    x = sx
                self.stroke.preview = [(sx, sy), (x, y)]
            else:
                lx, ly = pts[-1]
                if (x - lx) ** 2 + (y - ly) ** 2 >= 2.25:
                    pts.append((x, y))
                self.stroke.preview = list(pts)
            return True
        if self.drag is not None and 0 <= self.drag.index < len(self.session.items):
            ox, oy = self.drag.offset
            self.session.items[self.drag.index].move_to(*self._clamp(x + ox, y + oy))
            return True
        return False

    def _erase_to(self, x: float, y: float) -> bool:
        """擦掉從上一個位置到這裡途中新碰到的每一筆標註。"""
        state = self.erasing
        if state is None:
            return False
        (lx, ly), count = state.last, len(self.session.items)
        steps = max(1, math.ceil(math.hypot(x - lx, y - ly) / ERASE_STEP))
        for n in range(1, steps + 1):
            hits = self.session.hits_at(lx + (x - lx) * n / steps, ly + (y - ly) * n / steps)
            under = []
            for idx in sorted(hits, reverse=True):  # 由後往前刪，前面的索引不會位移
                item = self.session.items[idx]
                if any(item is kept for kept in state.under):
                    under.append(item)
                else:
                    self.session.remove_at(idx)
            state.under = under
        state.last = (x, y)
        return len(self.session.items) != count

    def _constrain(self, start: tuple[float, float], end: tuple[float, float], shift: bool) -> tuple[float, float]:
        if not shift:
            return end
        sx, sy = start
        dx, dy = end[0] - sx, end[1] - sy
        if self.tool in LINE_TOOLS:  # 每 45 度一格
            angle = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
            length = math.hypot(dx, dy)
            return self._clamp(sx + math.cos(angle) * length, sy + math.sin(angle) * length)
        side = min(abs(dx), abs(dy))  # 正方形／正圓，取較短邊才不會超出圖片
        return sx + math.copysign(side, dx or 1.0), sy + math.copysign(side, dy or 1.0)

    def release(self) -> None:
        if self.shape is not None:
            self._finish_shape()
        elif self.stroke is not None:
            self._finish_stroke()
        else:
            self._end_drag()

    def _finish_shape(self) -> None:
        shape, self.shape = self.shape, None
        if shape is None or self.tool not in SHAPE_TOOLS:
            return
        (ax, ay), (bx, by) = shape.start, shape.end
        if self.tool == "snip":
            x0, x1 = sorted((int(round(ax)), int(round(bx))))
            y0, y1 = sorted((int(round(ay)), int(round(by))))
            if min(x1 - x0, y1 - y0) >= MIN_CROP_SIZE:
                self.snip_request = (x0, y0, x1, y1)
            return
        before = self.session.to_list()
        if self.tool == "crop":
            # 只點一下（沒拉出範圍）代表取消裁切，恢復完整圖片。
            if abs(bx - ax) < MIN_CROP_SIZE or abs(by - ay) < MIN_CROP_SIZE:
                self.session.set_crop(None, self.width, self.height)
            else:
                self.session.set_crop((ax, ay, bx, by), self.width, self.height)
            self._commit(before, "crop")
            return
        if self.tool in LINE_TOOLS:
            too_small = math.hypot(bx - ax, by - ay) < MIN_SHAPE_SIZE * 2
        else:
            too_small = abs(bx - ax) < MIN_SHAPE_SIZE or abs(by - ay) < MIN_SHAPE_SIZE
        if too_small:
            return
        if self.session.add_shape(self.tool, shape.start, shape.end) is not None:  # type: ignore[arg-type]
            self._select_last()
        self._commit(before, self.tool)

    def add_text(self, text: str, x: float, y: float, style: TextStyle | None = None) -> bool:
        """新增文字方塊（文字由視窗的輸入框取得，可輸入中文）。"""
        self.text_request = None
        before = self.session.to_list()
        if self.session.add_text(text[:MAX_TEXT_LEN], *self._clamp(x, y), style=style) is not None:
            self._select_last()
        return self._commit(before, "text")

    def set_text(self, index: int, text: str, style: TextStyle | None = None) -> bool:
        """修改既有文字方塊的內容與樣式；清空文字等同刪除該圖層。"""
        if not (0 <= index < len(self.session.items)) or self.session.items[index].kind != "text":
            return False
        cleaned = " ".join(str(text).split())[:MAX_TEXT_LEN]
        if not cleaned:
            return self.delete(index)
        before = self.session.to_list()
        item = self.session.items[index]
        item.text, item.style = cleaned, style
        self.selected = index
        return self._commit(before, "text")

    def _finish_stroke(self) -> None:
        stroke, self.stroke = self.stroke, None
        if stroke is None or self.tool not in STROKE_TOOLS:
            return
        before = self.session.to_list()
        if self.session.add_stroke(self.tool, stroke.preview or stroke.points,
                                   color=self.stroke_colors[self.tool]) is not None:
            self._select_last()
        self._commit(before, self.tool)

    def _end_drag(self) -> None:
        drag, self.drag = self.drag, None
        if drag is not None:
            self._commit(drag.before, "move")
        erasing, self.erasing = self.erasing, None
        if erasing is not None:  # 按下到放開之間擦掉的全部算一次修改
            self._commit(erasing.before, "erase")

    def finish_gesture(self) -> None:
        """結算所有進行中的操作（數字輸入、拖曳、筆畫）。漏收放開事件時也靠這裡收尾。"""
        self.commit_typing()
        self._end_drag()
        if self.stroke is not None:
            self._finish_stroke()
        if self.tool == "snip":
            self.shape = None  # 沒放開滑鼠就被打斷時放棄，不擅自多存一張圖
        if self.shape is not None:
            self._finish_shape()

    # ---------------- 工具與編輯指令 ----------------
    def set_tool(self, mode: ToolMode) -> None:
        self.commit_typing()
        self._end_drag()
        self.stroke = None  # 畫到一半切換工具：放棄未完成的筆畫或圖形
        self.shape = None
        self.text_request = self.snip_request = None
        self.tool = mode
        self.hover = None
        if mode == "pan":
            self.selected = None

    def color_target(self) -> tuple[str, str] | None:
        """目前可以換色的對象 (種類, 顏色)：使用畫筆時是之後的筆畫，其他工具則是選取中的筆畫圖層。"""
        if self.tool in STROKE_TOOLS:
            return self.tool, self.stroke_colors[self.tool]
        if self.tool == "badge" and self.selected is not None and self.selected < len(self.session.items):
            item = self.session.items[self.selected]
            if item.is_stroke():
                return item.kind, normalize_hex_color(item.color) or DEFAULT_STROKE_COLORS[item.kind]
        return None

    def set_color(self, color: str) -> bool:
        """換色。使用畫筆時只影響之後的筆畫（不算修改）；否則改選取中的筆畫圖層，可復原。回傳圖層是否有修改。"""
        self.finish_gesture()
        target = self.color_target()
        if target is None:
            return False
        if self.tool in STROKE_TOOLS:
            self.stroke_colors[self.tool] = color
            return False
        before = self.session.to_list()
        self.session.items[self.selected].color = color
        return self._commit(before, "color")

    def undo(self) -> None:
        """進行中的操作優先取消；否則還原上一筆有效修改。"""
        if self.stroke is not None or self.shape is not None:
            self.stroke = self.shape = None
            return
        if self.typing is not None:
            self.typing = None
            return
        self.hover = None
        if self.drag is not None:  # 拖曳中按 Ctrl+Z：放回原位，不動到既有紀錄
            before, self.drag = self.drag.before, None
            self.session.load_list(before)
            return
        if self.erasing is not None:  # 擦到一半按 Ctrl+Z：這次擦掉的全部放回來
            before, self.erasing = self.erasing.before, None
            self.session.load_list(before)
            return
        if self._undo:
            self.session.load_list(self._undo.pop())
            self._select_last()
            self.revision += 1
            self.last_change = "undo"

    def delete(self, index: int | None, *, select_last: bool = True) -> bool:
        self._end_drag()
        if index is None or not (0 <= index < len(self.session.items)):
            return False
        before = self.session.to_list()
        self.session.remove_at(index)
        if select_last:
            self._select_last()
        else:
            self.selected = None
        self.hover = None
        return self._commit(before, "delete")

    def remove_last(self) -> bool:
        if not self.session.items:
            return False
        return self.delete(len(self.session.items) - 1)

    def nudge(self, dx: float, dy: float) -> bool:
        if self.typing is not None or self.selected is None:
            return False
        self._end_drag()
        before = self.session.to_list()
        self.session.nudge_at(self.selected, dx, dy, self.width, self.height)
        self._commit(before, "nudge")
        return True

    def resize(self, index: int | None, steps: int) -> float:
        """調整指定圖層大小；沒有指定時只調整之後新增圖層的預設大小（不算修改）。"""
        if index is None:
            return self.session.adjust_scale(steps)
        self._end_drag()
        before = self.session.to_list()
        scale = self.session.adjust_scale(steps, target_index=index)
        self._commit(before, "resize")
        return scale

    def clear(self) -> None:
        self.finish_gesture()
        before = self.session.to_list()
        self.session.clear_all()
        self.selected = self.hover = None
        self._commit(before, "clear")

    # ---------------- 多位數字輸入 ----------------
    def type_char(self, ch: str, at: tuple[float, float], anchor: tuple[float, float]) -> bool:
        if self.typing is None:
            if ch not in AnnotationSession.ALLOWED_START_CHARS:
                return False
            self.typing = NumberInput(ch, at, anchor)
            return True
        if ch not in AnnotationSession.ALLOWED_BODY_CHARS or len(self.typing.text) >= MAX_TYPING_LEN:
            return False
        self.typing.text += ch
        return True

    def backspace_typing(self) -> bool:
        if self.typing is None:
            return False
        self.typing.text = self.typing.text[:-1]
        if not self.typing.text:
            self.typing = None
        return True

    def cancel_typing(self) -> bool:
        cancelled, self.typing = self.typing is not None, None
        return cancelled

    def commit_typing(self) -> None:
        typing, self.typing = self.typing, None
        if typing is None:
            return
        before = self.session.to_list()
        if self.session.add_number_label(typing.text, *typing.pos) is not None:
            self._select_last()
        self._commit(before, "number")

    def typing_moved_away(self, pointer: tuple[float, float], limit: float) -> bool:
        """滑鼠離開輸入位置超過 limit 就定案。回傳是否有定案。"""
        if self.typing is None:
            return False
        ax, ay = self.typing.anchor
        if math.hypot(pointer[0] - ax, pointer[1] - ay) <= limit:
            return False
        self.commit_typing()
        return True

    def typing_preview(self) -> AnnotationItem | None:
        if self.typing is None:
            return None
        x, y = self.typing.pos
        return AnnotationItem(kind="number", text=self.typing.text, x=x, y=y, scale=self.session.current_scale)

    # ---------------- 共用快捷鍵 ----------------
    def handle_key(
        self,
        keysym: str,
        char: str,
        state: int,
        pointer: tuple[float, float],
        typing_at: tuple[float, float],
        anchor: tuple[float, float],
    ) -> str:
        """處理兩個視窗共用的標註快捷鍵，回傳處理的動作名稱；空字串代表交給視窗自行處理。

        pointer 是滑鼠所在的圖片座標（[ ] 調整指到的圖層），typing_at 是開始輸入數字時的位置。
        Enter、Esc、F2、Ctrl+C、空白鍵及沒有輸入中的 Backspace 在兩個視窗語意不同，由視窗處理。
        """
        ctrl, shift = key_modifiers(state)
        if ctrl and keysym.lower() == "z":
            self.undo()
            return "undo"
        if self.typing is None and not ctrl:
            tool = self.tool_keys.get(keysym.lower())
            if tool is not None:
                self.set_tool(tool)
                return "tool"
        if self.tool == "pan":  # 其餘按鍵都會改到標註，移動畫面時不處理
            return ""
        if self.typing is None and not ctrl:
            steps = bracket_steps(keysym)
            if steps:
                hit = self.session.hit_test(*pointer)
                self.resize(hit, steps)
                return "resize" if hit is not None else "default_scale"
        if self.typing is None and self.selected is not None:
            if keysym in ARROW_KEYS:
                step = 10.0 if shift else 1.0
                ux, uy = ARROW_KEYS[keysym]
                self.nudge(ux * step, uy * step)
                return "nudge"
            if keysym == "Delete":
                self.delete(self.selected)
                return "delete"
        if self.typing is not None:
            if keysym == "BackSpace":
                self.backspace_typing()
                return "typing"
            if keysym in ("space", "Tab"):
                self.commit_typing()
                return "number"
        ch = typed_char(keysym, char)
        if ch and not ctrl and self.type_char(ch, typing_at, anchor):
            return "typing"
        return ""
