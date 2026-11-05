"""階段 5：整合主程式（行程內模型 + 一次解碼 + 緩衝式同步 + 播放清單）。

架構要點（為何這樣設計）：
  - ASR(transformers) 與翻譯(transformers) 都在「同一個 Python 行程 / 同一個 CUDA context」內，
    由單一 worker 嚴格序列化執行（同一時間只有一個 GPU 工作），避免跨行程/重疊使用 GPU 而 deadlock。
  - 音訊一次解碼成陣列，不開持續串流的 ffmpeg 子程序。
  - 模型只在啟動時載入一次，切換影片時重用。

同步策略：每句字幕帶影片時間軸起始秒，播放端依 player.position() 在正確時間點顯示；
若播放追上「尚未處理到」的區段就暫停緩衝，處理產出後再續播。

用法：
    python main.py [影片或資料夾路徑]
    （不給參數則開啟目前目錄的影片清單；播放清單視窗點選即播）
"""
import os
import queue
import subprocess
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8")

import truststore

truststore.inject_into_ssl()  # 用 Windows 憑證庫；防毒/代理檢查 HTTPS 時，模型下載才不會憑證失敗

import numpy as np
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from asr import get_asr
from overlay import PlayerWindow
from translator import get_translator
from vad import VADSegmenter

SR = 16000

# 輕量人聲強化濾鏡（ffmpeg -af）：高通去低頻隆隆聲、低通去高頻嘶聲、afftdn 降噪、dynaudnorm 動態音量
# 正規化（把小聲的呢喃/語氣詞拉上來）。實測：保留對白且多抓到原本漏掉的短促語音；過度降噪反而會
# 讓真詞變形，這組是測過最穩的平衡。可用環境變數 VOICE_ENHANCE=0 預設關閉，或齒輪選單即時開關。
VOICE_FILTER = "highpass=f=80,lowpass=f=7500,afftdn=nf=-25,dynaudnorm=f=200:g=15:p=0.7"


def start_decode_proc(path: str, voice_enhance: bool = True) -> subprocess.Popen:
    """以 Popen 啟動解碼，讓切換影片時可中止前一個尚未完成的解碼。voice_enhance 開啟時加人聲強化濾鏡。"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = ["ffmpeg", "-i", path]
    if voice_enhance:
        cmd += ["-af", VOICE_FILTER]
    cmd += ["-f", "f32le", "-ac", "1", "-ar", str(SR), "-nostdin", "-y", "-"]
    return subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=creationflags,
    )


class _AudioFeed:
    """背景執行緒邊解碼邊寫入的成長中緩衝區；worker 邊讀邊處理，不必等整檔解完。"""

    def __init__(self):
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.done = threading.Event()

    def append(self, data: bytes):
        with self._lock:
            self._buf.extend(data)

    def n_samples(self) -> int:
        with self._lock:
            return len(self._buf) // 4

    def slice(self, start: int, end: int) -> np.ndarray:
        with self._lock:
            raw = bytes(self._buf[start * 4:end * 4])
        return np.frombuffer(raw, dtype=np.float32)


class Controller:
    """持有常駐模型；管理單一影片的處理 worker，可切換影片。"""

    def __init__(self, win: PlayerWindow):
        self.win = win
        self.transcribe = None
        self.translate = None
        self.models_ready = threading.Event()
        # ASR 與翻譯模型可獨立選分級（low/high）。預設取 MODEL_TIER；可用 ASR_TIER / MT_TIER 個別覆蓋。
        # 都未設定時 ASR 用 high；翻譯用 low（7B），因 30B-A3B 權重約 18GB，須自行選用。
        _default = os.environ.get("MODEL_TIER", "high").strip().lower()
        _default = _default if _default in ("low", "high") else "high"
        self.asr_tier = os.environ.get("ASR_TIER", _default).strip().lower()
        self.asr_tier = self.asr_tier if self.asr_tier in ("low", "high") else _default
        self.mt_tier = (os.environ.get("MT_TIER") or os.environ.get("MODEL_TIER") or "low").strip().lower()
        self.mt_tier = self.mt_tier if self.mt_tier in ("low", "high") else "low"
        # ASR 辨識語言：None=自動偵測，或語言名（"Japanese" 等）。可由齒輪選單即時切換（免重載）。
        self.asr_lang = os.environ.get("QWEN_LANG", "").strip() or None
        # 人聲強化（ffmpeg 濾鏡）：預設開，VOICE_ENHANCE=0 可關。切換需重新解碼當前影片。
        self.voice_enhance = os.environ.get("VOICE_ENHANCE", "1").strip() not in ("0", "false", "False")
        self.switching = False                 # 是否正在切換模型（poll 會顯示提示）

        # 解碼與 worker 分開停止：切換模型時只重啟 worker、沿用已解碼的音訊緩衝，免得重解碼。
        self.decode_stop = threading.Event()   # 停止 reader/解碼（每部影片一個）
        self.worker_stop = threading.Event()   # 停止處理 worker（每個 worker 實例一個）
        self.subtitle_queue: "queue.Queue" = queue.Queue()
        self.progress = {"processed_sec": 0.0}
        self.seek_to = None
        self.pending = []
        self.shown_idx = -1
        self.buffering = False
        self.active = False                    # 是否已選定影片（含解碼中）
        self.current_path = None               # 目前播放中的影片路徑
        self.current_feed = None               # 目前影片的音訊緩衝（切換模型時沿用）
        self._decode_proc = None               # 目前進行中的解碼子程序（可中止）

        threading.Thread(target=self._load_models, daemon=True).start()

    def _load_models(self):
        self.transcribe = get_asr(self.asr_tier)
        self.translate = get_translator(self.mt_tier)
        self.models_ready.set()

    # ---- 獨立切換 ASR / 翻譯模型分級（low/high）----
    def switch_asr(self, tier: str):
        """齒輪選單呼叫（UI 執行緒）：只重載 ASR，翻譯子行程不動。"""
        self._switch_models(asr_tier=tier, msg="切換辨識模型中…")

    def switch_mt(self, tier: str):
        """齒輪選單呼叫（UI 執行緒）：只重啟翻譯子行程，ASR 不動。"""
        self._switch_models(mt_tier=tier, msg="切換翻譯模型中…")

    def _switch_models(self, *, asr_tier=None, mt_tier=None, msg: str):
        if self.switching:
            return
        asr_tier = asr_tier if (asr_tier in ("low", "high") and asr_tier != self.asr_tier) else None
        mt_tier = mt_tier if (mt_tier in ("low", "high") and mt_tier != self.mt_tier) else None
        if not asr_tier and not mt_tier:
            return
        self.switching = True
        # 沿用目前已解碼的音訊緩衝（不重啟解碼），回到目前位置
        resume_feed = self.current_feed if self.active else None
        resume_pos = self.win.position_sec() if self.active else 0.0
        # 只停掉目前 worker（保留 reader/解碼繼續跑）；暫停播放並提示（UI 執行緒，可直接動 UI）
        self.worker_stop.set()
        self.worker_stop = threading.Event()
        self.win.player.pause()
        self.win.set_text(msg)
        self.models_ready.clear()
        threading.Thread(target=self._do_switch, args=(asr_tier, mt_tier, resume_feed, resume_pos), daemon=True).start()

    def _do_switch(self, asr_tier, mt_tier, resume_feed, resume_pos: float):
        # 背景執行緒：不可直接呼叫 Qt UI。只重載有變動的模型 → 必要時重啟處理。
        if mt_tier:
            old_translate = self.translate
            self.translate = None
            if old_translate is not None and hasattr(old_translate, "close"):
                old_translate.close()
        if asr_tier:
            self.transcribe = None
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
            self.transcribe = get_asr(asr_tier)
            self.asr_tier = asr_tier
        if mt_tier:
            self.translate = get_translator(mt_tier)
            self.mt_tier = mt_tier

        if resume_feed is not None:
            # 重置處理狀態，沿用已解碼的緩衝，從目前位置重新處理（不重設播放器來源/位置）
            self.subtitle_queue = queue.Queue()
            self.progress = {"processed_sec": resume_pos}
            self.pending = []
            self.shown_idx = -1
            self.buffering = True          # 讓 poll 的緩衝邏輯在處理跟上後自動續播
            self.seek_to = resume_pos
            threading.Thread(target=self._worker, args=(resume_feed, self.worker_stop), daemon=True).start()

        self.models_ready.set()
        self.switching = False

    # ---- 切換 ASR 辨識語言（即時，免重載模型）----
    def set_language(self, lang: str):
        """lang：""／None=自動偵測，或語言名（"Japanese" 等）。下一句起生效。"""
        self.asr_lang = (lang or "").strip() or None

    # ---- 切換人聲強化（需重新解碼當前影片，免重載模型）----
    def set_voice_enhance(self, on: bool):
        """齒輪選單呼叫（UI 執行緒）。換濾鏡需重新解碼，回到目前播放位置。"""
        on = bool(on)
        if on == self.voice_enhance:
            return
        self.voice_enhance = on
        if not self.active or not self.current_path:
            return
        resume_pos = self.win.position_sec()
        # 停掉舊 worker 與舊解碼（換濾鏡 → 不能沿用緩衝，需重新解碼）
        self.worker_stop.set()
        self.worker_stop = threading.Event()
        self.decode_stop.set()
        self.decode_stop = threading.Event()
        if self._decode_proc is not None and self._decode_proc.poll() is None:
            self._decode_proc.kill()
        self.subtitle_queue = queue.Queue()
        self.progress = {"processed_sec": resume_pos}
        self.pending = []
        self.shown_idx = -1
        self.buffering = True          # 讓 poll 的緩衝邏輯在處理跟上後自動續播
        self.seek_to = resume_pos
        self.win.player.pause()
        self.win.set_text("套用人聲強化中…" if on else "關閉人聲強化中…")
        threading.Thread(target=self._prepare_and_run,
                         args=(self.current_path, self.decode_stop, self.worker_stop), daemon=True).start()

    # ---- 切換 / 播放影片 ----
    def play_video(self, path: str):
        if not self.models_ready.is_set():
            self.win.set_text("模型載入中，請稍候…")
            return
        # 停掉舊 worker 與舊解碼、清空狀態
        self.worker_stop.set()
        self.worker_stop = threading.Event()
        self.decode_stop.set()
        self.decode_stop = threading.Event()
        old_proc = self._decode_proc
        if old_proc is not None and old_proc.poll() is None:
            old_proc.kill()
        self.subtitle_queue = queue.Queue()
        self.progress = {"processed_sec": 0.0}
        self.pending = []
        self.shown_idx = -1
        self.buffering = False
        self._ready_to_play = False
        self.seek_to = None
        self.active = True     # 立即標記「已選定影片」，避免閒置提示蓋掉解碼進度訊息
        self.current_path = path

        self.win.load_video(path)
        self.win.set_text("解碼音訊中…")
        threading.Thread(target=self._prepare_and_run, args=(path, self.decode_stop, self.worker_stop), daemon=True).start()

    def _prepare_and_run(self, path: str, decode_stop: threading.Event, worker_stop: threading.Event):
        proc = start_decode_proc(path, self.voice_enhance)
        self._decode_proc = proc
        feed = _AudioFeed()
        self.current_feed = feed
        threading.Thread(target=self._reader, args=(proc, feed, decode_stop), daemon=True).start()
        threading.Thread(target=self._worker, args=(feed, worker_stop), daemon=True).start()
        # 不必等解碼完成；播放可立即開始，worker 邊解碼邊處理（由緩衝暫停機制保持同步）
        self._ready_to_play = True

    def _reader(self, proc: subprocess.Popen, feed: "_AudioFeed", decode_stop: threading.Event):
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk or decode_stop.is_set():
                    break
                feed.append(chunk)
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            proc.wait()
            feed.done.set()

    def request_seek(self, sec: float):
        """使用者拉動進度條時呼叫；若目標在「尚未處理到」的前方，worker 會跳到該點繼續處理。"""
        self.seek_to = sec

    def _worker(self, feed: "_AudioFeed", run_stop: threading.Event):
        # 取用啟動當下的模型參照；切換模型會啟新 worker，舊 worker 仍用自己的舊模型直到結束。
        transcribe = self.transcribe
        translate = self.translate
        seg = VADSegmenter()
        block = int(SR * 0.5)
        i = 0
        while True:
            if run_stop.is_set():
                return
            # 快轉：若使用者拉到「目前處理進度前方」，直接跳過中間（略過段落不產字幕）
            st = self.seek_to
            if st is not None:
                self.seek_to = None
                target = int(st * SR)
                if target > i:
                    i = (target // block) * block
                    seg = VADSegmenter()
                    seg.consumed = i  # 維持時間戳對齊影片時間軸

            n = feed.n_samples()
            end = min(i + block, n)
            if end <= i:
                if feed.done.is_set():
                    break
                time.sleep(0.05)
                continue

            sentence_audio = seg.feed(feed.slice(i, end))
            i = end
            self.progress["processed_sec"] = (seg.consumed + len(seg.buf)) / SR
            if sentence_audio is None:
                continue
            start_sec = seg.last_start_sec
            end_sec = seg.last_end_sec
            src = transcribe(sentence_audio, language=self.asr_lang)
            if not src:
                continue
            try:
                tgt = translate(src)
            except Exception as e:
                print(f"[translate skip] {type(e).__name__}", file=sys.stderr)
                continue
            if tgt and not run_stop.is_set():
                self.subtitle_queue.put((start_sec, end_sec, tgt))
        self.progress["processed_sec"] = float("inf")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "."
    start_dir = arg if os.path.isdir(arg) else (os.path.dirname(os.path.abspath(arg)) or ".")
    autoplay = arg if os.path.isfile(arg) else None

    app = QApplication(sys.argv[:1])
    win = PlayerWindow(start_dir)
    win.show()
    win.set_text("模型載入中…（首次會下載模型）")

    ctrl = Controller(win)
    ctrl._ready_to_play = False
    win.on_video_selected = ctrl.play_video

    LINGER_SEC = 2.5        # 語音結束後字幕續留供閱讀的秒數；超過就清空（空白段不顯示殘留字幕）
    LEAD_SEC = 0.3          # 處理進度落後播放未達此值 → 暫停緩衝
    RESUME_LEAD_SEC = 1.5   # 緩衝後要等處理「領先」到此值才續播（遲滯，避免一播又馬上落後）
    started_play = {"v": False}

    def poll():
        # 切換模型中、或模型尚未就緒：不動播放器、不更新字幕（保留當下提示文字）
        if ctrl.switching or not ctrl.models_ready.is_set():
            return
        if autoplay and not ctrl.active and not getattr(ctrl, "_kicked", False):
            ctrl._kicked = True
            ctrl.play_video(autoplay)
            return

        # 影片解碼完成 → 開始播放
        if getattr(ctrl, "_ready_to_play", False) and not started_play["v"]:
            win.set_text("")
            win.start()
            started_play["v"] = True
        if not started_play["v"]:
            if not ctrl.active:
                # 尚未選片：提示
                if win.playlist.count() == 0:
                    win.set_text("請按「開啟資料夾」選擇影片")
                else:
                    win.set_text("請在播放清單點選影片")
            return

        # 收字幕
        got = False
        try:
            while True:
                ctrl.pending.append(ctrl.subtitle_queue.get_nowait())
                got = True
        except queue.Empty:
            pass
        if got:
            ctrl.pending.sort(key=lambda x: x[0])

        pos = win.position_sec()
        processed = ctrl.progress["processed_sec"]

        # 緩衝（遲滯）：處理落後就暫停；要等處理「明顯領先」才續播，避免一播又落後而抖動。
        if ctrl.buffering:
            if processed >= pos + RESUME_LEAD_SEC:
                win.player.play()
                ctrl.buffering = False
                ctrl.shown_idx = None    # 強制下面重設字幕：清掉「字幕處理中／切換模型中」提示
            else:
                return                    # 仍在緩衝，保持暫停與提示
        elif processed < pos + LEAD_SEC:
            win.player.pause()
            ctrl.buffering = True
            win.set_text("（字幕處理中…）")
            return

        # 找出「起始時間已到」的最後一句；只在 [start, end+LINGER] 區間內顯示，
        # 落在空白段（或拉動進度到無對話處）就清空，不殘留前一句或提示文字。
        # 註：shown_idx 用 None 當「強制刷新」哨兵，與 -1（已是空白）區分，否則落在空白段時
        #     desired==-1==shown_idx 會略過 set_text，導致提示文字／舊字幕清不掉。
        idx = -1
        for i, item in enumerate(ctrl.pending):
            if item[0] <= pos:
                idx = i
            else:
                break
        desired = -1
        if idx >= 0:
            start_sec, end_sec, _ = ctrl.pending[idx]
            if pos <= end_sec + LINGER_SEC:
                desired = idx
        if desired != ctrl.shown_idx:
            win.set_text(ctrl.pending[desired][2] if desired >= 0 else "")
            ctrl.shown_idx = desired

    # 切換影片時，poll 需重置 started_play
    def on_select(path):
        started_play["v"] = False
        ctrl.play_video(path)
    win.on_video_selected = on_select

    def on_seek(sec):
        ctrl.request_seek(sec)
        ctrl.shown_idx = None   # 強制刷新：拉到空白處也會清掉舊字幕（None=哨兵，非 -1）
    win.on_seek = on_seek

    # 齒輪選單：獨立切換 ASR / 翻譯模型分級、ASR 辨識語言、人聲強化
    win.set_current_asr(ctrl.asr_tier)
    win.on_switch_asr = ctrl.switch_asr
    win.set_current_mt(ctrl.mt_tier)
    win.on_switch_mt = ctrl.switch_mt
    win.set_current_lang(ctrl.asr_lang or "")
    win.on_switch_lang = ctrl.set_language
    win.set_current_voice(ctrl.voice_enhance)
    win.on_toggle_voice = ctrl.set_voice_enhance

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(50)

    try:
        app.exec()
    finally:
        ctrl.worker_stop.set()
        ctrl.decode_stop.set()
        if ctrl.translate is not None and hasattr(ctrl.translate, "close"):
            ctrl.translate.close()


if __name__ == "__main__":
    main()
