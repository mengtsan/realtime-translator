"""階段 3：動態滑動視窗脈絡管理——批次截斷以最大化 LLM 後端 prefix cache 命中率。"""
from collections import deque


class SlidingContext:
    def __init__(self, max_pairs=5, max_tokens=500, evict_batch=3, count_tokens=None):
        self.pairs = deque()  # [(src, tgt), ...]
        self.max_pairs = max_pairs
        self.max_tokens = max_tokens
        self.evict_batch = evict_batch
        self.count_tokens = count_tokens or (lambda s: max(1, len(s) // 3))

    def _total_tokens(self):
        return sum(self.count_tokens(s) + self.count_tokens(t) for s, t in self.pairs)

    def add_pair(self, src, tgt):
        """一句翻完後，把確認的 原文→譯文 加進歷史；批次截斷降低 prefix 變動頻率。"""
        self.pairs.append((src, tgt))
        while len(self.pairs) > self.max_pairs or self._total_tokens() > self.max_tokens:
            for _ in range(min(self.evict_batch, len(self.pairs) - 1)):
                self.pairs.popleft()

    def build_history_block(self):
        """產生給 LLM 的歷史脈絡字串（穩定前綴的一部分）。"""
        lines = []
        for src, tgt in self.pairs:
            lines.append(f"原文：{src}")
            lines.append(f"譯文：{tgt}")
        return "\n".join(lines)


def make_qwen_token_counter(model_id="Qwen/Qwen3-8B"):
    """用 Qwen3-7B 的真實 tokenizer 計數（只下載 tokenizer 檔，不下載權重）。"""
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(model_id)
    return lambda s: len(tok.encode(s, add_special_tokens=False))
