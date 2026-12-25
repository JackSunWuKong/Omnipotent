"""
图形用户界面（基于 PyQt5 + PyQtWebEngine）
彻底解决 macOS / Windows 中文输入法（IME）上屏与焦点事件传递：
1. 重写 inputMethodEvent 与 inputMethodQuery，精准接收原生输入法的预编辑文本与最终上屏提交
2. 增加资源大小列与底部实时统计信息
3. 极速内置播放窗口
"""

import os
import sys
import re
import csv
import json
import subprocess
import threading
from urllib.parse import urlparse

# 确保在导入 QApplication 之前完全释放原生输入法通道
if "QT_IM_MODULE" in os.environ:
    del os.environ["QT_IM_MODULE"]

# 确保 macOS / Unix 底层网络库与 SSL 证书链正确挂载，解决 HTTPS 证书验证失败导致的原生播放器报错
try:
    import certifi
    os.environ["SSL_CERT_FILE"] = certifi.where()
    os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
except Exception:
    pass

from PyQt5.QtCore import Qt, pyqtSignal, QObject, QUrl, QVariant, QByteArray, QTimer, QCoreApplication

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QCheckBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QFileDialog, QTextEdit, QPlainTextEdit,
    QProgressBar, QSplitter, QGroupBox, QFrame, QSizePolicy, QMessageBox, QDialog,
    QTabWidget, QSlider, QStyle, QStyleOptionSlider, QScrollArea, QStackedWidget, QComboBox,
    QListWidget, QListWidgetItem, QTextBrowser
)

from PyQt5.QtWebEngineWidgets import QWebEngineView

from PyQt5.QtGui import QInputMethodEvent, QPixmap, QIcon, QFont, QDesktopServices, QWindow

from PyQt5.QtMultimedia import QMediaPlayer, QMediaContent
from PyQt5.QtMultimediaWidgets import QVideoWidget

from sniffer_engine import SnifferEngine
from scan_delta import ScanHistory, category_hint, clean_results, similar_titles
from page_batch_ui import open_batch
from downloader import Downloader, format_speed, format_eta
from resource_searcher import ResourceSearcher
from player_server import get_proxy_stream_url
from stream_vision_analyzer import stream_vision_analyzer
from monkey_runtime import monkey_runtime
from play_engine import play_media_direct
from http_client import fetch_with_retry
from i18n import tr, get_i18n


def format_size_str(size_bytes: int, is_stream=False):
    """格式化资源大小展示"""
    if size_bytes and size_bytes > 0:
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        elif size_bytes < 1024 * 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.2f} MB"
        else:
            return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"
    elif is_stream:
        return tr("size_hd_stream")
    return tr("size_unknown")


def open_media_with_system(media_source: str):
    """跨平台调用系统播放器打开本地已下载好的视频"""
    try:
        if sys.platform == "win32":
            os.startfile(media_source)
        elif sys.platform == "darwin":
            subprocess.run(["open", media_source])
        else:
            subprocess.run(["xdg-open", media_source])
        return True
    except Exception:
        return False


class ChineseFriendlyLineEdit(QFrame):
    """
    真正原生输入法适配单行输入框（圆角无边无缝集成样式）：
    - macOS 下通过 QWindow.fromWinId + createWindowContainer 嵌入无原生边框的 AppKit NSTextField，
      直连系统 NSTextView / IMK，支持 Cmd+C/V/X/A/Z 快捷键及搜狗/原生拼音选词后回车安全提交。
    - Windows/Linux 或缺少 PyObjC 时自动回退为标准 QLineEdit。
    """
    returnPressed = pyqtSignal()
    textChanged = pyqtSignal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setObjectName("InputCard")
        self.setFixedHeight(36)
        self.setStyleSheet("""
            QFrame#InputCard {
                background-color: #ffffff;
                border: 1.5px solid #cbd5e1;
                border-radius: 8px;
            }
            QFrame#InputCard:hover {
                border: 1.5px solid #94a3b8;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 6)
        layout.setSpacing(0)
        self._layout = layout

        self._native_tf = None
        self._delegate = None
        self._container = None
        self._line_edit = None

        if sys.platform == "darwin":
            try:
                import objc
                from AppKit import (
                    NSTextField, NSMakeRect, NSColor, NSFont,
                    NSFocusRingTypeNone, NSApplication, NSEventModifierFlagCommand,
                    NSEventModifierFlagShift
                )
                from Foundation import NSObject

                owner = self

                if "_OmniNativeTextField" not in globals():
                    class _OmniNativeTextField(NSTextField):
                        def performKeyEquivalent_(self, event):
                            flags = event.modifierFlags()
                            if flags & NSEventModifierFlagCommand:
                                chars = (event.charactersIgnoringModifiers() or "").lower()
                                action_map = {
                                    "a": "selectAll:",
                                    "c": "copy:",
                                    "v": "paste:",
                                    "x": "cut:",
                                }
                                if chars == "z":
                                    action = "redo:" if (flags & NSEventModifierFlagShift) else "undo:"
                                    if NSApplication.sharedApplication().sendAction_to_from_(action, None, self):
                                        return True
                                elif chars in action_map:
                                    if NSApplication.sharedApplication().sendAction_to_from_(action_map[chars], None, self):
                                        return True
                            return objc.super(_OmniNativeTextField, self).performKeyEquivalent_(event)

                    globals()["_OmniNativeTextField"] = _OmniNativeTextField

                if "_OmniTextFieldDelegate" not in globals():
                    class _OmniTextFieldDelegate(NSObject):
                        def initWithOwner_(self, py_owner):
                            self = objc.super(_OmniTextFieldDelegate, self).init()
                            if self is not None:
                                self._owner = py_owner
                            return self

                        def controlTextDidChange_(self, notification):
                            if hasattr(self, "_owner") and self._owner is not None:
                                self._owner.textChanged.emit(self._owner.text())

                        def control_textView_doCommandBySelector_(self, control, text_view, selector):
                            sel = str(selector)
                            if sel == "insertNewline:":
                                if hasattr(self, "_owner") and self._owner is not None:
                                    self._owner.returnPressed.emit()
                                return True
                            if sel == "insertTab:":
                                if hasattr(self, "_owner") and self._owner is not None:
                                    self._owner.focusNextChild()
                                return True
                            return False

                    globals()["_OmniTextFieldDelegate"] = _OmniTextFieldDelegate

                tf_cls = globals()["_OmniNativeTextField"]
                del_cls = globals()["_OmniTextFieldDelegate"]

                tf = tf_cls.alloc().initWithFrame_(NSMakeRect(0, 0, 400, 24))
                tf.setBezeled_(False)
                tf.setBordered_(False)
                tf.setFocusRingType_(NSFocusRingTypeNone)
                tf.setEditable_(True)
                tf.setSelectable_(True)
                tf.setDrawsBackground_(True)
                tf.setBackgroundColor_(NSColor.whiteColor())
                tf.setTextColor_(NSColor.colorWithRed_green_blue_alpha_(0.06, 0.09, 0.16, 1.0))
                tf.setFont_(NSFont.systemFontOfSize_(13.5))
                if tf.cell() is not None:
                    tf.cell().setUsesSingleLineMode_(True)
                    tf.cell().setScrollable_(True)
                    tf.cell().setWraps_(False)

                delegate = del_cls.alloc().initWithOwner_(owner)
                tf.setDelegate_(delegate)

                win = QWindow.fromWinId(objc.pyobjc_id(tf))
                container = QWidget.createWindowContainer(win, self)
                container.setFocusPolicy(Qt.StrongFocus)
                layout.addWidget(container)

                self._native_tf = tf
                self._delegate = delegate
                self._container = container
                return
            except Exception:
                pass

        layout.setContentsMargins(6, 2, 6, 2)
        le = QLineEdit(self)
        le.setAttribute(Qt.WA_InputMethodEnabled, True)
        le.setFocusPolicy(Qt.StrongFocus)
        le.setStyleSheet("""
            QLineEdit {
                background-color: transparent;
                color: #0f172a;
                border: none;
                padding: 2px 4px;
                font-size: 13.5px;
            }
        """)
        le.returnPressed.connect(self.returnPressed.emit)
        le.textChanged.connect(self.textChanged.emit)
        layout.addWidget(le)
        self._line_edit = le

    def setFixedHeight(self, h: int):
        super().setFixedHeight(h)
        if hasattr(self, "_layout") and self._native_tf is not None:
            pad_v = max(4, (h - 22) // 2)
            self._layout.setContentsMargins(12, pad_v, 12, max(4, pad_v - 1))

    def setPlaceholderText(self, text: str):
        if self._native_tf is not None:
            self._native_tf.setPlaceholderString_(str(text) if text else "")
        elif self._line_edit is not None:
            self._line_edit.setPlaceholderText(str(text) if text else "")

    def setEnabled(self, enabled: bool):
        super().setEnabled(enabled)
        if self._native_tf is not None:
            self._native_tf.setEnabled_(bool(enabled))
        elif self._line_edit is not None:
            self._line_edit.setEnabled(bool(enabled))

    def setFocus(self, reason=Qt.OtherFocusReason):
        if self._native_tf is not None and self._native_tf.window() is not None:
            self._native_tf.window().makeFirstResponder_(self._native_tf)
        elif self._line_edit is not None:
            self._line_edit.setFocus(reason)
        else:
            super().setFocus(reason)

    def text(self) -> str:
        if self._native_tf is not None:
            return str(self._native_tf.stringValue() or "").replace("\r\n", "").replace("\n", "").replace("\r", "").strip()
        return self._line_edit.text().strip()

    def setText(self, text: str):
        val = str(text) if text else ""
        if self._native_tf is not None:
            self._native_tf.setStringValue_(val)
        elif self._line_edit is not None:
            self._line_edit.setText(val)


class ClickableSlider(QSlider):
    """
    智能进度条：
    1. 点击任意位置瞬移跳转（解决原生 QSlider 点击只移动一个 step 的痛点）
    2. 拖拽防反弹锁：拖动过程中阻止 QMediaPlayer 的 positionChanged 事件反弹篡改进度条
    3. 松开瞬间向底核精准 Seek 提交
    """
    def __init__(self, orientation=Qt.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.is_dragging = False

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.is_dragging = True
            val = self.pixel_pos_to_val(ev.pos().x())
            self.setValue(val)
            ev.accept()
            # 触发实时跳转尝试
            self.sliderMoved.emit(val)
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self.is_dragging:
            val = self.pixel_pos_to_val(ev.pos().x())
            self.setValue(val)
            ev.accept()
            self.sliderMoved.emit(val)
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.is_dragging = False
            val = self.pixel_pos_to_val(ev.pos().x())
            self.setValue(val)
            self.sliderReleased.emit()
            ev.accept()
        super().mouseReleaseEvent(ev)

    def pixel_pos_to_val(self, x):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        width = groove.width() - handle.width()
        if width <= 0:
            return self.minimum()
        offset = x - groove.x() - handle.width() // 2
        offset = max(0, min(offset, width))
        ratio = offset / width
        return int(self.minimum() + ratio * (self.maximum() - self.minimum()))


class EmbeddedPlayerDialog(QDialog):
    """
    原生硬件加速视频播放弹窗（真正集成在软件内部的极速秒播窗口）
    异步启动本地流媒体代理 + M3U8 真实画质/片头分析 + Esc/关闭安全停播。
    """
    proxy_ready_signal = pyqtSignal(str)
    vision_ready_signal = pyqtSignal(int, str, int)  # intro_sec, real_res, quality_score

    def __init__(self, video_url: str, title: str = "正在播放", referer: str = "", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.video_url = video_url
        self.referer = referer
        self.title_text = title
        self.play_url = video_url
        self._closed = False
        self._smart_intro_sec = 90
        self._vision_summary = ""
        self.setWindowTitle(tr("player_title", title=title))
        self.resize(1020, 640)
        self.setStyleSheet("background-color: #0d1117; color: #ffffff;")
        self.setFocusPolicy(Qt.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 1. 顶部状态与工具栏
        top_bar = QWidget()
        top_bar.setStyleSheet("background-color: #161b22; border-bottom: 1px solid #30363d;")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(14, 8, 14, 8)

        title_lbl = QLabel(f"🎬 {title}")
        title_lbl.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 14px;")
        top_layout.addWidget(title_lbl)

        self.status_lbl = QLabel(tr("player_status_loading"))
        self.status_lbl.setStyleSheet("color: #00C853; font-size: 12px; margin-left: 12px;")
        top_layout.addWidget(self.status_lbl)

        top_layout.addStretch()

        self.btn_skip_intro = QPushButton("⚡ 秒跳片头")
        self.btn_skip_intro.setFocusPolicy(Qt.NoFocus)
        self.btn_skip_intro.setToolTip("AI 智能分析切片断点，秒级跳过片头曲与广告")
        self.btn_skip_intro.setStyleSheet("""
            QPushButton {
                background-color: #0288D1;
                color: #ffffff;
                font-weight: bold;
                padding: 5px 10px;
                border-radius: 4px;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #0277bd; }
        """)
        self.btn_skip_intro.clicked.connect(self.skip_intro_smart)
        top_layout.addWidget(self.btn_skip_intro)

        self.btn_sys = QPushButton(tr("player_btn_sys"))
        self.btn_sys.setFocusPolicy(Qt.NoFocus)
        self.btn_sys.setStyleSheet("""
            QPushButton {
                background-color: #238636;
                color: #ffffff;
                font-weight: bold;
                padding: 5px 12px;
                border-radius: 4px;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #2ea043; }
        """)
        self.btn_sys.clicked.connect(self.play_with_system_direct)
        top_layout.addWidget(self.btn_sys)

        self.btn_copy = QPushButton(tr("player_btn_copy"))
        self.btn_copy.setFocusPolicy(Qt.NoFocus)
        self.btn_copy.setStyleSheet("""
            QPushButton {
                background-color: #21262d;
                color: #c9d1d9;
                padding: 5px 10px;
                border: 1px solid #30363d;
                border-radius: 4px;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #30363d; }
        """)
        self.btn_copy.clicked.connect(self.copy_url)
        top_layout.addWidget(self.btn_copy)

        layout.addWidget(top_bar)

        # 2. 原生硬件视频播放视口
        self.video_widget = QVideoWidget()
        self.video_widget.setStyleSheet("background-color: #000000;")
        layout.addWidget(self.video_widget, 1)

        # 3. 底部播放控制面板
        control_bar = QWidget()
        control_bar.setStyleSheet("background-color: #161b22; border-top: 1px solid #30363d;")
        ctrl_layout = QHBoxLayout(control_bar)
        ctrl_layout.setContentsMargins(14, 8, 14, 8)
        ctrl_layout.setSpacing(10)

        # 播放/暂停按钮
        self.btn_play = QPushButton("⏸")
        self.btn_play.setFocusPolicy(Qt.NoFocus)
        self.btn_play.setFixedSize(36, 30)
        self.btn_play.setStyleSheet("font-size: 15px; font-weight: bold; background-color: #00C853; color: white; border-radius: 4px;")
        self.btn_play.clicked.connect(self.toggle_play)
        ctrl_layout.addWidget(self.btn_play)

        # 进度时间标签
        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setStyleSheet("color: #8b949e; font-size: 12px; min-width: 95px;")
        ctrl_layout.addWidget(self.time_lbl)

        # 高精度防反弹即点即跳进度滑动条
        self.slider = ClickableSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.setStyleSheet("""
            QSlider::groove:horizontal { height: 6px; background: #30363d; border-radius: 3px; }
            QSlider::sub-page:horizontal { background: #00C853; border-radius: 3px; }
            QSlider::handle:horizontal { background: #ffffff; width: 14px; margin-top: -4px; margin-bottom: -4px; border-radius: 7px; }
        """)
        self.slider.sliderMoved.connect(self.on_slider_moved)
        self.slider.sliderReleased.connect(self.on_slider_released)
        ctrl_layout.addWidget(self.slider, 1)

        # 音量控制
        vol_icon = QLabel("🔊")
        vol_icon.setStyleSheet("font-size: 14px;")
        ctrl_layout.addWidget(vol_icon)

        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(80)
        self.vol_slider.setFixedWidth(80)
        self.vol_slider.setFocusPolicy(Qt.NoFocus)
        self.vol_slider.setStyleSheet("""
            QSlider::groove:horizontal { height: 4px; background: #30363d; border-radius: 2px; }
            QSlider::sub-page:horizontal { background: #58a6ff; border-radius: 2px; }
            QSlider::handle:horizontal { background: #ffffff; width: 10px; margin-top: -3px; margin-bottom: -3px; border-radius: 5px; }
        """)
        self.vol_slider.valueChanged.connect(self.set_volume)
        ctrl_layout.addWidget(self.vol_slider)

        # 全屏切换按钮
        self.btn_fullscreen = QPushButton(tr("player_fullscreen"))
        self.btn_fullscreen.setFocusPolicy(Qt.NoFocus)
        self.btn_fullscreen.setStyleSheet("background-color: #21262d; color: #c9d1d9; padding: 4px 8px; border: 1px solid #30363d; border-radius: 4px;")
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
        ctrl_layout.addWidget(self.btn_fullscreen)

        layout.addWidget(control_bar)

        # 4. 初始化底层 QMediaPlayer
        self.player = QMediaPlayer(None, QMediaPlayer.VideoSurface)
        self.player.setVideoOutput(self.video_widget)
        self.player.setVolume(80)

        self.player.stateChanged.connect(self.on_state_changed)
        self.player.positionChanged.connect(self.on_position_changed)
        self.player.durationChanged.connect(self.on_duration_changed)
        self.player.mediaStatusChanged.connect(self.on_media_status_changed)
        self.player.error.connect(self.on_media_error)

        self.proxy_ready_signal.connect(self._on_proxy_ready)
        self.vision_ready_signal.connect(self._on_vision_ready)

        if os.path.exists(video_url):
            self.play_url = video_url
            self.player.setMedia(QMediaContent(QUrl.fromLocalFile(video_url)))
            self.player.play()
        else:
            threading.Thread(target=self._prepare_stream_async, daemon=True).start()

    def _prepare_stream_async(self):
        """后台异步解析流媒体代理与 M3U8 画质/片头特征，避免阻塞 UI 线程"""
        try:
            resolved_url = get_proxy_stream_url(self.video_url, referer=self.referer)
        except Exception:
            resolved_url = self.video_url
        if not self._closed:
            self.proxy_ready_signal.emit(resolved_url)

        # 同步用 stream_vision_analyzer 探测真实分辨率与片头时长
        if ".m3u8" in self.video_url.lower():
            try:
                r = fetch_with_retry(self.video_url, headers={"Referer": self.referer or self.video_url}, timeout=4.0, retries=0)
                if r and r.status_code == 200 and "#EXTM3U" in r.text[:200]:
                    report = stream_vision_analyzer.analyze_m3u8_manifest(r.text, self.title_text)
                    if not self._closed:
                        self.vision_ready_signal.emit(report.intro_offset_sec, report.real_resolution, report.real_quality_score)
            except Exception:
                pass

    def _on_proxy_ready(self, resolved_url: str):
        if self._closed:
            return
        self.play_url = resolved_url
        self.player.setMedia(QMediaContent(QUrl(resolved_url)))
        self.player.play()

    def _on_vision_ready(self, intro_sec: int, real_res: str, quality_score: int):
        if self._closed:
            return
        if intro_sec > 0:
            self._smart_intro_sec = intro_sec
        self._vision_summary = f" | 实测画质: {real_res} ({quality_score}分) | 预估片头: {self._smart_intro_sec}s"
        self.btn_skip_intro.setToolTip(f"AI 检测到约 {self._smart_intro_sec}s 片头断点，点击直达正片")
        if tr("player_status_playing") in self.status_lbl.text():
            self.status_lbl.setText(tr("player_status_playing") + self._vision_summary)

    def keyPressEvent(self, event):
        """
        全功能键盘快捷键响应：
        - 空格键：暂停 / 播放
        - 方向左键 / 右键：快退 5 秒 / 快进 5 秒 (Shift/Cmd+方向键快进退 30 秒)
        - 方向上键 / 下键：音量增加 / 减小
        - F 键：全屏 / 退出全屏
        - Esc 键：全屏时退出全屏
        """
        key = event.key()
        modifiers = event.modifiers()

        if key == Qt.Key_Space:
            self.toggle_play()
            event.accept()
            return
        elif key == Qt.Key_Left:
            step = 30000 if (modifiers & (Qt.ShiftModifier | Qt.ControlModifier | Qt.MetaModifier)) else 5000
            new_pos = max(0, self.player.position() - step)
            self.set_position(new_pos)
            self.status_lbl.setText(f"⏪ 快退 {step // 1000}s")
            self.status_lbl.setStyleSheet("color: #58a6ff; font-size: 12px; margin-left: 12px;")
            event.accept()
            return
        elif key == Qt.Key_Right:
            step = 30000 if (modifiers & (Qt.ShiftModifier | Qt.ControlModifier | Qt.MetaModifier)) else 5000
            new_pos = min(self.player.duration(), self.player.position() + step)
            self.set_position(new_pos)
            self.status_lbl.setText(f"⏩ 快进 {step // 1000}s")
            self.status_lbl.setStyleSheet("color: #58a6ff; font-size: 12px; margin-left: 12px;")
            event.accept()
            return
        elif key == Qt.Key_Up:
            cur_vol = self.player.volume()
            new_vol = min(100, cur_vol + 5)
            self.vol_slider.setValue(new_vol)
            self.status_lbl.setText(f"🔊 音量: {new_vol}%")
            self.status_lbl.setStyleSheet("color: #58a6ff; font-size: 12px; margin-left: 12px;")
            event.accept()
            return
        elif key == Qt.Key_Down:
            cur_vol = self.player.volume()
            new_vol = max(0, cur_vol - 5)
            self.vol_slider.setValue(new_vol)
            self.status_lbl.setText(f"🔉 音量: {new_vol}%")
            self.status_lbl.setStyleSheet("color: #58a6ff; font-size: 12px; margin-left: 12px;")
            event.accept()
            return
        elif key == Qt.Key_F:
            self.toggle_fullscreen()
            event.accept()
            return
        elif key == Qt.Key_Escape:
            if self.isFullScreen():
                self.toggle_fullscreen()
                event.accept()
                return

        super().keyPressEvent(event)

    def play_with_system_direct(self):
        if not play_media_direct(self.play_url, title=self.title_text):
            open_media_with_system(self.play_url)

    def toggle_play(self):
        if self.player.state() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def on_state_changed(self, state):
        if state == QMediaPlayer.PlayingState:
            self.btn_play.setText("⏸")
        else:
            self.btn_play.setText("▶")

    def on_position_changed(self, position):
        # 如果用户正在鼠标拖拽滑动条或点击中，严格禁止底层反弹篡改进度条滑块位置
        if not self.slider.is_dragging and not self.slider.isSliderDown():
            self.slider.setValue(position)
        self.update_time_label(position, self.player.duration())

    def on_duration_changed(self, duration):
        self.slider.setRange(0, duration)
        self.update_time_label(self.player.position(), duration)

    def on_slider_moved(self, position):
        self.update_time_label(position, self.player.duration())

    def on_slider_released(self):
        target_pos = self.slider.value()
        self.set_position(target_pos)

    def set_position(self, position):
        self.player.setPosition(position)
        self.slider.setValue(position)
        self.update_time_label(position, self.player.duration())

    def set_volume(self, value):
        self.player.setVolume(value)

    def update_time_label(self, pos_ms, dur_ms):
        pos_sec = max(0, pos_ms // 1000)
        dur_sec = max(0, dur_ms // 1000)
        pos_str = f"{pos_sec // 60:02d}:{pos_sec % 60:02d}"
        dur_str = f"{dur_sec // 60:02d}:{dur_sec % 60:02d}"
        if dur_sec >= 3600:
            pos_str = f"{pos_sec // 3600:02d}:{(pos_sec % 3600) // 60:02d}:{pos_sec % 60:02d}"
            dur_str = f"{dur_sec // 3600:02d}:{(dur_sec % 3600) // 60:02d}:{dur_sec % 60:02d}"
        self.time_lbl.setText(f"{pos_str} / {dur_str}")

    def on_media_status_changed(self, status):
        if status in [QMediaPlayer.BufferedMedia, QMediaPlayer.BufferingMedia]:
            self.status_lbl.setText(tr("player_status_playing") + self._vision_summary)
            self.status_lbl.setStyleSheet("color: #00C853; font-size: 12px; margin-left: 12px;")
        elif status == QMediaPlayer.LoadingMedia:
            self.status_lbl.setText(tr("player_status_loading"))
            self.status_lbl.setStyleSheet("color: #58a6ff; font-size: 12px; margin-left: 12px;")
        elif status == QMediaPlayer.EndOfMedia:
            self.btn_play.setText("▶")

    def on_media_error(self, error):
        err_msg = self.player.errorString() or "Failed to load media"
        if hasattr(self, "play_url") and "127.0.0.1" in self.play_url and not getattr(self, "_tried_direct_fallback", False):
            self._tried_direct_fallback = True
            self.status_lbl.setText("⚡ 正在切换直连极速通道重试...")
            self.status_lbl.setStyleSheet("color: #0288D1; font-size: 12px; margin-left: 12px;")
            self.play_url = self.video_url
            self.player.setMedia(QMediaContent(QUrl(self.video_url)))
            self.player.play()
            return

        if sys.platform == "darwin" and self.video_url.lower().split("?")[0].endswith((".flv", ".f4v", ".mkv", ".webm", ".avi")):
            self.status_lbl.setText("⚠ macOS 原生内核不支持该封装格式，点击右上角【外部播放器/ffplay】可直接播放")
        else:
            self.status_lbl.setText(f"⚠ 原生解码提示: {err_msg} (可点击右上角调用外部播放器播放)")
        self.status_lbl.setStyleSheet("color: #f85149; font-size: 12px; margin-left: 12px;")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.btn_fullscreen.setText(tr("player_fullscreen"))
        else:
            self.showFullScreen()
            self.btn_fullscreen.setText(tr("player_exit_fullscreen"))

    def skip_intro_smart(self):
        """AI 智能秒跳片头曲与片前广告（基于 stream_vision_analyzer 实测切片断点）"""
        current_pos = self.player.position()
        intro_ms = max(30000, self._smart_intro_sec * 1000)
        target_pos = max(current_pos + intro_ms, intro_ms)
        self.set_position(target_pos)
        self.status_lbl.setText(f"⚡ 已跳过约 {self._smart_intro_sec}s 片头，直达正片！")
        self.status_lbl.setStyleSheet("color: #00C853; font-size: 12px; margin-left: 12px;")

    def copy_url(self):
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(self.video_url)
            QMessageBox.information(self, tr("msg_tip"), tr("stream_link_copied"))

    def _stop_playback(self):
        self._closed = True
        try:
            self.player.stop()
            self.player.setMedia(QMediaContent())
        except Exception:
            pass

    def done(self, result):
        self._stop_playback()
        super().done(result)

    def closeEvent(self, event):
        self._stop_playback()
        event.accept()


class ResourcePreviewDialog(QDialog):
    """
    终极万能沉浸式资源预览窗口：
    不管是样张大图、多层跳转的复杂网页/门户平台、软件安装镜像，全部支持即时预览与深度穿透！
    1. 拥有样张图片：毫秒级渲染样张大图
    2. 网页/平台/复杂跳转：多层跳转自动追踪 + 深度嗅探直连资源 + 内嵌微内核极速全景网页交互预览
    """
    download_requested = pyqtSignal(dict)
    image_loaded_signal = pyqtSignal(bytes)
    image_failed_signal = pyqtSignal()
    deep_sniff_finished_signal = pyqtSignal(list, str)  # 穿透捕获到的资源列表, 终点页面标题
    live_stream_found_signal = pyqtSignal(str, str)     # 直播流URL, 流类型标签

    def __init__(self, resource_item: dict, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.item = resource_item
        title = self.item.get("label", tr("category_unknown"))
        self.setWindowTitle(tr("preview_title", title=title))
        self.resize(920, 680)
        self.setStyleSheet("""
            QDialog { background-color: #f6f8fa; color: #24292e; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        # 1. 顶部标题栏与穿透状态
        header_widget = QWidget()
        header_widget.setStyleSheet("background-color: #ffffff; border: 1px solid #e1e4e8; border-radius: 6px; padding: 8px;")
        h_layout = QVBoxLayout(header_widget)
        h_layout.setContentsMargins(12, 8, 12, 8)

        self.lbl_title = QLabel(f"<b>{title}</b>")
        self.lbl_title.setStyleSheet("font-size: 15px; color: #0366d6;")
        self.lbl_title.setWordWrap(True)
        h_layout.addWidget(self.lbl_title)

        raw_cat = self.item.get('category', 'other')
        cat_name = tr(f"cat_{raw_cat}") if f"cat_{raw_cat}" in get_i18n().get_all_keys() else tr("category_unknown")
        meta_info = tr("preview_type", cat=cat_name, ext=self.item.get('ext', ''), source=self.item.get('source_engine', tr('source_default')))
        self.lbl_meta = QLabel(meta_info)
        self.lbl_meta.setStyleSheet("color: #586069; font-size: 12px; margin-top: 3px;")
        h_layout.addWidget(self.lbl_meta)
        layout.addWidget(header_widget)

        # 2. 中间多模式沉浸式预览视口 (QStackedWidget)
        # Page 0: 图片/大样张预览模式 (QScrollArea)
        # Page 1: 复杂页面/平台实时微内核内嵌全景渲染 (QWebEngineView)
        self.stack = QStackedWidget()

        # --- 模式 1: 图像/文档样张 ---
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("background-color: #ffffff; border: 1px solid #d1d5db; border-radius: 6px;")

        self.preview_content = QWidget()
        self.pc_layout = QVBoxLayout(self.preview_content)
        self.pc_layout.setAlignment(Qt.AlignCenter)
        self.pc_layout.setContentsMargins(16, 16, 16, 16)

        self.img_label = QLabel()
        self.img_label.setAlignment(Qt.AlignCenter)
        self.img_label.setStyleSheet("color: #888; font-size: 13px;")
        self.pc_layout.addWidget(self.img_label)
        self.scroll.setWidget(self.preview_content)
        self.stack.addWidget(self.scroll)

        # --- 模式 2: 网页/平台微内核即时渲染视口 ---
        self.web_container = QWidget()
        self.web_layout = QVBoxLayout(self.web_container)
        self.web_layout.setContentsMargins(0, 0, 0, 0)
        self.web_layout.setSpacing(6)

        self.web_status_lbl = QLabel(tr("preview_web_loading"))
        self.web_status_lbl.setStyleSheet("color: #0366d6; font-size: 12px; padding: 4px 8px; background-color: #f1f8ff; border: 1px solid #c8e1ff; border-radius: 4px;")
        self.web_layout.addWidget(self.web_status_lbl)

        self.web_view = QWebEngineView()
        self.web_view.setStyleSheet("border: 1px solid #d1d5db; border-radius: 6px; background-color: #ffffff;")
        self.web_view.loadFinished.connect(self._inject_adblock_script)
        self.web_layout.addWidget(self.web_view, 1)
        self.stack.addWidget(self.web_container)

        layout.addWidget(self.stack, 1)

        # --- 穿透发现内嵌直出资源条 (若追踪多层后发现真实附件/下载包，显示此醒目横条) ---
        self.found_box = QWidget()
        self.found_box.setVisible(False)
        self.found_box.setStyleSheet("background-color: #e6ffed; border: 1px solid #acf2bd; border-radius: 6px; padding: 8px;")
        fb_layout = QHBoxLayout(self.found_box)
        fb_layout.setContentsMargins(10, 6, 10, 6)

        self.found_lbl = QLabel(tr("preview_found_link", title=title, ext=self.item.get('ext', '')))
        self.found_lbl.setStyleSheet("color: #22863a; font-weight: bold; font-size: 13px;")
        fb_layout.addWidget(self.found_lbl, 1)

        self.btn_found_down = QPushButton(tr("preview_btn_found_down"))
        self.btn_found_down.setStyleSheet("background-color: #2ea44f; color: white; font-weight: bold; padding: 5px 14px; border-radius: 4px;")
        self.btn_found_down.clicked.connect(self._on_found_download)
        fb_layout.addWidget(self.btn_found_down)
        layout.addWidget(self.found_box)

        # --- 直播流自动嗅探发现横条（进房后自动捕获到 m3u8 时显示）---
        self.live_stream_box = QWidget()
        self.live_stream_box.setVisible(False)
        self.live_stream_box.setStyleSheet("background-color: #0d2137; border: 1px solid #1a73e8; border-radius: 6px; padding: 8px;")
        ls_layout = QHBoxLayout(self.live_stream_box)
        ls_layout.setContentsMargins(10, 6, 10, 6)

        self.live_stream_lbl = QLabel("📡 已嗅探到直播流，可直接播放！")
        self.live_stream_lbl.setStyleSheet("color: #4fc3f7; font-weight: bold; font-size: 13px;")
        ls_layout.addWidget(self.live_stream_lbl, 1)

        self.btn_play_live = QPushButton("▶ 立即播放直播")
        self.btn_play_live.setStyleSheet("background-color: #00C853; color: white; font-weight: bold; padding: 5px 16px; border-radius: 4px; font-size: 13px;")
        self.btn_play_live.clicked.connect(self._on_play_live_stream)
        ls_layout.addWidget(self.btn_play_live)
        layout.addWidget(self.live_stream_box)

        # 3. 底部操作按键栏
        btn_bar = QHBoxLayout()
        btn_bar.setContentsMargins(0, 4, 0, 0)

        self.btn_browser = QPushButton(tr("preview_btn_browser"))
        self.btn_browser.setStyleSheet("background-color: #ffffff; border: 1px solid #d1d5db; padding: 7px 14px; border-radius: 4px; font-size: 13px;")
        self.btn_browser.clicked.connect(lambda: open_media_with_system(self.item.get("url", "")))
        btn_bar.addWidget(self.btn_browser)

        self.btn_copy = QPushButton(tr("preview_btn_copy"))
        self.btn_copy.setStyleSheet("background-color: #ffffff; border: 1px solid #d1d5db; padding: 7px 14px; border-radius: 4px; font-size: 13px;")
        self.btn_copy.clicked.connect(self.copy_link)
        btn_bar.addWidget(self.btn_copy)

        self.btn_toggle_view = QPushButton(tr("preview_btn_toggle"))
        self.btn_toggle_view.setStyleSheet("background-color: #f1f8ff; border: 1px solid #c8e1ff; color: #0366d6; padding: 7px 14px; border-radius: 4px; font-size: 13px;")
        self.btn_toggle_view.clicked.connect(self._toggle_view_mode)
        btn_bar.addWidget(self.btn_toggle_view)

        btn_bar.addStretch()

        self.btn_down = QPushButton(tr("preview_btn_down"))
        self.btn_down.setStyleSheet("""
            QPushButton {
                background-color: #2ea44f;
                color: #ffffff;
                font-size: 13px;
                font-weight: bold;
                padding: 7px 18px;
                border-radius: 4px;
                border: 1px solid rgba(27,31,35,.15);
            }
            QPushButton:hover { background-color: #2c974b; }
        """)
        self.btn_down.clicked.connect(self.confirm_download)
        btn_bar.addWidget(self.btn_down)

        self.btn_close = QPushButton(tr("preview_btn_close"))
        self.btn_close.setStyleSheet("background-color: #f3f4f6; border: 1px solid #d1d5db; padding: 7px 14px; border-radius: 4px; font-size: 13px;")
        self.btn_close.clicked.connect(self.close)
        btn_bar.addWidget(self.btn_close)

        layout.addLayout(btn_bar)

        self.image_loaded_signal.connect(self._on_image_loaded)
        self.image_failed_signal.connect(self._on_image_failed)
        self.deep_sniff_finished_signal.connect(self._on_deep_sniff_finished)
        self.live_stream_found_signal.connect(self._on_live_stream_found)

        self._best_download_item = self.item
        self._live_stream_url = ""
        self._sniff_timer = None
        self._closed = False
        self._init_preview_pipeline()

    def _init_preview_pipeline(self):
        cat = self.item.get("category", "")
        p_img = self.item.get("preview_img", "")
        res_url = self.item.get("url", "")

        # 1. 如果有明确样张大图，优先展示大图
        if p_img or cat == "image":
            self.stack.setCurrentIndex(0)
            self.img_label.setText(tr("preview_img_loading"))
            target_img_url = p_img if p_img else res_url
            self._fetch_image_async(target_img_url)

        # 2. 如果是网页、门户或者跳转链接，启动微内核内嵌全景渲染 + 异步多层深度穿透
        elif res_url.startswith("http://") or res_url.startswith("https://"):
            # 切换到全景浏览器渲染视口
            self.stack.setCurrentIndex(1)
            self.web_status_lbl.setText(tr("preview_rendering_target", url=res_url))
            self.web_view.setUrl(QUrl(res_url))

            # 同时启动后台多层穿透跟踪（追踪多层重定向与真实隐藏下载附件）
            threading.Thread(target=self._deep_sniff_worker, args=(res_url,), daemon=True).start()

            # 如果是直播间，启动 JS 流媒体嗅探轮询（每2秒轮询 Monkey Hook 缓存）
            if cat in ("live_room",) or self.item.get("ext") == "web":
                self._start_live_stream_poll()

        else:
            self.stack.setCurrentIndex(0)
            self.img_label.setText(tr("preview_direct_url_tip", url=res_url))

    def _fetch_image_async(self, img_url: str):
        def worker():
            try:
                headers = {
                    "Referer": self.item.get("referer", "https://sc.chinaz.com/")
                }
                r = fetch_with_retry(img_url, timeout=7.0, headers=headers, retries=0)
                if r and r.status_code == 200 and len(r.content) > 0:
                    if not self._closed:
                        self.image_loaded_signal.emit(r.content)
                    return
            except Exception:
                pass
            if not self._closed:
                self.image_failed_signal.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _deep_sniff_worker(self, initial_url: str):
        """后台多层穿透嗅探：即使跳转多层也能挖掘出最终直下文件与高清样张"""
        try:
            from urllib.parse import urljoin
            from http_client import decode_html_bytes, make_soup
            r = fetch_with_retry(initial_url, timeout=6.0, retries=0)
            if not r:
                return
            final_url = str(r.url)
            soup = make_soup(decode_html_bytes(r.content, r.headers))
            page_title = soup.title.string.strip() if soup.title and soup.title.string else ""

            found_downloads = []
            for a in soup.find_all("a", href=True):
                h = a["href"].strip()
                full_link = urljoin(final_url, h)
                low = full_link.lower().split("?")[0]
                if any(low.endswith(ext) for ext in [".rar", ".zip", ".doc", ".docx", ".pdf", ".7z", ".exe", ".dmg", ".pkg"]):
                    t = a.get_text(strip=True) or os.path.basename(low)
                    ext = low.split(".")[-1]
                    found_downloads.append({
                        "url": full_link,
                        "label": t,
                        "ext": ext,
                        "category": "document" if ext in ["doc", "docx", "pdf"] else "archive",
                        "referer": final_url
                    })

            imgs = [urljoin(final_url, img.get("src") or "") for img in soup.find_all("img") if img.get("src")]
            valid_imgs = [i for i in imgs if any(ext in i.lower() for ext in [".jpg", ".png", ".jpeg"]) and not any(k in i.lower() for k in ["logo", "icon", "avatar"])]
            if valid_imgs and not self.item.get("preview_img") and not self._closed:
                self._fetch_image_async(valid_imgs[0])

            if not self._closed:
                self.deep_sniff_finished_signal.emit(found_downloads[:5], page_title)
        except Exception:
            pass

    def _on_deep_sniff_finished(self, found_list: list, page_title: str):
        if page_title:
            self.lbl_title.setText(f"<b>{page_title}</b>")
        if found_list:
            top_file = found_list[0]
            self._best_download_item = top_file
            self.found_lbl.setText(tr("preview_found_link", title=top_file.get("label", tr("attachment_pkg")), ext=top_file.get("ext", "")))
            self.web_status_lbl.setText(tr("preview_found_status", count=len(found_list)))
            self.found_box.setVisible(True)

    def _on_found_download(self):
        self.download_requested.emit(self._best_download_item)
        self.close()

    def _inject_adblock_script(self, ok):
        """实时注入全局 CSS 屏蔽样式与广告拦截 JS，彻底拔除网页浮动广告与弹窗"""
        if not ok:
            return
        adblock_js = """
        (function() {
            // 1. 注入强力广告拦截 CSS
            const style = document.createElement('style');
            style.type = 'text/css';
            style.innerHTML = `
                [class*="ad-"], [id*="advert"], [class*="advert"], [class*="banner"],
                [id*="banner"], [class*="popup"], [id*="popup"], [class*="fixed-ad"],
                iframe[src*="union"], iframe[src*="ad"], iframe[src*="pos"],
                .adsbygoogle, .gg-box, .side-ad, .bottom-bar, .float-bar,
                #BAIDU_SSP__wrapper, [id*="cproIframe"], .header-ad, .footer-ad {
                    display: none !important;
                    visibility: hidden !important;
                    opacity: 0 !important;
                    pointer-events: none !important;
                    height: 0 !important;
                }
            `;
            document.head.appendChild(style);

            // 2. 遍历并移除已知广告悬浮节点
            const adSelectors = [
                'iframe[src*="pos"]', 'iframe[src*="ad"]', 'iframe[src*="union"]',
                '.ad-box', '.gg-box', '#couplet', '.popup-ad'
            ];
            adSelectors.forEach(sel => {
                document.querySelectorAll(sel).forEach(el => el.remove());
            });
        })();
        """
        # 注入 🐒【篡改猴 (Tampermonkey) 原型链 Hook + 广告拦截矩阵】
        monkey_js = monkey_runtime.get_core_hook_script()
        self.web_view.page().runJavaScript(monkey_js)
        self.web_view.page().runJavaScript(adblock_js)

    def _start_live_stream_poll(self):
        """启动定时器轮询 Monkey Hook 缓存，自动嗅探直播流媒体 URL"""
        if self._sniff_timer:
            return
        self._sniff_poll_count = 0
        self._sniff_timer = QTimer(self)
        self._sniff_timer.timeout.connect(self._poll_monkey_stream_cache)
        self._sniff_timer.start(2000)  # 每2秒轮询一次
        self.web_status_lbl.setText("🔍 正在嗅探直播流，请稍候...")

    def _poll_monkey_stream_cache(self):
        """从 WebEngineView 的 JS 上下文中轮询 Monkey Hook 截获的流媒体"""
        self._sniff_poll_count += 1
        if self._sniff_poll_count > 30:  # 最多轮询30次（约60秒）
            if self._sniff_timer:
                self._sniff_timer.stop()
            self.web_status_lbl.setText("⚠ 未嗅探到直播流，请手动在内嵌浏览器中点击播放")
            return

        def _handle_js_result(result):
            if not isinstance(result, list) or not result:
                return
            # 筛选真实媒体流（过滤 mse://  和图片/CSS 等噪音）
            STREAM_EXTS = ['.m3u8', '.mp4', '.flv', '.f4v', '.webm']
            STREAM_KEYS = ['/hls/', '/live/', 'm3u8', 'stream', 'video', '/play/', '/vod/']
            for item in result:
                url = item.get('url', '')
                if not url.startswith('http'):
                    continue
                url_l = url.lower().split('?')[0]
                is_stream = any(url_l.endswith(e) for e in STREAM_EXTS) or any(k in url_l for k in STREAM_KEYS)
                if is_stream and url not in ('', self._live_stream_url):
                    self._live_stream_url = url
                    src_type = item.get('type', '嗅探捕获')
                    self.live_stream_found_signal.emit(url, src_type)
                    if self._sniff_timer:
                        self._sniff_timer.stop()
                    return

        self.web_view.page().runJavaScript(
            "(() => { return window.__MONKEY_STREAM_CACHE__ || []; })()",
            _handle_js_result
        )

    def _on_live_stream_found(self, stream_url: str, src_type: str):
        """嗅探到直播流后，显示播放横条并保存流 URL"""
        self._live_stream_url = stream_url
        self.live_stream_lbl.setText(f"📡 已嗅探到直播流 [{src_type}]：{stream_url[:60]}...")
        self.live_stream_box.setVisible(True)
        self.web_status_lbl.setText(f"✅ 直播流已锁定，点击右侧按钮立即播放！")

    def _on_play_live_stream(self):
        """点击立即播放直播按钮，启动内嵌播放器"""
        if not self._live_stream_url:
            return
        title = self.item.get("label", "直播")
        referer = self.item.get("referer", self.item.get("url", ""))
        self.close()
        # 弹出原生播放器
        dialog = EmbeddedPlayerDialog(self._live_stream_url, title=title, referer=referer, parent=self.parent())
        dialog.exec_()

    def _toggle_view_mode(self):
        curr = self.stack.currentIndex()
        next_idx = 1 if curr == 0 else 0
        self.stack.setCurrentIndex(next_idx)
        if next_idx == 1 and not self.web_view.url().isValid():
            self.web_view.setUrl(QUrl(self.item.get("url", "")))

    def _on_image_loaded(self, data: bytes):
        try:
            pix = QPixmap()
            pix.loadFromData(QByteArray(data))
            if not pix.isNull():
                scaled = pix.scaled(720, 540, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self.img_label.setPixmap(scaled)
                return
        except Exception:
            pass
        self._on_image_failed()

    def _on_image_failed(self):
        # 若图片失败且为有效网页，自动切换至微内核内嵌视口
        res_url = self.item.get("url", "")
        if res_url.startswith("http://") or res_url.startswith("https://"):
            self.stack.setCurrentIndex(1)
        else:
            self.img_label.setText(tr("preview_img_tip"))

    def copy_link(self):
        QApplication.clipboard().setText(self._best_download_item.get("url", ""))
        QMessageBox.information(self, tr("msg_tip"), tr("preview_link_copied"))

    def confirm_download(self):
        self.download_requested.emit(self._best_download_item)
        self.close()

    def _cleanup_resources(self):
        self._closed = True
        if self._sniff_timer and self._sniff_timer.isActive():
            self._sniff_timer.stop()
        try:
            self.web_view.stop()
            self.web_view.setUrl(QUrl("about:blank"))
        except Exception:
            pass

    def done(self, result):
        self._cleanup_resources()
        super().done(result)

    def closeEvent(self, event):
        self._cleanup_resources()
        event.accept()


class NovelReaderDialog(QDialog):
    """
    专用小说原生极速阅读视口（集章节目录、排版字体调节、护眼主题、全本导出于一体）
    """
    chapter_loaded_signal = pyqtSignal(int, str, str)  # req_id, title, content
    chapters_ready_signal = pyqtSignal(list)           # chapter list

    THEMES = {
        "green": {
            "name_key": "reader_theme_green",
            "bg": "#CCE8CF",
            "text": "#1B3B22",
            "sidebar_bg": "#BBDDBE",
            "sidebar_text": "#1B3B22",
            "border": "#A4CBA8"
        },
        "parchment": {
            "name_key": "reader_theme_parchment",
            "bg": "#F5EEDC",
            "text": "#3D2B1F",
            "sidebar_bg": "#ECE2CD",
            "sidebar_text": "#3D2B1F",
            "border": "#D8CAB0"
        },
        "dark": {
            "name_key": "reader_theme_dark",
            "bg": "#1E1E1E",
            "text": "#D4D4D4",
            "sidebar_bg": "#252526",
            "sidebar_text": "#CCCCCC",
            "border": "#3E3E42"
        },
        "white": {
            "name_key": "reader_theme_white",
            "bg": "#FFFFFF",
            "text": "#24292E",
            "sidebar_bg": "#F6F8FA",
            "sidebar_text": "#24292E",
            "border": "#E1E4E8"
        }
    }

    def __init__(self, book_info: dict, parent=None):
        super().__init__(parent)
        self.book_info = book_info
        self.book_url = book_info.get("url", "")
        self.book_title = book_info.get("label", "小说阅读").split("]")[0].replace("📖 《", "").replace("》", "").strip()
        if "《" in self.book_title and "》" in self.book_title:
            self.book_title = self.book_title[self.book_title.find("《")+1:self.book_title.find("》")]

        self.setWindowTitle(tr("reader_title", title=self.book_title))
        self.resize(1080, 720)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.current_theme = "green"
        self.font_size = 18
        self.all_chapters = []
        self.current_chapter_idx = 0
        self.chapter_cache = {}
        self._chapter_req_id = 0
        self._closed = False

        self.chapter_loaded_signal.connect(self._on_chapter_loaded)
        self.chapters_ready_signal.connect(self._on_chapters_ready)

        self._init_ui()
        self._apply_theme()
        self._fetch_toc_async()

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. 顶部控制工具栏
        self.top_bar = QWidget()
        top_layout = QHBoxLayout(self.top_bar)
        top_layout.setContentsMargins(16, 10, 16, 10)
        top_layout.setSpacing(12)

        self.title_lbl = QLabel(f"📖 <b>《{self.book_title}》</b>")
        self.title_lbl.setStyleSheet("font-size: 15px; font-weight: bold;")
        top_layout.addWidget(self.title_lbl)

        top_layout.addStretch()

        # 字号缩放
        btn_smaller = QPushButton(tr("reader_font_smaller"))
        btn_smaller.setCursor(Qt.PointingHandCursor)
        btn_smaller.clicked.connect(self._decrease_font)
        top_layout.addWidget(btn_smaller)

        btn_larger = QPushButton(tr("reader_font_larger"))
        btn_larger.setCursor(Qt.PointingHandCursor)
        btn_larger.clicked.connect(self._increase_font)
        top_layout.addWidget(btn_larger)

        # 主题切换按钮组
        for theme_key in ["green", "parchment", "dark", "white"]:
            btn_t = QPushButton(tr(self.THEMES[theme_key]["name_key"]))
            btn_t.setCursor(Qt.PointingHandCursor)
            btn_t.clicked.connect(lambda chk, tk=theme_key: self._set_theme(tk))
            top_layout.addWidget(btn_t)

        # AI 剧情梗概与人物图谱助手
        self.btn_ai_summary = QPushButton("🤖 AI 剧情梗概")
        self.btn_ai_summary.setToolTip("AI 智能提炼全书核心前瞻剧情、主角关系与势力脉络")
        self.btn_ai_summary.setStyleSheet("background-color: #673AB7; color: white; font-weight: bold; border-radius: 4px; padding: 5px 12px;")
        self.btn_ai_summary.setCursor(Qt.PointingHandCursor)
        self.btn_ai_summary.clicked.connect(self._generate_ai_summary)
        top_layout.addWidget(self.btn_ai_summary)

        # 导出全本 TXT
        self.btn_export = QPushButton(tr("reader_export_txt"))
        self.btn_export.setStyleSheet("background-color: #00897B; color: white; font-weight: bold; border-radius: 4px; padding: 5px 12px;")
        self.btn_export.setCursor(Qt.PointingHandCursor)
        self.btn_export.clicked.connect(self._export_full_txt)
        top_layout.addWidget(self.btn_export)

        main_layout.addWidget(self.top_bar)

        # 2. 中间主体（左目录 + 右阅读正文）
        self.splitter = QSplitter(Qt.Horizontal)

        # 左侧目录抽屉
        self.toc_container = QWidget()
        toc_layout = QVBoxLayout(self.toc_container)
        toc_layout.setContentsMargins(10, 10, 10, 10)
        toc_layout.setSpacing(8)

        self.toc_header = QLabel(tr("reader_toc"))
        self.toc_header.setStyleSheet("font-weight: bold; font-size: 14px;")
        toc_layout.addWidget(self.toc_header)

        self.toc_filter = ChineseFriendlyLineEdit()
        self.toc_filter.setPlaceholderText(tr("reader_toc_search"))
        self.toc_filter.textChanged.connect(self._filter_toc)
        toc_layout.addWidget(self.toc_filter)

        self.toc_list = QListWidget()
        self.toc_list.itemClicked.connect(self._on_toc_clicked)
        toc_layout.addWidget(self.toc_list, 1)

        self.splitter.addWidget(self.toc_container)

        # 右侧阅读正文面板
        self.reading_container = QWidget()
        reading_layout = QVBoxLayout(self.reading_container)
        reading_layout.setContentsMargins(24, 16, 24, 16)
        reading_layout.setSpacing(10)

        self.chapter_title_lbl = QLabel("")
        self.chapter_title_lbl.setStyleSheet("font-size: 20px; font-weight: bold; padding-bottom: 8px;")
        self.chapter_title_lbl.setAlignment(Qt.AlignCenter)
        reading_layout.addWidget(self.chapter_title_lbl)

        self.text_browser = QTextBrowser()
        self.text_browser.setOpenExternalLinks(False)
        self.text_browser.setStyleSheet("border: none; padding: 10px;")
        reading_layout.addWidget(self.text_browser, 1)

        self.splitter.addWidget(self.reading_container)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 4)
        main_layout.addWidget(self.splitter, 1)

        # 3. 底部导航栏（上一章 / 进度 / 下一章）
        self.bottom_bar = QWidget()
        btm_layout = QHBoxLayout(self.bottom_bar)
        btm_layout.setContentsMargins(20, 10, 20, 10)

        self.btn_prev = QPushButton(tr("reader_prev_ch"))
        self.btn_prev.setCursor(Qt.PointingHandCursor)
        self.btn_prev.clicked.connect(self._prev_chapter)
        btm_layout.addWidget(self.btn_prev)

        btm_layout.addStretch()

        self.progress_lbl = QLabel("0 / 0 (0%)")
        self.progress_lbl.setStyleSheet("font-size: 13px; font-weight: bold;")
        btm_layout.addWidget(self.progress_lbl)

        btm_layout.addStretch()

        self.btn_next = QPushButton(tr("reader_next_ch"))
        self.btn_next.setCursor(Qt.PointingHandCursor)
        self.btn_next.clicked.connect(self._next_chapter)
        btm_layout.addWidget(self.btn_next)

        main_layout.addWidget(self.bottom_bar)

    def _apply_theme(self):
        th = self.THEMES[self.current_theme]
        bg = th["bg"]
        txt = th["text"]
        s_bg = th["sidebar_bg"]
        s_txt = th["sidebar_text"]
        bd = th["border"]

        self.setStyleSheet(f"""
            QDialog {{ background-color: {bg}; color: {txt}; }}
            QWidget#top_bar {{ background-color: {s_bg}; border-bottom: 1px solid {bd}; }}
            QWidget#bottom_bar {{ background-color: {s_bg}; border-top: 1px solid {bd}; }}
            QPushButton {{
                background-color: {s_bg};
                color: {s_txt};
                border: 1px solid {bd};
                border-radius: 4px;
                padding: 4px 10px;
                font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {bd}; }}
            QLineEdit {{
                background-color: {bg};
                color: {txt};
                border: 1px solid {bd};
                border-radius: 4px;
                padding: 4px 8px;
            }}
        """)

        self.top_bar.setObjectName("top_bar")
        self.bottom_bar.setObjectName("bottom_bar")
        self.toc_container.setStyleSheet(f"background-color: {s_bg}; border-right: 1px solid {bd};")
        self.toc_header.setStyleSheet(f"color: {s_txt}; font-size: 14px; font-weight: bold;")
        self.toc_list.setStyleSheet(f"""
            QListWidget {{
                background-color: {s_bg};
                color: {s_txt};
                border: none;
                outline: none;
                font-size: 13px;
            }}
            QListWidget::item {{
                padding: 6px 8px;
                border-radius: 4px;
            }}
            QListWidget::item:selected {{
                background-color: {bd};
                color: {txt};
                font-weight: bold;
            }}
        """)

        self.reading_container.setStyleSheet(f"background-color: {bg};")
        self.chapter_title_lbl.setStyleSheet(f"color: {txt}; font-size: 21px; font-weight: bold;")
        self.text_browser.setStyleSheet(f"""
            QTextBrowser {{
                background-color: {bg};
                color: {txt};
                border: none;
                font-family: 'PingFang SC', 'Microsoft YaHei', 'SimSun', serif;
                font-size: {self.font_size}px;
                line-height: 1.8;
                padding: 10px 24px;
            }}
        """)
        self.progress_lbl.setStyleSheet(f"color: {txt}; font-size: 13px;")

    def _set_theme(self, theme_name: str):
        self.current_theme = theme_name
        self._apply_theme()

    def _decrease_font(self):
        if self.font_size > 12:
            self.font_size -= 2
            self._apply_theme()

    def _increase_font(self):
        if self.font_size < 36:
            self.font_size += 2
            self._apply_theme()

    def _fetch_toc_async(self):
        self.text_browser.setPlainText(tr("reader_loading_ch"))
        def worker():
            chs = ResourceSearcher.fetch_novel_chapters(self.book_url)
            self.chapters_ready_signal.emit(chs)
        threading.Thread(target=worker, daemon=True).start()

    def _on_chapters_ready(self, chapters: list):
        self.all_chapters = chapters
        self.toc_list.clear()
        for idx, ch in enumerate(chapters):
            item = QListWidgetItem(ch["title"])
            item.setData(Qt.UserRole, idx)
            self.toc_list.addItem(item)

        if chapters:
            self._load_chapter(0)
        else:
            self.text_browser.setPlainText("未成功提取到在线目录，该书可能为纯网盘转存资源。您可点击下载全本保存至本地阅读。")

    def _filter_toc(self, text: str):
        keyword = text.strip().lower()
        for i in range(self.toc_list.count()):
            it = self.toc_list.item(i)
            it.setHidden(keyword not in it.text().lower())

    def _load_chapter(self, index: int):
        if not (0 <= index < len(self.all_chapters)):
            return
        self._chapter_req_id += 1
        req_id = self._chapter_req_id
        self.current_chapter_idx = index
        self.toc_list.setCurrentRow(index)
        ch = self.all_chapters[index]
        self.chapter_title_lbl.setText(ch["title"])

        total = len(self.all_chapters)
        pct = int(((index + 1) / total) * 100) if total > 0 else 0
        self.progress_lbl.setText(f"{index + 1} / {total} ({pct}%)")

        self.btn_prev.setEnabled(index > 0)
        self.btn_next.setEnabled(index < total - 1)

        if index in self.chapter_cache:
            t, content = self.chapter_cache[index]
            self._on_chapter_loaded(req_id, t, content)
            self._prefetch_next_chapters(index)
            return

        self.text_browser.setPlainText(tr("reader_loading_ch"))

        def worker():
            t, content = ResourceSearcher.fetch_chapter_content(ch["url"])
            actual_title = t or ch["title"]
            self.chapter_cache[index] = (actual_title, content)
            if not self._closed:
                self.chapter_loaded_signal.emit(req_id, actual_title, content)

        threading.Thread(target=worker, daemon=True).start()

    def _prefetch_next_chapters(self, current_idx: int):
        """智能后台预加载未来 2 章，用户点【下一章】时实现 0 毫秒秒切！"""
        def prefetch_worker():
            for offset in [1, 2]:
                if self._closed:
                    return
                next_idx = current_idx + offset
                if 0 <= next_idx < len(self.all_chapters) and next_idx not in self.chapter_cache:
                    n_ch = self.all_chapters[next_idx]
                    t, content = ResourceSearcher.fetch_chapter_content(n_ch["url"])
                    if content and "正文加载失败" not in content:
                        self.chapter_cache[next_idx] = (t or n_ch["title"], content)
        threading.Thread(target=prefetch_worker, daemon=True).start()

    def _on_chapter_loaded(self, req_id: int, title: str, content: str):
        if self._closed or req_id != self._chapter_req_id:
            return
        self.chapter_title_lbl.setText(title)
        self.text_browser.setPlainText(content)
        self.text_browser.verticalScrollBar().setValue(0)
        self._prefetch_next_chapters(self.current_chapter_idx)

    def _on_toc_clicked(self, item: QListWidgetItem):
        idx = item.data(Qt.UserRole)
        self._load_chapter(idx)

    def _prev_chapter(self):
        if self.current_chapter_idx > 0:
            self._load_chapter(self.current_chapter_idx - 1)

    def _next_chapter(self):
        if self.current_chapter_idx < len(self.all_chapters) - 1:
            self._load_chapter(self.current_chapter_idx + 1)

    def _export_full_txt(self):
        if not self.all_chapters:
            QMessageBox.warning(self, tr("msg_tip"), "暂无可导出的章节内容。")
            return

        save_path, _ = QFileDialog.getSaveFileName(self, "导出全本 TXT", f"{self.book_title}.txt", "Text Files (*.txt)")
        if not save_path:
            return

        # 异步后台多线程高速并发爬取章节合成 TXT
        self.btn_export.setEnabled(False)
        self.btn_export.setText("正在极速导出 0%...")

        def export_worker():
            try:
                total_chs = len(self.all_chapters)
                results_dict = {}

                def fetch_single(idx_ch):
                    idx, ch = idx_ch
                    t, body = ResourceSearcher.fetch_chapter_content(ch["url"])
                    return idx, t or ch["title"], body

                import concurrent.futures
                done_count = 0
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                    futs = [ex.submit(fetch_single, (i, ch)) for i, ch in enumerate(self.all_chapters)]
                    for f in concurrent.futures.as_completed(futs):
                        if self._closed:
                            return
                        idx, t, body = f.result()
                        results_dict[idx] = (t, body)
                        done_count += 1
                        pct = int((done_count / total_chs) * 100)
                        QTimer.singleShot(0, lambda p=pct: (not self._closed) and self.btn_export.setText(f"导出中 {p}%..."))

                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(f"《{self.book_title}》\n")
                    f.write(f"共 {total_chs} 章 | 纯净排版全本\n")
                    f.write("=" * 50 + "\n\n")
                    for i in range(total_chs):
                        t, content = results_dict.get(i, (self.all_chapters[i]["title"], "本章内容加载失败"))
                        f.write(f"### {t}\n\n")
                        f.write(content + "\n\n" + "-" * 30 + "\n\n")

                if not self._closed:
                    QTimer.singleShot(0, lambda: (not self._closed) and QMessageBox.information(self, tr("msg_tip"), tr("reader_export_done", path=save_path)))
            except Exception as e:
                if not self._closed:
                    QTimer.singleShot(0, lambda err=e: (not self._closed) and QMessageBox.warning(self, tr("msg_tip"), f"导出失败: {err}"))
            finally:
                if not self._closed:
                    QTimer.singleShot(0, lambda: (not self._closed) and (self.btn_export.setEnabled(True), self.btn_export.setText(tr("reader_export_txt"))))

        threading.Thread(target=export_worker, daemon=True).start()

    def _generate_ai_summary(self):
        """基于全书真实章节目录与已缓存正文抽取核心脉络与高频角色/关键词"""
        if not self.all_chapters:
            QMessageBox.information(self, tr("msg_tip"), "正在加载章节目录，请稍候...")
            return

        total = len(self.all_chapters)
        milestones = []
        for label_tag, idx in [("开篇", 0), ("前期", max(0, total // 4)), ("中段", max(0, total // 2)), ("后期", max(0, (total * 3) // 4)), ("最新/终章", total - 1)]:
            title = self.all_chapters[idx]["title"]
            if title not in [m[1] for m in milestones]:
                milestones.append((label_tag, f"第 {idx + 1} 章: {title}"))

        # 从全书章节标题和已读取章节文本中统计高频实体词（2~4字中文词频，排除章节套词）
        corpus_parts = [c["title"] for c in self.all_chapters]
        for _, (_, body) in list(self.chapter_cache.items())[:8]:
            corpus_parts.append(body[:3000])
        corpus = "\n".join(corpus_parts)

        stop_tokens = {"第章", "章节", "正文", "大结局", "番外", "自己", "什么", "没有", "已经", "一个", "他们", "我们", "你们", "这个", "那个", "知道", "出来", "看着", "说道", "突然", "因为", "所以", "如果", "但是"}
        freq = {}
        for tok in re.findall(r"[\u4e00-\u9fa5]{2,4}", corpus):
            if tok in stop_tokens or tok.startswith("第") or tok.endswith("章"):
                continue
            freq[tok] = freq.get(tok, 0) + 1
        top_terms = [f"{w}({c})" for w, c in sorted(freq.items(), key=lambda kv: kv[1], reverse=True)[:12]]

        milestone_lines = "\n".join([f"  • [{tag}] {desc}" for tag, desc in milestones])
        keywords_line = "、".join(top_terms) if top_terms else "目录文本较短，打开几章后再次点击可提取角色与高频词"
        summary_text = (
            f"【全书真实目录脉络与关键词提取】\n\n"
            f"📖 作品名称: 《{self.book_title}》\n"
            f"📚 章节总量: 共 {total} 章 (当前已缓存 {len(self.chapter_cache)} 章正文)\n\n"
            f"🌟 [章节推进关键节点]\n{milestone_lines}\n\n"
            f"🔎 [高频出现词条 / 角色与概念线索]\n  {keywords_line}\n\n"
            f"💡 [说明] 以上节点与词条完全基于《{self.book_title}》实际抓取的目录及正文内容实时统计。"
        )

        dlg = QDialog(self)
        dlg.setWindowTitle(f"🤖 全书脉络与高频词分析 - 《{self.book_title}》")
        dlg.resize(620, 480)
        d_layout = QVBoxLayout(dlg)
        browser = QTextBrowser(dlg)
        browser.setStyleSheet("""
            background-color: #1e1e1e;
            color: #dcdcdc;
            font-size: 14px;
            line-height: 1.6;
            padding: 16px;
            border-radius: 6px;
        """)
        browser.setPlainText(summary_text)
        d_layout.addWidget(browser)
        btn_close = QPushButton("我知道了", dlg)
        btn_close.setStyleSheet("background-color: #673AB7; color: white; font-weight: bold; padding: 6px 16px; border-radius: 4px;")
        btn_close.clicked.connect(dlg.close)
        d_layout.addWidget(btn_close, 0, Qt.AlignRight)
        dlg.exec_()

    def done(self, result):
        self._closed = True
        super().done(result)

    def closeEvent(self, event):
        self._closed = True
        event.accept()


class WorkerSignals(QObject):
    log_signal = pyqtSignal(str)
    scan_finished = pyqtSignal(list)
    progress_signal = pyqtSignal(int, float, float)  # pct, speed (B/s), eta (s)
    download_finished = pyqtSignal(list)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("万象探索 (OmniFinder) - 个人网络多媒体与资源探索助手 (学习研究版)")
        self.resize(1150, 820)

        self.signals = WorkerSignals()
        self.signals.log_signal.connect(self.append_log)
        self.signals.scan_finished.connect(self.on_scan_finished)
        self.signals.progress_signal.connect(self.update_progress)
        self.signals.download_finished.connect(self.on_download_finished)

        self.all_resources = []
        self.row_checks = {}
        self.downloaded_video_files = []
        self.save_dir = os.path.join(os.path.expanduser("~"), "Downloads", "UniversalScraper")
        os.makedirs(self.save_dir, exist_ok=True)

        self.init_ui()
        get_i18n().register_listener(self.update_ui_texts)
        self.update_ui_texts()

    def init_ui(self):
        central_widget = QWidget()
        central_widget.setObjectName("MainCanvas")
        self.setCentralWidget(central_widget)

        central_widget.setStyleSheet("""
            QWidget#MainCanvas {
                background-color: #f4f6f9;
                font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", Roboto, sans-serif;
            }
            QFrame#Card, QFrame#SidebarCard {
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 10px;
            }
            QLabel#SectionTitle {
                color: #475569;
                font-size: 12px;
                font-weight: 700;
                letter-spacing: 0.3px;
            }
            QLabel#BrandTitle {
                color: #0f172a;
                font-size: 15px;
                font-weight: 700;
            }
            QLabel#BrandBadge {
                background-color: #eff6ff;
                color: #2563eb;
                border: 1px solid #bfdbfe;
                border-radius: 10px;
                padding: 2px 9px;
                font-size: 11px;
                font-weight: 600;
            }
            QCheckBox {
                color: #334155;
                font-size: 12.5px;
                spacing: 6px;
                padding: 3px 2px;
            }
            QPushButton {
                background-color: #f8fafc;
                color: #1e293b;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #f1f5f9;
                border-color: #94a3b8;
            }
            QPushButton:disabled {
                color: #94a3b8;
                background-color: #f8fafc;
                border-color: #e2e8f0;
            }
            QPushButton#PrimaryBtn {
                background-color: #2563eb;
                color: #ffffff;
                border: 1px solid #2563eb;
                border-radius: 8px;
                font-size: 13.5px;
                font-weight: 700;
                padding: 0 20px;
            }
            QPushButton#PrimaryBtn:hover {
                background-color: #1d4ed8;
                border-color: #1d4ed8;
            }
            QPushButton#PrimaryBtn:pressed {
                background-color: #1e40af;
            }
            QPushButton#PrimaryBtn:disabled {
                background-color: #93c5fd;
                border-color: #93c5fd;
                color: #ffffff;
            }
            QPushButton#SuccessBtn {
                background-color: #059669;
                color: #ffffff;
                border: 1px solid #059669;
                border-radius: 6px;
                font-size: 12.5px;
                font-weight: 700;
                padding: 6px 16px;
            }
            QPushButton#SuccessBtn:hover {
                background-color: #047857;
                border-color: #047857;
            }
            QPushButton#SuccessBtn:disabled {
                background-color: #a7f3d0;
                border-color: #a7f3d0;
                color: #ffffff;
            }
            QComboBox {
                background-color: #f8fafc;
                color: #1e293b;
                font-weight: 600;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 12px;
                min-width: 112px;
            }
            QComboBox:hover {
                border-color: #94a3b8;
            }
            QComboBox::drop-down {
                border: none;
                width: 18px;
            }
            QComboBox QAbstractItemView {
                background-color: #ffffff;
                border: 1px solid #cbd5e1;
                selection-background-color: #eff6ff;
                selection-color: #1d4ed8;
            }
            QLineEdit#ReadonlyPath {
                background-color: #f8fafc;
                color: #475569;
                border: 1px solid #e2e8f0;
                border-radius: 6px;
                padding: 5px 10px;
                font-size: 12px;
            }
            QTableWidget {
                background-color: #ffffff;
                alternate-background-color: #fafbfc;
                color: #0f172a;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                gridline-color: transparent;
                selection-background-color: #eff6ff;
                selection-color: #0f172a;
                font-size: 12.5px;
            }
            QTableWidget::item {
                padding: 4px 8px;
                border-bottom: 1px solid #f1f5f9;
            }
            QHeaderView::section {
                background-color: #f8fafc;
                color: #475569;
                font-weight: 700;
                font-size: 12px;
                padding: 8px 8px;
                border: none;
                border-bottom: 1px solid #e2e8f0;
            }
            QSplitter::handle {
                background-color: transparent;
                width: 8px;
            }
        """)

        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(14, 12, 14, 12)
        main_layout.setSpacing(10)

        # 1. 顶部 OmniFinder 极简搜索卡片（品牌栏 + 主搜索框 + 紧凑开关栏）
        self.omni_group = QFrame()
        self.omni_group.setObjectName("Card")
        self.omni_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        omni_layout = QVBoxLayout(self.omni_group)
        omni_layout.setContentsMargins(16, 12, 16, 12)
        omni_layout.setSpacing(10)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.brand_title = QLabel("OmniFinder · 万象探索")
        self.brand_title.setObjectName("BrandTitle")
        brand_row.addWidget(self.brand_title)

        self.brand_badge = QLabel("智能协议嗅探 · 多源聚合")
        self.brand_badge.setObjectName("BrandBadge")
        brand_row.addWidget(self.brand_badge)

        brand_row.addStretch()

        self.page_batch_button = QPushButton("离线采集")
        self.page_batch_button.setFixedHeight(28)
        self.page_batch_button.setCursor(Qt.PointingHandCursor)
        self.page_batch_button.setToolTip("打开本地 HTML 批量离线采集与增量对比任务库")
        self.page_batch_button.clicked.connect(lambda checked=False: open_batch(self))
        brand_row.addWidget(self.page_batch_button)

        self.lang_label = QLabel()
        self.lang_label.setStyleSheet("color: #64748b; font-size: 12px; font-weight: 600; margin-left: 4px;")
        brand_row.addWidget(self.lang_label)

        self.lang_combo = QComboBox()
        self.lang_combo.setFixedHeight(28)
        for code_item, name_item in get_i18n().get_supported_languages():
            self.lang_combo.addItem(name_item, code_item)
        curr_code = get_i18n().current_lang
        idx = self.lang_combo.findData(curr_code)
        if idx >= 0:
            self.lang_combo.setCurrentIndex(idx)
        self.lang_combo.currentIndexChanged.connect(self.on_language_changed)
        brand_row.addWidget(self.lang_combo)
        omni_layout.addLayout(brand_row)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)
        self.omni_input = ChineseFriendlyLineEdit()
        self.omni_input.setFixedHeight(40)
        self.omni_input.returnPressed.connect(self.start_universal_action)
        input_row.addWidget(self.omni_input, 1)

        self.btn_omni = QPushButton()
        self.btn_omni.setObjectName("PrimaryBtn")
        self.btn_omni.setFixedHeight(40)
        self.btn_omni.setCursor(Qt.PointingHandCursor)
        self.btn_omni.clicked.connect(self.start_universal_action)
        input_row.addWidget(self.btn_omni)
        omni_layout.addLayout(input_row)

        options_row = QHBoxLayout()
        options_row.setSpacing(14)
        self.force_browser_chk = QCheckBox()
        options_row.addWidget(self.force_browser_chk)

        self.chk_deep_dive = QCheckBox()
        self.chk_deep_dive.setChecked(True)
        self.chk_deep_dive.setStyleSheet("color: #1d4ed8; font-weight: 600;")
        options_row.addWidget(self.chk_deep_dive)

        options_row.addStretch()

        self.lbl_tip = QLabel()
        self.lbl_tip.setStyleSheet("color: #64748b; font-size: 11.5px;")
        options_row.addWidget(self.lbl_tip)
        omni_layout.addLayout(options_row)

        main_layout.addWidget(self.omni_group)

        # 2. 中部核心工作区（左侧简洁分类边栏 + 右侧资源表格卡片）
        splitter = QSplitter(Qt.Horizontal)
        splitter.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self.filter_group = QFrame()
        self.filter_group.setObjectName("SidebarCard")
        self.filter_group.setMinimumWidth(206)
        self.filter_group.setMaximumWidth(236)
        filter_layout = QVBoxLayout(self.filter_group)
        filter_layout.setContentsMargins(14, 14, 14, 14)
        filter_layout.setSpacing(6)

        self.lbl_filter_title = QLabel()
        self.lbl_filter_title.setObjectName("SectionTitle")
        filter_layout.addWidget(self.lbl_filter_title)

        filter_divider = QFrame()
        filter_divider.setFrameShape(QFrame.HLine)
        filter_divider.setStyleSheet("background-color: #f1f5f9; max-height: 1px; margin: 2px 0 4px 0;")
        filter_layout.addWidget(filter_divider)

        self.chk_video = QCheckBox()
        self.chk_video.setChecked(True)
        self.chk_video.stateChanged.connect(self.filter_table)
        filter_layout.addWidget(self.chk_video)

        self.chk_novel = QCheckBox()
        self.chk_novel.setChecked(True)
        self.chk_novel.stateChanged.connect(self.filter_table)
        filter_layout.addWidget(self.chk_novel)

        self.chk_software = QCheckBox()
        self.chk_software.setChecked(True)
        self.chk_software.stateChanged.connect(self.filter_table)
        filter_layout.addWidget(self.chk_software)

        self.chk_doc = QCheckBox()
        self.chk_doc.setChecked(True)
        self.chk_doc.stateChanged.connect(self.filter_table)
        filter_layout.addWidget(self.chk_doc)

        self.chk_image = QCheckBox()
        self.chk_image.setChecked(True)
        self.chk_image.stateChanged.connect(self.filter_table)
        filter_layout.addWidget(self.chk_image)

        filter_layout.addStretch()

        sel_row = QHBoxLayout()
        sel_row.setSpacing(6)
        self.btn_select_all = QPushButton()
        self.btn_select_all.setCursor(Qt.PointingHandCursor)
        self.btn_select_all.setStyleSheet("padding: 4px 6px; font-size: 11.5px;")
        self.btn_select_all.clicked.connect(self.select_all_items)
        sel_row.addWidget(self.btn_select_all)

        self.btn_deselect_all = QPushButton()
        self.btn_deselect_all.setCursor(Qt.PointingHandCursor)
        self.btn_deselect_all.setStyleSheet("padding: 4px 6px; font-size: 11.5px;")
        self.btn_deselect_all.clicked.connect(self.deselect_all_items)
        sel_row.addWidget(self.btn_deselect_all)
        filter_layout.addLayout(sel_row)

        splitter.addWidget(self.filter_group)

        # 右侧表格卡片
        self.table_group = QFrame()
        self.table_group.setObjectName("Card")
        table_layout = QVBoxLayout(self.table_group)
        table_layout.setContentsMargins(14, 12, 14, 12)
        table_layout.setSpacing(8)

        table_header_row = QHBoxLayout()
        table_header_row.setSpacing(10)
        self.lbl_table_title = QLabel()
        self.lbl_table_title.setObjectName("SectionTitle")
        table_header_row.addWidget(self.lbl_table_title)

        self.stats_label = QLabel()
        self.stats_label.setStyleSheet("color: #2563eb; font-weight: 600; font-size: 12px; margin-left: 6px;")
        table_header_row.addWidget(self.stats_label)
        table_header_row.addStretch()

        self.scan_history = ScanHistory()
        self.scan_task = None
        self.delta = None
        self.btn_delta = QPushButton(tr("delta_title"))
        self.btn_delta.setFixedHeight(28)
        self.btn_delta.setCursor(Qt.PointingHandCursor)
        self.btn_delta.setEnabled(False)
        self.btn_delta.clicked.connect(self.show_scan_delta)
        table_header_row.addWidget(self.btn_delta)

        self.btn_export_data = QPushButton()
        self.btn_export_data.setFixedHeight(28)
        self.btn_export_data.setCursor(Qt.PointingHandCursor)
        self.btn_export_data.clicked.connect(self.export_scraped_data)
        table_header_row.addWidget(self.btn_export_data)
        table_layout.addLayout(table_header_row)

        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 44)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 158)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(3, 120)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Fixed)
        self.table.setColumnWidth(4, 212)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Interactive)
        self.table.setColumnWidth(5, 130)
        self.table.horizontalHeader().setMinimumSectionSize(44)
        self.table.itemDoubleClicked.connect(self.on_table_double_clicked)
        self.table.itemChanged.connect(self.update_summary_stats)
        table_layout.addWidget(self.table, 1)

        splitter.addWidget(self.table_group)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        main_layout.addWidget(splitter, 1)

        # 3. 底部下载工具栏卡片
        self.bottom_group = QFrame()
        self.bottom_group.setObjectName("Card")
        self.bottom_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        bottom_layout = QVBoxLayout(self.bottom_group)
        bottom_layout.setContentsMargins(14, 10, 14, 10)
        bottom_layout.setSpacing(8)

        path_layout = QHBoxLayout()
        path_layout.setSpacing(8)
        self.lbl_save_dir = QLabel()
        self.lbl_save_dir.setStyleSheet("color: #475569; font-weight: 600; font-size: 12px;")
        path_layout.addWidget(self.lbl_save_dir)

        self.path_display = QLineEdit(self.save_dir)
        self.path_display.setObjectName("ReadonlyPath")
        self.path_display.setReadOnly(True)
        path_layout.addWidget(self.path_display, 1)

        self.btn_change_path = QPushButton()
        self.btn_change_path.setFixedHeight(30)
        self.btn_change_path.setCursor(Qt.PointingHandCursor)
        self.btn_change_path.clicked.connect(self.choose_save_dir)
        path_layout.addWidget(self.btn_change_path)

        self.btn_open_folder = QPushButton()
        self.btn_open_folder.setFixedHeight(30)
        self.btn_open_folder.setCursor(Qt.PointingHandCursor)
        self.btn_open_folder.clicked.connect(self.open_download_folder)
        path_layout.addWidget(self.btn_open_folder)

        self.btn_start_download = QPushButton()
        self.btn_start_download.setObjectName("SuccessBtn")
        self.btn_start_download.setFixedHeight(32)
        self.btn_start_download.setCursor(Qt.PointingHandCursor)
        self.btn_start_download.clicked.connect(self.start_download)
        path_layout.addWidget(self.btn_start_download)

        bottom_layout.addLayout(path_layout)

        progress_info_layout = QHBoxLayout()
        progress_info_layout.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                background-color: #f1f5f9;
                border: none;
                border-radius: 5px;
                text-align: center;
                height: 14px;
                font-size: 10px;
                font-weight: 700;
                color: #0f172a;
            }
            QProgressBar::chunk {
                background-color: #10b981;
                border-radius: 5px;
            }
        """)
        progress_info_layout.addWidget(self.progress_bar, 1)

        self.speed_label = QLabel("🚀 0.0 KB/s")
        self.speed_label.setStyleSheet("color: #2563eb; font-weight: 600; font-size: 11.5px; min-width: 95px;")
        progress_info_layout.addWidget(self.speed_label)

        self.eta_label = QLabel("⏱ --:--")
        self.eta_label.setStyleSheet("color: #64748b; font-weight: 600; font-size: 11.5px; min-width: 75px;")
        progress_info_layout.addWidget(self.eta_label)

        bottom_layout.addLayout(progress_info_layout)
        main_layout.addWidget(self.bottom_group)

        # 4. 可折叠运行日志抽屉（默认收起仅保留单行实时状态预览，腾出大视野给资源表）
        self.log_group = QFrame()
        self.log_group.setObjectName("Card")
        self.log_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        log_layout = QVBoxLayout(self.log_group)
        log_layout.setContentsMargins(14, 8, 14, 8)
        log_layout.setSpacing(6)

        log_header = QHBoxLayout()
        log_header.setSpacing(8)
        self.lbl_log_title = QLabel()
        self.lbl_log_title.setObjectName("SectionTitle")
        log_header.addWidget(self.lbl_log_title)

        self.lbl_latest_log = QLabel("就绪 · 等待输入网址或关键词")
        self.lbl_latest_log.setStyleSheet("color: #64748b; font-size: 11.5px;")
        log_header.addWidget(self.lbl_latest_log, 1)

        self.btn_toggle_log = QPushButton("展开日志 ▾")
        self.btn_toggle_log.setFixedHeight(24)
        self.btn_toggle_log.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_log.setStyleSheet("padding: 2px 10px; font-size: 11px;")
        self.btn_toggle_log.clicked.connect(self._toggle_log_drawer)
        log_header.addWidget(self.btn_toggle_log)
        log_layout.addLayout(log_header)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setVisible(False)
        self.log_text.setFixedHeight(115)
        self.log_text.setStyleSheet("""
            QTextEdit {
                background-color: #f8fafc;
                color: #334155;
                border: 1px solid #e2e8f0;
                border-radius: 6px;
                padding: 6px 8px;
                font-family: Menlo, Monaco, monospace;
                font-size: 11.5px;
            }
        """)
        log_layout.addWidget(self.log_text)

        self.notify_banner = QLabel()
        self.notify_banner.setStyleSheet("""
            QLabel {
                background-color: #0f172a;
                color: #ffffff;
                font-weight: 600;
                padding: 7px 14px;
                border-radius: 6px;
                font-size: 12.5px;
            }
        """)
        self.notify_banner.setAlignment(Qt.AlignCenter)
        self.notify_banner.setVisible(False)
        log_layout.addWidget(self.notify_banner)

        main_layout.addWidget(self.log_group)

    def _toggle_log_drawer(self):
        vis = not self.log_text.isVisible()
        self.log_text.setVisible(vis)
        self.btn_toggle_log.setText("收起日志 ▴" if vis else "展开日志 ▾")

    def show_toast(self, text: str, duration_ms: int = 4000, bg_color: str = "#2E7D32"):
        """毫秒级全局平滑悬浮提示，不弹模态窗口，0打断用户体验"""
        if hasattr(self, "notify_banner"):
            self.notify_banner.setStyleSheet(f"""
                QLabel {{
                    background-color: {bg_color};
                    color: #ffffff;
                    font-weight: bold;
                    padding: 8px 16px;
                    border-radius: 4px;
                    font-size: 13px;
                }}
            """)
            self.notify_banner.setText(text)
            self.notify_banner.setVisible(True)
            QTimer.singleShot(duration_ms, lambda: self.notify_banner.setVisible(False))

    def on_language_changed(self, index):
        selected_code = self.lang_combo.itemData(index)
        if selected_code:
            get_i18n().set_language(selected_code)

    def update_ui_texts(self):
        """核心全局全方位多语言热切换刷新引擎：0死角无残留同步翻译"""
        self.setWindowTitle(tr("app_title"))
        self.omni_input.setPlaceholderText(tr("omni_placeholder"))
        self.btn_omni.setText(tr("btn_omni"))

        # 开关正文保持简练、不挤占横向空间，详细说明放入 ToolTip
        force_full = tr("chk_force_browser")
        self.force_browser_chk.setText(force_full.split(" (")[0].split("（")[0])
        self.force_browser_chk.setToolTip(force_full)

        deep_full = tr("chk_deep_dive")
        self.chk_deep_dive.setText(deep_full.split(" (")[0].split("（")[0])
        self.chk_deep_dive.setToolTip(deep_full)

        tip_full = tr("lbl_tip")
        self.lbl_tip.setText(tip_full.split("，")[0].split(",")[0])
        self.lbl_tip.setToolTip(tip_full)
        self.lang_label.setText(tr("lbl_lang"))

        self.lbl_filter_title.setText(tr("filter_group"))
        for chk, key in (
            (self.chk_video, "chk_video"),
            (self.chk_novel, "chk_novel"),
            (self.chk_software, "chk_software"),
            (self.chk_doc, "chk_doc"),
            (self.chk_image, "chk_image"),
        ):
            full_txt = tr(key)
            chk.setText(full_txt.split(" (")[0].split("（")[0])
            chk.setToolTip(full_txt)
        self.btn_select_all.setText(tr("btn_select_all"))
        self.btn_deselect_all.setText(tr("btn_deselect_all"))

        self.lbl_table_title.setText(tr("table_group").split(" (")[0].split("（")[0])
        self.btn_export_data.setText(tr("btn_export_data").split(" (")[0].split("（")[0])
        self.btn_export_data.setToolTip(tr("btn_export_data"))
        self.btn_delta.setText(tr("delta_title"))
        self.table.setHorizontalHeaderLabels([
            tr("col_check"),
            tr("col_name"),
            tr("col_type"),
            tr("col_size"),
            tr("col_action"),
            tr("col_url")
        ])

        self.lbl_save_dir.setText(tr("lbl_save_dir"))
        self.btn_change_path.setText(tr("btn_change_dir"))
        self.btn_open_folder.setText(tr("btn_open_dir"))
        self.btn_start_download.setText(tr("btn_start_download"))
        self.lbl_log_title.setText(tr("log_group"))

        self.filter_table()

    def append_log(self, text: str):
        self.log_text.append(text)
        if hasattr(self, "lbl_latest_log"):
            first_line = str(text).strip().splitlines()[-1] if str(text).strip() else ""
            if len(first_line) > 85:
                first_line = first_line[:82] + "..."
            if first_line:
                self.lbl_latest_log.setText(first_line)

    def update_progress(self, val: int, speed: float = 0.0, eta: float = 0.0):
        self.progress_bar.setValue(val)
        if hasattr(self, "speed_label") and speed > 0:
            self.speed_label.setText(f"🚀 {format_speed(speed)}")
        elif hasattr(self, "speed_label") and val >= 100:
            self.speed_label.setText("🚀 --")

        if hasattr(self, "eta_label") and eta > 0:
            self.eta_label.setText(f"⏱ {format_eta(eta)}")
        elif hasattr(self, "eta_label") and val >= 100:
            self.eta_label.setText("⏱ 00:00")

    def choose_save_dir(self):
        dir_path = QFileDialog.getExistingDirectory(self, tr("dialog_choose_dir"), self.save_dir)
        if dir_path:
            self.save_dir = dir_path
            self.path_display.setText(dir_path)

    def open_download_folder(self):
        if not os.path.exists(self.save_dir):
            os.makedirs(self.save_dir, exist_ok=True)
        open_media_with_system(self.save_dir)

    def start_universal_action(self):
        if not self.btn_omni.isEnabled():
            return
        raw_text = self.omni_input.text().strip()
        if not raw_text:
            QMessageBox.warning(self, tr("msg_tip"), tr("msg_input_empty"))
            return

        self.btn_omni.setEnabled(False)
        self.all_resources = []
        self.row_checks = {}
        self.table.setRowCount(0)

        # 智能全自动路由决策
        is_explicit_url = raw_text.startswith("http://") or raw_text.startswith("https://")
        is_p2p = any(raw_text.lower().startswith(p) for p in ["magnet:", "ed2k://", "thunder://"])

        # 智能域名识别器：即使用户未输入 http:// 或 https://（例如输入 999rn.cn, kdsou.com, macwk.cn 等）
        # 自动识别为目标网页 URL，避免被错误误判为影视/小说关键词去搜索一堆毫不相干的东西！
        domain_pattern = re.compile(
            r'^(?:https?://)?'
            r'(?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)+'
            r'(?:com|cn|net|org|top|vip|cc|xyz|tv|me|io|info|biz|co|app|live|work|tech|site|club|fun|online|shop|store|ltd|mobi|asia|so|red|pro|ink|pub|ren)'
            r'(?::\d+)?(?:/.*)?$',
            re.IGNORECASE
        )
        is_bare_domain = bool(domain_pattern.match(raw_text))

        force_cdp = self.force_browser_chk.isChecked()

        self.btn_delta.setEnabled(False)
        self.scan_task = None
        if is_explicit_url or is_bare_domain:
            target_url = raw_text if is_explicit_url else f"https://{raw_text}"
            self.scan_task = ('page', target_url, force_cdp)
            self.append_log(tr("log_start_url", url=target_url))
            def run_url_worker():
                try:
                    engine = SnifferEngine(log_cb=self.signals.log_signal.emit)
                    if force_cdp:
                        results = engine.analyze_with_playwright(target_url)
                    else:
                        results = engine.analyze_auto(target_url)
                    self.signals.scan_finished.emit(results)
                except Exception as e:
                    self.signals.log_signal.emit(f"❌ [分析异常] 嗅探分析遇到不可恢复错误: {e}")
                    self.signals.scan_finished.emit([])
            threading.Thread(target=run_url_worker, daemon=True).start()

        elif is_p2p:
            self.append_log(tr("log_start_p2p"))
            p2p_item = [{
                "url": raw_text,
                "category": "document",
                "ext": raw_text.split(":")[0],
                "size": 0,
                "label": f"🧲 P2P资源: {raw_text[:40]}...",
                "referer": ""
            }]
            self.signals.scan_finished.emit(p2p_item)

        else:
            self.append_log(tr("log_start_search", keyword=raw_text))
            is_deep = self.chk_deep_dive.isChecked()
            # 获取用户勾选的专有分类（当用户专门勾选小说/文档/软件等单一或特定分类时精准定向）
            cat_hint = None
            active_cats = []
            if self.chk_video.isChecked(): active_cats.append("video")
            if self.chk_novel.isChecked(): active_cats.append("novel")
            if self.chk_software.isChecked(): active_cats.append("software")
            if self.chk_doc.isChecked(): active_cats.append("document")
            if self.chk_image.isChecked(): active_cats.append("image")

            cat_hint = category_hint(active_cats)

            self.scan_task = ('search', raw_text, is_deep, cat_hint)
            def run_search_worker():
                try:
                    searcher = ResourceSearcher(log_cb=self.signals.log_signal.emit)
                    results = searcher.search_all(raw_text, deep_dive=is_deep, category_hint=cat_hint)
                    if not getattr(self, "_closing", False):
                        self.signals.scan_finished.emit(results)
                except Exception as e:
                    if not getattr(self, "_closing", False):
                        self.signals.log_signal.emit(f"❌ [搜索异常] 检索过程遇到错误: {e}")
                        self.signals.scan_finished.emit([])
            threading.Thread(target=run_search_worker, daemon=True).start()

    def on_scan_finished(self, results):
        self.btn_omni.setEnabled(True)
        results, skipped, bad_sizes = clean_results(results)
        self.all_resources = results
        # 不篡改用户当前的左侧分类筛选勾选，避免后续搜索因残留单项勾选而返回空列表
        self.filter_table()
        self.append_log(tr("log_scan_done", count=len(results)))
        self.delta = self.scan_history.record(self.scan_task, results) if self.scan_task else None
        self.scan_task = None
        self.quality_counts = (skipped, bad_sizes, sum(not r['label'] for r in results))
        if any(self.quality_counts):
            self.append_log(tr('quality_stats').format(*self.quality_counts))
        self.btn_delta.setEnabled(self.delta is not None)
        if self.delta:
            self.append_log(self.delta_summary())

    def delta_summary(self):
        d = self.delta
        if d.baseline:
            text = f"{tr('delta_base')} · {tr('delta_unique')}: {d.same}"
        else:
            text = ' · '.join(f'{tr(key)}: {count}' for key, count in (
                ('delta_new', len(d.added)), ('delta_changed', len(d.changed)),
                ('delta_missing', len(d.missing)), ('delta_same', d.same)))
        return f"{text} · {tr('delta_dup')}: {d.duplicates}"

    def show_scan_delta(self):
        if not self.delta:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('delta_title'))
        dialog.resize(760, 460)
        dialog.setStyleSheet("""
            QDialog { background-color: #f4f6f9; }
            QPlainTextEdit {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                padding: 10px;
                font-family: Menlo, Monaco, monospace;
                font-size: 12px;
            }
        """)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 14, 14, 14)
        view = QPlainTextEdit(dialog)
        view.setReadOnly(True)
        lines = [self.delta_summary(), tr('quality_stats').format(*self.quality_counts)]
        for key, items in (('delta_new', self.delta.added), ('delta_changed', self.delta.changed),
                           ('delta_missing', self.delta.missing)):
            if items:
                lines.extend(['', f'{tr(key)} ({len(items)})', *items])
        hints = similar_titles(self.all_resources)
        lines.extend(['', f'{tr("similar_hint")} ({len(hints)})', *hints])
        view.setPlainText('\n'.join(lines))
        layout.addWidget(view)
        dialog.exec_()
        dialog.deleteLater()


    def filter_table(self):
        show_video = self.chk_video.isChecked()
        show_novel = self.chk_novel.isChecked()
        show_software = self.chk_software.isChecked()
        show_doc = self.chk_doc.isChecked()
        show_image = self.chk_image.isChecked()

        filtered = []
        for r in self.all_resources:
            cat = r["category"]
            if cat in ["video", "video_stream", "audio", "live_room"] and show_video:
                filtered.append(r)
            elif cat == "novel" and show_novel:
                filtered.append(r)
            elif cat == "magnet":
                # 磁力BT资源：仅在勾选影视或软件时展示，避免污染纯办公文档与小说在线阅读
                if show_video or show_software:
                    filtered.append(r)
            elif cat == "pan_drive":
                # 网盘转存资源：仅在勾选软件或办公文档时展示
                if show_doc or show_software:
                    filtered.append(r)
            elif cat == "software" and show_software:
                filtered.append(r)
            elif cat in ["document", "archive", "archive_or_doc"] and show_doc:
                filtered.append(r)
            elif cat == "image" and show_image:
                filtered.append(r)

        # Track each original row separately, including duplicate URLs and hidden rows.
        for old_row in range(self.table.rowCount()):
            old_item = self.table.item(old_row, 0)
            if old_item is not None:
                self.row_checks[old_item.data(Qt.UserRole + 1)] = old_item.checkState()
        indices = {id(item): i for i, item in enumerate(self.all_resources)}
        self.table.blockSignals(True)
        for old_row in range(self.table.rowCount()):
            old_w = self.table.cellWidget(old_row, 4)
            if old_w is not None:
                self.table.removeCellWidget(old_row, 4)
                old_w.hide()
                old_w.deleteLater()
        self.table.clearContents()
        self.table.setRowCount(len(filtered))
        for row, item in enumerate(filtered):
            # 0. 勾选框
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            index = indices[id(item)]
            chk_item.setCheckState(self.row_checks.get(index, Qt.Checked))
            chk_item.setData(Qt.UserRole, item)
            chk_item.setData(Qt.UserRole + 1, index)
            self.table.setItem(row, 0, chk_item)

            # 1. 整理好的资源名称
            label_text = item.get("label") or os.path.basename(item["url"])
            clean_name = label_text.replace(".m3u8", "").replace(".mp4", "")
            name_item = QTableWidgetItem(clean_name)
            name_item.setToolTip(clean_name)
            self.table.setItem(row, 1, name_item)

            # 2. 类型说明
            raw_c = item.get("category", "")
            ext_suffix = f" (.{item.get('ext', '')})" if item.get('ext') and raw_c in ['software', 'document'] else ""
            cat_desc = tr(f"cat_{raw_c}") + ext_suffix if f"cat_{raw_c}" in get_i18n().get_all_keys() else tr("cat_other")
            if "免费公开展播" in clean_name:
                cat_desc = "📡 实时直播 (免费秒播)"
            elif "付费互动" in clean_name or "门票流" in clean_name:
                cat_desc = "🟡 互动直播 (带门票/菜单)"
            elif "门票/收费直播间" in clean_name:
                cat_desc = "🔒 收费直播间 (需门票/进入)"
            cat_item = QTableWidgetItem(cat_desc)
            cat_item.setToolTip(cat_desc)
            self.table.setItem(row, 2, cat_item)

            # 3. 资源大小展示
            size_val = item.get("size", 0)
            is_stream = item["category"] in ["video_stream", "video"]
            size_display = "实时直播" if ("直播" in cat_desc or "直播间" in clean_name) else format_size_str(size_val, is_stream=is_stream)
            size_item = QTableWidgetItem(size_display)
            size_item.setTextAlignment(Qt.AlignCenter)
            size_item.setToolTip(size_display)
            self.table.setItem(row, 3, size_item)

            # 4. 快速操作列（协调胶囊按钮：主次分明，克制配色）
            btn_container = QWidget()
            btn_container.setFixedWidth(204)
            btn_layout = QHBoxLayout(btn_container)
            btn_layout.setContentsMargins(4, 4, 4, 4)
            btn_layout.setSpacing(6)

            btn_style_base = "font-weight: 600; font-size: 11.5px; padding: 3px 10px; border-radius: 5px; min-width: 72px; min-height: 24px;"
            btn_primary_green = f"background-color: #10b981; color: #ffffff; border: 1px solid #059669; {btn_style_base}"
            btn_primary_blue = f"background-color: #2563eb; color: #ffffff; border: 1px solid #1d4ed8; {btn_style_base}"
            btn_secondary_slate = f"background-color: #f8fafc; color: #1e293b; border: 1px solid #cbd5e1; {btn_style_base}"
            btn_indigo = f"background-color: #6366f1; color: #ffffff; border: 1px solid #4f46e5; {btn_style_base}"
            btn_amber = f"background-color: #d97706; color: #ffffff; border: 1px solid #b45309; {btn_style_base}"

            _is_stream_url = any(item["url"].lower().split("?")[0].endswith(e)
                                 for e in [".m3u8", ".mp4", ".flv", ".f4v", ".webm"])
            if item["category"] in ["video", "video_stream", "audio"] or (
                    item.get("category") == "live_room" and _is_stream_url):
                play_btn = QPushButton(tr("btn_play"))
                play_btn.setCursor(Qt.PointingHandCursor)
                play_btn.setStyleSheet(btn_primary_green)
                play_btn.clicked.connect(lambda checked, url=item["url"], t=clean_name, ref=item.get("referer", ""): self.play_item_stream(url, t, ref))
                btn_layout.addWidget(play_btn)
            elif item.get("category") == "live_room" or item.get("ext") == "web":
                play_btn = QPushButton("▶ 播放")
                play_btn.setCursor(Qt.PointingHandCursor)
                play_btn.setStyleSheet(btn_primary_green)
                play_btn.clicked.connect(lambda checked, it=item: self.sniff_and_play_live_room(it))
                btn_layout.addWidget(play_btn)
            elif item["category"] == "novel":
                read_btn = QPushButton(tr("btn_read_novel"))
                read_btn.setCursor(Qt.PointingHandCursor)
                read_btn.setStyleSheet(btn_primary_green)
                read_btn.clicked.connect(lambda checked, it=item: self.open_novel_reader(it))
                btn_layout.addWidget(read_btn)

                down_btn = QPushButton(tr("btn_download_novel"))
                down_btn.setCursor(Qt.PointingHandCursor)
                down_btn.setStyleSheet(btn_secondary_slate)
                down_btn.clicked.connect(lambda checked, it=item: self.download_novel_item(it))
                btn_layout.addWidget(down_btn)
            elif item["category"] == "pan_drive":
                pan_btn = QPushButton(tr("btn_pan"))
                pan_btn.setCursor(Qt.PointingHandCursor)
                pan_btn.setStyleSheet(btn_indigo)
                pan_btn.clicked.connect(lambda checked, it=item: self.open_pan_drive_item(it))
                btn_layout.addWidget(pan_btn)
            elif item["category"] == "magnet":
                mag_btn = QPushButton(tr("btn_magnet"))
                mag_btn.setCursor(Qt.PointingHandCursor)
                mag_btn.setStyleSheet(btn_amber)
                mag_btn.clicked.connect(lambda checked, it=item: self.open_magnet_item(it))
                btn_layout.addWidget(mag_btn)
            else:
                prev_btn = QPushButton(tr("btn_preview"))
                prev_btn.setCursor(Qt.PointingHandCursor)
                prev_btn.setStyleSheet(btn_primary_blue)
                prev_btn.clicked.connect(lambda checked, it=item: self.preview_resource_item(it))
                btn_layout.addWidget(prev_btn)

                down_single_btn = QPushButton(tr("btn_download_single"))
                down_single_btn.setCursor(Qt.PointingHandCursor)
                down_single_btn.setStyleSheet(btn_secondary_slate)
                down_single_btn.clicked.connect(lambda checked, it=item: self.download_single_item(it))
                btn_layout.addWidget(down_single_btn)

            self.table.setCellWidget(row, 4, btn_container)

            # 5. 真实链接
            url_item = QTableWidgetItem(item["url"])
            url_item.setToolTip(item["url"])
            self.table.setItem(row, 5, url_item)

        self.table.blockSignals(False)
        self.update_summary_stats()

    def update_summary_stats(self):
        """实时统计表格中显示项数量、已勾选数量及总估计大小"""
        total_rows = self.table.rowCount()
        selected_count = 0
        total_bytes = 0

        for row in range(total_rows):
            chk_item = self.table.item(row, 0)
            if chk_item and chk_item.checkState() == Qt.Checked:
                selected_count += 1
                data = chk_item.data(Qt.UserRole)
                if data:
                    sz = data.get("size", 0)
                    if sz > 0:
                        total_bytes += sz
                    elif data.get("category") in ["video", "video_stream"]:
                        total_bytes += 900 * 1024 * 1024

        size_text = "0 B" if selected_count == 0 else format_size_str(total_bytes, is_stream=False)
        self.stats_label.setText(tr("stats_template", total=total_rows, selected=selected_count, size=size_text))

    def export_scraped_data(self):
        """🐙【八爪鱼 (Octoparse) 级数据导出中心】：将采集到的结构化数据导出为 Excel (CSV) 或 JSON 格式"""
        total_rows = self.table.rowCount()
        if total_rows == 0:
            QMessageBox.information(self, tr("msg_tip"), tr("msg_export_empty"))
            return

        export_items = []
        for row in range(total_rows):
            chk_item = self.table.item(row, 0)
            data = chk_item.data(Qt.UserRole) if chk_item else None
            name_item = self.table.item(row, 1)
            type_item = self.table.item(row, 2)
            size_item = self.table.item(row, 3)
            url_item = self.table.item(row, 5)

            name = name_item.text() if name_item else ""
            cat_desc = type_item.text() if type_item else ""
            size_str = size_item.text() if size_item else ""
            raw_url = url_item.text() if url_item else ""
            referer = (data or {}).get("referer", "")
            raw_category = (data or {}).get("category", "")
            ext = (data or {}).get("ext", "")

            export_items.append({
                "序号 (Index)": row + 1,
                "资源名称 (Title)": name,
                "类型说明 (Category)": cat_desc,
                "原始分类 (RawCategory)": raw_category,
                "格式后缀 (Extension)": ext,
                "资源大小 (Size)": size_str,
                "资源直链 (URL)": raw_url,
                "页面来源 (Referer)": referer
            })

        default_filename = os.path.join(self.save_dir, "scraped_data.csv")
        file_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            tr("btn_export_data"),
            default_filename,
            "CSV / Excel 表格 (*.csv);;JSON 数据 (*.json)"
        )

        if not file_path:
            return

        try:
            if file_path.lower().endswith(".json") or "json" in selected_filter.lower():
                if not file_path.lower().endswith(".json"):
                    file_path += ".json"
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(export_items, f, ensure_ascii=False, indent=2)
            else:
                if not file_path.lower().endswith(".csv"):
                    file_path += ".csv"
                with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.DictWriter(f, fieldnames=[
                        "序号 (Index)",
                        "资源名称 (Title)",
                        "类型说明 (Category)",
                        "原始分类 (RawCategory)",
                        "格式后缀 (Extension)",
                        "资源大小 (Size)",
                        "资源直链 (URL)",
                        "页面来源 (Referer)"
                    ])
                    writer.writeheader()
                    writer.writerows(export_items)

            self.show_toast(f"✅ {tr('msg_export_done', path=file_path)}")
            QMessageBox.information(self, tr("msg_success"), tr("msg_export_done", path=file_path))
        except Exception as e:
            QMessageBox.critical(self, tr("msg_tip"), f"导出失败: {e}")

    def sniff_and_play_live_room(self, item: dict):
        """
        直播间一键播放：后台用 Playwright 自动嗅探真实流媒体，嗅探到后立即弹出播放器。
        用 QTimer 轮询共享队列传递结果（避免 PyQt5 局部类信号跨线程失效问题）。
        """
        import queue as _queue
        room_url = item.get("url", "")
        title = item.get("label", "直播间")
        referer = item.get("referer", room_url)

        # 如果 URL 本身已经是流媒体直链，直接播放
        if any(room_url.lower().split("?")[0].endswith(e) for e in [".m3u8", ".mp4", ".flv", ".f4v", ".webm"]):
            self.play_item_stream(room_url, title, referer)
            return

        result_q = _queue.Queue()
        cancel_event = threading.Event()

        # ── 进度对话框 ──────────────────────────────────────
        progress_dlg = QDialog(self)
        progress_dlg.setWindowTitle("🔍 正在嗅探直播流...")
        progress_dlg.resize(500, 160)
        progress_dlg.setStyleSheet(
            "QDialog { background-color: #161b22; color: #c9d1d9; }"
            "QLabel  { color: #c9d1d9; font-size: 13px; }"
        )
        pd_layout = QVBoxLayout(progress_dlg)
        pd_layout.setContentsMargins(20, 16, 20, 16)
        pd_layout.setSpacing(10)

        pd_title = QLabel("📡 正在后台智能解析并直连直播流...")
        pd_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #58a6ff;")
        pd_layout.addWidget(pd_title)

        pd_lbl = QLabel("⏳ 正在自动穿透房间并捕获高清流，稍候立即开播...")
        pd_lbl.setWordWrap(True)
        pd_layout.addWidget(pd_lbl)

        pd_bar = QProgressBar()
        pd_bar.setRange(0, 0)
        pd_bar.setStyleSheet(
            "QProgressBar { border:1px solid #30363d; border-radius:4px; background:#0d1117; height:8px; }"
            "QProgressBar::chunk { background:#00C853; border-radius:3px; }"
        )
        pd_layout.addWidget(pd_bar)

        pd_cancel = QPushButton("取消")
        pd_cancel.setStyleSheet(
            "background:#21262d; color:#c9d1d9; border:1px solid #30363d;"
            " padding:5px 16px; border-radius:4px;"
        )
        pd_layout.addWidget(pd_cancel, alignment=Qt.AlignRight)

        log_q = _queue.Queue()

        def _sniff_worker():
            try:
                def _log(msg):
                    if not cancel_event.is_set():
                        log_q.put(("step", msg))

                engine = SnifferEngine(log_cb=_log)

                def _on_stream_found(stream_url, ref):
                    if cancel_event.is_set():
                        return
                    if stream_url:
                        result_q.put(("found", stream_url, title))
                    else:
                        result_q.put(("failed", ref))

                engine.sniff_live_room_visible(room_url, _on_stream_found, timeout_sec=60, cancel_event=cancel_event)
            except Exception as e:
                if not cancel_event.is_set():
                    result_q.put(("failed", str(e)))

        poll_timer = QTimer(progress_dlg)
        poll_count = [0]
        MAX_POLLS = 120

        def _poll():
            if cancel_event.is_set():
                poll_timer.stop()
                return
            while not log_q.empty():
                kind, msg = log_q.get_nowait()
                if kind == "step":
                    pd_lbl.setText(msg)

            poll_count[0] += 1
            if poll_count[0] >= MAX_POLLS:
                poll_timer.stop()
                cancel_event.set()
                progress_dlg.accept()
                QMessageBox.warning(self, "嗅探超时",
                    "等待60秒仍未捕获到直播流。\n\n可能原因：\n• 该主播当前不在线\n• 需要付费才能观看\n• 网络连接问题")
                return

            if result_q.empty():
                return

            poll_timer.stop()
            kind = result_q.queue[0][0]

            if kind == "found":
                _, stream_url, stream_title = result_q.get_nowait()
                progress_dlg.accept()
                self.append_log(f"✅ [嗅探成功] 捕获到直播流：{stream_url}")
                self.play_item_stream(stream_url, stream_title, referer)
            else:
                _, err_msg = result_q.get_nowait()
                progress_dlg.accept()
                QMessageBox.warning(self, "未找到直播流",
                    "嗅探完成，但未检测到直播流。\n\n可能原因：\n• 该主播当前不在线\n• 需要付费才能观看\n• 网络连接问题\n\n" + err_msg)

        poll_timer.timeout.connect(_poll)

        def _on_cancel():
            cancel_event.set()
            poll_timer.stop()

        pd_cancel.clicked.connect(progress_dlg.reject)
        progress_dlg.rejected.connect(_on_cancel)

        worker_thread = threading.Thread(target=_sniff_worker, daemon=True)
        worker_thread.start()
        poll_timer.start(500)

        self.append_log(f"🔍 [自动嗅探] 正在后台嗅探直播间：{room_url}")
        progress_dlg.exec_()

    def play_item_stream(self, stream_url: str, title: str, referer: str = ""):
        """用户点击【▶ 立即播放】或双击视频行：0.01秒弹出播放窗口并开启硬件加速"""
        # 防呆容灾：如果误传入普通 HTML 网页链接（如直播间主页），转为打开沉浸式全景预览，避免原生解码器报 Failed to load media
        clean_u = stream_url.lower().split("?")[0]
        if not any(clean_u.endswith(ext) for ext in [".m3u8", ".mp4", ".flv", ".f4v", ".webm", ".mkv", ".ts", ".mp3", ".aac", ".m4a"]) and not any(k in clean_u for k in ["/hls/", "/live/", "m3u8", "master"]):
            self.preview_resource_item({"url": stream_url, "label": title, "category": "live_room", "ext": "web", "referer": referer})
            return

        self.append_log(tr("log_open_player", title=title))
        dialog = EmbeddedPlayerDialog(stream_url, title=title, referer=referer, parent=self)
        dialog.exec_()

    def preview_resource_item(self, item: dict):
        """弹出资源沉浸式预览窗口（大图样张 / 软件信息），确认无误后再一键下载"""
        self.append_log(tr("log_open_preview", title=item.get("label", "")))
        diag = ResourcePreviewDialog(item, parent=self)
        diag.download_requested.connect(self.download_single_item)
        diag.exec_()

    def download_single_item(self, item: dict):
        """单项即时下载"""
        self.table.blockSignals(True)
        # 仅勾选该项并触发下载
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it:
                d = it.data(Qt.UserRole)
                it.setCheckState(Qt.Checked if (d and d.get("url") == item.get("url")) else Qt.Unchecked)
        self.table.blockSignals(False)
        self.start_download()

    def open_pan_drive_item(self, item: dict):
        """打开网盘转存：一键自动复制链接与提取码，无感唤醒浏览器，0阻断弹窗"""
        url = item.get("url", "")
        pwd = item.get("pwd", "")
        clipboard = QApplication.clipboard()
        copy_text = f"链接: {url}" + (f"\n提取码: {pwd}" if pwd else "")
        clipboard.setText(copy_text)
        self.append_log(f"【网盘转存】已复制网盘链接与提取码: {copy_text}")
        pwd_hint = f"（提取码: {pwd}）" if pwd else "（免密直连）"
        self.show_toast(f"⚡ 已自动复制网盘链接与提取码 {pwd_hint}，正在唤起浏览器...", duration_ms=3500, bg_color="#7B1FA2")
        QDesktopServices.openUrl(QUrl(url))

    def open_magnet_item(self, item: dict):
        """磁力直通：一键复制 magnet 链接，无感唤醒本机 BT/下载器，0阻断弹窗"""
        url = item.get("url", "")
        clipboard = QApplication.clipboard()
        clipboard.setText(url)
        self.append_log(f"【磁力直通】已复制磁力链接到剪贴板: {url[:60]}...")
        self.show_toast("🧲 已复制磁力直通链接 (magnet:) 至剪贴板，正在唤醒下载客户端...", duration_ms=3500, bg_color="#E65100")
        QDesktopServices.openUrl(QUrl(url))

    def open_novel_reader(self, item: dict):
        """唤醒专用小说原生阅读窗口"""
        self.append_log(f"【小说阅读】正在打开专属极速阅读窗口: 《{item.get('label', '')}》")
        dialog = NovelReaderDialog(item, parent=self)
        dialog.exec_()

    def download_novel_item(self, item: dict):
        """小说全本下载：一键自动后台全量抓取各章节并整合成 TXT 保存至下载目录，免任何弹窗折腾"""
        clean_name = item.get("label", "小说").replace("📖 ", "").replace(" ", "_")
        self.append_log(f"⚡ [自动化引擎] 正在全自动抓取《{clean_name}》全本并整合为 TXT...")
        self.download_single_item(item)

    def on_table_double_clicked(self, item):
        row = item.row()
        chk_item = self.table.item(row, 0)
        if not chk_item:
            return
        data = chk_item.data(Qt.UserRole)
        if not data:
            return
        _is_stream_url = any(data["url"].lower().split("?")[0].endswith(e)
                             for e in [".m3u8", ".mp4", ".flv", ".f4v", ".webm"])
        if (data.get("ext") == "web" or data.get("category") == "live_room") and not _is_stream_url:
            # 直播间双击 → 直接嗅探播放，不再进房查看
            self.sniff_and_play_live_room(data)
        elif data.get("category") in ["video", "video_stream", "audio"] or (
                data.get("category") == "live_room" and _is_stream_url):
            url = data["url"]
            title = self.table.item(row, 1).text() if self.table.item(row, 1) else "视频"
            referer = data.get("referer", "")
            self.play_item_stream(url, title, referer)
        elif data.get("category") == "novel":
            self.open_novel_reader(data)
        elif data.get("category") == "pan_drive":
            self.open_pan_drive_item(data)
        elif data.get("category") == "magnet":
            self.open_magnet_item(data)
        else:
            self.preview_resource_item(data)


    def select_all_items(self):
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item:
                item.setCheckState(Qt.Checked)
        self.table.blockSignals(False)
        self.update_summary_stats()

    def deselect_all_items(self):
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item:
                item.setCheckState(Qt.Unchecked)
        self.table.blockSignals(False)
        self.update_summary_stats()

    def start_download(self):
        if not self.btn_start_download.isEnabled():
            return

        selected = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked:
                data = item.data(Qt.UserRole)
                if data:
                    selected.append(data)

        if not selected:
            QMessageBox.information(self, tr("msg_tip"), tr("msg_no_selected"))
            return

        self.btn_start_download.setEnabled(False)
        self.progress_bar.setValue(0)
        raw_input = self.omni_input.text().strip()
        default_referer = raw_input if raw_input.startswith("http") else ""

        def download_worker():
            dl = Downloader(self.save_dir)
            downloaded_videos = []
            total = len(selected)
            for idx, res in enumerate(selected, 1):
                url = res.get("url", "")
                cat = res.get("category", "")
                ext = res.get("ext", "")
                label = res.get("label", "")
                item_referer = res.get("referer") or default_referer
                clean_title = label.replace("🎬 ", "").replace("📖 ", "").replace(" ", "_")

                base_pct = int(((idx - 1) / total) * 100)
                span = 100 / total

                def item_progress_cb(item_pct, speed=0.0, eta=0.0):
                    overall_pct = min(99, int(base_pct + (item_pct / 100.0) * span))
                    self.signals.progress_signal.emit(overall_pct, float(speed), float(eta))

                # 过滤非 HTTP 直链与网页入口，防止把 HTML 或 magnet 交给直链下载器报错
                if cat == "magnet" or url.lower().startswith("magnet:"):
                    self.signals.log_signal.emit(f"⏭ [跳过直下] 磁力链接请点击【磁力直通】调用 BT 客户端: {label}")
                    continue
                if cat == "pan_drive":
                    self.signals.log_signal.emit(f"⏭ [跳过直下] 网盘资源请点击【转存网盘】在浏览器中转存: {label}")
                    continue
                if cat == "live_room" or ext == "web":
                    self.signals.log_signal.emit(f"⏭ [跳过直下] 网页/直播间入口需先点播放/预览解析真实流地址: {label}")
                    continue

                if cat == "novel":
                    dl.download_novel_book(
                        book_url=url,
                        book_title=clean_title,
                        fetch_chapters_fn=ResourceSearcher.fetch_novel_chapters,
                        fetch_content_fn=ResourceSearcher.fetch_chapter_content,
                        log_cb=self.signals.log_signal.emit,
                        progress_cb=item_progress_cb
                    )
                elif cat == "video_stream" or ext == "m3u8":
                    ok, path = dl.download_m3u8(
                        url, item_referer, clean_title,
                        log_cb=self.signals.log_signal.emit,
                        progress_cb=item_progress_cb
                    )
                    if ok and path:
                        downloaded_videos.append(path)
                else:
                    ok, path = dl.download_file(
                        url, item_referer, clean_title, ext,
                        log_cb=self.signals.log_signal.emit,
                        progress_cb=item_progress_cb
                    )
                    if ok and path and cat == "video":
                        downloaded_videos.append(path)

                self.signals.progress_signal.emit(int((idx / total) * 100), 0.0, 0.0)

            self.signals.download_finished.emit(downloaded_videos)

        threading.Thread(target=download_worker, daemon=True).start()

    def on_download_finished(self, downloaded_videos):
        self.btn_start_download.setEnabled(True)
        self.progress_bar.setValue(100)
        self.append_log(tr("log_download_done"))

        if downloaded_videos:
            first_vid = downloaded_videos[0]
            play_reply = QMessageBox.question(
                self,
                tr("msg_download_done"),
                tr("msg_download_done_video", file=os.path.basename(first_vid)),
                QMessageBox.Yes | QMessageBox.No
            )
            if play_reply == QMessageBox.Yes:
                open_media_with_system(first_vid)
        else:
            QMessageBox.information(self, tr("msg_success"), tr("msg_download_done_general", dir=self.save_dir))

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(150, self._ensure_input_focus)

    def _ensure_input_focus(self):
        if getattr(self, "_closing", False):
            return
        if sys.platform == "darwin":
            try:
                from Cocoa import NSApplication
                NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            except Exception:
                pass
        self.activateWindow()
        self.raise_()
        self.omni_input.setFocus()

    def closeEvent(self, event):
        self._closing = True
        event.accept()


def main():
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

    # 注入 Chromium 底层参数：彻底解除 CORS 跨域限制与自动播放拦截，开启硬件加速
    sys.argv.extend([
        "--disable-web-security",
        "--allow-running-insecure-content",
        "--autoplay-policy=no-user-gesture-required",
        "--enable-gpu-rasterization"
    ])

    app = QApplication(sys.argv)

    # 必须在 QApplication 创建后再设置 macOS 激活策略，防止提前实例化普通 NSApplication 破坏 Qt QNSApplication 与输入法总线
    if sys.platform == "darwin":
        try:
            from Cocoa import NSApplication, NSApplicationActivationPolicyRegular
            app_cocoa = NSApplication.sharedApplication()
            app_cocoa.setActivationPolicy_(NSApplicationActivationPolicyRegular)
            app_cocoa.activateIgnoringOtherApps_(True)
        except Exception:
            pass

    window = MainWindow()
    window.show()
    window.raise_()
    window.activateWindow()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
