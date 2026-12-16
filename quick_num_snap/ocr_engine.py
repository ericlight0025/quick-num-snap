from __future__ import annotations

import base64
import ctypes
from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
from typing import Callable

from PIL import Image, ImageOps

from .logging_utils import get_logger


logger = get_logger("ocr")
CREATE_NO_WINDOW = 0x08000000

# PowerShell 5.1 預熱常駐 Worker：載入一次 WinRT Windows.Media.Ocr，後續每張圖 ~60-120ms 完成辨識
_PS_OCR_WORKER_SCRIPT = r"""
$ProgressPreference = 'SilentlyContinue'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$stdinReader = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), $utf8NoBom)
$stdoutWriter = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput(), $utf8NoBom)
$stdoutWriter.AutoFlush = $true

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile,Windows.Foundation,ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
})[0]

function Await-WinRt($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
    if ($langs.Count -gt 0) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0])
    }
}

$stdoutWriter.WriteLine('{"status":"ready"}')

while ($null -ne ($line = $stdinReader.ReadLine())) {
    $trimmed = $line.Trim()
    if ($trimmed -eq '__EXIT__') { break }
    if ($trimmed -eq '') { continue }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        if ($null -eq $engine) {
            throw 'Windows.Media.Ocr engine unavailable'
        }
        $req = $trimmed | ConvertFrom-Json
        $imgPath = [string]$req.path
        $file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $ocrResult = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        } finally {
            if ($null -ne $stream) { $stream.Dispose() }
        }

        $linesOut = @()
        foreach ($ocrLine in $ocrResult.Lines) {
            $wordsOut = @()
            foreach ($w in $ocrLine.Words) {
                $r = $w.BoundingRect
                $wordsOut += @{
                    t = $w.Text
                    x = [math]::Round($r.X, 1)
                    y = [math]::Round($r.Y, 1)
                    w = [math]::Round($r.Width, 1)
                    h = [math]::Round($r.Height, 1)
                }
            }
            $linesOut += ,$wordsOut
        }
        $sw.Stop()
        $resp = @{
            ok = $true
            ms = $sw.ElapsedMilliseconds
            lines = $linesOut
        } | ConvertTo-Json -Compress -Depth 6
        $stdoutWriter.WriteLine($resp)
    } catch {
        $sw.Stop()
        $errResp = @{
            ok = $false
            ms = $sw.ElapsedMilliseconds
            error = $_.Exception.Message
        } | ConvertTo-Json -Compress
        $stdoutWriter.WriteLine($errResp)
    }
}
"""


@dataclass
class OcrOutcome:
    ok: bool
    text: str
    elapsed_ms: int
    line_count: int
    error: str = ""


def _is_cjk(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    return (
        0x2E80 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0xFE30 <= cp <= 0xFE4F
        or 0xFF00 <= cp <= 0xFFEF
        or 0x3000 <= cp <= 0x303F
    )


def _is_ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


_NO_SPACE_BEFORE = set(".,;:!?)]}%°、，。：；！？）」』】》〉")
_NO_SPACE_AFTER = set("([{$NT¥€£#（「『【《〈")


def join_ocr_words(words: list[dict]) -> str:
    """智慧合併 Windows.Media.Ocr 的分詞結果：消除中文字間多餘空白，保留英文單字與欄位間距。"""
    if not words:
        return ""

    parts: list[str] = []
    n = len(words)
    for idx, item in enumerate(words):
        token = str(item.get("t", "")).strip()
        if not token:
            continue

        if token == "一" and 0 < idx < n - 1:
            prev_t = str(words[idx - 1].get("t", "")).strip()
            next_t = str(words[idx + 1].get("t", "")).strip()
            if prev_t and next_t and _is_ascii_alnum(prev_t[-1]) and _is_ascii_alnum(next_t[0]):
                token = "-"

        if not parts:
            parts.append(token)
            continue

        prev_item = words[idx - 1]
        prev_token = parts[-1]
        prev_last = prev_token[-1]
        curr_first = token[0]

        prev_right = float(prev_item.get("x", 0.0)) + float(prev_item.get("w", 0.0))
        curr_left = float(item.get("x", 0.0))
        avg_h = max(12.0, (float(prev_item.get("h", 16.0)) + float(item.get("h", 16.0))) / 2.0)
        gap = curr_left - prev_right

        if gap > avg_h * 2.2:
            parts.append("    " + token)
            continue

        so_far = "".join(parts)
        if token in {",", "."} and prev_last.isdigit() and idx + 1 < n:
            next_t = str(words[idx + 1].get("t", "")).strip()
            if next_t and next_t[0].isdigit():
                parts.append(token)
                continue
        if so_far.endswith((",", ".")) and len(so_far) >= 2 and so_far[-2].isdigit() and curr_first.isdigit():
            parts.append(token)
            continue

        if token in {"-", "/", "_"} or prev_last in {"-", "/", "_"}:
            if gap <= avg_h * 0.8:
                parts.append(token)
                continue

        if curr_first in _NO_SPACE_BEFORE or prev_last in _NO_SPACE_AFTER:
            parts.append(token)
            continue

        if _is_cjk(prev_last) and _is_cjk(curr_first):
            if gap > avg_h * 0.9:
                parts.append(" " + token)
            else:
                parts.append(token)
            continue

        if (_is_cjk(prev_last) and curr_first.isascii()) or (prev_last.isascii() and _is_cjk(curr_first)):
            if prev_last == ":" or gap > avg_h * 0.45:
                parts.append(" " + token)
            else:
                parts.append(token)
            continue

        parts.append(" " + token)

    text = "".join(parts)
    text = re.sub(r"\bNT\s+\$", "NT$", text)
    return text.strip()


def reconstruct_ocr_lines(raw_lines: list) -> str:
    """將同一水平高度（表格同列不同欄）或由上到下的 OCR 行重組為乾淨多行文字。"""
    if not raw_lines:
        return ""
    if isinstance(raw_lines, dict):
        raw_lines = [[raw_lines]]
    elif raw_lines and isinstance(raw_lines[0], dict):
        raw_lines = [raw_lines]

    enriched: list[tuple[float, float, float, list[dict]]] = []
    for words in raw_lines:
        if isinstance(words, dict):
            words = [words]
        if not words:
            continue
        ys = [float(w.get("y", 0.0)) for w in words]
        hs = [max(8.0, float(w.get("h", 16.0))) for w in words]
        xs = [float(w.get("x", 0.0)) for w in words]
        top_y = sum(ys) / len(ys)
        avg_h = sum(hs) / len(hs)
        left_x = min(xs)
        enriched.append((top_y, left_x, avg_h, words))

    if not enriched:
        return ""

    enriched.sort(key=lambda item: (item[0], item[1]))

    merged_rows: list[list[tuple[float, float, float, list[dict]]]] = []
    for entry in enriched:
        top_y, left_x, avg_h, _ = entry
        if not merged_rows:
            merged_rows.append([entry])
            continue
        last_row = merged_rows[-1]
        row_y = sum(e[0] for e in last_row) / len(last_row)
        row_h = sum(e[2] for e in last_row) / len(last_row)
        if abs(top_y - row_y) <= max(row_h, avg_h) * 0.55:
            last_row.append(entry)
        else:
            merged_rows.append([entry])

    final_lines: list[str] = []
    for row in merged_rows:
        row.sort(key=lambda e: e[1])
        combined_words: list[dict] = []
        for _, _, _, words in row:
            combined_words.extend(words)
        line_str = join_ocr_words(combined_words)
        if line_str:
            final_lines.append(line_str)

    return "\n".join(final_lines)


def prepare_image_for_ocr(image: Image.Image, upscale_min_height: int = 720) -> Image.Image:
    """針對小字或窄區域擷圖自動放大與補邊，大幅提升數字與中英混排辨識率。"""
    rgb = image.convert("RGB")
    w, h = rgb.size
    if w < 4 or h < 4:
        return rgb

    scale = 1.0
    if h < 180 or w < 260:
        scale = 2.5
    elif h < upscale_min_height:
        scale = 2.0

    if scale > 1.0 and (w * scale) <= 4200 and (h * scale) <= 4200:
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        rgb = rgb.resize(new_size, Image.Resampling.BICUBIC)

    border_color = rgb.getpixel((0, 0))
    rgb = ImageOps.expand(rgb, border=16, fill=border_color)
    return rgb


class _WorkerProcessHandle:
    """封裝單一 OCR 子程序及其非阻塞 stdout 佇列與 stderr 緩衝區，支援隨時安全強制終止。"""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self.stdout_queue: queue.Queue[str | None] = queue.Queue()
        self.stderr_tail: deque[str] = deque(maxlen=30)
        self._terminated = False

        threading.Thread(target=self._read_stdout_loop, daemon=True, name="WinOcrStdout").start()
        threading.Thread(target=self._read_stderr_loop, daemon=True, name="WinOcrStderr").start()

    def _read_stdout_loop(self) -> None:
        stream = self.proc.stdout
        if stream is None:
            self.stdout_queue.put(None)
            return
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                self.stdout_queue.put(line)
        except Exception as exc:
            if not self._terminated:
                logger.debug("OCR stdout 讀取結束：%s", exc)
        finally:
            self.stdout_queue.put(None)

    def _read_stderr_loop(self) -> None:
        stream = self.proc.stderr
        if stream is None:
            return
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                cleaned = line.strip()
                if cleaned:
                    self.stderr_tail.append(cleaned)
                    logger.warning("OCR worker stderr: %s", cleaned)
        except Exception:
            pass

    def is_alive(self) -> bool:
        return (not self._terminated) and (self.proc.poll() is None)

    def last_stderr_summary(self) -> str:
        if not self.stderr_tail:
            return ""
        return " | ".join(list(self.stderr_tail)[-3:])

    def shutdown(self, grace_timeout: float = 0.25, force_immediate: bool = False) -> None:
        """終止子程序（不依賴任何請求鎖，可由逾時處理或 close() 直接呼叫以瞬間解除阻塞）。"""
        self._terminated = True
        if self.proc.poll() is None:
            if not force_immediate and grace_timeout > 0:
                try:
                    if self.proc.stdin:
                        self.proc.stdin.write("__EXIT__\n")
                        self.proc.stdin.flush()
                    self.proc.wait(timeout=grace_timeout)
                except Exception:
                    pass
            if self.proc.poll() is None:
                try:
                    self.proc.kill()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=0.5)
                except Exception:
                    pass

        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass


class WindowsOcrWorker:
    """背景常駐的 Windows.Media.Ocr 引擎：具備單次請求逾時保護、stderr 紀錄與無死鎖快速關閉。"""

    def __init__(
        self,
        upscale_min_height: int = 720,
        request_timeout_sec: float = 6.0,
        startup_timeout_sec: float = 8.0,
        worker_cmd_override: list[str] | None = None,
    ) -> None:
        self.upscale_min_height = upscale_min_height
        self.request_timeout_sec = max(0.2, float(request_timeout_sec))
        self.startup_timeout_sec = max(0.2, float(startup_timeout_sec))
        self._worker_cmd_override = worker_cmd_override

        # _state_lock 僅保護 _handle 與 _closed 指標（不跨 I/O 持有，確保 close() 永遠瞬間取得並殺掉卡住的子程序）
        self._state_lock = threading.Lock()
        # _req_lock 序列化單次請求（取得時亦帶 timeout）
        self._req_lock = threading.Lock()
        self._handle: _WorkerProcessHandle | None = None
        self._closed = False

    def start_background_warmup(self) -> None:
        def _warmup() -> None:
            if not self._req_lock.acquire(timeout=self.startup_timeout_sec):
                return
            try:
                self._get_or_spawn_handle_locked()
            finally:
                self._req_lock.release()

        threading.Thread(target=_warmup, daemon=True, name="WinOcrWarmup").start()

    @staticmethod
    def _powershell_path() -> Path:
        # 只由 Windows 系統目錄啟動，不搜尋 EXE 所在目錄或目前工作目錄。
        buf = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
        if not 0 < length < len(buf):
            raise OSError("無法取得 Windows 系統目錄")
        return Path(buf.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe"

    def _build_worker_command(self) -> list[str]:
        if self._worker_cmd_override is not None:
            return list(self._worker_cmd_override)
        encoded_cmd = base64.b64encode(_PS_OCR_WORKER_SCRIPT.encode("utf-16-le")).decode("ascii")
        return [
            str(self._powershell_path()),
            "-NoProfile",
            "-NoLogo",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded_cmd,
        ]

    def _detach_and_kill_handle(self, expected: _WorkerProcessHandle | None = None, force: bool = True) -> None:
        target: _WorkerProcessHandle | None = None
        with self._state_lock:
            if expected is None or self._handle is expected:
                target = self._handle
                self._handle = None
            else:
                target = expected
        if target is not None:
            target.shutdown(grace_timeout=0.0 if force else 0.25, force_immediate=force)

    def _get_or_spawn_handle_locked(self) -> tuple[_WorkerProcessHandle | None, str]:
        """呼叫端需已持有 _req_lock。"""
        with self._state_lock:
            if self._closed:
                return None, "OCR 服務已關閉"
            if self._handle is not None and self._handle.is_alive():
                return self._handle, ""
            stale = self._handle
            self._handle = None

        if stale is not None:
            stale.shutdown(force_immediate=True)

        try:
            proc = subprocess.Popen(
                self._build_worker_command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            logger.error("啟動 OCR 子程序失敗：%s", exc)
            return None, f"無法啟動 OCR 背景服務：{exc}"

        handle = _WorkerProcessHandle(proc)
        try:
            ready_line = handle.stdout_queue.get(timeout=self.startup_timeout_sec)
        except queue.Empty:
            stderr_msg = handle.last_stderr_summary()
            handle.shutdown(force_immediate=True)
            err = f"OCR 背景服務啟動逾時（>{self.startup_timeout_sec:.1f}s）"
            if stderr_msg:
                err = f"{err}：{stderr_msg}"
            logger.error(err)
            return None, err

        if not ready_line or "ready" not in ready_line:
            stderr_msg = handle.last_stderr_summary()
            handle.shutdown(force_immediate=True)
            err = "OCR 背景服務未正常就緒"
            if stderr_msg:
                err = f"{err}：{stderr_msg}"
            logger.error(err)
            return None, err

        with self._state_lock:
            if self._closed:
                handle.shutdown(force_immediate=True)
                return None, "OCR 服務已關閉"
            self._handle = handle
        return handle, ""

    def recognize_image(self, image: Image.Image, timeout_sec: float | None = None) -> OcrOutcome:
        t0 = time.perf_counter()
        if image.width < 4 or image.height < 4:
            return OcrOutcome(ok=True, text="", elapsed_ms=0, line_count=0)

        eff_timeout = max(0.2, float(timeout_sec if timeout_sec is not None else self.request_timeout_sec))
        # 尚未取得請求鎖時不建立含有畫面的暫存檔。
        if not self._req_lock.acquire(timeout=eff_timeout):
            return OcrOutcome(False, "", int((time.perf_counter() - t0) * 1000), 0,
                              error=f"等待前次 OCR 佇列逾時（>{eff_timeout:.1f}s）")
        tmp_path = None
        try:
            try:
                handle, start_err = self._get_or_spawn_handle_locked()
                if handle is None or handle.proc.stdin is None:
                    return OcrOutcome(
                        ok=False,
                        text="",
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        line_count=0,
                        error=start_err or "無法啟動 Windows.Media.Ocr 背景服務",
                    )

                prepared = prepare_image_for_ocr(image, upscale_min_height=self.upscale_min_height)
                with tempfile.NamedTemporaryFile(prefix="qns_ocr_", suffix=".png", delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                    prepared.save(tmp, format="PNG", compress_level=1)
                payload = json.dumps({"path": str(tmp_path)}, ensure_ascii=False)
                try:
                    handle.proc.stdin.write(payload + "\n")
                    handle.proc.stdin.flush()
                except Exception as exc:
                    stderr_msg = handle.last_stderr_summary()
                    self._detach_and_kill_handle(handle, force=True)
                    err = f"傳送圖片至 OCR 服務失敗：{exc}"
                    if stderr_msg:
                        err = f"{err} ({stderr_msg})"
                    logger.warning(err)
                    return OcrOutcome(
                        ok=False,
                        text="",
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        line_count=0,
                        error=err,
                    )

                try:
                    raw_resp = handle.stdout_queue.get(timeout=eff_timeout)
                except queue.Empty:
                    stderr_msg = handle.last_stderr_summary()
                    self._detach_and_kill_handle(handle, force=True)
                    err = f"OCR 辨識逾時（>{eff_timeout:.1f}s），已自動重置背景服務"
                    if stderr_msg:
                        err = f"{err} ({stderr_msg})"
                    logger.error(err)
                    return OcrOutcome(
                        ok=False,
                        text="",
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        line_count=0,
                        error=err,
                    )

                if not raw_resp:
                    stderr_msg = handle.last_stderr_summary()
                    self._detach_and_kill_handle(handle, force=True)
                    err = "OCR 背景服務已中斷或無回應"
                    if stderr_msg:
                        err = f"{err} ({stderr_msg})"
                    logger.warning(err)
                    return OcrOutcome(
                        ok=False,
                        text="",
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        line_count=0,
                        error=err,
                    )
            finally:
                self._req_lock.release()

            data = json.loads(raw_resp)
            if not data.get("ok"):
                err_msg = str(data.get("error", "未知 OCR 錯誤"))
                logger.warning("OCR 回報失敗：%s", err_msg)
                return OcrOutcome(
                    ok=False,
                    text="",
                    elapsed_ms=int(data.get("ms") or ((time.perf_counter() - t0) * 1000)),
                    line_count=0,
                    error=err_msg,
                )

            raw_lines = data.get("lines") or []
            text = reconstruct_ocr_lines(raw_lines)
            line_count = len(text.splitlines()) if text else 0
            total_ms = int((time.perf_counter() - t0) * 1000)
            return OcrOutcome(ok=True, text=text, elapsed_ms=total_ms, line_count=line_count)
        except Exception as exc:
            logger.exception("OCR 處理發生未預期例外")
            return OcrOutcome(
                ok=False,
                text="",
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                line_count=0,
                error=str(exc),
            )
        finally:
            if tmp_path is not None:
                for delay in (0, 0.05, 0.2):
                    try:
                        if delay:
                            time.sleep(delay)
                        tmp_path.unlink(missing_ok=True)
                        break
                    except OSError:
                        if delay == 0.2:
                            logger.warning("OCR 暫存圖片清理失敗，請檢查系統暫存資料夾")

    def recognize_async(
        self,
        image: Image.Image,
        callback: Callable[[OcrOutcome], None],
    ) -> threading.Event:
        done_event = threading.Event()
        img_copy = image.copy()

        def _job() -> None:
            try:
                outcome = self.recognize_image(img_copy)
            except Exception as exc:
                logger.exception("非同步 OCR 例外")
                outcome = OcrOutcome(ok=False, text="", elapsed_ms=0, line_count=0, error=str(exc))
            try:
                callback(outcome)
            except Exception:
                logger.exception("OCR callback 執行失敗")
            finally:
                done_event.set()

        threading.Thread(target=_job, daemon=False, name="WinOcrRecognize").start()
        return done_event

    def close(self) -> None:
        """非阻塞快速關閉：不等待 _req_lock，直接標記關閉並終止子程序，讓正在等待 stdout 的執行緒立即解鎖。"""
        with self._state_lock:
            self._closed = True
            handle = self._handle
            self._handle = None
        if handle is not None:
            handle.shutdown(grace_timeout=0.25, force_immediate=False)
