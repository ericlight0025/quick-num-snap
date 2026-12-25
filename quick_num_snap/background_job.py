from __future__ import annotations

from collections import deque
import gc
import threading
from typing import Any, Callable

Job = Callable[[], Any]
Done = Callable[[Any, "Exception | None"], None]


class LatestJob:
    """在背景執行緒一次跑一件工作；還沒開始的舊工作會被新的取代，只有最後一件一定會執行。

    背景執行緒不碰 Tk：完成的結果先排隊，由主執行緒呼叫 deliver() 或 wait() 時才執行 done。

    背景執行緒活著的期間暫停 Python 的循環垃圾回收。回收可能發生在任何執行緒，若在背景收到已丟棄的
    Tk 圖片，它會等主執行緒處理刪除；主執行緒這時若正在等背景存檔，兩邊就會互等而卡死。
    """

    _alive_count = 0  # 只在主執行緒讀寫

    def __init__(self, name: str) -> None:
        self._name = name
        self._lock = threading.Lock()
        self._next: tuple[Job, Done] | None = None
        self._running = False
        self._accepting = False  # 執行緒還會再回頭看 _next
        self._thread: threading.Thread | None = None
        self._finished: deque[tuple[Done, Any, Exception | None]] = deque()

    def submit(self, job: Job, done: Done) -> None:
        with self._lock:
            self._next = (job, done)
            if self._accepting:
                return
        self.join()  # 上一個執行緒已決定結束，只是還沒完全退出
        # 非 daemon：程式結束時 Python 會等檔案寫完。
        thread = threading.Thread(target=self._run, name=self._name, daemon=False)
        LatestJob._alive_count += 1
        gc.disable()
        self._thread, self._accepting = thread, True
        try:
            thread.start()
        except RuntimeError:  # 系統無法再開執行緒：直接在這裡做完
            self._run()
            self._release_thread()

    def _run(self) -> None:
        while True:
            with self._lock:
                if self._next is None:
                    self._accepting = False
                    return
                (job, done), self._next = self._next, None
                self._running = True
            try:
                result, error = job(), None
            except Exception as exc:
                result, error = None, exc
            with self._lock:
                self._finished.append((done, result, error))
                self._running = False

    def _release_thread(self) -> None:
        if self._thread is not None:
            self._thread = None
            LatestJob._alive_count -= 1
            if LatestJob._alive_count == 0:
                gc.enable()

    @property
    def busy(self) -> bool:
        """還有工作在排隊或執行中。"""
        with self._lock:
            return self._running or self._next is not None

    def join(self) -> None:
        """等所有工作做完，但不回報結果。"""
        if self._thread is not None:
            self._thread.join()
            self._release_thread()

    def deliver(self) -> bool:
        """回報已完成的結果。還需要再呼叫一次時回傳 True。"""
        alive = self._thread is not None and self._thread.is_alive()
        while self._finished:
            done, result, error = self._finished.popleft()
            done(result, error)
        if not alive:
            self._release_thread()
        return alive

    def wait(self) -> None:
        self.join()
        self.deliver()
