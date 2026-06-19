# 即時影片字幕翻譯播放器（本地全離線 / Windows 11）

把影片檔的語音即時轉成**台灣正體中文字幕**並疊加顯示。全程本地、可斷網。

## 本機決定（階段 0 確認）

| 項目 | 決定 | 備註 |
|---|---|---|
| 音訊來源 | **特定影片檔** | 用 ffmpeg 解出 16k 單聲道音軌餵入；不走 WASAPI loopback |
| GPU | **RTX 5090 Laptop GPU / 24GB VRAM** | Blackwell, sm_120 |
| CUDA wheel | **cu128**（非 reference 的 cu124）| Blackwell 必須 CUDA 12.8+ |
| Python | **3.12.10**（venv）| 本機無 3.11；3.12 套件支援已完整 |
| 來源語言 | **日文/韓文/CJK** | ASR 選 Qwen3-ASR；faster-whisper 保底 |
| 串流 ASR | **Qwen3-ASR-1.7B**（行程內 transformers）| CJK 準確；單獨實測 40s 片段 15 句、9.9s 跑完 |
| 翻譯模型 | **huihui-ai/Huihui-HY-MT1.5-1.8B-abliterated**（行程內 transformers，safetensors）| Hunyuan-MT 家族專用機器翻譯的 abliterated 版；日→繁中準確、不拒答/不消毒露骨原文 |
| 執行方式 | **行程內 transformers（同一 CUDA context）** | 不再用 LM Studio/Ollama 等外部後端——見下方「GPU deadlock」備註 |

## 已安裝工具鏈

- ffmpeg / ffplay 8.0.1 ✅
- PyTorch 2.11.0+cu128、transformers、silero-vad、qwen-asr、PyQt6（含 QtMultimedia）✅
- LM Studio / Ollama：**已棄用**（曾用於翻譯後端，因 GPU deadlock 改為行程內）

## 啟動

```
run.bat                 # 開啟目前目錄影片清單（左側點選即播）
run.bat "資料夾路徑"     # 指定資料夾
run.bat "影片.mp4"       # 直接播放並翻譯
```

## 架構（階段 5 最終）

```
影片檔 ──ffmpeg背景解碼(串流寫入緩衝)──▶ 成長中的 16k 單聲道音訊緩衝（_AudioFeed）
                              │ worker 邊解碼邊消費，不必等整檔解完
        ┌─────── 單一 worker 執行緒（嚴格序列化，同一時間只有一個 GPU 工作）───────┐
        │  VADSegmenter 斷句 → Qwen3-ASR 轉錄 → Hy-MT1.5 翻譯（每句帶影片時間戳）   │
        └──────────────────────────────────────────────────────────────────────┘
                              │ subtitle_queue: (start_sec, 譯文)
                              ▼
   PyQt6 播放器（QMediaPlayer + QGraphicsVideoItem，字幕為 QGraphicsTextItem 疊在影片上）
   PotPlayer 風格無邊框深色介面：大字體時間 + 金色拖曳進度條 + 圖示控制列
   + 獨立浮動播放清單視窗（自訂標題列、搜尋、ADD/DEL/SORT）
   poll(QTimer 50ms)：依 player.position() 在正確時間點顯示字幕；處理未跟上則暫停緩衝
```

### 介面風格（PotPlayer 風）

- 主視窗、播放清單皆為**無邊框視窗**，自訂標題列（可拖曳移動、📌釘選最上層、─最小化、☐最大化、✕關閉）。
- 主控制列：▶/⏸ ⏹ ⏮ ⏭ ⏏(開資料夾) + 時間 + 🔊音量(金色滑桿) + ⚙(設定，尚未實作) + ☰(顯示/隱藏播放清單)。
- 播放清單為獨立浮動視窗（不是側邊面板），開啟主視窗時自動貼齊主視窗右側；可獨立拖曳/縮放/關閉/釘選。
- 視窗縮放：無邊框視窗僅提供右下角 `QSizeGrip` 縮放（未實作四邊框拖曳縮放）。
- 對外公開介面維持不變（`win.playlist`/`win.player`/`win.set_text`/`win.start`/`win.position_sec`/`win.load_video`/`win.on_video_selected`/`win.on_seek`），`main.py` 不需修改。

## ⚠️ 關鍵踩雷與解法（階段 5 偵錯記錄）

1. **GPU deadlock（最大坑）**：transformers-ASR 與「外部 llama.cpp（LM Studio）」在同一張 GPU 上**時間重疊使用**會 deadlock，表現為 ASR 或 LLM 的第一次 generate 永久卡住。
   - 隔離測試證實：ASR 單獨跑正常；QMediaPlayer + 背景 ASR 正常；一旦並存外部 LLM 就卡。
   - **解法**：翻譯改為**行程內 transformers**（同一 CUDA context），ASR 與翻譯由單一 worker **嚴格序列化**，永不重疊。
2. **持續串流的 ffmpeg 擷取子程序**與播放器/ASR 並存也會卡 → 改為**一次解碼整段音訊**成陣列。
3. **字幕視窗被影片蓋掉**：QVideoWidget 的硬體影像表面會蓋過子元件 → 改用 **QGraphicsView + QGraphicsVideoItem + QGraphicsTextItem**（同一 scene、Z 值分層）才正確合成。
4. **外部 ffplay 疊加視窗**在 Windows 上被 SDL 硬體表面蓋掉、且與字幕視窗合成衝突 → 改為**內嵌播放**。
5. 單一翻譯請求 hang 會凍結整條 pipeline → worker 對翻譯包 try/except，單句失敗就跳過。
6. **長片（1.5~2.5 小時、多 GB）一直卡在「解碼音訊中…」**：舊架構是「整檔解碼完才開始」，這類檔案 ffmpeg 解碼本身就要 1.5~3.5 分鐘以上，看起來像卡死。改為**背景執行緒邊解碼邊寫入緩衝（`_AudioFeed`）、worker 邊讀邊處理**，播放與字幕幾乎立即開始（實測 5GB 檔案：ready_to_play +0.05s、第一句字幕 +5.31s）。

## 同步與快轉行為

- 每句字幕帶「影片時間軸起始秒」，依 `player.position()` 在對應時間點顯示。
- 處理**領先**播放時：字幕準時出現；處理**落後**時：暫停播放顯示「字幕處理中…」，跟上後續播。
- **快轉**：往回拉立即顯示已處理字幕；往前拉超過處理進度時，worker 直接**跳到目標點**繼續處理（中間略過段落不產字幕）。

## 調校旋鈕

- `vad.py`：`max_sec`（單句最長，預設 8s）、`silence_sec`（句尾靜音判定，預設 0.6s）
- `main.py`：`LEAD_SEC`（緩衝領先門檻）、`HOLD_SEC`（字幕殘留清除）
- `asr.py`：來源語言預設**自動偵測**（`language=None`，qwen_asr 原生支援）；已知素材語言固定時，設環境變數 `QWEN_LANG=Japanese`（或 `English`/`Korean`...）強制指定可提升準確率。可換 `Qwen3-ASR-0.6B` 換取速度
- `translator.py`：`MODEL_ID`、`TARGET_LANG`、生成參數（temp/top_p/top_k）

## 進度

- [x] 階段 0：環境與依賴
- [x] 階段 1：音訊擷取（檔案模式）+ VAD
- [x] 階段 2：串流 ASR
- [x] 階段 3：滑動視窗
- [x] 階段 4：LLM 翻譯（行程內 transformers）
- [x] 階段 5：字幕 Overlay + 整合（內嵌播放器 + 控制列 + 清單 + 快轉 + PotPlayer 風無邊框介面）
