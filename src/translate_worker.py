"""翻譯子程序：獨立行程載入 llama.cpp GGUF 模型，透過 stdin/stdout 提供翻譯服務。

為什麼要獨立行程（關鍵）：Qwen3-ASR(PyTorch/CUDA) 與翻譯(llama.cpp/CUDA) 若在「同一個
Python 行程」內各自實際執行 GPU 運算，會互相破壞對方的 CUDA 狀態——實測：一旦 ASR 跑過一次，
ASR 本身慢約 40 倍（0.2s → 15~20s）、且 llama.cpp 翻譯輸出變成亂碼「/////」。
（VRAM 充足、CUDA 版本一致、關閉 CUDA graphs 都無法解決，確認是同行程雙 CUDA runtime 衝突。）

解法：把 llama.cpp 翻譯拆到這個獨立子行程，擁有自己乾淨、獨立的 CUDA context；主行程只留
PyTorch-ASR。再由上層單一 worker 嚴格序列化（同一時間只有一邊在算），兩邊就互不干擾，
同時保留 GPU 上的 Qwen3-ASR 與 GGUF 翻譯。

協定：父行程每次寫入一行 JSON {"src": "..."}；本行程回一行 JSON {"tgt": "..."}。
模型載入完成時先送出一行 "__READY__"。本行程不 import torch，確保 CUDA context 乾淨。
"""
import json
import os
import re
import sys

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

MODEL_TIER = os.environ.get("MODEL_TIER", "high").strip().lower()
TARGET_LANG = "繁体中文"

MT_MODELS = {
    "low": dict(
        repo_id="mradermacher/Huihui-HY-MT1.5-1.8B-abliterated-i1-GGUF",
        filename="Huihui-HY-MT1.5-1.8B-abliterated.i1-Q4_K_M.gguf",
    ),
    "high": dict(
        repo_id="mradermacher/Huihui-HY-MT1.5-7B-abliterated-i1-GGUF",
        filename="Huihui-HY-MT1.5-7B-abliterated.i1-Q4_K_M.gguf",
    ),
}


def _build_prompt(src: str) -> str:
    return f"将以下文本翻译为{TARGET_LANG}，注意只需要输出翻译后的结果，不要额外解释：{src}"


def clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"^(譯文|翻譯|中文|译文)[：:]\s*", "", text.strip())
    return text.strip().strip("「」\"'")


def main():
    from llama_cpp import Llama

    cfg = MT_MODELS.get(MODEL_TIER, MT_MODELS["high"])
    model = Llama.from_pretrained(
        repo_id=cfg["repo_id"],
        filename=cfg["filename"],
        n_gpu_layers=-1,
        n_ctx=2048,
        verbose=False,
    )

    # 通知父行程：模型已就緒，可開始送翻譯請求
    sys.stdout.write("__READY__\n")
    sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            src = json.loads(line).get("src", "")
            out = model.create_chat_completion(
                messages=[{"role": "user", "content": _build_prompt(src)}],
                max_tokens=256,
                temperature=0.7,
                top_p=0.6,
                top_k=20,
                repeat_penalty=1.05,
            )
            tgt = clean(out["choices"][0]["message"]["content"])
        except Exception:
            tgt = ""
        sys.stdout.write(json.dumps({"tgt": tgt}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
