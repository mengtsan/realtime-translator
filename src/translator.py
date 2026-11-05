"""階段 4（改版四）：行程外 llama-server 翻譯（獨立 CUDA context）。

對外只暴露 get_translator() -> translate(src) -> str，介面與先前相容（main.py 不需改）。

為何要獨立行程：Qwen3-ASR(PyTorch/CUDA) 與 llama.cpp(CUDA) 在同一行程內各自實際執行 GPU 運算時
會互相破壞 CUDA 狀態（ASR 慢約 40 倍、翻譯輸出亂碼「/////」）。翻譯跑在專案內建的 llama-server.exe
（setup.bat 下載的官方預編譯版，免編譯、免裝 CUDA Toolkit），只監聽 127.0.0.1；上層單一 worker
嚴格序列化呼叫（同一時間只有一邊在算），兩邊互不干擾。
"""
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LLAMA_SERVER = os.path.join(ROOT, "tools", "llama.cpp", "llama-server.exe")
SERVER_LOG = os.path.join(ROOT, "llama-server.log")
LOAD_TIMEOUT_SEC = 600
REQUEST_TIMEOUT_SEC = 60

TARGET_LANG = "繁体中文"

# 生成參數依 Hy-MT2 模型卡：7B 與 30B-A3B 的建議值不同。
MT_MODELS = {
    "low": dict(
        repo_id="tencent/Hy-MT2-7B-GGUF",
        filename="Hy-MT2-7B-Q4_K_M.gguf",
        sampling=dict(temperature=0.7, top_p=0.6, top_k=20, repeat_penalty=1.05),
    ),
    "high": dict(
        repo_id="tencent/Hy-MT2-30B-A3B-GGUF",
        filename="Hy-MT2-30B-A3B-Q4_K_M.gguf",
        # 模型卡的 top_k=-1（不限制）；llama.cpp 以 0 表示不限制
        sampling=dict(temperature=0.7, top_p=1.0, top_k=0, repeat_penalty=1.0),
    ),
}

# 只連本機，不走系統代理設定
_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_job = None


def _bind_to_this_process(proc: subprocess.Popen):
    """把子行程放進 Job Object：主程式結束（含當機）時系統會一併關閉它，避免殘留占用 VRAM。"""
    global _job
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    )
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    if _job is None:
        _job = kernel32.CreateJobObjectW(None, None)
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject(_job, 9, ctypes.byref(info), ctypes.sizeof(info))
    if not kernel32.AssignProcessToJobObject(_job, int(proc._handle)):
        print(f"[translator] job object failed: {ctypes.get_last_error()}", file=sys.stderr)


def _model_file(cfg: dict) -> str:
    """已下載過就直接用本機檔案（可斷網）；只有第一次才連線下載。"""
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        return hf_hub_download(cfg["repo_id"], cfg["filename"], local_files_only=True)
    except LocalEntryNotFoundError:
        return hf_hub_download(cfg["repo_id"], cfg["filename"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(proc: subprocess.Popen, base_url: str) -> bool:
    deadline = time.time() + LOAD_TIMEOUT_SEC
    while time.time() < deadline and proc.poll() is None:
        try:
            with _http.open(f"{base_url}/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass  # 尚未開始監聽，或模型載入中（503）
        time.sleep(0.5)
    return False


def _build_prompt(src: str) -> str:
    return f"将以下文本翻译为 {TARGET_LANG}，注意**只需要输出翻译后的结果，不要额外解释**：\n\n{src}"


def clean(text: str) -> str:
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.DOTALL)
    text = re.sub(r"^(譯文|翻譯|中文|译文)[：:]\s*", "", text.strip())
    return text.strip().strip("「」\"'")


def get_translator(tier: str = None):
    """啟動 llama-server 並回傳 translate(src) -> str；模型常駐，由呼叫端序列化使用。

    可用 tier 指定模型分級（low/high）；回傳的 translate 物件帶有 .proc（子行程，
    供切換模型時關閉）與 .close()。"""
    tier = (tier or os.environ.get("MODEL_TIER") or "low").strip().lower()
    cfg = MT_MODELS.get(tier, MT_MODELS["low"])
    model_path = _model_file(cfg)

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    # 不指定 GPU 層數：由 llama.cpp 依剩餘 VRAM 自動配置，放不下的部分留在 CPU
    cmd = [
        LLAMA_SERVER, "-m", model_path, "--host", "127.0.0.1", "--port", str(port),
        "-c", "2048", "--parallel", "1", "--jinja", "--no-webui",
    ]
    with open(SERVER_LOG, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    _bind_to_this_process(proc)
    if not _wait_ready(proc, base_url):
        print(f"[translator] llama-server failed to start, see {SERVER_LOG}", file=sys.stderr)

    lock = threading.Lock()

    def translate(src: str) -> str:
        if not src or not src.strip():
            return ""
        if proc.poll() is not None:
            return ""  # 子行程已死
        body = json.dumps({
            "messages": [{"role": "user", "content": _build_prompt(src)}],
            "max_tokens": 256,
            **cfg["sampling"],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json"},
        )
        with lock:
            try:
                with _http.open(req, timeout=REQUEST_TIMEOUT_SEC) as r:
                    out = json.load(r)
                return clean(out["choices"][0]["message"]["content"] or "")
            except (OSError, ValueError, KeyError, IndexError):
                return ""

    def close():
        """關閉 llama-server（切換模型時用）。"""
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
