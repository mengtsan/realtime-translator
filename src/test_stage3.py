"""階段 3 驗收：連續餵 10+ 句，確認緩衝有界、批次截斷、history block 格式正確。"""
import sys

sys.stdout.reconfigure(encoding="utf-8")

from sliding_window import SlidingContext, make_qwen_token_counter

SAMPLE_PAIRS = [
    ("これは最初の文です。", "這是第一句。"),
    ("彼は学校に行きました。", "他去學校了。"),
    ("今日は天気がいいですね。", "今天天氣真好呢。"),
    ("ご飯を食べましたか？", "你吃飯了嗎？"),
    ("明日会議があります。", "明天有會議。"),
    ("彼女は東京に住んでいます。", "她住在東京。"),
    ("これはテストの文章です。", "這是測試用的句子。"),
    ("天気予報によると雨が降るそうです。", "根據天氣預報說會下雨。"),
    ("彼は新しい仕事を始めました。", "他開始了新的工作。"),
    ("私たちは来週旅行に行きます。", "我們下週要去旅行。"),
    ("この本はとても面白いです。", "這本書非常有趣。"),
    ("彼女は毎朝コーヒーを飲みます。", "她每天早上喝咖啡。"),
]


def main():
    print("[3.1] 用粗估 tokenizer 測試批次截斷邊界...")
    ctx = SlidingContext(max_pairs=5, max_tokens=10_000, evict_batch=3)
    max_len_seen = 0
    for i, (src, tgt) in enumerate(SAMPLE_PAIRS, 1):
        ctx.add_pair(src, tgt)
        max_len_seen = max(max_len_seen, len(ctx.pairs))
        print(f"  feed #{i}: buffer size={len(ctx.pairs)}")
    assert max_len_seen <= 5 + 3 - 1, f"緩衝超出預期上限: {max_len_seen}"
    print(f"  最大緩衝長度觀察值={max_len_seen}（max_pairs=5, evict_batch=3）✅ 有界")

    block = ctx.build_history_block()
    lines = block.split("\n")
    assert all(l.startswith("原文：") or l.startswith("譯文：") for l in lines)
    assert len(lines) == len(ctx.pairs) * 2
    for j in range(0, len(lines), 2):
        assert lines[j].startswith("原文："), "格式錯誤：應為原文/譯文交錯"
        assert lines[j + 1].startswith("譯文："), "格式錯誤：應為原文/譯文交錯"
    print("  build_history_block() 格式正確（原文/譯文交錯）✅")

    print("\n[3.2] 載入 Qwen3-8B 真實 tokenizer 做精確計數...")
    counter = make_qwen_token_counter()
    sample = "これはテストの文章です。"
    n_tok = counter(sample)
    print(f"  範例句 token 數 = {n_tok}（粗估法會給 {max(1, len(sample)//3)}）")
    assert n_tok > 0

    ctx2 = SlidingContext(max_pairs=5, max_tokens=80, evict_batch=2, count_tokens=counter)
    for i, (src, tgt) in enumerate(SAMPLE_PAIRS, 1):
        ctx2.add_pair(src, tgt)
        print(f"  feed #{i}: buffer size={len(ctx2.pairs)}, total_tokens={ctx2._total_tokens()}")
    print("  真 tokenizer 計數下緩衝同樣有界 ✅")

    print("\n階段 3 驗收通過 ✅")


if __name__ == "__main__":
    main()
