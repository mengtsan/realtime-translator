@echo off
:: run.bat — 一鍵啟動即時字幕翻譯播放器
:: 模型(ASR + 翻譯)都在行程內由 Python 直接載入，不需要任何外部後端。
::
:: 用法:
::   run.bat                 開啟目前目錄的影片清單（左側點選即播）
::   run.bat "資料夾路徑"     開啟指定資料夾的影片清單
::   run.bat "影片.mp4"       直接播放並翻譯指定影片

call venv\Scripts\activate.bat
python src\main.py %*
