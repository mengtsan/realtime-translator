"""階段 5：整合主程式（行程內模型 + 一次解碼 + 緩衝式同步 + 播放清單）。

架構要點（為何這樣設計）：
  - ASR(transformers) 與翻譯(transformers) 都在「同一個 Python 行程 / 同一個 CUDA context」內，
    由單一 worker 嚴格序列化執行（同一時間只有一個 GPU 工作），避免跨行程/重疊使用 GPU 而 deadlock。
  - 音訊一次解碼成陣列，不開持續串流的 ffmpeg 子程序。
  - 模型只在啟動時載入一次，切換影片時重用。

同步策略：每句字幕帶影片時間軸起始秒，播放端依 player.position() 在正確時間點顯示；
若播放追上「尚未處理到」的區段就暫停緩衝，處理產出後再續播。

用法：
    python main.py [影片或資料夾路徑]
    （不給參數則開啟目前目錄的影片清單；播放清單視窗點選即播）
"""
import os
import queue
import subprocess
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8")

import numpy as np
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from asr import get_asr
from overlay import PlayerWindow
from translator import get_translator
from vad import VADSegmenter

SR = 16000


def start_decode_proc(path: str) -> subprocess.Popen:
    """以 Popen 啟動解碼，讓切換影片時可中止前一個尚未完成的解碼。"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        ["ffmpeg", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-nostdin", "-y", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=creationflags,
    )


class _AudioFeed:
    """背景執行緒邊解碼邊寫入的成長中緩衝區；worker 邊讀邊處理，不必等整檔解完。"""

    def __init__(self):
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.done = threading.Event()

    def append(self, data: bytes):
        with self._lock:
            self._buf.extend(data)

    def n_samples(self) -> int:
        with self._lock:
            return len(self._buf) // 4

    def slice(self, start: int, end: int) -> np.ndarray:
        with self._lock:
            raw = bytes(self._buf[start * 4:end * 4])
        return np.frombuffer(raw, dtype=np.float32)


class Controller:
    """持有常駐模型；管理單一影片的處理 worker，可切換影片。"""

    def __init__(self, win: PlayerWindow):
        self.win = win
        self.transcribe = None
        self.translate = None
        self.models_ready = threading.Event()

        self.run_stop = threading.Event()      # 目前這支 worker 的停止旗標
        self.subtitle_queue: "queue.Queue" = queue.Queue()
        self.progress = {"processed_sec": 0.0}
        self.seek_to = None
        self.pending = []
        self.shown_idx = -1
        self.buffering = False
        self.active = False                    # 是否已選定影片（含解碼中）
        self._decode_proc = None               # 目前進行中的解碼子程序（可中止）

        threading.Thread(target=self._load_models, daemon=True).start()

    def _load_models(self):
        self.transcribe = get_asr()
        self.translate = get_translator()
        self.models_ready.set()

    # ---- 切換 / 播放影片 ----
    def play_video(self, path: str):
        if not self.models_ready.is_set():
            self.win.set_text("模型載入中，請稍候…")
            return
        # 停掉舊 worker、中止尚未完成的舊解碼、清空狀態
        self.run_stop.set()
        self.run_stop = threading.Event()
        old_proc = self._decode_proc
        if old_proc is not None and old_proc.poll() is None:
            old_proc.kill()
        self.subtitle_queue = queue.Queue()
        self.progress = {"processed_sec": 0.0}
        self.pending = []
        self.shown_idx = -1
        self.buffering = False
        self._ready_to_play = False
        self.seek_to = None
        self.active = True     # 立即標記「已選定影片」，避免閒置提示蓋掉解碼進度訊息

        self.win.load_video(path)
        self.win.set_text("解碼音訊中…")
        threading.Thread(target=self._prepare_and_run, args=(path, self.run_stop), daemon=True).start()

    def _prepare_and_run(self, path: str, run_stop: threading.Event):
        proc = start_decode_proc(path)
        self._decode_proc = proc
        feed = _AudioFeed()
        threading.Thread(target=self._reader, args=(proc, feed, run_stop), daemon=True).start()
        threading.Thread(target=self._worker, args=(feed, run_stop), daemon=True).start()
        # 不必等解碼完成；播放可立即開始，worker 邊解碼邊處理（由緩衝暫停機制保持同步）
        self._ready_to_play = True

    def _reader(self, proc: subprocess.Popen, feed: "_AudioFeed", run_stop: threading.Event):
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk or run_stop.is_set():
                    break
                feed.append(chunk)
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            proc.wait()
            feed.done.set()

    def request_seek(self, sec: float):
        """使用者拉動進度條時呼叫；若目標在「尚未處理到」的前方，worker 會跳到該點繼續處理。"""
        self.seek_to = sec

    def _worker(self, feed: "_AudioFeed", run_stop: threading.Event):
        seg = VADSegmenter()
        block = int(SR * 0.5)
        i = 0
        while True:
            if run_stop.is_set():
                return
            # 快轉：若使用者拉到「目前處理進度前方」，直接跳過中間（略過段落不產字幕）
            st = self.seek_to
            if st is not None:
                self.seek_to = None
                target = int(st * SR)
                if target > i:
                    i = (target // block) * block
                    seg = VADSegmenter()
                    seg.consumed = i  # 維持時間戳對齊影片時間軸

            n = feed.n_samples()
            end = min(i + block, n)
            if end <= i:
                if feed.done.is_set():
                    break
                time.sleep(0.05)
                continue

            sentence_audio = seg.feed(feed.slice(i, end))
            i = end
            self.progress["processed_sec"] = (seg.consumed + len(seg.buf)) / SR
            if sentence_audio is None:
                continue
            start_sec = seg.last_start_sec
            src = self.transcribe(sentence_audio)
            if not src:
                continue
            try:
                tgt = self.translate(src)
            except Exception as e:
                print(f"[translate skip] {type(e).__name__}", file=sys.stderr)
                continue
            if tgt and not run_stop.is_set():
                self.subtitle_queue.put((start_sec, tgt))
        self.progress["processed_sec"] = float("inf")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "."
    start_dir = arg if os.path.isdir(arg) else (os.path.dirname(os.path.abspath(arg)) or ".")
    autoplay = arg if os.path.isfile(arg) else None

    app = QApplication(sys.argv[:1])
    win = PlayerWindow(start_dir)
    win.show()
    win.set_text("模型載入中…（首次會下載模型）")

    ctrl = Controller(win)
    ctrl._ready_to_play = False
    win.on_video_selected = ctrl.play_video

    HOLD_SEC = 6.0
    LEAD_SEC = 0.3
    started_play = {"v": False}

    def poll():
        # 模型就緒提示
        if not ctrl.models_ready.is_set():
            return
        if autoplay and not ctrl.active and not getattr(ctrl, "_kicked", False):
            ctrl._kicked = True
            ctrl.play_video(autoplay)
            return

        # 影片解碼完成 → 開始播放
        if getattr(ctrl, "_ready_to_play", False) and not started_play["v"]:
            win.set_text("")
            win.start()
            started_play["v"] = True
        if not started_play["v"]:
            if not ctrl.active:
                # 尚未選片：提示
                if win.playlist.count() == 0:
                    win.set_text("請按「開啟資料夾」選擇影片")
                else:
                    win.set_text("請在播放清單點選影片")
            return

        # 收字幕
        got = False
        try:
            while True:
                ctrl.pending.append(ctrl.subtitle_queue.get_nowait())
                got = True
        except queue.Empty:
            pass
        if got:
            ctrl.pending.sort(key=lambda x: x[0])

        pos = win.position_sec()

        if ctrl.progress["processed_sec"] < pos + LEAD_SEC:
            if not ctrl.buffering:
                win.player.pause()
                ctrl.buffering = True
                win.set_text("（字幕處理中…）")
            return
        elif ctrl.buffering:
            win.player.play()
            ctrl.buffering = False
            ctrl.shown_idx = -1

        idx = -1
        for i, (start_sec, _) in enumerate(ctrl.pending):
            if start_sec <= pos:
                idx = i
            else:
                break
        if idx >= 0:
            if idx != ctrl.shown_idx:
                win.set_text(ctrl.pending[idx][1])
                ctrl.shown_idx = idx
            else:
                start_sec = ctrl.pending[idx][0]
                if idx + 1 >= len(ctrl.pending) and pos - start_sec > HOLD_SEC:
                    win.set_text("")

    # 切換影片時，poll 需重置 started_play
    def on_select(path):
        started_play["v"] = False
        ctrl.play_video(path)
    win.on_video_selected = on_select

    def on_seek(sec):
        ctrl.request_seek(sec)
        ctrl.shown_idx = -1   # 重新評估該位置要顯示哪句字幕
    win.on_seek = on_seek

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(50)

    try:
        app.exec()
    finally:
        ctrl.run_stop.set()


if __name__ == "__main__":
    main()
