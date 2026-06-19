"""階段 1：從影片檔擷取 16kHz 單聲道音訊串流。"""
import queue
import subprocess
import threading
import time

import numpy as np

SAMPLE_RATE = 16000
BLOCK_SEC = 0.5


def capture_file(path: str, audio_queue: "queue.Queue[np.ndarray]", stop_flag: threading.Event,
                  sr: int = SAMPLE_RATE, block_sec: float = BLOCK_SEC, realtime: bool = False):
    """用 ffmpeg 邊解碼邊餵音框。

    realtime=False（預設，單元測試用）：解碼多快就餵多快。
    realtime=True（階段 5 整合用）：依音框時長節流，讓擷取速度貼齊實際播放時間軸，
    這樣才能跟畫面上另開的影片視窗大致同步。
    """
    cmd = ["ffmpeg", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"]
    # CREATE_NO_WINDOW：避免在 Windows 上彈出 ffmpeg 的主控台視窗（getattr 兼顧非 Windows）。
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=creationflags
    )
    block_bytes = int(sr * block_sec) * 4  # f32 = 4 bytes/sample
    start = time.monotonic()
    fed_sec = 0.0
    try:
        while not stop_flag.is_set():
            raw = proc.stdout.read(block_bytes)
            if not raw:
                break
            if realtime:
                fed_sec += block_sec
                wait = fed_sec - (time.monotonic() - start)
                if wait > 0:
                    time.sleep(wait)
            audio_queue.put(np.frombuffer(raw, dtype=np.float32).copy())
    finally:
        stop_flag.set()
        proc.terminate()
