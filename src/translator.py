"""階段 4（改版）：行程內 LLM 翻譯。

改用 transformers 在「同一個 Python 行程 / 同一個 CUDA context」內直接載入翻譯模型，
不再透過外部 LM Studio —— 這樣 ASR 與翻譯由我們嚴格序列化，避免跨行程 GPU deadlock。

模型：huihui-ai/Huihui-HY-MT1.5-1.8B-abliterated
（Hunyuan-MT 家族專用機器翻譯的 abliterated/去審查版，36 語；日→繁中準確，且不會對露骨原文拒答或消毒化）。
"""
import re

import torch

MODEL_ID = "huihui-ai/Huihui-HY-MT1.5-1.8B-abliterated"
TARGET_LANG = "繁体中文"


def _build_prompt(src: str) -> str:
    return f"将以下文本翻译为{TARGET_LANG}，注意只需要输出翻译后的结果，不要额外解释：{src}"


def clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"^(譯文|翻譯|中文|译文)[：:]\s*", "", text.strip())
    return text.strip().strip("「」\"'")


def get_translator():
    """回傳 translate(src) -> str。模型常駐 GPU，由呼叫端序列化使用。"""
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(MODEL_ID, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_ID,
        dtype=torch.bfloat16,
        device_map="cuda:0",
        trust_remote_code=True,
    )
    model.eval()

    @torch.inference_mode()
    def translate(src: str) -> str:
        if not src or not src.strip():
            return ""
        messages = [{"role": "user", "content": _build_prompt(src)}]
        kw = dict(add_generation_prompt=True, return_tensors="pt", return_dict=True)
        try:
            enc = tok.apply_chat_template(messages, enable_thinking=False, **kw)
        except TypeError:
            # 該 tokenizer 的 chat template 不接受 enable_thinking 參數
            enc = tok.apply_chat_template(messages, **kw)
        # 只保留 generate() 認得的鍵（token_type_ids 會被拒絕）
        enc = {k: enc[k].to(model.device) for k in ("input_ids", "attention_mask") if k in enc}
        out = model.generate(
            **enc,
            max_new_tokens=256,
            do_sample=True,
            temperature=0.7,
            top_p=0.6,
            top_k=20,
            repetition_penalty=1.05,
            pad_token_id=tok.eos_token_id,
        )
        gen = out[0][enc["input_ids"].shape[1]:]
        text = tok.decode(gen, skip_special_tokens=True)
        return clean(text)

    return translate
