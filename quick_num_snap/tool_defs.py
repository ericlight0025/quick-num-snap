"""所有標註工具的定義：名稱、快捷鍵、提示文字、顏色與分類集中在這一張表。

新增工具時先在 TOOLS 加一筆（以及下面的 ToolMode），工具列、快捷鍵、狀態列提示、
底部快捷鍵列、圖層清單名稱與各種分類都會跟著更新。仍須另外寫的是外觀與行為：
annotator 的繪製與點選判定、studio 的圖示與拖曳預覽。漏掉的部分由 tests/test_tool_defs.py 檢查。

這裡不依賴 Tkinter 與其他模組。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ToolMode = Literal["badge", "pen", "highlighter", "rect", "ellipse", "arrow", "text", "mosaic", "crop", "snip",
                   "solid", "hlrect", "line", "eraser", "pan"]

RED = "#EF4444"
YELLOW = "#FFEB3B"
BLACK = "#000000"
# 深色介面上代表紅色與黃色的按鈕、文字顏色
RED_TINT = "#FF9396"
YELLOW_TINT = "#F9D86A"


@dataclass(frozen=True)
class Tool:
    mode: ToolMode
    keys: str  # 快捷鍵字母，第一個顯示在按鈕與快捷鍵列
    hint: str  # 切換到這個工具時狀態列的說明
    short: str = ""  # 底部快捷鍵列的簡稱；只有編輯視窗的進階工具需要
    layer: str = ""  # 圖層清單上的名稱；不會產生圖層的工具留空
    saved: str = ""  # 用這個工具修改並存檔後的訊息；不會改到圖片的工具留空
    basic: bool = False  # 擷圖浮窗也有的基本工具；其餘只在編輯視窗
    # 拖曳兩點的圖形分類：outline 有線寬、fill 整塊填滿、mosaic 馬賽克、region 只框範圍不產生圖形
    shape: Literal["", "outline", "fill", "mosaic", "region"] = ""
    straight: bool = False  # 以長度而非寬高判斷，Shift 鎖定 45 度
    redacts: bool = False  # 會遮住內容，存檔時提醒原文仍在
    color: str | None = None  # 新圖層的預設顏色
    tint: str | None = None  # 介面上代表這個工具的顏色；None 用一般文字色


# 進階工具依左側工具列由上到下的順序排列。
TOOLS: tuple[Tool, ...] = (
    Tool("badge", "bv", "序號：點空白處依序標號，按住圖層可拖曳移動",
         layer="序號", saved="已新增序號並複製圖片", basic=True),
    Tool("pen", "pr", "畫筆：拖曳畫線，按住 Shift 畫直線，圖片下方可換顏色",
         layer="紅筆", saved="已新增畫筆標記並同步剪貼簿", basic=True, color=RED, tint=RED_TINT),
    Tool("highlighter", "hm", "螢光筆：拖曳標記，按住 Shift 畫直線，圖片下方可換顏色",
         layer="螢光筆", saved="已新增螢光筆標記並同步剪貼簿", basic=True, color=YELLOW, tint=YELLOW_TINT),
    Tool("pan", "g", "移動畫面：按住拖曳或按方向鍵移動圖片，不會改到標註；滾輪縮放，Ctrl+0 回到適應視窗",
         short="移動畫面"),
    Tool("rect", "u", "矩形框：拖曳框出重點，按住 Shift 畫正方形",
         short="框", layer="矩形", saved="已新增矩形框並同步剪貼簿", shape="outline", color=RED, tint=RED_TINT),
    Tool("ellipse", "o", "圓形框：拖曳圈出重點，按住 Shift 畫正圓",
         short="圓", layer="圓形", saved="已新增圓形框並同步剪貼簿", shape="outline", color=RED, tint=RED_TINT),
    Tool("solid", "f", "實心方框：拖曳蓋上不透明黑色方塊，按住 Shift 畫正方形",
         short="實心", layer="實心方框", saved="已新增實心方框並同步剪貼簿", shape="fill", redacts=True, color=BLACK),
    Tool("hlrect", "y", "醒目提示方框：拖曳蓋上半透明黃色，底下的字仍看得到，按住 Shift 畫正方形",
         short="醒目", layer="醒目提示", saved="已新增醒目提示方框並同步剪貼簿", shape="fill",
         color=YELLOW, tint=YELLOW_TINT),
    Tool("arrow", "a", "箭頭：從起點拖到目標，按住 Shift 鎖定 45 度",
         short="箭頭", layer="箭頭", saved="已新增箭頭並同步剪貼簿", shape="outline", straight=True,
         color=RED, tint=RED_TINT),
    Tool("line", "l", "線條：拖曳畫直線，按住 Shift 鎖定 45 度",
         short="線條", layer="線條", saved="已新增線條並同步剪貼簿", shape="outline", straight=True,
         color=RED, tint=RED_TINT),
    Tool("text", "t", "文字：點空白處輸入說明文字（可打中文），可選簡單或鮮豔樣式，雙擊文字可修改",
         short="文字", layer="文字", saved="已更新文字方塊並同步剪貼簿"),
    Tool("mosaic", "x", "馬賽克：拖曳蓋住要遮的個資",
         short="馬賽克", layer="馬賽克", saved="已加上馬賽克並同步剪貼簿", shape="mosaic", redacts=True),
    Tool("crop", "c", "裁切：拖曳選出要保留的範圍，單點一下取消裁切，Ctrl+Z 可復原",
         short="裁切", saved="已更新裁切範圍並同步剪貼簿", shape="region", redacts=True),
    Tool("snip", "n", "擷取成新圖：在圖片上拖曳框選，放開後另存成新的一張，原圖不變",
         short="擷取成新圖", shape="region"),
    Tool("eraser", "e", "橡皮擦：點一下或拖過標註，整筆擦掉，Ctrl+Z 可復原",
         short="橡皮擦"),
)

TOOL_BY_MODE: dict[str, Tool] = {t.mode: t for t in TOOLS}
BASIC_TOOLS = tuple(t for t in TOOLS if t.basic)
EXTRA_TOOLS = tuple(t for t in TOOLS if not t.basic)


def tool_keys(tools: tuple[Tool, ...]) -> dict[str, ToolMode]:
    return {key: t.mode for t in tools for key in t.keys}


def modes_with_shape(*shapes: str) -> tuple[ToolMode, ...]:
    return tuple(t.mode for t in TOOLS if t.shape in shapes)
