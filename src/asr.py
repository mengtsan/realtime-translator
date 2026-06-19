"""階段 2：串流 ASR 統一介面。對外只暴露 get_asr() -> transcribe(audio_np) -> str。"""
import os

import numpy as np
import torch

SAMPLE_RATE = 16000

# 來源語言：留空/未設定 = 自動偵測（qwen_asr 原生支援 language=None）。
# 若知道素材語言固定（例如全部日文），可設環境變數 QWEN_LANG=Japanese 強制指定以提升準確率。
QWEN_LANG = os.environ.get("QWEN_LANG", "").strip() or None


def get_asr():
    from qwen_asr import Qwen3ASRModel

    model = Qwen3ASRModel.from_pretrained(
        "Qwen/Qwen3-ASR-1.7B",
        max_new_tokens=256,
        dtype=torch.bfloat16,
        device_map="cuda:0",
    )

    def transcribe(audio_np: np.ndarray, sr: int = SAMPLE_RATE) -> str:
        results = model.transcribe(audio=(audio_np, sr), language=QWEN_LANG)
        return results[0].text.strip()

    return transcribe
