"""階段 2 驗收：音訊擷取 + VAD + Qwen3-ASR，console 即時印出原文，並計時單句延遲。"""
import queue
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8")

from audio_capture import capture_file
from vad import VADSegmenter
from asr import get_asr


def main(path: str):
    audio_queue: "queue.Queue" = queue.Queue()
    stop_flag = threading.Event()

    t = threading.Thread(target=capture_file, args=(path, audio_queue, stop_flag), daemon=True)
    t.start()

    seg = VADSegmenter()
    print("[ASR] 載入模型中...")
    transcribe = get_asr()
    print("[ASR] 模型已載入（常駐，不重載）")

    n = 0
    t0 = time.time()
    while not (stop_flag.is_set() and audio_queue.empty()):
        try:
            chunk = audio_queue.get(timeout=1.0)
        except queue.Empty:
            continue
        sentence_audio = seg.feed(chunk)
        if sentence_audio is not None:
            n += 1
            t_infer0 = time.time()
            text = transcribe(sentence_audio)
            infer_ms = (time.time() - t_infer0) * 1000
            dur = len(sentence_audio) / 16000
            print(f"[ASR] #{n} ({dur:.1f}s audio, {infer_ms:.0f}ms infer): {text}")

    print(f"完成。共處理 {n} 個語句，總耗時 {time.time() - t0:.1f}s。")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python test_stage2.py <影片或音訊檔路徑>")
        sys.exit(1)
    main(sys.argv[1])
