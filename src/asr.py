"""階段 2：串流 ASR 統一介面。對外只暴露 get_asr() -> transcribe(audio_np) -> str。"""
import os
import re

import numpy as np
import torch

SAMPLE_RATE = 16000

# 至少要有一個「語意字元」（拉丁字母/數字/假名/漢字/諺文/西里爾），才算真的有語音內容。
# Qwen3-ASR 在非語音段（呼吸聲、環境音、配樂等）會幻覺出純標點/符號串（如「/////」「……」），
# 這類輸出沒有任何語意字元，會被視為非語音而丟棄，避免翻譯與顯示這些雜訊字幕。
_WORD_CHARS = re.compile(
    r"[A-Za-z0-9"
    r"぀-ヿｦ-ﾟ"   # 平假名 / 片假名（含半形）
    r"㐀-鿿"               # CJK 漢字（含擴展 A）
    r"가-힣"               # 諺文
    r"Ѐ-ӿ"               # 西里爾
    r"]"
)


def is_speech_text(text: str) -> bool:
    """判斷 ASR 輸出是否為真正的語音內容（用來濾掉非語音幻覺）。"""
    text = text.strip()
    if not text:
        return False
    if not _WORD_CHARS.search(text):
        return False  # 純標點/符號（例如「/////」「……」）→ 非語音
    compact = re.sub(r"\s", "", text)
    if len(set(compact)) == 1 and len(compact) >= 4:
        return False  # 單一字元重複（例如「ーーーー」「ＡＡＡＡ」）→ 幻覺
    return True

# 來源語言：留空/未設定 = 自動偵測（qwen_asr 原生支援 language=None）。
# 若知道素材語言固定（例如全部日文），可設環境變數 QWEN_LANG=Japanese 強制指定以提升準確率。
QWEN_LANG = os.environ.get("QWEN_LANG", "").strip() or None

# 模型分級：MODEL_TIER=low（較快/較省 VRAM）或 high（預設，較準確）。
MODEL_TIER = os.environ.get("MODEL_TIER", "high").strip().lower()
ASR_MODELS = {
    "low": "Qwen/Qwen3-ASR-0.6B",
    "high": "Qwen/Qwen3-ASR-1.7B",
}


_UNSET = object()   # transcribe(language=...) 的哨兵：區分「未指定」與「明確傳 None＝自動」


def get_asr(tier: str = None):
    from qwen_asr import Qwen3ASRModel

    tier = (tier or MODEL_TIER).strip().lower()
    model_id = ASR_MODELS.get(tier, ASR_MODELS["high"])
    model = Qwen3ASRModel.from_pretrained(
        model_id,
        max_new_tokens=256,
        dtype=torch.bfloat16,
        device_map="cuda:0",
    )
    # 第一次推論要暖機約 20 秒；放在載入階段先跑，否則影片開頭會卡住並漏掉字幕
    model.transcribe(audio=(np.zeros(SAMPLE_RATE, dtype=np.float32), SAMPLE_RATE), language="Japanese")

    def transcribe(audio_np: np.ndarray, sr: int = SAMPLE_RATE, language=_UNSET) -> str:
        # language：未指定 → 用 QWEN_LANG 預設；可傳 None（自動偵測）或語言名（"Japanese" 等）。
        # 註：自動偵測對「短促語氣詞/呻吟」常偵測失敗回傳空字串，固定語言（如 Japanese）較穩。
        lang = QWEN_LANG if language is _UNSET else language
        results = model.transcribe(audio=(audio_np, sr), language=lang)
        text = results[0].text.strip()
        return text if is_speech_text(text) else ""

    return transcribe
