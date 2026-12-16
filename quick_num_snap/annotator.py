from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from typing import Literal

from PIL import Image, ImageDraw, ImageFont


AnnotationKind = Literal["badge", "number", "pen", "highlighter"]
ToolMode = Literal["badge", "pen", "highlighter"]

PEN_DEFAULT_HEX = "#EF4444"
HIGHLIGHTER_DEFAULT_HEX = "#FFEB3B"

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msjhbd.ttc",   # 微軟正黑體 粗體
    r"C:\Windows\Fonts\segoeuib.ttf", # Segoe UI Bold
    r"C:\Windows\Fonts\arialbd.ttf",  # Arial Bold
    r"C:\Windows\Fonts\msjh.ttc",
]


@lru_cache(maxsize=64)
def _load_bold_font(px_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for font_path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(font_path, px_size)
        except Exception:
            continue
    return ImageFont.load_default()


def _parse_hex_color(hex_str: str, fallback: tuple[int, int, int] = (229, 57, 53)) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def simplify_stroke_points(
    points: list[tuple[float, float]],
    min_dist: float = 1.8,
) -> list[tuple[float, float]]:
    """精簡滑鼠取樣點序列，保留頭尾與轉折細節，避免 JSON 過大並讓線條更滑順。"""
    if not points:
        return []
    if len(points) == 1:
        p0 = (round(float(points[0][0]), 1), round(float(points[0][1]), 1))
        return [p0]

    out: list[tuple[float, float]] = [(round(float(points[0][0]), 1), round(float(points[0][1]), 1))]
    min_d2 = min_dist * min_dist
    for px, py in points[1:-1]:
        lx, ly = out[-1]
        if (px - lx) * (px - lx) + (py - ly) * (py - ly) >= min_d2:
            out.append((round(float(px), 1), round(float(py), 1)))

    end_pt = (round(float(points[-1][0]), 1), round(float(points[-1][1]), 1))
    if out[-1] != end_pt or len(out) == 1:
        out.append(end_pt)
    return out


def _point_to_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    seg_len2 = vx * vx + vy * vy
    if seg_len2 <= 1e-6:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / seg_len2))
    proj_x = ax + t * vx
    proj_y = ay + t * vy
    return math.hypot(px - proj_x, py - proj_y)


def stroke_width_for(kind: AnnotationKind, scale: float) -> float:
    s = max(0.4, min(3.5, float(scale)))
    if kind == "highlighter":
        return max(10.0, 24.0 * s)
    return max(2.0, 4.2 * s)


@dataclass
class AnnotationItem:
    kind: AnnotationKind
    text: str = ""
    x: float = 0.0  # 相對於擷圖區域左上角的中心點 X
    y: float = 0.0  # 相對於擷圖區域左上角的中心點 Y
    scale: float = 1.0
    badge_num: int | None = None
    points: list[tuple[float, float]] | None = None  # 僅 pen / highlighter 使用（圖片座標）
    color: str | None = None

    def is_stroke(self) -> bool:
        return self.kind in ("pen", "highlighter")

    def move_to(self, new_x: float, new_y: float) -> None:
        dx = new_x - self.x
        dy = new_y - self.y
        self.move_by(dx, dy)

    def move_by(self, dx: float, dy: float) -> None:
        self.x += dx
        self.y += dy
        if self.points:
            self.points = [(px + dx, py + dy) for (px, py) in self.points]

    def recompute_center_from_points(self) -> None:
        if not self.points:
            return
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        self.x = (min(xs) + max(xs)) / 2.0
        self.y = (min(ys) + max(ys)) / 2.0

    def to_dict(self) -> dict:
        d: dict = {
            "kind": self.kind,
            "text": self.text,
            "x": round(float(self.x), 2),
            "y": round(float(self.y), 2),
            "scale": round(float(self.scale), 3),
            "badge_num": self.badge_num,
        }
        if self.points is not None:
            d["points"] = [[round(float(px), 1), round(float(py), 1)] for px, py in self.points]
        if self.color:
            d["color"] = self.color
        return d

    @classmethod
    def from_dict(cls, raw: dict) -> AnnotationItem:
        raw_kind = str(raw.get("kind", "number"))
        if raw_kind in ("badge", "number", "pen", "highlighter"):
            kind_val: AnnotationKind = raw_kind  # type: ignore[assignment]
        else:
            kind_val = "number"
        b_num = raw.get("badge_num")
        raw_pts = raw.get("points")
        pts: list[tuple[float, float]] | None = None
        if isinstance(raw_pts, list) and raw_pts:
            pts = []
            for pt in raw_pts:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    pts.append((float(pt[0]), float(pt[1])))
        item = cls(
            kind=kind_val,
            text=str(raw.get("text", "")),
            x=float(raw.get("x", 0.0)),
            y=float(raw.get("y", 0.0)),
            scale=float(raw.get("scale", 1.0)),
            badge_num=int(b_num) if b_num is not None else None,
            points=pts,
            color=str(raw["color"]) if raw.get("color") else None,
        )
        if item.is_stroke() and item.points:
            item.recompute_center_from_points()
        return item


@lru_cache(maxsize=256)
def render_badge_sprite(
    text: str,
    scale_q: float = 1.0,
    hex_color: str = "#E53935",
) -> Image.Image:
    """4 倍超取樣渲染高對比圓圈序號章（白邊＋紅底＋陰影＋粗白字，深淺背景皆清晰）。"""
    ss = 4
    base_radius = max(12, int(round(16 * scale_q)))
    pad = max(4, int(round(4 * scale_q)))
    w = (base_radius + pad) * 2
    h = w

    hi_w, hi_h = w * ss, h * ss
    canvas = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    cx, cy = hi_w // 2, hi_h // 2
    r = base_radius * ss
    ring_w = max(ss * 2, int(round(2.4 * scale_q * ss)))
    shadow_offset = max(ss, int(round(1.5 * scale_q * ss)))

    draw.ellipse(
        (cx - r - ring_w // 2, cy - r - ring_w // 2 + shadow_offset, cx + r + ring_w // 2, cy + r + ring_w // 2 + shadow_offset),
        fill=(0, 0, 0, 115),
    )
    draw.ellipse(
        (cx - r - ring_w // 2, cy - r - ring_w // 2, cx + r + ring_w // 2, cy + r + ring_w // 2),
        fill=(255, 255, 255, 255),
    )
    rgb = _parse_hex_color(hex_color)
    inner_r = r - ring_w // 2
    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        fill=(*rgb, 255),
    )

    digits_len = max(1, len(text))
    font_factor = 1.15 if digits_len == 1 else (0.92 if digits_len == 2 else 0.74)
    font_px = max(10 * ss, int(round(base_radius * font_factor * ss)))
    font = _load_bold_font(font_px)

    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = cx - tw / 2 - bbox[0]
    ty = cy - th / 2 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))

    return canvas.resize((w, h), Image.Resampling.LANCZOS)


@lru_cache(maxsize=256)
def render_number_label_sprite(
    text: str,
    scale_q: float = 1.0,
    hex_color: str = "#E53935",
    active_typing: bool = False,
) -> Image.Image:
    """4 倍超取樣渲染多位數字標籤（白底＋鮮紅粗框＋深紅粗體字）。"""
    ss = 4
    display_text = f"{text}|" if active_typing else text
    if not display_text:
        display_text = "|"

    font_px_1x = max(13, int(round(20 * scale_q)))
    font_hi = _load_bold_font(font_px_1x * ss)

    dummy = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    d_dummy = ImageDraw.Draw(dummy)
    bbox = d_dummy.textbbox((0, 0), display_text, font=font_hi)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    pad_x = int(round(10 * scale_q * ss))
    pad_y = int(round(6 * scale_q * ss))
    border_w = max(ss * 2, int(round(2.5 * scale_q * ss)))
    margin = int(round(4 * scale_q * ss))
    shadow_off = max(ss, int(round(1.8 * scale_q * ss)))

    box_w = tw + pad_x * 2
    box_h = th + pad_y * 2
    hi_w = box_w + margin * 2
    hi_h = box_h + margin + margin + shadow_off

    canvas = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    x0, y0 = margin, margin
    x1, y1 = margin + box_w, margin + box_h
    corner_r = int(round(7 * scale_q * ss))

    rgb = _parse_hex_color(hex_color)
    border_rgb = (255, 152, 0) if active_typing else rgb
    bg_rgba = (255, 253, 235, 250) if active_typing else (255, 255, 255, 248)
    text_rgb = (183, 28, 28) if not active_typing else (216, 67, 21)

    draw.rounded_rectangle(
        (x0, y0 + shadow_off, x1, y1 + shadow_off),
        radius=corner_r,
        fill=(0, 0, 0, 105),
    )
    draw.rounded_rectangle(
        (x0, y0, x1, y1),
        radius=corner_r,
        fill=bg_rgba,
        outline=(*border_rgb, 255),
        width=border_w,
    )

    tx = x0 + (box_w - tw) / 2 - bbox[0]
    ty = y0 + (box_h - th) / 2 - bbox[1]
    draw.text((tx, ty), display_text, font=font_hi, fill=(*text_rgb, 255))

    out_w = max(1, int(round(hi_w / ss)))
    out_h = max(1, int(round(hi_h / ss)))
    return canvas.resize((out_w, out_h), Image.Resampling.LANCZOS)


@lru_cache(maxsize=128)
def _render_stroke_sprite_cached(
    kind: str,
    rel_points: tuple[tuple[float, float], ...],
    scale_q: float,
    hex_color: str,
) -> Image.Image:
    """
    2 倍超取樣單一遮罩渲染筆畫（紅筆 / 螢光筆）：
    先在單通道灰階遮罩上以 255 繪製整條圓頭圓角路徑，再套用固定透明度（螢光筆不因轉折重疊而變黑變濁）。
    """
    if not rel_points:
        return Image.new("RGBA", (2, 2), (0, 0, 0, 0))

    is_hl = kind == "highlighter"
    stroke_w = stroke_width_for("highlighter" if is_hl else "pen", scale_q)
    half_w = stroke_w / 2.0
    pad = math.ceil(half_w + 3.0)

    xs = [p[0] for p in rel_points]
    ys = [p[1] for p in rel_points]
    half_span_x = max(abs(min(xs)), abs(max(xs)))
    half_span_y = max(abs(min(ys)), abs(max(ys)))

    out_w = max(4, int(math.ceil((half_span_x + pad) * 2.0)))
    out_h = max(4, int(math.ceil((half_span_y + pad) * 2.0)))

    # 對於超大筆畫自動降為 1x 以避免記憶體暴增，一般筆畫維持 2x 抗鋸齒超取樣
    ss = 1 if (out_w * out_h > 2_200_000) else 2
    hi_w, hi_h = out_w * ss, out_h * ss
    cx_hi, cy_hi = hi_w / 2.0, hi_h / 2.0

    mask = Image.new("L", (hi_w, hi_h), 0)
    mdraw = ImageDraw.Draw(mask)
    hi_width = max(2, int(round(stroke_w * ss)))
    hi_r = hi_width / 2.0

    hi_pts = [(cx_hi + px * ss, cy_hi + py * ss) for (px, py) in rel_points]
    if len(hi_pts) >= 2:
        mdraw.line(hi_pts, fill=255, width=hi_width, joint="curve")

    # 圓頭端點與轉折補圓，確保任意角度皆滑順無鋸齒缺角
    for hx, hy in hi_pts:
        mdraw.ellipse((hx - hi_r, hy - hi_r, hx + hi_r, hy + hi_r), fill=255)

    if ss > 1:
        mask = mask.resize((out_w, out_h), Image.Resampling.BILINEAR)

    if is_hl:
        rgb = _parse_hex_color(hex_color or HIGHLIGHTER_DEFAULT_HEX, fallback=(255, 235, 59))
        # 半透明約 43%（110/255），底下的深淺色文字都能清晰透出
        alpha_mask = mask.point(lambda v: (v * 110) // 255)
    else:
        rgb = _parse_hex_color(hex_color or PEN_DEFAULT_HEX, fallback=(239, 68, 68))
        alpha_mask = mask.point(lambda v: (v * 248) // 255)

    colored = Image.new("RGBA", (out_w, out_h), (*rgb, 0))
    colored.putalpha(alpha_mask)
    return colored


def get_item_sprite(
    item: AnnotationItem,
    hex_color: str = "#E53935",
    active_typing: bool = False,
) -> Image.Image:
    scale_q = round(max(0.4, min(3.5, item.scale)), 2)
    if item.kind == "badge":
        return render_badge_sprite(item.text, scale_q=scale_q, hex_color=item.color or hex_color)
    if item.kind in ("pen", "highlighter"):
        pts = item.points or [(item.x, item.y)]
        rel_pts = tuple((round(px - item.x, 1), round(py - item.y, 1)) for px, py in pts)
        default_c = HIGHLIGHTER_DEFAULT_HEX if item.kind == "highlighter" else (item.color or PEN_DEFAULT_HEX)
        return _render_stroke_sprite_cached(item.kind, rel_pts, scale_q, item.color or default_c)
    return render_number_label_sprite(
        item.text,
        scale_q=scale_q,
        hex_color=item.color or hex_color,
        active_typing=active_typing,
    )


class AnnotationSession:
    """管理單次擷圖上的所有序號章、多位數字標籤、紅筆與螢光筆圖層。"""

    ALLOWED_START_CHARS = set("0123456789-+")
    ALLOWED_BODY_CHARS = set("0123456789.,-+/:%$#")

    def __init__(self, default_scale: float = 1.0, badge_color: str = "#E53935") -> None:
        self.items: list[AnnotationItem] = []
        self.current_scale: float = max(0.5, min(3.0, default_scale))
        self.badge_color: str = badge_color

    def next_badge_number(self) -> int:
        used = {item.badge_num for item in self.items if item.kind == "badge" and item.badge_num is not None}
        n = 1
        while n in used:
            n += 1
        return n

    def add_badge(self, x: float, y: float) -> AnnotationItem:
        num = self.next_badge_number()
        item = AnnotationItem(
            kind="badge",
            text=str(num),
            x=x,
            y=y,
            scale=self.current_scale,
            badge_num=num,
        )
        self.items.append(item)
        return item

    def add_number_label(self, text: str, x: float, y: float, scale: float | None = None) -> AnnotationItem | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        item = AnnotationItem(
            kind="number",
            text=cleaned,
            x=x,
            y=y,
            scale=scale if scale is not None else self.current_scale,
            badge_num=None,
        )
        self.items.append(item)
        return item

    def add_stroke(
        self,
        kind: Literal["pen", "highlighter"],
        points: list[tuple[float, float]],
        scale: float | None = None,
        color: str | None = None,
    ) -> AnnotationItem | None:
        simplified = simplify_stroke_points(points)
        if not simplified:
            return None
        xs = [p[0] for p in simplified]
        ys = [p[1] for p in simplified]
        cx = (min(xs) + max(xs)) / 2.0
        cy = (min(ys) + max(ys)) / 2.0
        stroke_color = color or (HIGHLIGHTER_DEFAULT_HEX if kind == "highlighter" else PEN_DEFAULT_HEX)
        item = AnnotationItem(
            kind=kind,
            text="",
            x=cx,
            y=cy,
            scale=scale if scale is not None else self.current_scale,
            badge_num=None,
            points=simplified,
            color=stroke_color,
        )
        self.items.append(item)
        return item

    def hit_test(self, x: float, y: float) -> int | None:
        """由最上層往下層檢查滑鼠是否點在既有圖層上（筆畫採精準線段距離判定，不誤判中空圓圈內部）。"""
        for idx in reversed(self.ordered_indices_for_render()):
            item = self.items[idx]
            if item.is_stroke():
                pts = item.points or [(item.x, item.y)]
                tol = stroke_width_for(item.kind, item.scale) / 2.0 + 5.0
                if len(pts) == 1:
                    if math.hypot(x - pts[0][0], y - pts[0][1]) <= tol:
                        return idx
                else:
                    for i in range(len(pts) - 1):
                        if _point_to_segment_dist(x, y, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) <= tol:
                            return idx
                continue

            sprite = get_item_sprite(item, hex_color=self.badge_color)
            hw = sprite.width / 2.0 + 3.0
            hh = sprite.height / 2.0 + 3.0
            if (item.x - hw) <= x <= (item.x + hw) and (item.y - hh) <= y <= (item.y + hh):
                return idx
        return None

    def remove_at(self, index: int) -> AnnotationItem | None:
        if 0 <= index < len(self.items):
            return self.items.pop(index)
        return None

    def undo_last(self) -> AnnotationItem | None:
        if self.items:
            return self.items.pop()
        return None

    def clear_all(self) -> None:
        self.items.clear()

    def adjust_scale(self, delta_steps: int, target_index: int | None = None) -> float:
        step = 0.12 * (1 if delta_steps > 0 else -1)
        if target_index is not None and 0 <= target_index < len(self.items):
            target = self.items[target_index]
            target.scale = round(max(0.4, min(3.0, target.scale + step)), 2)
            self.current_scale = target.scale
            return target.scale
        self.current_scale = round(max(0.4, min(3.0, self.current_scale + step)), 2)
        return self.current_scale

    def get_item_bounds(self, index: int) -> tuple[float, float, float, float] | None:
        if not (0 <= index < len(self.items)):
            return None
        item = self.items[index]
        sprite = get_item_sprite(item, hex_color=self.badge_color)
        hw = sprite.width / 2.0
        hh = sprite.height / 2.0
        return (item.x - hw, item.y - hh, item.x + hw, item.y + hh)

    def nudge_at(self, index: int, dx: float, dy: float, max_w: float, max_h: float) -> bool:
        if not (0 <= index < len(self.items)):
            return False
        item = self.items[index]
        clamped_x = max(0.0, min(float(max_w), item.x + dx))
        clamped_y = max(0.0, min(float(max_h), item.y + dy))
        item.move_to(clamped_x, clamped_y)
        return True

    def to_list(self) -> list[dict]:
        return [item.to_dict() for item in self.items]

    def load_list(self, raw_items: list[dict]) -> None:
        self.items = []
        for raw in raw_items or []:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind", ""))
            if kind in ("pen", "highlighter") and raw.get("points"):
                self.items.append(AnnotationItem.from_dict(raw))
            elif str(raw.get("text", "")).strip():
                self.items.append(AnnotationItem.from_dict(raw))

    def ordered_indices_for_render(self) -> list[int]:
        """螢光筆固定渲染於最底層（不遮蓋紅筆與序號章文字），其餘依繪製先後疊加。"""
        hl = [i for i, it in enumerate(self.items) if it.kind == "highlighter"]
        fg = [i for i, it in enumerate(self.items) if it.kind != "highlighter"]
        return hl + fg

    def render_onto_image(self, base_image: Image.Image) -> Image.Image:
        """將所有螢光筆、紅筆與標號高品質合成到原始擷圖上，回傳最終 RGB 圖檔。"""
        rgba = base_image.convert("RGBA")
        for idx in self.ordered_indices_for_render():
            item = self.items[idx]
            sprite = get_item_sprite(item, hex_color=self.badge_color, active_typing=False)
            px = int(round(item.x - sprite.width / 2.0))
            py = int(round(item.y - sprite.height / 2.0))
            rgba.alpha_composite(sprite, dest=(px, py))
        return rgba.convert("RGB")
