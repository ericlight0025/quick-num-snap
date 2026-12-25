from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import re
from typing import Literal

from PIL import Image, ImageDraw, ImageFont


AnnotationKind = Literal["badge", "number", "pen", "highlighter", "rect", "ellipse", "arrow", "text", "mosaic",
                         "solid", "hlrect", "line"]
ToolMode = Literal["badge", "pen", "highlighter", "rect", "ellipse", "arrow", "text", "mosaic", "crop", "snip",
                   "solid", "hlrect", "line", "eraser", "pan"]

# 以兩個端點（起點、終點）記錄的圖形圖層；與筆畫一樣存在 points，移動時整組平移。
SHAPE_KINDS = ("rect", "ellipse", "arrow", "mosaic", "solid", "hlrect", "line")
# 有線寬的圖形（邊框、箭頭、線條）與整塊填滿的方框（實心、醒目提示）。
OUTLINE_KINDS = ("rect", "ellipse", "arrow", "line")
FILL_KINDS = ("solid", "hlrect")
# 對齊整數像素的範圍圖層，畫面與輸出的邊界一致。
PIXEL_BOX_KINDS = ("mosaic",) + FILL_KINDS
POINT_KINDS = ("pen", "highlighter") + SHAPE_KINDS
KNOWN_KINDS = ("badge", "number", "text") + POINT_KINDS
# 裁切範圍以特殊項目存進圖層清單（舊版讀到時因沒有文字會直接略過，不影響舊版開檔）。
CROP_KIND = "crop"
SHAPE_DEFAULT_HEX = "#EF4444"
MAX_LOADED_TEXT_LEN = 1000  # 圖層檔裡單一文字的上限，避免損壞的檔案耗盡記憶體

# 文字方塊樣式：None 是「簡單」（白底紅框標籤），vivid 是「鮮豔」（粗體亮橘字加白邊，沒有底框）。
TextStyle = Literal["vivid"]
VIVID_TEXT_HEX = "#FF5210"

PEN_DEFAULT_HEX = "#EF4444"
HIGHLIGHTER_DEFAULT_HEX = "#FFEB3B"
DEFAULT_STROKE_COLORS = {"pen": PEN_DEFAULT_HEX, "highlighter": HIGHLIGHTER_DEFAULT_HEX}
SOLID_DEFAULT_HEX = "#000000"
HIGHLIGHT_ALPHA = 110  # 半透明約 43%（110/255），底下的深淺色文字都能清晰透出
_SHAPE_COLORS = {"solid": SOLID_DEFAULT_HEX, "hlrect": HIGHLIGHTER_DEFAULT_HEX}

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


def normalize_hex_color(value: object) -> str | None:
    """統一成大寫 #RRGGBB；不是有效顏色時回傳 None。"""
    s = str(value or "").strip().lstrip("#")
    return f"#{s.upper()}" if re.fullmatch(r"[0-9A-Fa-f]{6}", s) else None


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


def stroke_width_for(kind: str, scale: float) -> float:
    s = max(0.4, min(3.5, float(scale)))
    if kind == "highlighter":
        return max(10.0, 24.0 * s)
    return max(2.0, 4.2 * s)


def mosaic_block_for(scale: float) -> int:
    return max(4, int(round(10 * max(0.4, min(3.5, float(scale))))))


def _finite(value: object) -> float:
    number = float(value)  # type: ignore[arg-type]
    if not math.isfinite(number):
        raise ValueError(f"座標或大小不是有效數字：{value}")
    return number


def _bbox(points) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _arrow_geometry(ax: float, ay: float, bx: float, by: float, width: float):
    """回傳 (線段終點, 箭頭三角形三點)。箭頭大小隨線寬放大，短箭頭自動縮小避免箭頭比線長。"""
    length = math.hypot(bx - ax, by - ay)
    if length < 1e-6:
        return (bx, by), [(bx, by)] * 3
    ux, uy = (bx - ax) / length, (by - ay) / length
    head = min(max(12.0, width * 3.6), length * 0.6)
    half = head * 0.55
    hx, hy = bx - ux * head, by - uy * head
    tri = [(bx, by), (hx - uy * half, hy + ux * half), (hx + uy * half, hy - ux * half)]
    return (bx - ux * head * 0.7, by - uy * head * 0.7), tri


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
    style: TextStyle | None = None  # 僅 text 使用

    def is_stroke(self) -> bool:
        return self.kind in ("pen", "highlighter")

    def has_points(self) -> bool:
        return self.kind in POINT_KINDS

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
        if self.style:
            d["style"] = self.style
        return d

    @classmethod
    def from_dict(cls, raw: dict) -> AnnotationItem:
        raw_kind = str(raw.get("kind", "number"))
        if raw_kind in KNOWN_KINDS:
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
                    pts.append((_finite(pt[0]), _finite(pt[1])))
        item = cls(
            kind=kind_val,
            text=str(raw.get("text", ""))[:MAX_LOADED_TEXT_LEN],
            x=_finite(raw.get("x", 0.0)),
            y=_finite(raw.get("y", 0.0)),
            scale=_finite(raw.get("scale", 1.0)),
            badge_num=int(b_num) if b_num is not None else None,
            points=pts,
            color=str(raw["color"]) if raw.get("color") else None,
            style="vivid" if kind_val == "text" and raw.get("style") == "vivid" else None,
        )
        if item.has_points() and item.points:
            item.recompute_center_from_points()
        return item

    def limit_to(self, width: float, height: float) -> None:
        """把座標限制在圖片附近，避免損壞的圖層檔要求極大的繪圖空間。

        正常圖層的中心在圖片內、大小不超過圖片，因此端點最多超出圖片半張，不會被這裡改到。
        """
        if self.points:
            mx, my = width / 2.0, height / 2.0
            limited = [(max(-mx, min(width + mx, x)), max(-my, min(height + my, y))) for x, y in self.points]
            if limited != self.points:
                self.points = limited
                self.recompute_center_from_points()
        else:
            self.x = max(0.0, min(float(width), self.x))
            self.y = max(0.0, min(float(height), self.y))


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
        alpha_mask = mask.point(lambda v: (v * HIGHLIGHT_ALPHA) // 255)
    else:
        rgb = _parse_hex_color(hex_color or PEN_DEFAULT_HEX, fallback=(239, 68, 68))
        alpha_mask = mask.point(lambda v: (v * 248) // 255)

    colored = Image.new("RGBA", (out_w, out_h), (*rgb, 0))
    colored.putalpha(alpha_mask)
    return colored


@lru_cache(maxsize=128)
def _render_shape_sprite_cached(
    kind: str,
    rel_points: tuple[tuple[float, float], ...],
    scale_q: float,
    hex_color: str,
) -> Image.Image:
    """2 倍超取樣渲染矩形框、圓形框、箭頭與線條。圖片以兩端點外框中心為中心，四周留白對稱。"""
    width = stroke_width_for("pen", scale_q)
    (ax, ay), (bx, by) = rel_points[0], rel_points[-1]
    extra = max(12.0, width * 3.6) * 0.6 if kind == "arrow" else 0.0
    pad = math.ceil(width / 2.0 + extra + 3.0)
    half_w = max(abs(ax), abs(bx)) + pad
    half_h = max(abs(ay), abs(by)) + pad
    out_w, out_h = max(4, int(math.ceil(half_w * 2))), max(4, int(math.ceil(half_h * 2)))
    ss = 1 if out_w * out_h > 2_200_000 else 2
    canvas = Image.new("RGBA", (out_w * ss, out_h * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    rgb = _parse_hex_color(hex_color, fallback=(239, 68, 68))
    fill = (*rgb, 255)
    cx, cy = out_w * ss / 2.0, out_h * ss / 2.0

    def at(px: float, py: float) -> tuple[float, float]:
        return cx + px * ss, cy + py * ss

    line_w = max(2, int(round(width * ss)))
    if kind == "line":
        draw.line([at(ax, ay), at(bx, by)], fill=fill, width=line_w)
        r = line_w / 2.0
        for ex, ey in (at(ax, ay), at(bx, by)):
            draw.ellipse((ex - r, ey - r, ex + r, ey + r), fill=fill)
    elif kind == "arrow":
        end, tri = _arrow_geometry(ax, ay, bx, by, width)
        draw.line([at(ax, ay), at(*end)], fill=fill, width=line_w)
        r = line_w / 2.0
        sx, sy = at(ax, ay)
        draw.ellipse((sx - r, sy - r, sx + r, sy + r), fill=fill)
        draw.polygon([at(*p) for p in tri], fill=fill)
    else:
        x0, y0 = at(min(ax, bx), min(ay, by))
        x1, y1 = at(max(ax, bx), max(ay, by))
        if kind == "ellipse":
            draw.ellipse((x0, y0, x1, y1), outline=fill, width=line_w)
        else:
            draw.rounded_rectangle((x0, y0, x1, y1), radius=max(1, line_w // 2), outline=fill, width=line_w)
    if ss > 1:
        canvas = canvas.resize((out_w, out_h), Image.Resampling.LANCZOS)
    return canvas


@lru_cache(maxsize=32)
def _render_fill_sprite_cached(kind: str, w: int, h: int, hex_color: str) -> Image.Image:
    """整塊填滿的方框：實心完全不透明，可遮住內容；醒目提示半透明，底下的字仍看得到。"""
    rgb = _parse_hex_color(hex_color)
    return Image.new("RGBA", (w, h), (*rgb, HIGHLIGHT_ALPHA if kind == "hlrect" else 255))


_MOSAIC_CACHE: dict[tuple, tuple[Image.Image, Image.Image]] = {}


def _render_mosaic_sprite(item: AnnotationItem, base: Image.Image | None) -> Image.Image:
    """依底圖該範圍產生馬賽克。沒有底圖時回傳同尺寸的透明圖，供點選判定與外框使用。"""
    x0, y0, x1, y1 = _bbox(item.points or [(item.x, item.y)])
    w, h = max(1, int(round(x1 - x0))), max(1, int(round(y1 - y0)))
    if base is None:
        return Image.new("RGBA", (w, h), (0, 0, 0, 0))
    left, top = int(round(item.x - w / 2.0)), int(round(item.y - h / 2.0))
    block = mosaic_block_for(item.scale)
    key = (id(base), left, top, w, h, block)
    cached = _MOSAIC_CACHE.get(key)
    if cached is not None and cached[0] is base:
        return cached[1]
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    box = (max(0, left), max(0, top), min(base.width, left + w), min(base.height, top + h))
    if box[2] > box[0] and box[3] > box[1]:
        region = base.crop(box).convert("RGB")
        small = region.resize((max(1, math.ceil(region.width / block)), max(1, math.ceil(region.height / block))),
                              Image.Resampling.BOX)
        out.paste(small.resize(region.size, Image.Resampling.NEAREST).convert("RGBA"), (box[0] - left, box[1] - top))
    if len(_MOSAIC_CACHE) >= 64:
        _MOSAIC_CACHE.clear()
    _MOSAIC_CACHE[key] = (base, out)
    return out


@lru_cache(maxsize=256)
def render_vivid_text_sprite(text: str, scale_q: float = 1.0, hex_color: str = VIVID_TEXT_HEX) -> Image.Image:
    """4 倍超取樣渲染鮮豔文字：粗體亮色字加白邊與淡陰影，深淺背景皆清晰。"""
    ss = 4
    font = _load_bold_font(max(16, int(round(28 * scale_q))) * ss)
    edge = max(ss * 2, int(round(2.5 * scale_q * ss)))
    shadow = max(ss, int(round(1.5 * scale_q * ss)))
    left, top, right, bottom = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font, stroke_width=edge)
    # 四周留白相同，文字才會置中在圖層座標；尺寸取 ss 的倍數，縮小後不變形。
    pad = shadow + ss
    w = math.ceil((right - left + pad * 2) / ss)
    h = math.ceil((bottom - top + pad * 2) / ss)
    canvas = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    at = (pad - left, pad - top)
    draw.text((at[0], at[1] + shadow), text, font=font, fill=(0, 0, 0, 90), stroke_width=edge, stroke_fill=(0, 0, 0, 90))
    draw.text(at, text, font=font, fill=(255, 255, 255, 255), stroke_width=edge, stroke_fill=(255, 255, 255, 255))
    draw.text(at, text, font=font, fill=(*_parse_hex_color(hex_color), 255))
    return canvas.resize((w, h), Image.Resampling.LANCZOS)


def get_item_sprite(
    item: AnnotationItem,
    hex_color: str = "#E53935",
    active_typing: bool = False,
    base: Image.Image | None = None,
) -> Image.Image:
    scale_q = round(max(0.4, min(3.5, item.scale)), 2)
    if item.kind == "mosaic":
        return _render_mosaic_sprite(item, base)
    if item.kind in FILL_KINDS:
        x0, y0, x1, y1 = _bbox(item.points or [(item.x, item.y)])
        return _render_fill_sprite_cached(item.kind, max(1, round(x1 - x0)), max(1, round(y1 - y0)),
                                          item.color or _SHAPE_COLORS[item.kind])
    if item.kind in OUTLINE_KINDS:
        pts = item.points or [(item.x, item.y)]
        rel_pts = tuple((round(px - item.x, 1), round(py - item.y, 1)) for px, py in (pts[0], pts[-1]))
        return _render_shape_sprite_cached(item.kind, rel_pts, scale_q, item.color or SHAPE_DEFAULT_HEX)
    if item.kind == "badge":
        return render_badge_sprite(item.text, scale_q=scale_q, hex_color=item.color or hex_color)
    if item.kind in ("pen", "highlighter"):
        pts = item.points or [(item.x, item.y)]
        rel_pts = tuple((round(px - item.x, 1), round(py - item.y, 1)) for px, py in pts)
        default_c = HIGHLIGHTER_DEFAULT_HEX if item.kind == "highlighter" else (item.color or PEN_DEFAULT_HEX)
        return _render_stroke_sprite_cached(item.kind, rel_pts, scale_q, item.color or default_c)
    if item.kind == "text" and item.style == "vivid":
        return render_vivid_text_sprite(item.text, scale_q, item.color or VIVID_TEXT_HEX)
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
        # 裁切範圍 (x0, y0, x1, y1)，圖片座標；None 代表不裁切。原圖保留，隨時可改或復原。
        self.crop: tuple[int, int, int, int] | None = None
        # 畫面顯示馬賽克時取樣的底圖（輸出時以 render_onto_image 收到的底圖為準）。
        self.base_image: Image.Image | None = None
        self.skipped_layers: int = 0  # 從檔案載入時因內容損壞而略過的圖層數

    def snapshot(self) -> AnnotationSession:
        """目前圖層的獨立副本；之後的編輯不會影響它，可交給背景執行緒存檔。"""
        copy = AnnotationSession(self.current_scale, self.badge_color)
        copy.items = [replace(item, points=list(item.points) if item.points is not None else None)
                      for item in self.items]
        copy.crop = self.crop
        copy.base_image = self.base_image
        return copy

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

    def add_shape(
        self,
        kind: Literal["rect", "ellipse", "arrow", "mosaic", "solid", "hlrect", "line"],
        start: tuple[float, float],
        end: tuple[float, float],
        scale: float | None = None,
        color: str | None = None,
    ) -> AnnotationItem | None:
        if kind not in SHAPE_KINDS:
            return None
        if kind in PIXEL_BOX_KINDS:  # 對齊整數像素，畫面與輸出的範圍一致
            (ax, ay), (bx, by) = start, end
            start = (float(round(min(ax, bx))), float(round(min(ay, by))))
            end = (float(round(max(ax, bx))), float(round(max(ay, by))))
        pts = [(round(float(start[0]), 1), round(float(start[1]), 1)), (round(float(end[0]), 1), round(float(end[1]), 1))]
        item = AnnotationItem(
            kind=kind,
            scale=scale if scale is not None else self.current_scale,
            points=pts,
            color=None if kind == "mosaic" else (color or _SHAPE_COLORS.get(kind, SHAPE_DEFAULT_HEX)),
        )
        item.recompute_center_from_points()
        self.items.append(item)
        return item

    def add_text(self, text: str, x: float, y: float, scale: float | None = None,
                 style: TextStyle | None = None) -> AnnotationItem | None:
        cleaned = " ".join(str(text).split())
        if not cleaned:
            return None
        item = AnnotationItem(kind="text", text=cleaned, x=x, y=y,
                              scale=scale if scale is not None else self.current_scale, style=style)
        self.items.append(item)
        return item

    def set_crop(self, rect: tuple[float, float, float, float] | None, max_w: float, max_h: float) -> None:
        if rect is None:
            self.crop = None
            return
        x0, y0, x1, y1 = rect
        x0, x1 = sorted((int(round(max(0.0, min(max_w, x0)))), int(round(max(0.0, min(max_w, x1))))))
        y0, y1 = sorted((int(round(max(0.0, min(max_h, y0)))), int(round(max(0.0, min(max_h, y1))))))
        self.crop = (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None

    def hits_at(self, x: float, y: float) -> list[int]:
        """該點上的所有圖層，由最上層排到最下層。"""
        hits: list[int] = []
        while (idx := self.hit_test(x, y, skip=hits)) is not None:
            hits.append(idx)
        return hits

    def hit_test(self, x: float, y: float, skip: Collection[int] = ()) -> int | None:
        """由最上層往下層檢查滑鼠是否點在既有圖層上（筆畫採精準線段距離判定，不誤判中空圓圈內部）。"""
        for idx in reversed(self.ordered_indices_for_render()):
            if idx in skip:
                continue
            item = self.items[idx]
            if item.kind in OUTLINE_KINDS:
                pts = item.points or [(item.x, item.y)]
                tol = stroke_width_for("pen", item.scale) / 2.0 + 5.0
                (ax, ay), (bx, by) = pts[0], pts[-1]
                if item.kind in ("arrow", "line"):
                    if _point_to_segment_dist(x, y, ax, ay, bx, by) <= tol + 4.0:
                        return idx
                    continue
                x0, y0, x1, y1 = min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)
                if item.kind == "rect":
                    inside_outer = x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol
                    inside_inner = x0 + tol < x < x1 - tol and y0 + tol < y < y1 - tol
                    if inside_outer and not inside_inner:
                        return idx
                    continue
                rx, ry = max(1.0, (x1 - x0) / 2.0), max(1.0, (y1 - y0) / 2.0)
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                r = math.hypot((x - cx) / rx, (y - cy) / ry)
                if abs(r - 1.0) * min(rx, ry) <= tol or (r <= 1.0 and min(rx, ry) <= tol):
                    return idx
                continue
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
        self.items.clear()  # 裁切不是標註，清空標註時保留

    def adjust_scale(self, delta_steps: int, target_index: int | None = None) -> float:
        step = 0.12 * (1 if delta_steps > 0 else -1)
        if target_index is not None and 0 <= target_index < len(self.items):
            target = self.items[target_index]
            if target.kind in FILL_KINDS and target.points:
                # 填滿的方框沒有線寬，改成四邊各放大或縮小 2 像素，不影響之後新圖層的粗細。
                x0, y0, x1, y1 = _bbox(target.points)
                grow = 2.0 if delta_steps > 0 else -2.0
                if grow > 0 or min(x1 - x0, y1 - y0) > 8:
                    target.points = [(x0 - grow, y0 - grow), (x1 + grow, y1 + grow)]
                return target.scale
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
        out = [item.to_dict() for item in self.items]
        if self.crop is not None:
            x0, y0, x1, y1 = self.crop
            out.append({"kind": CROP_KIND, "text": "", "points": [[x0, y0], [x1, y1]]})
        return out

    def load_list(self, raw_items: list[dict], size: tuple[int, int] | None = None) -> int:
        """載入圖層，回傳因內容損壞而略過的數量。size 是圖片大小，從檔案讀取時用來限制座標範圍。"""
        self.items = []
        self.crop = None
        skipped = 0
        for raw in raw_items or []:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            kind = str(raw.get("kind", ""))
            try:
                if kind == CROP_KIND:
                    self.crop = _parse_crop(raw.get("points"))
                    skipped += self.crop is None
                    continue
                if kind in POINT_KINDS:
                    pts = raw.get("points")
                    if not (isinstance(pts, list) and len(pts) >= (2 if kind in SHAPE_KINDS else 1)):
                        skipped += 1
                        continue
                elif not str(raw.get("text", "")).strip():
                    continue  # 較新版本的圖層種類，看不懂就略過
                item = AnnotationItem.from_dict(raw)
            except (TypeError, ValueError, OverflowError):
                skipped += 1
                continue
            if size is not None:
                item.limit_to(*size)
            self.items.append(item)
        return skipped

    def ordered_indices_for_render(self) -> list[int]:
        """馬賽克最底層、螢光筆與醒目提示方框其次（不遮蓋紅筆與序號章文字），其餘依繪製先後疊加。"""
        mosaic = [i for i, it in enumerate(self.items) if it.kind == "mosaic"]
        hl = [i for i, it in enumerate(self.items) if it.kind in ("highlighter", "hlrect")]
        fg = [i for i, it in enumerate(self.items) if it.kind not in ("highlighter", "hlrect", "mosaic")]
        return mosaic + hl + fg

    def render_onto_image(self, base_image: Image.Image) -> Image.Image:
        """將馬賽克、螢光筆、紅筆、圖形與標號合成到原始擷圖上，再套用裁切，回傳最終 RGB 圖檔。"""
        return self._render(base_image, self.crop)

    def render_region(self, base_image: Image.Image, rect: tuple[int, int, int, int]) -> Image.Image | None:
        """只輸出 rect 範圍（含標註，馬賽克不會還原）。已裁切時只取裁切範圍內的部分，完全在外面回傳 None。"""
        x0, y0, x1, y1 = rect
        cx0, cy0, cx1, cy1 = self.crop or (0, 0, base_image.width, base_image.height)
        box = (max(0, x0, cx0), max(0, y0, cy0), min(base_image.width, x1, cx1), min(base_image.height, y1, cy1))
        if box[2] <= box[0] or box[3] <= box[1]:
            return None
        return self._render(base_image, box)

    def _render(self, base_image: Image.Image, crop: tuple[int, int, int, int] | None) -> Image.Image:
        rgba = base_image.convert("RGBA")
        for idx in self.ordered_indices_for_render():
            item = self.items[idx]
            sprite = get_item_sprite(item, hex_color=self.badge_color, active_typing=False, base=base_image)
            px = int(round(item.x - sprite.width / 2.0))
            py = int(round(item.y - sprite.height / 2.0))
            rgba.alpha_composite(sprite, dest=(px, py))
        if crop is not None:
            x0, y0, x1, y1 = crop
            box = (max(0, x0), max(0, y0), min(rgba.width, x1), min(rgba.height, y1))
            if box[2] > box[0] and box[3] > box[1]:
                rgba = rgba.crop(box)
        return rgba.convert("RGB")


def _parse_crop(raw) -> tuple[int, int, int, int] | None:
    try:
        (ax, ay), (bx, by) = raw[0][:2], raw[-1][:2]
        x0, x1 = sorted((int(round(float(ax))), int(round(float(bx)))))
        y0, y1 = sorted((int(round(float(ay))), int(round(float(by)))))
    except (TypeError, ValueError, IndexError, KeyError, OverflowError):
        return None
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None
