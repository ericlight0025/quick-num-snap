from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from PIL import Image, ImageDraw, ImageFont


AnnotationKind = Literal["badge", "number"]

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


@dataclass
class AnnotationItem:
    kind: AnnotationKind
    text: str
    x: float  # 相對於擷圖區域左上角的中心點 X
    y: float  # 相對於擷圖區域左上角的中心點 Y
    scale: float = 1.0
    badge_num: int | None = None

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "text": self.text,
            "x": round(float(self.x), 2),
            "y": round(float(self.y), 2),
            "scale": round(float(self.scale), 3),
            "badge_num": self.badge_num,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> AnnotationItem:
        kind_val: AnnotationKind = "badge" if raw.get("kind") == "badge" else "number"
        b_num = raw.get("badge_num")
        return cls(
            kind=kind_val,
            text=str(raw.get("text", "")),
            x=float(raw.get("x", 0.0)),
            y=float(raw.get("y", 0.0)),
            scale=float(raw.get("scale", 1.0)),
            badge_num=int(b_num) if b_num is not None else None,
        )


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

    # 柔和外陰影
    draw.ellipse(
        (cx - r - ring_w // 2, cy - r - ring_w // 2 + shadow_offset, cx + r + ring_w // 2, cy + r + ring_w // 2 + shadow_offset),
        fill=(0, 0, 0, 115),
    )
    # 白色高對比外環
    draw.ellipse(
        (cx - r - ring_w // 2, cy - r - ring_w // 2, cx + r + ring_w // 2, cy + r + ring_w // 2),
        fill=(255, 255, 255, 255),
    )
    # 鮮明主色圓底
    rgb = _parse_hex_color(hex_color)
    inner_r = r - ring_w // 2
    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        fill=(*rgb, 255),
    )

    # 依位數自動微調字級（1~9 大字，10~99 適中）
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
    """4 倍超取樣渲染多位數字標籤（白底＋鮮紅粗框＋深紅粗體字，輸入中顯示閃爍游標感外框）。"""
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
    hi_h = box_h + margin * 2 + shadow_off

    canvas = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    x0, y0 = margin, margin
    x1, y1 = margin + box_w, margin + box_h
    corner_r = int(round(7 * scale_q * ss))

    rgb = _parse_hex_color(hex_color)
    border_rgb = (255, 152, 0) if active_typing else rgb
    bg_rgba = (255, 253, 235, 250) if active_typing else (255, 255, 255, 248)
    text_rgb = (183, 28, 28) if not active_typing else (216, 67, 21)

    # 陰影
    draw.rounded_rectangle(
        (x0, y0 + shadow_off, x1, y1 + shadow_off),
        radius=corner_r,
        fill=(0, 0, 0, 105),
    )
    # 白底紅框膠囊標籤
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


def get_item_sprite(
    item: AnnotationItem,
    hex_color: str = "#E53935",
    active_typing: bool = False,
) -> Image.Image:
    scale_q = round(max(0.5, min(3.0, item.scale)), 2)
    if item.kind == "badge":
        return render_badge_sprite(item.text, scale_q=scale_q, hex_color=hex_color)
    return render_number_label_sprite(
        item.text,
        scale_q=scale_q,
        hex_color=hex_color,
        active_typing=active_typing,
    )


class AnnotationSession:
    """管理單次擷圖上的所有序號章與多位數字標籤（支援新增、拖曳、縮放、復原、自動補號）。"""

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

    def hit_test(self, x: float, y: float) -> int | None:
        """由最上層往下層檢查滑鼠是否點在既有標號上，回傳索引。"""
        for idx in range(len(self.items) - 1, -1, -1):
            item = self.items[idx]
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
            target.scale = round(max(0.5, min(3.0, target.scale + step)), 2)
            self.current_scale = target.scale
            return target.scale
        self.current_scale = round(max(0.5, min(3.0, self.current_scale + step)), 2)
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
        item.x = max(0.0, min(float(max_w), item.x + dx))
        item.y = max(0.0, min(float(max_h), item.y + dy))
        return True

    def to_list(self) -> list[dict]:
        return [item.to_dict() for item in self.items]

    def load_list(self, raw_items: list[dict]) -> None:
        self.items = []
        for raw in raw_items or []:
            if isinstance(raw, dict) and str(raw.get("text", "")).strip():
                self.items.append(AnnotationItem.from_dict(raw))

    def render_onto_image(self, base_image: Image.Image) -> Image.Image:
        """將所有標號高品質合成到原始擷圖上，回傳最終 RGB 圖檔。"""
        rgba = base_image.convert("RGBA")
        for item in self.items:
            sprite = get_item_sprite(item, hex_color=self.badge_color, active_typing=False)
            px = int(round(item.x - sprite.width / 2.0))
            py = int(round(item.y - sprite.height / 2.0))
            rgba.alpha_composite(sprite, dest=(px, py))
        return rgba.convert("RGB")
