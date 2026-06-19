"""階段 5 內容安全驗證：用測試圖樣影片驗證 PotPlayer 風格主視窗 + 浮動播放清單（不碰實際內容、不載模型）。"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from overlay import PlayerWindow

SAMPLES_DIR = os.path.abspath("samples/_ui_test")
VIDEO = os.path.join(SAMPLES_DIR, "_pattern.mp4")
OUT_MAIN = "samples/_overlay_check_main.png"
OUT_LIST = "samples/_overlay_check_list.png"


def main():
    app = QApplication(sys.argv[:1])
    win = PlayerWindow(SAMPLES_DIR)
    win.show()
    win.load_video(VIDEO)
    win.start()

    QTimer.singleShot(1500, lambda: win.set_text("測試字幕：確認疊加 + 控制列正常。"))

    def grab():
        win.grab().save(OUT_MAIN)
        win.playlist_win.grab().save(OUT_LIST)
        print(f"已存檔 {OUT_MAIN} ({win.width()}x{win.height()})  {OUT_LIST} ({win.playlist_win.width()}x{win.playlist_win.height()})")
        app.quit()

    QTimer.singleShot(2500, grab)
    app.exec()


if __name__ == "__main__":
    main()
