"""原始碼與 Windows 單檔程式共用的本機資料根目錄。"""

from pathlib import Path
import sys


# 單檔程式會解壓縮到暫存區，本機設定、擷圖和日誌須留在 EXE 旁。
PACKAGE_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
