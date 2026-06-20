"""階段 1：Silero VAD 斷句——累積音框，偵測一句完整語句後吐出。"""
import numpy as np
import torch
from silero_vad import get_speech_timestamps, load_silero_vad

_model = load_silero_vad()


class VADSegmenter:
    def __init__(self, sr: int = 16000, max_sec: float = 8.0, silence_sec: float = 0.6):
        self.sr = sr
        self.buf = np.array([], dtype=np.float32)
        self.max_samples = int(sr * max_sec)
        self.silence_samples = int(sr * silence_sec)
        # consumed：已從全域音訊流前緣丟棄的樣本數，用來推算每句在影片時間軸的位置。
        self.consumed = 0
        # 最近一次回傳的語句，其語音開始 / 結束時間（秒，相對影片開頭）。
        self.last_start_sec = 0.0
        self.last_end_sec = 0.0

    def feed(self, chunk: np.ndarray):
        """回傳一段完整語句（np.ndarray）或 None。回傳非 None 時，
        self.last_start_sec / self.last_end_sec 同步更新為該句語音在影片時間軸上的起訖秒數。"""
        self.buf = np.concatenate([self.buf, chunk])
        ts = get_speech_timestamps(torch.from_numpy(self.buf), _model, sampling_rate=self.sr)
        if not ts:
            if len(self.buf) > self.max_samples:
                self.consumed += len(self.buf)
                self.buf = np.array([], dtype=np.float32)
            return None
        last_end = ts[-1]["end"]
        trailing_silence = len(self.buf) - last_end
        if trailing_silence >= self.silence_samples or len(self.buf) >= self.max_samples:
            speech_start = ts[0]["start"]
            self.last_start_sec = (self.consumed + speech_start) / self.sr
            self.last_end_sec = (self.consumed + last_end) / self.sr
            seg = self.buf[:last_end]
            self.buf = self.buf[last_end:]
            self.consumed += last_end
            return seg
        return None
