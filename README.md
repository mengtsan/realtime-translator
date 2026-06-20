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
| 串流 ASR | **Qwen3-ASR**（行程內 transformers，分 low/high 兩級，見下）| CJK 準確；1.7B 單獨實測 40s 片段 15 句、9.9s 跑完 |
| 翻譯模型 | **huihui-ai/Huihui-HY-MT1.5**（llama.cpp，GGUF，分 low/high 兩級，見下）| Hunyuan-MT 家族專用機器翻譯的 abliterated 版；日→繁中準確、不拒答/不消毒露骨原文 |
| 執行方式 | **ASR=主行程 transformers；翻譯=獨立子行程 llama.cpp（各自獨立 CUDA context）**，單一 worker 嚴格序列化 | 同行程雙 CUDA runtime 會互相破壞，必須拆行程——見下方「PyTorch-ASR + llama.cpp 同行程衝突」 |

## 模型分級（ASR 與翻譯可獨立選）

ASR 與翻譯各有 low/high 兩級，**可獨立搭配**（例如 ASR 用 high 求準、翻譯用 low 求快）：

| Tier | ASR（行程內 transformers） | 翻譯（GGUF，i1-Q4_K_M，子行程 llama.cpp） |
|---|---|---|
| `low` | [Qwen/Qwen3-ASR-0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) | [mradermacher/Huihui-HY-MT1.5-1.8B-abliterated-i1-GGUF](https://huggingface.co/mradermacher/Huihui-HY-MT1.5-1.8B-abliterated-i1-GGUF) |
| `high`（預設） | [Qwen/Qwen3-ASR-1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) | [mradermacher/Huihui-HY-MT1.5-7B-abliterated-i1-GGUF](https://huggingface.co/mradermacher/Huihui-HY-MT1.5-7B-abliterated-i1-GGUF) |

兩種切法：

- **執行中切換（UI）**：點控制列右下角的 **⚙ 齒輪鈕**，「辨識模型(ASR)」與「翻譯模型」各一組（0.6B/1.7B、1.8B/7B），分開選。切 ASR 只重載 ASR、切翻譯只重啟翻譯子行程，**保留目前播放位置**、沿用已解碼音訊、不重新解碼。
- **啟動時指定（環境變數）**：`MODEL_TIER=low|high` 同時設兩者預設；或 `ASR_TIER` / `MT_TIER` 個別覆蓋。齒輪選單會同步勾選目前分級。

  ```
  set ASR_TIER=high
  set MT_TIER=low
  run.bat "影片.mp4"
  ```

翻譯模型透過 `llama_cpp.Llama.from_pretrained()` 自動下載指定的 GGUF 量化檔（imatrix Q4_K_M）並用 `n_gpu_layers=-1` 全層丟 GPU。

## 已安裝工具鏈

- ffmpeg / ffplay 8.0.1 ✅
- PyTorch 2.11.0+cu128、transformers、silero-vad、qwen-asr、PyQt6（含 QtMultimedia）✅
- **llama-cpp-python**（CUDA build，翻譯模型後端，跑在獨立子行程）⚠️ 需從源碼編譯：

  ```
  set CUDA_PATH=C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8
  set CUDACXX=%CUDA_PATH%\bin\nvcc.exe
  set CMAKE_ARGS=-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=120 -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS=/DNDEBUG -DCMAKE_CXX_FLAGS=/DNDEBUG
  set FORCE_CMAKE=1
  venv\Scripts\python.exe -m pip install llama-cpp-python --no-cache-dir --no-binary llama-cpp-python --no-build-isolation
  ```
  - 需先在「VS2022 Developer Command Prompt」（或先執行 `vcvars64.bat`，並確保 `vswhere.exe` 在 PATH，否則 `cl.exe` 不會被設好）。
  - **CUDA 工具鏈要對齊 PyTorch（cu128 → 用 CUDA 12.8 的 nvcc）**；系統若同時裝了 13.0，務必用 `CUDACXX` 指到 12.8，避免版本不一致。
  - `CMAKE_BUILD_TYPE=Release` + `/DNDEBUG`：關閉 llama.cpp sampler 的除錯 `assert(found)`，否則罕見數值邊界會跳 MSVC 當機視窗。
  - `CMAKE_CUDA_ARCHITECTURES=120` 對應 Blackwell（RTX 50 系列）sm_120；其他 GPU 請改成對應的 compute capability（例如 RTX 40 系是 `89`）。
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
- 主控制列：▶/⏸ ⏹ ⏮ ⏭ ⏏(開資料夾) + 時間 + 🔊音量(金色滑桿) + ⚙(設定：辨識/翻譯模型各自選、辨識語言、人聲強化) + ☰(顯示/隱藏播放清單)。
- **開資料夾對話框**：用非原生對話框並顯示資料夾內的影片檔（原生「選資料夾」只顯示資料夾、選之前看不到內容，違反直覺）。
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
7. **PyTorch-ASR + llama.cpp 同行程衝突（換成 GGUF 翻譯後的大坑）**：把翻譯從 transformers 換成 llama.cpp(GGUF) 後，只要 ASR 與翻譯在**同一個 Python 行程**內各自實際跑 GPU，就會互相破壞 CUDA 狀態——一直卡在「字幕處理中」。
   - 逐層隔離實測（high tier）：llama.cpp 單獨跑 0.5s 正常；ASR 單獨跑 0.2s 正常；**兩者同行程交替跑 → ASR 變 15~20s（慢 ~40 倍）、翻譯輸出變亂碼「`/////`」**。
   - 排除過：VRAM 充足（僅用 6GB/24GB）、CUDA 版本一致（重編 llama.cpp 對齊 PyTorch 的 cu128）、關閉 CUDA graphs——**都無效**。確認是同行程雙 CUDA runtime 衝突。
   - **解法**：翻譯拆到獨立子行程 `translate_worker.py`（只 import llama.cpp、不 import torch，擁有乾淨獨立的 CUDA context），主行程只留 PyTorch-ASR，透過 stdin/stdout JSON 協定通訊，仍由單一 worker 嚴格序列化。修正後 ASR 0.2~0.3s、翻譯 0.3~0.7s，皆正常。
   - （附帶）`asr.py` 的 `is_speech_text()`：濾掉 ASR 在非語音段幻覺出的純標點/符號串（`/////`、`……` 等），避免雜訊字幕。
8. **高階模型「漏掉整段」其實是語言自動偵測失敗**：1.7B ASR 在 `language=None`（自動偵測）下，遇到**短促語氣詞/呻吟**（うん、あ、ふふふ…）會偵測失敗回傳空字串；0.6B 則照樣輸出，所以看起來反而高階漏更多。
   - 實測（某段 8 句）：自動偵測高階只辨識到 **1/8**；強制 `Japanese` → **8/8** 全救回。
   - **解法**：齒輪選單可選辨識語言（自動/日/韓/英/中），固定語言對短音較穩；或啟動設 `QWEN_LANG=Japanese`。切換語言即時生效、免重載模型。

## 同步與快轉行為

- 每句字幕帶「影片時間軸起始秒」，依 `player.position()` 在對應時間點顯示。
- 處理**領先**播放時：字幕準時出現；處理**落後**時：暫停播放顯示「字幕處理中…」，跟上後續播。
- **快轉**：往回拉立即顯示已處理字幕；往前拉超過處理進度時，worker 直接**跳到目標點**繼續處理（中間略過段落不產字幕）。

## 調校旋鈕

- `vad.py`：`max_sec`（單句最長，預設 8s）、`silence_sec`（句尾靜音判定，預設 0.6s）
- `main.py`：`LEAD_SEC`（緩衝暫停門檻）、`RESUME_LEAD_SEC`（緩衝後續播門檻，遲滯）、`LINGER_SEC`（語音結束後字幕續留秒數）
- `asr.py`：來源語言預設**自動偵測**（`QWEN_LANG` 未設＝`None`）；**自動偵測對短促語氣詞常失敗回傳空字串**，建議日語素材用 **⚙ 齒輪選單→辨識語言→日語**，或設 `QWEN_LANG=Japanese`（亦支援 `Korean`/`English`/`Chinese`）。語言可執行中即時切換、免重載。
- `asr.py` 的 `is_speech_text()`：濾掉 ASR 在非語音段（呼吸聲、環境音、配樂等）幻覺出的純標點/符號串（如 `/////`、`……`、單一字元重複），這類輸出不翻譯也不顯示；真正的語音（含假名語氣詞如「あっ」）保留。
- 環境變數 `MODEL_TIER=low|high`（兩者預設）／`ASR_TIER`、`MT_TIER`（個別覆蓋）：ASR 與翻譯模型分級可獨立選；亦可在 ⚙ 齒輪選單即時切換（見上方「模型分級」）
- **人聲強化**（`main.py` 的 `VOICE_FILTER`）：解碼時套 ffmpeg 濾鏡 `highpass=80,lowpass=7500,afftdn=nf=-25,dynaudnorm`——去低頻隆隆/高頻嘶聲、降噪、把小聲語句音量拉上來（實測小聲語音 RMS ×3）。預設開，⚙ 齒輪選單可即時開關，或 `VOICE_ENHANCE=0` 啟動關閉。實測能多抓到原本漏掉的短促語音且不傷對白；過度降噪反而會讓真詞變形，這組是測過最穩的平衡。
- `translator.py`：`MT_MODELS`（各 tier 的 repo/檔名）、`TARGET_LANG`、生成參數（temp/top_p/top_k）

## 進度

- [x] 階段 0：環境與依賴
- [x] 階段 1：音訊擷取（檔案模式）+ VAD
- [x] 階段 2：串流 ASR
- [x] 階段 3：滑動視窗
- [x] 階段 4：LLM 翻譯（行程內 transformers）
- [x] 階段 5：字幕 Overlay + 整合（內嵌播放器 + 控制列 + 清單 + 快轉 + PotPlayer 風無邊框介面）
