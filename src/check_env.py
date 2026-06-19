"""階段 0 驗收：確認 GPU/CUDA/相依套件就緒。"""
import shutil
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8")


def check_torch():
    import torch
    ok = torch.cuda.is_available()
    name = torch.cuda.get_device_name(0) if ok else "N/A"
    cap = torch.cuda.get_device_capability(0) if ok else None
    print(f"[torch]   {torch.__version__}  cuda_available={ok}  device={name}  sm={cap}")
    return ok


def check_ffmpeg():
    path = shutil.which("ffmpeg")
    print(f"[ffmpeg]  {'found: ' + path if path else 'NOT FOUND'}")
    return path is not None


def check_import(mod):
    try:
        m = __import__(mod)
        ver = getattr(m, "__version__", "?")
        print(f"[{mod}]  {ver}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[{mod}]  MISSING ({e})")
        return False


def check_lmstudio():
    """LM Studio 預設 OpenAI 相容端點 http://localhost:1234/v1"""
    try:
        import urllib.request, json
        with urllib.request.urlopen("http://localhost:1234/v1/models", timeout=2) as r:
            data = json.load(r)
        ids = [m["id"] for m in data.get("data", [])]
        print(f"[lmstudio] 線上，已載入模型: {ids or '（無，請在 LM Studio 載入並開 Server）'}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[lmstudio] 未連上 (localhost:1234) — 階段 4 前在 LM Studio 開 'Local Server' 即可 ({e})")
        return None  # 非階段 0 阻擋項


if __name__ == "__main__":
    results = {
        "torch+cuda": check_torch(),
        "ffmpeg": check_ffmpeg(),
        "numpy": check_import("numpy"),
        "soundfile": check_import("soundfile"),
        "silero_vad": check_import("silero_vad"),
    }
    check_lmstudio()
    print("-" * 40)
    hard_fail = [k for k, v in results.items() if v is False]
    if hard_fail:
        print("階段 0 未通過，缺：", ", ".join(hard_fail))
        sys.exit(1)
    print("階段 0 驗收通過 ✅")
