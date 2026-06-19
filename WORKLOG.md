# 工作日誌

記錄本專案開發過程中的關鍵決策、踩雷與解法，依時間順序整理。詳細架構與使用方式見 `README.md`。

## 階段 0：環境與選型

- 確認硬體：RTX 5090 Laptop GPU / 24GB VRAM（Blackwell, sm_120）→ 必須用 cu128 wheel（非 reference cu124）。
- Python 3.12.10（本機無 3.11，3.12 套件支援已完整）。
- 音訊來源決定為「指定影片檔」，用 ffmpeg 解音軌，不走 WASAPI loopback。
- 來源語言為日文/韓文/CJK → ASR 選 `Qwen3-ASR-1.7B`（單獨實測 40s 片段：15 句、9.9s 跑完）。

## 階段 1–3：音訊擷取、VAD、串流 ASR、滑動視窗

- `audio_capture.py`：ffmpeg 子程序解音軌；後改為一次性 `decode_audio()`（見下方 deadlock 段落）。
- `vad.py`：`VADSegmenter` 用 Silero VAD 斷句，並追蹤 `consumed`（已丟棄樣本數）與 `last_start_sec`（該句在影片時間軸上的起始秒），讓字幕能對齊原始時間軸而非處理完成的時間。

## 階段 4：LLM 翻譯——模型選型的反覆過程

1. 一開始嘗試用外部 LM Studio（GGUF, llama.cpp）載入翻譯模型，透過 OpenAI SDK 相容介面呼叫。
2. 使用者指定翻譯模型：`tencent/Hy-MT2-1.8B`（精準）。
3. **使用者下達關鍵架構指示**：「我建議你自己控制模型，不要藉由外部的程式」。
   - 原因：外部 LM Studio（獨立 CUDA context）與行程內 transformers-ASR 同時使用 GPU 時會 **deadlock**（見下方專節）。
   - 改為翻譯也載入到同一 Python 行程內，用 `transformers` 直接跑。
4. 使用者要求換成 abliterated（去審查）版本，原連結是 GGUF 格式：
   `mradermacher/Huihui-HY-MT1.5-1.8B-abliterated-i1-GGUF`。
   - GGUF 需要 llama.cpp/llama-cpp-python，會重新引入獨立後端、重現 deadlock 風險。
   - 改用功能等價的 safetensors/transformers 版本：`huihui-ai/Huihui-HY-MT1.5-1.8B-abliterated`（已向使用者說明替換理由，未被反對）。
   - 此模型為 Hunyuan-MT 家族專用機器翻譯的 abliterated 版，36 語言，對露骨原文不會拒答/消毒化——符合內容為成人向素材的需求。
5. 修正 `transformers` 的一個技巧性錯誤：`tokenizer.apply_chat_template(..., return_dict=True)` 回傳的 dict 可能含 `token_type_ids`，`model.generate()` 會因不認得這個 kwarg 直接 `ValueError`。修法：只取 `input_ids`/`attention_mask` 餵進 `generate()`。

## 階段 5：整合、Overlay、GPU deadlock 全鏈路偵錯

### GPU deadlock（耗時最久、影響最大的問題）

**現象**：完整整合後（QMediaPlayer 播放 + 背景 ASR + 外部 LM Studio 翻譯）卡死不動，沒有任何錯誤訊息。

**偵錯方法**：用一系列獨立最小重現腳本逐層排除，而非對著完整系統盲猜：
1. 只跑 ASR（無播放器、無 LM Studio）→ 正常。
2. QMediaPlayer 播放 + 背景執行緒跑 ASR → 正常。
3. 完整整合，但先確認停掉 LM Studio 後 GPU 是否真的釋放 → 確認釋放，但**舊版串流式 ffmpeg 架構下仍然卡住**。

**結論**：兩個疊加的根因：
- (a) 行程內 transformers（ASR）與外部行程的 llama.cpp（LM Studio）共用同一張 GPU，**時間上重疊使用**時會跨 CUDA context 死鎖。
- (b) 舊架構用**持續串流**的 ffmpeg 子程序（`Popen` 管線），與播放器/GPU 工作並存時也會造成卡頓/衝突。

**修法**（使用者指示的方向，經實證後落地）：
- 翻譯模型也改成行程內 `transformers`，與 ASR 在**同一個 CUDA context**。
- 兩者由**單一 worker 執行緒嚴格序列化**，任何時刻只有一個 GPU 工作在跑，永不重疊。
- 音訊改為**一次性解碼**成 numpy 陣列（`decode_audio()` 用 `subprocess.run` 一次跑完），不再用長駐串流子程序。

驗證：ASR=15、SUBS=15、SKIP=0，無凍結。

### 字幕被影片蓋掉

- 最初用 `QVideoWidget`（widget-based）疊一個子 `QLabel` 當字幕——`QVideoWidget` 的硬體影像表面會直接蓋過子元件，導致字幕完全看不到（即使邏輯上是子元件）。
- 改用 `QGraphicsView + QGraphicsScene`，影片用 `QGraphicsVideoItem`（Z=0）、字幕用 `QGraphicsTextItem`（Z=10），同一個 scene 內由 Qt 自己處理 Z 排序合成，徹底解決。

### 外部 ffplay + 透明疊加視窗（已棄用的中間方案）

- 在改用內嵌播放器之前，曾嘗試外部 `ffplay` 播放 + 另開一個 `WindowStaysOnTopHint` 透明視窗顯示字幕，並用 Win32 API（`FindWindowW`/`GetWindowRect`/`SetWindowPos`）追蹤 ffplay 視窗位置同步疊加視窗位置。
- 問題：SDL/硬體加速的影片表面在 Windows 上，當疊加視窗與 ffplay 視窗佔據**完全相同的螢幕矩形**時，會繞過正常的 DWM 視窗合成，導致疊加視窗（即使置頂）依然不可見。
- 嘗試過 `SDL_RENDER_DRIVER=software` 環境變數、定時強制 `SetWindowPos(HWND_TOPMOST)`，皆未解決。
- **最終放棄此架構**，改用 PyQt6 內嵌 `QMediaPlayer`（見上一節），一次性解決視窗管理與合成問題。

### 字幕時間同步策略

- 每句字幕標記其在影片時間軸上的起始秒（`VADSegmenter.last_start_sec`），顯示時機依 `player.position()` 而非「算出來的當下」，避免 ASR/翻譯延遲造成字幕提早出現。
- 緩衝策略：若處理進度 (`processed_sec`) 落後播放位置 + 領先門檻 (`LEAD_SEC=0.3s`)，暫停播放並顯示「（字幕處理中…）」，跟上後自動續播——確保字幕不會因處理速度不均而永久脫節。

### 播放清單與標準控制列（使用者指定需求）

- 使用者要求「目前最多數的媒體播放介面」→ 實作播放/暫停按鈕、可拖曳進度條、時間顯示、音量滑桿。
- 使用者要求「打開目前目錄、點選播放影片的清單」→ 左側 `QListWidget` 播放清單 + 「開啟資料夾」按鈕（`QFileDialog`），點選清單項目即觸發 `on_video_selected` callback 切換播放。

### 快轉（seek）邏輯與一次誤報

- 使用者拖曳進度條時，worker 執行緒會直接跳到目標秒數對應的音訊位置繼續處理（中間略過的內容不產生字幕），並重建 `VADSegmenter` 把 `consumed` 設為目標位置，維持時間戳算法正確。
- 使用者回報「快轉之後字幕就不產生了」。
  - 先用模擬版 worker 與顯示邏輯各自做隔離測試，皆通過。
  - 用真實 40 秒測試片做端到端測試時，觀察到 `pos=4563.5s`、`processed=4889.0s` 等明顯不合理的數值——追查發現是**測試片在測試視窗內就已播完**，`player.position()` 在串流結束後回傳的數值不可靠，並非真正的快轉邏輯錯誤。
  - 使用者自行判斷：「短片看不到快轉的問題」——與排查結論一致。
  - 改用 5 分鐘測試片（`samples/_clip_5min.mp4`，300.15s）重測：快轉到 180s（在播放 30s 時觸發），緩衝約 1 秒後 worker 從 `processed=14.0` 跳到 `processed=182.5`，字幕重新對齊並隨播放進度正確跟進（`shown_idx` 隨 `pos` 180s→202s 同步遞增）。**確認快轉邏輯本身沒有 bug**。
  - 移除所有偵錯用的列印與環境變數驅動的自動快轉測試 harness，並用 `ast.parse()` + grep 確認 `main.py` 乾淨，重跑乾淨煙霧測試（`ASR=17 SKIP=0 err=0`）確認移除偵錯碼後行為不變。

## 階段 5 追加：PotPlayer 風格介面改版

使用者提供 PotPlayer 截圖作為介面參考。確認三個取捨後（播放清單做成獨立浮動視窗、主視窗與清單皆無邊框自訂標題列、控制列圖示用 Unicode 符號而非另外找圖檔），重寫 `overlay.py`：

- 共用 `_TitleBar` 元件：可拖曳移動（標題文字加 `WA_TransparentForMouseEvents` 讓滑鼠事件穿透到標題列本身才能拖曳）、📌 釘選最上層（`WindowStaysOnTopHint`，切換後需重新 `show()`）、最小化/最大化/關閉、雙擊切換最大化。
- 主視窗：深色背景 + 金色（`#e0b030`）拖曳進度條與音量條（自訂 `QSlider` QSS）、大字體目前時間、純圖示控制列（▶/⏸ ⏹ ⏮ ⏭ ⏏ + 🔊 + ⚙ + ☰）。
- 播放清單改為**獨立 `PlaylistWindow`**（`Qt.WindowType.FramelessWindowHint | Window`），開啟主視窗時自動貼齊主視窗右側；自帶搜尋框、ADD/DEL/SORT。
- 無邊框視窗縮放只做右下角 `QSizeGrip`，未實作四邊拖曳縮放（範圍外，PotPlayer 原生有但屬於低優先度的細節）。
- 刻意保持 `PlayerWindow` 對外公開介面（`win.playlist`/`win.player`/`win.set_text`/`win.start`/`win.position_sec`/`win.load_video`/`win.on_video_selected`/`win.on_seek`）完全不變，因此 `main.py` 不需要任何修改——這是介面改版時刻意維持的相容性邊界。

**內容安全踩雷**：第一次用真實 `samples/` 目錄跑 `test_overlay.py` 驗證播放清單視窗截圖時，清單列出了該目錄裡其他真實檔案的檔名，其中一個含露骨成人內容字眼，截圖被顯示給使用者看到——違反既定的內容安全原則。修法：立即刪除該截圖，另建一個只放中性測試素材（`_pattern.mp4`）的獨立資料夾 `samples/_ui_test/`，改用該資料夾重新驗證後確認乾淨，並在驗證後刪除暫存截圖與測試資料夾。**教訓**：之後任何會把目錄內容（檔名、清單、縮圖等）顯示出來的 UI 驗證，都必須先確認該目錄只含中性測試素材，不能直接用使用者的真實素材目錄。

## 階段 5 追加：長片解碼卡死（一次解碼架構的根本問題）

使用者用自己真實的長片（1.5~2.5 小時、多 GB）測試時回報兩次問題：

1. 「字幕一直出現請點選左邊的清單，然後沒有辨識字幕產生」
   - 根因：`ctrl.active` 旗標只在 `decode_audio()`（當時是同步阻塞）跑完後才設為 `True`，但 50ms 的 poll 迴圈在這整段期間持續用「閒置提示」蓋掉真正的進度訊息。
   - 修法：`active = True` 改成在 `play_video()` 內**立即同步**設定，不等解碼完成；另外把 `subprocess.run`（阻塞）換成 `subprocess.Popen` 並保留參考（`self._decode_proc`），切換影片時可 `.kill()` 中止前一個尚未完成的解碼。
   - 用 mock 過模型與解碼的隔離測試腳本驗證旗標時序與中止邏輯，皆通過；並用 5 分鐘真實短片做 60 秒煙霧測試確認無迴歸。
2. 「一直都在音訊解碼中」（修了 (1) 之後問題仍在）
   - 直接在使用者本機對真實檔案實測 ffmpeg 解碼耗時：5GB 等級的檔案，光是**解碼本身**就要 1.5~3.5 分鐘以上。
   - 真正根因：架構是「整檔解碼完才開始任何事」——不是卡死，是設計上就要等那麼久，使用者感覺像當機。
   - 修法：把一次性整檔解碼，改成**背景執行緒邊解碼邊寫入成長中的緩衝區**（新增 `_AudioFeed`：`bytearray` + `threading.Lock` + `done: threading.Event()`），另一支 worker 執行緒邊讀邊處理（`feed.slice(i, end)` 只複製需要的區段，避免整段重複複製造成 O(n²)）。worker 讀不到新資料時短暫 `sleep(0.05)` 等待，`feed.done` 設定後才視為真正結束。
   - `start_decode_proc()` 加 `-nostdin -y` 防呆（避免任何互動式提示阻塞）。
   - **為何這次串流式 ffmpeg 不會重現階段 5 最初的 GPU deadlock**：當年的死結是「外部 LM Studio（獨立 CUDA context）+ 行程內 ASR 同時用 GPU」疊加「長駐即時節奏的擷取子程序」；這次的 ffmpeg 是**單次、有限、純 CPU**的檔案解碼（無 `-hwaccel`），跑完輸入檔就自然結束，不會跟行程內 transformers 搶 GPU，風險來源完全不同。
   - **驗證**（使用者自己的真實 5GB 影片，僅記錄技術性時間數據，未顯示任何檔名/內容）：`ready_to_play at +0.05s`、第一句字幕 `+5.31s`；180 秒測試窗口內 82 次成功的 ASR/翻譯 generate 呼叫、0 個錯誤。確認修復有效。

## 階段 5 追加：ASR 語言改為自動偵測

- 使用者問「英文影片也一樣會翻譯嗎」——回答：翻譯端（Hunyuan-MT）本身支援 36 語言、會自動偵測來源語言，但 ASR 端 `QWEN_LANG` 原本寫死 `"Japanese"`，英文素材會被錯誤的語言提示拖累準確率。
- 查 `qwen_asr` 原始碼確認 `transcribe(..., language=None)` 是官方支援的自動偵測模式。
- 修法：`asr.py` 改成 `QWEN_LANG = os.environ.get("QWEN_LANG", "").strip() or None` —— 預設自動偵測，已知素材語言固定時仍可用環境變數強制指定以提升準確率。

## 內容安全處理原則（全程遵守）

- 對話中與日誌中絕不出現實際轉錄/翻譯出的對白文字，亦不描述露骨畫面內容。
- UI/渲染驗證盡量用內容中性的素材：`ffmpeg testsrc` 測試圖樣影片（`samples/_pattern.mp4`）、通用日文測試句（如「田中先生は技術者です」之類）。
- 若偵錯必須查看含真實內容的截圖/日誌，僅回報技術性結論（例如「字幕成功疊加顯示」），用後即刪除該檔案。
- 本日誌中所有片段名稱、模型輸出範例均為技術驗證用的中性內容。

## 最終狀態

六個階段全部完成並驗證：

- [x] 階段 0：環境與依賴
- [x] 階段 1：音訊擷取（檔案模式）+ VAD
- [x] 階段 2：串流 ASR
- [x] 階段 3：滑動視窗
- [x] 階段 4：LLM 翻譯（行程內 transformers，abliterated 模型）
- [x] 階段 5：字幕 Overlay + 整合（內嵌播放器 + 控制列 + 播放清單 + 快轉）

詳細使用方式、調校旋鈕、架構圖見 `README.md`。
