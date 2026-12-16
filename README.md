# Quick Num Snap（極簡一鍵擷圖 ＋ 可移動數字圖層 ＋ 即時文字辨識暫存工具）

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![GUI Tkinter](https://img.shields.io/badge/GUI-Tkinter-1f6feb)
![影像 Pillow](https://img.shields.io/badge/%E5%BD%B1%E5%83%8F-Pillow-8CAAE6)
![OCR Windows.Media.Ocr（WinRT）](https://img.shields.io/badge/OCR-Windows.Media.Ocr%EF%BC%88WinRT%EF%BC%89-0078D6)
![Windows 10 | 11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![打包 PyInstaller](https://img.shields.io/badge/%E6%89%93%E5%8C%85-PyInstaller-4B8BBE)
![網路 完全離線](https://img.shields.io/badge/%E7%B6%B2%E8%B7%AF-%E5%AE%8C%E5%85%A8%E9%9B%A2%E7%B7%9A-lightgrey)
![License MIT](https://img.shields.io/badge/License-MIT-yellow)

**技術標籤：** `Python 3.10+` `Tkinter` `Pillow` `Windows.Media.Ocr（WinRT OCR）` `Win32 API（ctypes）` `RegisterHotKey 全域快捷鍵` `系統匣常駐` `多螢幕／高 DPI` `PyInstaller` `unittest` `Windows 10/11` `離線` `MIT`

專為「按一下擷圖 → 圖上直接標數字（隨時可移動圖層）+ 下方立刻產生所有文字 → 按 `Enter` 進剪貼簿並回到編輯模式」設計的 Windows 輕量常駐工具。

## 使用案例

以虛構庫存表示範框選擷圖、序號與數字標註，以及 OCR 文字。下圖為功能示意。

![Quick Num Snap 工作台示意圖：左側暫存紀錄、右上標號編輯、右下 OCR 文字](docs/images/quick-num-snap-workspace-demo.png)

## 核心特色

1. **一鍵擷圖（`PrintScreen`）**：
   - 常駐時安靜縮進右下角系統匣（預設只綁定 `PrintScreen`，不搶佔其他軟體常用快捷鍵）。
   - 支援多螢幕與高 DPI 縮放 1:1 不偏移。
   - 常駐期間會接手 `PrintScreen`，Windows 11 不會再跳出內建「剪取工具」；`Win`／`Alt`／`Ctrl`／`Shift`＋`PrintScreen` 仍保留系統原本功能。
   - 標註時自動關閉輸入法，注音模式下 `P`／`H`／`B` 與數字鍵一樣能用；文字框仍可打中文。
   - **其他擷圖方式（不改變 `PrintScreen`）**：按 `PrintScreen` 一律照舊從框選開始。下面這些放在**系統匣圖示的右鍵選單**與編輯視窗右上角的**「更多擷取 ▾」**，擷到之後一樣是同一個精簡標註畫面（序號、紅筆、螢光筆、OCR、`Enter` 暫存）：
     - **擷取目前視窗**：直接框好目前使用中的視窗（不含 Windows 11 的隱形邊框）。從系統匣選單叫用時，擷取的是工作列底下最上層的那個應用程式視窗；找不到時改成一般框選。
     - **擷取整個螢幕**：框好滑鼠游標所在的那一個螢幕。需要把所有螢幕一次擷下來時，照舊在框選畫面按 `Ctrl+A`。
     - **重複上次框選範圍**：直接套用上一次「按 `Enter` 暫存」的範圍，適合同一個位置要反覆擷圖。範圍記在 `captures/.layers/last_region.json`，重開程式後仍有效；取消的擷圖不會改掉它；螢幕配置變了會自動裁到現有畫面內，整個不在了就改成一般框選。
     - **延遲擷圖（3／5／10 秒）**：倒數期間不開任何視窗，只把系統匣圖示換成剩餘秒數，所以可以從容打開右鍵選單或下拉選單；時間到就凍結畫面，再框選選單。倒數中可從系統匣右鍵「取消延遲擷圖」。
     - 這些功能預設**不綁定任何快捷鍵**，以免搶走其他軟體的組合鍵（`Win`／`Alt`／`Ctrl`／`Shift`＋`PrintScreen` 也仍保留給系統）。需要一鍵叫用時，見下方「自訂快捷鍵」。
2. **三合一標註工具（序號章 ＋ 紅筆 ＋ 螢光筆）＋ 獨立可移動圖層**：
   - **序號模式（快捷鍵 `B`）**：左鍵單點空白處自動依序蓋高對比圓圈編號 `1` → `2` → `3`（刪掉中間號碼自動補號）。
   - **紅筆模式（快捷鍵 `P`）**：按住左鍵自由畫抗鋸齒紅線／圈選重點；**按住 `Shift` 拖曳可畫水平／垂直直線**。
   - **螢光筆模式（快捷鍵 `H`）**：半透明亮黃螢光筆（單一遮罩防疊色變濁，底下深淺色文字皆清晰透出）；**按住 `Shift` 拖曳可拉出筆直螢光標記線**。
   - **直接敲鍵盤數字（含九宮格，不限工具模式）**：滑鼠指哪直接打多位數字（如 `12,500`、`8080`），移開滑鼠或按空白鍵定案。
   - **隨時移動與微調圖層**：切回序號模式後，所有 `1, 2, 3`、紅筆筆畫與螢光筆皆為獨立圖層，可**按住拖曳移動**、**方向鍵 `↑↓←→` 1px 微調**（`Shift+方向鍵` 10px）、**指在圖層上轉滾輪（或按 `[` `]`）調整粗細大小**、**右鍵或 `Delete` 刪除**。
   - **編輯視窗的進階標註工具（畫布左側直排工具列）**：按 `PrintScreen` 的擷圖畫面維持上面三種工具；打開編輯視窗後另有：
     - **矩形框 `U`／圓形框 `O`**：拖曳圈出重點，按住 `Shift` 畫正方形／正圓。
     - **箭頭 `A`**：從起點拖到目標，可搭配序號指向；按住 `Shift` 鎖定 45 度。
     - **文字方塊 `T`**：點空白處跳出輸入框（可打中文），雙擊既有文字方塊修改，清空即刪除。
     - **馬賽克 `X`**：拖曳蓋住個資，輸出圖片只有該範圍被打格子。
     - **裁切 `C`**：拖曳選出要保留的範圍，範圍外變暗；原圖保留，可隨時重拉、單點一下取消，或 `Ctrl+Z` 復原。
     - 這些圖層一樣可以拖曳移動、方向鍵微調、滾輪調粗細、右鍵刪除與 `Ctrl+Z` 復原；舊版程式開啟新圖層檔時只會略過看不懂的圖層，不會出錯。
3. **下方即時產生所有圖片文字**：
   - 框選放開瞬間自動以 Windows 10/11 原生離線繁中 OCR（約 0.1 秒、具逾時自動重置保護）辨識圖片內所有文字，顯示於下方文字框。
4. **安全複製與每張圖配對 `.png + .txt` 暫存（`Enter`）**：
   - 按 `Enter` 立即寫入剪貼簿（若剪貼簿被其他程式鎖定失敗，會**保留畫面與所有標號提示重試**，絕不誤關視窗）。
   - 背景自動存入 `captures/`：
     - `snap_YYYYMMDD_HHMMSS_fff.png`（圖片）
     - `snap_YYYYMMDD_HHMMSS_fff.txt`（該張圖對應的完整文字內容）
     - `latest.txt`（永遠且僅對應**最新一張擷圖**的文字內容）
     - 僅在有標號圖層時才於 `captures/.layers/` 保存原始底圖與圖層 JSON，無標號時不重複存兩份圖。

5. **改檔名（`F2` / `Ctrl+R`）**：擷圖當下按 `F2` 可預先命名；編輯視窗按 `F2`、雙擊左側清單或點檔名可改名，`.png`、`.txt` 與圖層檔一起改，撞名會拒絕。
6. **圖片放大縮小**：編輯視窗在圖片空白處轉滾輪以游標為中心縮放（20%–500%），指在標號上轉滾輪則只調那顆標號；`Ctrl + +/-` 縮放、`Ctrl+0` 適應視窗、`Ctrl+1` 100%；放大後按住滑鼠中鍵或「空白鍵＋左鍵」平移。
7. **釘選擷圖（浮在桌面最上層當參考）**：
   - 編輯視窗工具列按「釘選」或在圖片上按 `Ctrl+T`，把目前這張（含標註）釘在桌面最上層；系統匣右鍵選單的「釘選最新擷圖到桌面最上層」則釘最新一張。可以同時釘好幾張。
   - 釘選圖以 1:1 實體像素顯示在游標所在的螢幕；比螢幕大時先縮到放得下。
   - **左鍵拖曳**移動、**滾輪**以游標為中心縮放（25%–400%）、**`Ctrl`＋滾輪**調透明度、**右鍵選單**可複製圖片／回到 100%／調透明度／關閉；**雙擊或 `Esc`** 關閉，`Ctrl+C` 複製。
8. **4K / 高 DPI 自適應**：視窗、按鈕、文字框與預設標號大小依系統縮放自動放大；主視窗預設佔螢幕約 84%×85%，圖片區與文字區中間可拖曳調整高度。

## 啟動與環境

- 環境需求：Windows 10/11、Python `>= 3.10`、依賴見 `requirements.txt`（`Pillow>=10.0.0`）。
- **背景常駐系統匣（推薦）**：雙擊 `run_quick_num_snap.bat`（直接縮進系統匣，按 `PrintScreen` 擷圖；雙擊系統匣圖示可隨時打開編輯與歷史視窗）。
- **開啟圖層編輯與暫存紀錄視窗**：雙擊 `open_history.bat`
- **單次立即擷圖（不常駐）**：雙擊 `snap_once.bat`
- **除錯日誌**：自動滾動寫入 `logs/quick_num_snap.log`。

### 自訂快捷鍵

從**系統匣右鍵選單「快捷鍵設定…」**或編輯視窗**「更多擷取 ▾」→「快捷鍵設定…」**打開設定視窗：

1. 點一下功能右邊的欄位，欄位顯示「請按下組合鍵…」後，直接按想要的組合鍵（例如 `Ctrl`＋`Alt`＋`W`）。`Esc` 取消錄製，`Backspace` 或「清除」改回不使用。
2. 可以取消勾選「按 PrintScreen 框選擷圖」，改用自己設定的按鍵（關掉時必須替框選擷圖設一組）。
3. 按「儲存」後寫入 `config.json`，**常駐中的程式立即套用，不必重開**。

設定時會先檢查：單獨一個字母、數字或空白鍵（沒有 `Ctrl`／`Alt`）會在打字時誤觸，不接受；兩個功能用了同一組鍵也不接受。如果某組鍵已被其他軟體佔用，設定視窗會直接告訴你是哪一項，換一組即可；那項功能仍可從系統匣選單使用。設定視窗開著時，擷圖熱鍵會暫停，避免錄製時跳出擷圖畫面。

可錄製的按鍵：`A`–`Z`、`0`–`9`、`F1`–`F24`、`Pause`、`ScrollLock`、`Insert`、`Delete`、`Home`、`End`、`PageUp`、`PageDown`、`Space`，可搭配 `Ctrl`、`Alt`、`Shift`。

也可以直接編輯 `config.json`（放在程式或 EXE 同一個資料夾，可從 `config.example.json` 複製），改完重新啟動。對應欄位如下，留空代表不綁定（預設）：

| 設定 | 功能 | 預設 |
| --- | --- | --- |
| `window_hotkey` | 擷取目前視窗 | 不綁定 |
| `screen_hotkey` | 擷取游標所在的整個螢幕 | 不綁定 |
| `repeat_region_hotkey` | 重複上次框選範圍 | 不綁定 |
| `delay_hotkey` | 延遲擷圖 | 不綁定 |
| `capture_delay_sec` | `delay_hotkey` 的倒數秒數（1–60） | `3` |
| `backup_hotkey` | 框選擷圖（PrintScreen 以外再加一組） | 不綁定 |
| `use_print_screen` | 按 PrintScreen 框選擷圖 | `true` |

組合鍵若已被其他程式佔用，程式照常啟動，系統匣選單上不會顯示那組熱鍵，功能仍可從選單使用。

### 快捷鍵一覽

| 位置 | 按鍵 | 功能 |
| --- | --- | --- |
| 任何地方 | `PrintScreen` | 框選擷圖（唯一預設綁定的全域鍵；可在「快捷鍵設定」關掉或另設） |
| 任何地方 | 自訂 | 擷取視窗／整個螢幕／重複上次範圍／延遲擷圖（預設不綁定，見「自訂快捷鍵」） |
| 框選畫面 | `Ctrl+A` | 擷取所有螢幕 |
| 框選畫面 | `Esc`／右鍵 | 取消 |
| 標註畫面 | `B`／`P`／`H` | 序號／紅筆／螢光筆 |
| 標註畫面 | 數字鍵 | 在游標處直接打數字 |
| 標註畫面 | `Enter`／`Ctrl+Enter` | 複製到剪貼簿並暫存 |
| 標註畫面 | `F2`／`Ctrl+R` | 預先命名 |
| 標註畫面 | `Ctrl+C` | 複製辨識文字 |
| 標註／編輯 | `Ctrl+Z` | 復原 |
| 標註畫面 | `Backspace` | 刪除最後一個圖層 |
| 編輯視窗 | `Backspace` | 復原 |
| 標註／編輯 | 方向鍵（`Shift` 加速）、`[` `]`、滾輪、`Delete`、右鍵 | 微調、粗細大小、刪除圖層 |
| 編輯視窗 | `U`／`O`／`A`／`T`／`X`／`C` | 矩形框／圓形框／箭頭／文字／馬賽克／裁切 |
| 編輯視窗 | `Ctrl+T` | 釘選目前這張到桌面最上層 |
| 編輯視窗 | `Ctrl+C`／`Enter` | 複製圖片 |
| 編輯視窗 | `F2`／`Ctrl+R` | 改檔名 |
| 編輯視窗 | `Ctrl` `+`／`-`／`0`／`1`、滾輪、中鍵或空白鍵＋左鍵 | 縮放、適應視窗、100%、平移 |
| 釘選圖 | 拖曳／滾輪／`Ctrl`＋滾輪／`Esc` 或雙擊 | 移動／縮放／透明度／關閉 |
| 系統匣圖示 | 單擊／雙擊／右鍵 | 擷圖／開編輯視窗／更多擷取方式與釘選 |

## 下載 Windows EXE

Windows 10／11（64 位元）可直接下載並執行。

- [從 Releases 下載 QuickNumSnap.exe](https://github.com/ericlight0025/quick-num-snap/releases/latest/download/QuickNumSnap.exe)

## 打包 Windows EXE

在 Windows 的命令提示字元切到專案資料夾，安裝依賴並執行打包：

```bat
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt PyInstaller==6.20.0
build_exe.bat
```

完成後雙擊 `dist\QuickNumSnap.exe`，程式會常駐系統匣。收到 EXE 的使用者可直接執行，不必安裝 Python。請把 EXE 放在可寫入的資料夾，因為 `captures/`、`logs/` 與選用的 `config.json` 都以 EXE 所在位置為基準。OCR 仍使用 Windows 本機辨識功能。

### 發佈新版

更新 `pyproject.toml` 與 `quick_num_snap/__init__.py` 的版號，合併到 `main` 即可。GitHub Actions 會在 Windows 上測試、打包，並用滑鼠鍵盤實際操作 EXE，全部通過後自動建立 Release 並附上 EXE。版號沒變時只測試、不發佈。
