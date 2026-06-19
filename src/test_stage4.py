"""階段 4 驗收：餵句子給 LM Studio/Qwen3-8B，確認輸出乾淨、無 thinking、歷史脈絡生效、計時延遲。"""
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

from sliding_window import SlidingContext
from translator import get_translator

# 用中性句子驗證脈絡一致性：人名「田中」應在多句間保持同樣譯名/語氣
TEST_SENTENCES = [
    "田中さんはエンジニアです。",
    "彼は毎日遅くまで働きます。",
    "今日は新しいプロジェクトについて話しました。",
    "田中さんはとても優秀な人です。",
]


def main():
    translate = get_translator()
    ctx = SlidingContext(max_pairs=5, max_tokens=500, evict_batch=3)

    print("[4.1] 連續翻譯，觀察輸出乾淨度與延遲：")
    latencies = []
    for i, src in enumerate(TEST_SENTENCES, 1):
        history = ctx.build_history_block()
        t0 = time.time()
        tgt = translate(history, src)
        dt = time.time() - t0
        latencies.append(dt)
        print(f"  #{i} ({dt*1000:.0f}ms) 原文：{src}")
        print(f"       譯文：{tgt}")
        assert "<think>" not in tgt, "輸出含 <think>，thinking 模式未關閉！"
        assert not tgt.startswith(("譯文", "翻譯", "中文")), "輸出含前導詞！"
        assert len(tgt) > 0, "輸出為空！"
        ctx.add_pair(src, tgt)

    avg_ms = sum(latencies) / len(latencies) * 1000
    print(f"\n平均延遲：{avg_ms:.0f}ms")
    print("階段 4 驗收通過 ✅（無 <think>、無前導詞、人名譯名請人工檢視上方輸出是否一致）")


if __name__ == "__main__":
    main()
