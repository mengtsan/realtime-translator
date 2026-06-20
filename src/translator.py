"""階段 4（改版三）：行程外 llama.cpp 翻譯（獨立 CUDA context）。

對外只暴露 get_translator() -> translate(src) -> str，介面與先前相容（main.py 不需改）。

為何改為「獨立子行程」：Qwen3-ASR(PyTorch/CUDA) 與 llama.cpp(CUDA) 在同一行程內各自實際執行
GPU 運算時會互相破壞 CUDA 狀態（ASR 慢約 40 倍、翻譯輸出亂碼「/////」）。把 llama.cpp 拆到
translate_worker.py 這個獨立子行程，各自擁有乾淨、獨立的 CUDA context；主行程只留 PyTorch-ASR。
上層單一 worker 嚴格序列化呼叫（同一時間只有一邊在算），兩邊互不干擾。詳見 translate_worker.py。
"""
import json
import os
import subprocess
import sys
import threading

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "translate_worker.py")


def get_translator(tier: str = None):
    """啟動翻譯子行程並回傳 translate(src) -> str；模型常駐子行程，由呼叫端序列化使用。

    可用 tier 指定子行程的模型分級（low/high）；回傳的 translate 物件帶有 .proc（子行程，
    供切換模型時關閉）與 .close()。"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = {**os.environ}
    if tier:
        env["MODEL_TIER"] = tier.strip().lower()
    proc = subprocess.Popen(
        [sys.executable, "-u", WORKER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,  # llama.cpp 的載入訊息丟掉，stdout 只走 JSON 協定
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
        creationflags=creationflags,
    )

    # 等待子行程載入模型完成（讀到 __READY__）。同時略過 llama.cpp 可能寫到 stdout 的雜訊行。
    while True:
        line = proc.stdout.readline()
        if line == "":  # EOF：子行程啟動失敗
            print("[translator] worker failed to start", file=sys.stderr)
            break
        if line.strip() == "__READY__":
            break

    lock = threading.Lock()

    def translate(src: str) -> str:
        if not src or not src.strip():
            return ""
        if proc.poll() is not None:
            return ""  # 子行程已死
        with lock:
            try:
                proc.stdin.write(json.dumps({"src": src}, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                while True:
                    line = proc.stdout.readline()
                    if line == "":
                        return ""  # 子行程結束
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # 略過非協定輸出（llama.cpp 雜訊）
                    if "tgt" in obj:
                        return obj["tgt"]
            except (BrokenPipeError, OSError):
                return ""

    def close():
        """關閉翻譯子行程（切換模型時用）。"""
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    translate.proc = proc
    translate.close = close
    return translate
