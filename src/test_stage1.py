"""階段 1 驗收：對影片檔跑音訊擷取 + VAD，印出語句片段時間。"""
import queue
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8")

from audio_capture import capture_file
from vad import VADSegmenter


def main(path: str):
    audio_queue: "queue.Queue" = queue.Queue()
    stop_flag = threading.Event()

    t = threading.Thread(target=capture_file, args=(path, audio_queue, stop_flag), daemon=True)
    t.start()

    seg = VADSegmenter()
    n_segments = 0
    t0 = time.time()
    while not (stop_flag.is_set() and audio_queue.empty()):
        try:
            chunk = audio_queue.get(timeout=1.0)
        except queue.Empty:
            continue
        sentence_audio = seg.feed(chunk)
        if sentence_audio is not None:
            n_segments += 1
            dur = len(sentence_audio) / 16000
            print(f"[VAD] segment #{n_segments}: {dur:.1f}s (t={time.time() - t0:.1f}s)")

    print(f"完成。共 {n_segments} 個語音片段。")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python test_stage1.py <影片或音訊檔路徑>")
        sys.exit(1)
    main(sys.argv[1])
