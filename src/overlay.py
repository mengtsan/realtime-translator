"""階段 5（PotPlayer 風格改版）：無邊框深色播放器 + 獨立浮動播放清單視窗。

對外公開介面（main.py 依賴，保持不變）：
    win.player, win.playlist（QListWidget）
    win.set_text(text) / win.start() / win.position_sec() / win.load_video(path)
    win.on_video_selected（callback(path)）/ win.on_seek（callback(sec)）
"""
import os

from PyQt6.QtCore import Qt, QUrl, QRectF
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem
from PyQt6.QtWidgets import (
    QFileDialog,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizeGrip,
    QSlider,
    QVBoxLayout,
    QWidget,
)

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".ts", ".m4v", ".mpg", ".mpeg"}

# ---- PotPlayer 風配色 ----
BG = "#1a1a1a"      # 主背景
PANEL = "#232323"   # 標題列/控制列底色
HOVER = "#3a3a3a"
GOLD = "#e0b030"
FG = "#dcdcdc"
DIM = "#888888"


def _fmt(ms: int) -> str:
    s = max(0, ms) // 1000
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _gold_slider_qss(handle_d=12, groove_h=4):
    r = handle_d // 2
    return f"""
        QSlider::groove:horizontal {{ height:{groove_h}px; background:#3a3a3a; border-radius:{groove_h//2}px; }}
        QSlider::sub-page:horizontal {{ background:{GOLD}; border-radius:{groove_h//2}px; }}
        QSlider::add-page:horizontal {{ background:#3a3a3a; border-radius:{groove_h//2}px; }}
        QSlider::handle:horizontal {{
            width:{handle_d}px; height:{handle_d}px; margin:-{r - groove_h//2}px 0;
            background:{GOLD}; border-radius:{r}px;
        }}
    """


def _icon_btn(text: str, w: int = 34, h: int = 30, danger=False, fontsize=13) -> QPushButton:
    b = QPushButton(text)
    b.setFixedSize(w, h)
    color = "#f0f0f0" if not danger else FG
    b.setStyleSheet(
        f"QPushButton{{background:transparent;color:{color};border:0;font-size:{fontsize}px;}}"
        f"QPushButton:hover{{background:{'#a03030' if danger else HOVER};border-radius:3px;}}"
    )
    return b


class _TitleBar(QWidget):
    """無邊框視窗的自訂標題列：可拖曳移動，提供釘選/最小化/最大化/關閉。"""

    def __init__(self, win: QWidget, title: str, *, pin=True, minbtn=True, maxbtn=True, menu: QMenu = None):
        super().__init__()
        self.win = win
        self._drag_pos = None
        self.setFixedHeight(32)
        self.setStyleSheet(f"background:{PANEL};")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(0)

        if menu is not None:
            cap = _icon_btn("▾", w=28)
            cap.clicked.connect(lambda: menu.exec(cap.mapToGlobal(cap.rect().bottomLeft())))
            lay.addWidget(cap)

        self.lbl = QLabel(title)
        self.lbl.setStyleSheet(f"color:{FG}; padding-left:6px;")
        self.lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.lbl, 1)

        self.btn_pin = None
        if pin:
            self.btn_pin = _icon_btn("📌", fontsize=12)
            self.btn_pin.setCheckable(True)
            self.btn_pin.clicked.connect(self._toggle_pin)
            lay.addWidget(self.btn_pin)
        if minbtn:
            b = _icon_btn("─")
            b.clicked.connect(self.win.showMinimized)
            lay.addWidget(b)
        self._maxbtn = None
        if maxbtn:
            self._maxbtn = _icon_btn("☐")
            self._maxbtn.clicked.connect(self._toggle_max)
            lay.addWidget(self._maxbtn)
        bclose = _icon_btn("✕", danger=True)
        bclose.clicked.connect(self.win.close)
        lay.addWidget(bclose)

    def set_title(self, text: str):
        self.lbl.setText(text)

    def _toggle_pin(self):
        flags = self.win.windowFlags()
        if self.btn_pin.isChecked():
            self.win.setWindowFlags(flags | Qt.WindowType.WindowStaysOnTopHint)
        else:
            self.win.setWindowFlags(flags & ~Qt.WindowType.WindowStaysOnTopHint)
        self.win.show()

    def _toggle_max(self):
        if self.win.isMaximized():
            self.win.showNormal()
        else:
            self.win.showMaximized()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = e.globalPosition().toPoint() - self.win.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag_pos is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.win.move(e.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, e):
        self._drag_pos = None

    def mouseDoubleClickEvent(self, e):
        if self._maxbtn is not None:
            self._toggle_max()


class _VideoView(QGraphicsView):
    """承載影片與字幕的 graphics view。"""

    def __init__(self):
        super().__init__()
        self.setStyleSheet("background: black; border: 0;")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)

        self.video_item = QGraphicsVideoItem()
        self.video_item.setZValue(0)
        self.scene.addItem(self.video_item)

        self.subtitle = QGraphicsTextItem()
        self.subtitle.setZValue(10)
        self.subtitle.setDefaultTextColor(QColor("white"))
        self.subtitle.setFont(QFont("Microsoft JhengHei", 24, QFont.Weight.Bold))
        self.scene.addItem(self.subtitle)

    def layout_scene(self):
        vw, vh = self.width(), self.height()
        self.video_item.setSize(QRectF(0, 0, vw, vh).size())
        self.scene.setSceneRect(0, 0, vw, vh)
        self.setSceneRect(0, 0, vw, vh)
        self.reposition_subtitle()

    def set_text(self, text: str):
        if text:
            html = (f'<div style="background-color: rgba(0,0,0,170); '
                    f'padding: 6px 14px;">{text}</div>')
            self.subtitle.setHtml(html)
        else:
            self.subtitle.setPlainText("")
        self.subtitle.setTextWidth(self.width() * 0.9)
        self.reposition_subtitle()

    def reposition_subtitle(self):
        rect = self.subtitle.boundingRect()
        x = (self.width() - rect.width()) / 2
        y = self.height() - rect.height() - 30
        self.subtitle.setPos(x, y)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_scene()


class PlaylistWindow(QWidget):
    """獨立浮動播放清單視窗（仿 PotPlayer Playlist 面板）。"""

    def __init__(self, start_dir: str = "."):
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.resize(360, 560)
        self.setStyleSheet(f"background:{BG};")
        self.setMinimumSize(260, 200)

        self.on_select = None  # main.py 透過 PlayerWindow 轉接

        self.title_bar = _TitleBar(self, "Playlist", minbtn=False)

        self.btn_folder = _icon_btn("📂", w=30, h=26)
        self.btn_folder.setToolTip("開啟資料夾")
        self.btn_folder.clicked.connect(self._choose_folder)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋…")
        self.search.setStyleSheet(
            f"QLineEdit{{background:{PANEL};color:{FG};border:1px solid #333;"
            f"border-radius:3px;padding:3px 6px;}}"
        )
        self.search.textChanged.connect(self._filter)

        header = QHBoxLayout()
        header.setContentsMargins(8, 6, 8, 6)
        header.addWidget(self.btn_folder)
        header.addWidget(self.search, 1)

        self.list = QListWidget()
        self.list.setStyleSheet(
            f"QListWidget{{background:{PANEL};color:{FG};border:0;}}"
            f"QListWidget::item{{padding:7px 10px;}}"
            f"QListWidget::item:selected{{background:#4a3a10;color:{GOLD};}}"
            f"QListWidget::item:hover{{background:{HOVER};}}"
        )
        self.list.itemClicked.connect(self._on_item)

        self.btn_add = QPushButton("ADD")
        self.btn_del = QPushButton("DEL")
        self.btn_sort = QPushButton("SORT")
        for b in (self.btn_add, self.btn_del, self.btn_sort):
            b.setStyleSheet(
                f"QPushButton{{background:{PANEL};color:{FG};border:1px solid #333;"
                f"border-radius:3px;padding:4px 10px;}}"
                f"QPushButton:hover{{background:{HOVER};}}"
            )
        self.btn_add.clicked.connect(self._add_files)
        self.btn_del.clicked.connect(self._delete_selected)
        self.btn_sort.clicked.connect(self._sort_list)

        footer = QHBoxLayout()
        footer.setContentsMargins(8, 6, 8, 6)
        footer.addWidget(self.btn_add)
        footer.addWidget(self.btn_del)
        footer.addWidget(self.btn_sort)
        footer.addStretch(1)
        grip = QSizeGrip(self)
        footer.addWidget(grip)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.title_bar)
        root.addLayout(header)
        root.addWidget(self.list, 1)
        root.addLayout(footer)

        self.populate_folder(start_dir)

    # ---- 清單內容 ----
    def populate_folder(self, folder: str):
        self.list.clear()
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return
        for name in names:
            if os.path.splitext(name)[1].lower() in VIDEO_EXTS:
                item = QListWidgetItem(f"▶  {name}")
                item.setData(Qt.ItemDataRole.UserRole, os.path.abspath(os.path.join(folder, name)))
                self.list.addItem(item)

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "選擇影片資料夾")
        if folder:
            self.populate_folder(folder)

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "加入影片", filter="影片檔 (*.mp4 *.mkv *.avi *.mov *.wmv *.flv *.webm *.ts *.m4v *.mpg *.mpeg)")
        for p in paths:
            item = QListWidgetItem(f"▶  {os.path.basename(p)}")
            item.setData(Qt.ItemDataRole.UserRole, os.path.abspath(p))
            self.list.addItem(item)

    def _delete_selected(self):
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def _sort_list(self):
        items = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            items.append((it.text(), it.data(Qt.ItemDataRole.UserRole)))
        items.sort(key=lambda t: t[0])
        self.list.clear()
        for text, path in items:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.list.addItem(item)

    def _filter(self, text: str):
        text = text.lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(text not in it.text().lower())

    def _on_item(self, item):
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and self.on_select:
            self.on_select(path)


class PlayerWindow(QWidget):
    def __init__(self, start_dir: str = "."):
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.resize(980, 620)
        self.setMinimumSize(480, 320)
        self.setStyleSheet(f"background:{BG};")

        # 由 main.py 設定：使用者在清單點選影片時呼叫，參數為影片完整路徑
        self.on_video_selected = None
        # 由 main.py 設定：使用者拉動進度條定位時呼叫，參數為目標秒數
        self.on_seek = None

        # ---- 獨立播放清單視窗 ----
        self.playlist_win = PlaylistWindow(start_dir)
        self.playlist_win.on_select = self._emit_select
        self.playlist = self.playlist_win.list  # 對外相容屬性（main.py 用到 win.playlist.count()）

        menu = QMenu()
        act_folder = menu.addAction("📂 開啟資料夾…")
        act_folder.triggered.connect(self.playlist_win._choose_folder)
        menu.addSeparator()
        act_toggle = menu.addAction("📋 顯示/隱藏播放清單")
        act_toggle.triggered.connect(self._toggle_playlist)

        self.title_bar = _TitleBar(self, "即時字幕翻譯播放器", menu=menu)

        self.view = _VideoView()

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.view.video_item)
        self.view.video_item.nativeSizeChanged.connect(lambda *_: self.view.layout_scene())

        # ---- 大字體時間 + 金色拖曳進度條 ----
        self.lbl_cur = QLabel("00:00")
        self.lbl_cur.setStyleSheet(f"color:{FG}; font-size:20px; font-weight:bold;")
        self.lbl_dur = QLabel("/ 00:00")
        self.lbl_dur.setStyleSheet(f"color:{DIM}; font-size:13px;")

        time_row = QHBoxLayout()
        time_row.setContentsMargins(12, 4, 12, 0)
        time_row.addWidget(self.lbl_cur)
        time_row.addWidget(self.lbl_dur)
        time_row.addStretch(1)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setStyleSheet(_gold_slider_qss(handle_d=12, groove_h=4))
        self.slider.sliderMoved.connect(self._seek)

        seek_row = QHBoxLayout()
        seek_row.setContentsMargins(12, 2, 12, 2)
        seek_row.addWidget(self.slider)

        # ---- 控制按鈕列 ----
        self.btn_play = _icon_btn("▶", w=34, h=30, fontsize=14)
        self.btn_play.clicked.connect(self.toggle_play)
        btn_stop = _icon_btn("⏹", fontsize=13)
        btn_stop.clicked.connect(self.stop)
        btn_prev = _icon_btn("⏮", fontsize=13)
        btn_prev.clicked.connect(lambda: self._play_relative(-1))
        btn_next = _icon_btn("⏭", fontsize=13)
        btn_next.clicked.connect(lambda: self._play_relative(1))
        btn_open = _icon_btn("⏏", fontsize=13)
        btn_open.setToolTip("開啟資料夾")
        btn_open.clicked.connect(self.playlist_win._choose_folder)

        self.lbl_time = QLabel("00:00:00 / 00:00:00")
        self.lbl_time.setStyleSheet(f"color:{DIM};")

        vol_icon = QLabel("🔊")
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setFixedWidth(90)
        self.vol.setRange(0, 100)
        self.vol.setValue(80)
        self.vol.setStyleSheet(_gold_slider_qss(handle_d=10, groove_h=4))
        self.audio.setVolume(0.8)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))

        btn_gear = _icon_btn("⚙", fontsize=14)
        btn_gear.setToolTip("設定（尚未實作）")
        btn_list = _icon_btn("☰", fontsize=14)
        btn_list.setToolTip("顯示/隱藏播放清單")
        btn_list.clicked.connect(self._toggle_playlist)

        ctrl_row = QHBoxLayout()
        ctrl_row.setContentsMargins(8, 2, 8, 8)
        ctrl_row.addWidget(self.btn_play)
        ctrl_row.addWidget(btn_stop)
        ctrl_row.addWidget(btn_prev)
        ctrl_row.addWidget(btn_next)
        ctrl_row.addWidget(btn_open)
        ctrl_row.addSpacing(10)
        ctrl_row.addWidget(self.lbl_time)
        ctrl_row.addStretch(1)
        ctrl_row.addWidget(vol_icon)
        ctrl_row.addWidget(self.vol)
        ctrl_row.addSpacing(8)
        ctrl_row.addWidget(btn_gear)
        ctrl_row.addWidget(btn_list)
        grip = QSizeGrip(self)
        ctrl_row.addWidget(grip)

        bottom = QVBoxLayout()
        bottom.setContentsMargins(0, 6, 0, 0)
        bottom.setSpacing(2)
        bottom.addLayout(time_row)
        bottom.addLayout(seek_row)
        bottom.addLayout(ctrl_row)
        bottom_w = QWidget()
        bottom_w.setStyleSheet(f"background:{PANEL};")
        bottom_w.setLayout(bottom)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.title_bar)
        root.addWidget(self.view, 1)
        root.addWidget(bottom_w)

        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(self._on_dur)
        self.player.playbackStateChanged.connect(self._on_state)

    def showEvent(self, event):
        super().showEvent(event)
        # 首次顯示時，把播放清單視窗緊靠在主視窗右側（仿截圖中的併排佈局）
        if not self.playlist_win.isVisible():
            geo = self.frameGeometry()
            self.playlist_win.move(geo.right() + 4, geo.top())
            self.playlist_win.show()

    def closeEvent(self, event):
        self.playlist_win.close()
        super().closeEvent(event)

    # ---- 播放清單轉接 ----
    def _emit_select(self, path: str):
        self.title_bar.set_title(os.path.basename(path))
        if self.on_video_selected:
            self.on_video_selected(path)

    def _toggle_playlist(self):
        self.playlist_win.setVisible(not self.playlist_win.isVisible())
        if self.playlist_win.isVisible():
            self.playlist_win.raise_()

    def _play_relative(self, delta: int):
        lst = self.playlist
        row = lst.currentRow()
        new = row + delta
        if 0 <= new < lst.count():
            lst.setCurrentRow(new)
            item = lst.item(new)
            if item:
                self._emit_select(item.data(Qt.ItemDataRole.UserRole))

    def populate_folder(self, folder: str):
        self.playlist_win.populate_folder(folder)

    def load_video(self, path: str):
        """切換到指定影片（不自動播放，由 main 控制 start()）。"""
        self.player.setSource(QUrl.fromLocalFile(path))
        self.set_text("")

    # ---- 對外介面（main.py 用）----
    def start(self):
        self.player.play()

    def position_sec(self) -> float:
        return self.player.position() / 1000.0

    def set_text(self, text: str):
        self.view.set_text(text)

    # ---- 控制列行為 ----
    def toggle_play(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def stop(self):
        self.player.pause()
        self.player.setPosition(0)

    def _seek(self, ms: int):
        self.player.setPosition(ms)
        if self.on_seek:
            self.on_seek(ms / 1000.0)

    def _on_state(self, st):
        playing = st == QMediaPlayer.PlaybackState.PlayingState
        self.btn_play.setText("⏸" if playing else "▶")

    def _on_pos(self, ms):
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self.lbl_cur.setText(_fmt(ms))
        self.lbl_time.setText(f"{_fmt(ms)} / {_fmt(self.player.duration())}")

    def _on_dur(self, ms):
        self.slider.setRange(0, ms)
        self.lbl_dur.setText(f"/ {_fmt(ms)}")
        self.lbl_time.setText(f"{_fmt(self.player.position())} / {_fmt(ms)}")
