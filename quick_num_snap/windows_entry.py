"""PyInstaller 的 Windows 單檔程式入口。"""

import os
import sys

from quick_num_snap.__main__ import main


if __name__ == "__main__":
    # 無主控台的 EXE 沒有標準輸出，仍需讓 argparse 能正常結束。
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    raise SystemExit(main())
