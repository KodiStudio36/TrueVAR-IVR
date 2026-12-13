import os
import logging
from PyQt5.QtMultimediaWidgets import QGraphicsVideoItem
from PyQt5.QtWidgets import (
    QGraphicsView, QGraphicsScene, QVBoxLayout, QWidget, QPushButton, QShortcut,
    QSlider, QStyle, QHBoxLayout, QLabel, QStackedLayout, QStackedWidget, QGridLayout,
    QFrame, QSizePolicy, QGraphicsOpacityEffect, QStyleOptionSlider
)
from PyQt5.QtMultimedia import QMediaPlayer, QMediaContent, QMediaPlaylist
from PyQt5.QtCore import QUrl, Qt, QSizeF, QRect, QRectF, QPointF, QEasingCurve, QEvent, QTimer, QPropertyAnimation, pyqtSignal
from PyQt5.QtGui import QWheelEvent, QMouseEvent, QKeySequence, QFont

from app.injector import Injector
from app.camera_manager import CameraManager
from app.translation_manager import TranslationManager
from interface.styles import COLORS

log = logging.getLogger(__name__)

class ZoomableVideoWidget(QGraphicsView):
    BACKGROUND = "#3A3F47"   # around the picture: lighter than black, still neutral
    PAN_LIMIT = 100000       # scene half-size: effectively unlimited panning
    VERTICAL_GAP = 48        # empty space above and below the picture at 1x
    MIN_ZOOM = 0.3           # zoom out below "fits the screen"
    # EXPERIMENTAL: hold the right button and drag left/right to step frames
    RIGHT_DRAG_SEEK = True
    SCRUB_PX_PER_FRAME = 8   # horizontal mouse movement for one frame

    # Emitted with the target position (ms) every time the camera player is
    # explicitly seeked, so the scoreboard player can jump to the same spot.
    seeked = pyqtSignal(int)

    def __init__(self, segments):
        super().__init__()

        self.camera_manager: CameraManager = Injector.find(CameraManager)
        self.segments = segments

        # Create a scene and a video item
        self.scene = QGraphicsScene(self)
        self.videoItem = QGraphicsVideoItem()
        self.scene.addItem(self.videoItem)

        # Set the scene on the view
        self.setScene(self.scene)

        # Set up the media player
        self.mediaPlayer = QMediaPlayer(self, QMediaPlayer.VideoSurface)
        self.mediaPlayer.setVideoOutput(self.videoItem)
        self.mediaPlayer.mediaStatusChanged.connect(self.statusChanged)
        self.mediaPlayer.error.connect(self._on_player_error)
        self._current_path = None

        # Set some initial zoom factor
        self.zoom_factor = 1.0
        self._is_home = True     # not panned since the last reset

        # Dragging variables
        self.dragging = False
        self.last_mouse_pos = None
        # Right-drag frame scrubbing
        self.scrubbing = False
        self._scrub_x = 0
        self._scrub_position = 0

        self.filename = None

        # Full-screen background video, no frame, no scroll bars.
        self.setStyleSheet(f"QGraphicsView {{ background-color: {self.BACKGROUND}; border: none; }}")
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Free panning: a scene far bigger than the video, so the view can be
        # centred anywhere - any corner of the picture can be dragged to the
        # middle of the screen, at any zoom. view_center is the scene point
        # shown in the middle of the screen.
        self.scene.setSceneRect(QRectF(-self.PAN_LIMIT, -self.PAN_LIMIT, 2 * self.PAN_LIMIT, 2 * self.PAN_LIMIT))
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.NoAnchor)
        self.view_center = None

        self.show()

    def resizeEvent(self, event):
        """The video fits the view minus a small gap above and below; the
        picture keeps its aspect ratio (never cropped - nothing at the edge of
        the mat may be hidden)."""
        width, height = self.viewport().width(), self.viewport().height()
        gap = min(self.VERTICAL_GAP, height // 10)
        self.videoItem.setAspectRatioMode(Qt.KeepAspectRatio)
        self.videoItem.setSize(QSizeF(width, height - 2 * gap))
        self.videoItem.setPos(0, gap)
        super().resizeEvent(event)
        if self.view_center is None or self.zoom_factor == 1.0 and self._is_home:
            self.view_center = QPointF(width / 2, height / 2)
            self._is_home = True
        self.centerOn(self.view_center)

    def wheelEvent(self, event: QWheelEvent):
        """ Handle mouse wheel event to zoom in and out """
        if event.angleDelta().y() > 0:
            self.zoom_in()
        else:
            self.zoom_out()

    def zoom_in(self):
        self.zoom_factor += 0.1
        self.setTransformAA()

    def zoom_out(self):
        if self.zoom_factor > self.MIN_ZOOM:
            self.zoom_factor = max(self.MIN_ZOOM, round(self.zoom_factor - 0.1, 2))
            self.setTransformAA()

    def zoom_reset(self):
        """Zoom 1x and the whole picture back in the middle."""
        self.zoom_factor = 1.0
        self.view_center = QPointF(self.viewport().width() / 2, self.viewport().height() / 2)
        self._is_home = True
        self.setTransformAA()

    def setTransformAA(self):
        # Zoom around the point in the middle of the screen
        transform = self.transform()
        transform.reset()
        transform.scale(self.zoom_factor, self.zoom_factor)
        self.setTransform(transform)
        if self.view_center is not None:
            self.centerOn(self.view_center)

    def mousePressEvent(self, event: QMouseEvent):
        """ Handle mouse press event for dragging """
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.last_mouse_pos = event.pos()
        elif event.button() == Qt.MiddleButton:
            self.zoom_reset()
        elif event.button() == Qt.RightButton:
            self.start_scrub(event.pos().x())

    def mouseMoveEvent(self, event: QMouseEvent):
        """ Handle mouse move event for dragging """
        if self.scrubbing:
            self.scrub_to(event.pos().x())
        if self.dragging:
            # Calculate how much the mouse moved
            delta = event.pos() - self.last_mouse_pos
            self.last_mouse_pos = event.pos()

            # Move the picture with the mouse, without any limit
            self.view_center -= QPointF(delta.x(), delta.y()) / self.zoom_factor
            self._is_home = False
            self.centerOn(self.view_center)

    def mouseReleaseEvent(self, event: QMouseEvent):
        """ Handle mouse release event to stop dragging """
        if event.button() == Qt.LeftButton:
            self.dragging = False
        elif event.button() == Qt.RightButton:
            self.end_scrub()

    # Right-drag frame seek. Public: the enlarged scoreboard covering the
    # video forwards its right-drags here too.
    def start_scrub(self, x):
        if not self.RIGHT_DRAG_SEEK:
            return
        self.scrubbing = True
        self._scrub_x = x
        self._scrub_position = self.mediaPlayer.position()
        self.pause_video()

    def end_scrub(self):
        self.scrubbing = False

    def scrub_to(self, x):
        """One frame per SCRUB_PX_PER_FRAME pixels of horizontal movement
        (right = forward). Counts from its own position, not the player's,
        which lags behind while seeks are still being applied."""
        steps = int((x - self._scrub_x) / self.SCRUB_PX_PER_FRAME)
        if steps == 0:
            return
        self._scrub_x += steps * self.SCRUB_PX_PER_FRAME
        frame_ms = 1000 / self.camera_manager.fps
        duration = self.mediaPlayer.duration()
        position = self._scrub_position + steps * frame_ms
        if duration > 0:
            position = min(position, duration)
        self._scrub_position = max(0.0, position)
        self.seek(self._scrub_position)

    def _on_player_error(self, code=None):
        # Only errorString() here: on PyQt5 `error` is shadowed by the signal.
        log.error(f"Replay player error: {self.mediaPlayer.errorString()} "
                  f"(code {code}) file={self._current_path}")

    def statusChanged(self, status):
        if status in (QMediaPlayer.InvalidMedia, QMediaPlayer.StalledMedia):
            log.error(f"Replay media status {'InvalidMedia' if status == QMediaPlayer.InvalidMedia else 'StalledMedia'} "
                      f"file={self._current_path} — file unfinalized (missing AVI index) or empty?")
        if status == QMediaPlayer.EndOfMedia:
            #load back media
            self.load_video(self.filename, self.mediaPlayer.duration())
            self.mediaPlayer.play()
            self.mediaPlayer.pause()

    def seek(self, position):
        """Single entry point for every camera seek, so the scoreboard follows."""
        position = max(0, int(position))
        self.mediaPlayer.setPosition(position)
        self.seeked.emit(position)

    def play_video(self):
        if self.mediaPlayer.position() == self.mediaPlayer.duration():
            self.seek(0)
        self.mediaPlayer.play()

    def pause_video(self):
        self.mediaPlayer.pause()

    def set_position(self, position):
        self.seek(position)

    def frame_forward(self):
        current_position = self.mediaPlayer.position()
        self.seek(current_position + 1000 / self.camera_manager.fps)

    def frame_backward(self):
        current_position = self.mediaPlayer.position()
        self.seek(current_position - 1000 / self.camera_manager.fps)

    def sec_forward(self):
        current_position = self.mediaPlayer.position()
        self.seek(current_position + 1000)

    def sec_backward(self):
        current_position = self.mediaPlayer.position()
        self.seek(current_position - 1000)

    def load_video(self, filename, position=None):
        self.filename = filename
        path = self.camera_manager.get_filepath(filename, self.segments)
        if path != self._current_path:
            size = os.path.getsize(path) if os.path.exists(path) else -1
            log.log(logging.INFO if size > 0 else logging.ERROR,
                    f"Replay load camera {filename} segment {self.segments}: "
                    f"{'MISSING' if size < 0 else f'{size / 1e6:.1f} MB'} {path}")
        self._current_path = path
        self.mediaPlayer.setMedia(QMediaContent(QUrl.fromLocalFile(path)))

        self.mediaPlayer.play()
        self.mediaPlayer.pause()

    def keyPressEvent(self, event):
        # Ignore all key events
        event.ignore()

    def set_segments(self, segments):
        self.segments = segments


class _FixedVideoView(QGraphicsView):
    """Plain (non-zoomable) video surface painted by Qt itself.

    QVideoWidget is NOT used on purpose: on X11 it draws through a hardware
    overlay, and the full-screen camera view repainting underneath it every
    frame painted over that overlay (dark rectangle wherever the scoreboard
    overlapped the camera picture)."""

    def __init__(self):
        super().__init__()
        self.scene = QGraphicsScene(self)
        self.item = QGraphicsVideoItem()
        self.item.setAspectRatioMode(Qt.KeepAspectRatio)
        self.scene.addItem(self.item)
        self.setScene(self.scene)
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet("QGraphicsView { background: transparent; border: none; }")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setInteractive(False)

    def resizeEvent(self, event):
        size = QSizeF(self.viewport().width(), self.viewport().height())
        self.item.setSize(size)
        self.scene.setSceneRect(QRectF(QPointF(0, 0), size))
        super().resizeEvent(event)

    def wheelEvent(self, event):
        event.ignore()


class ScoreboardPlayer(QStackedWidget):
    clicked = pyqtSignal()

    """Read-only player for the recorded scoreboard of one segment.

    It never drives anything itself: ReplayScreen tells it which segment to
    load, when to play/pause, and where to be. The scoreboard file is recorded
    in the same GStreamer pipeline as the cameras, so camera position X ms is
    scoreboard position X ms — no offset math needed.
    """

    WIDTH  = 360
    HEIGHT = round(WIDTH * 9 / 16)    # 203 — 16:9, matches the recorded 480x270

    # While playing, small drift is normal (two independent decoders). Only
    # re-seek once it's visible — ~3–4 frames at 30 fps.
    DRIFT_TOLERANCE_MS = 120

    def __init__(self, parent=None):
        super().__init__(parent)
        self.camera_manager: CameraManager = Injector.find(CameraManager)

        # Not a fixed size: a click enlarges it (see ReplayScreen.toggle_scoreboard)
        self.resize(self.WIDTH, self.HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        # No frame / box of its own: only the scoreboard picture floats over
        # the camera video.
        self.setStyleSheet("QStackedWidget { background: transparent; border: none; }")

        self.video = _FixedVideoView()
        self.addWidget(self.video)

        self.placeholder = QLabel("No scoreboard recording")
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setStyleSheet(f"color: {COLORS['text_secondary']}; font-size: 12px;"
                                       " background: rgba(0, 0, 0, 120);")
        self.addWidget(self.placeholder)
        # Clicks land on the inner video view / placeholder: catch them there
        for widget in (self.video.viewport(), self.placeholder):
            widget.installEventFilter(self)

        self.player = QMediaPlayer(self, QMediaPlayer.VideoSurface)
        self.player.setVideoOutput(self.video.item)
        self.player.setMuted(True)
        self.player.mediaStatusChanged.connect(self._status_changed)
        self.player.seekableChanged.connect(self._seekable_changed)

        self._loaded = False
        self._url = None
        self._pending_position = None

        self.setCurrentWidget(self.placeholder)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.clicked.emit()
            return True
        return False

    # ------------------------------------------------------------------ loading

    def load_segment(self, segment):
        self._pending_position = None
        if not self.camera_manager.has_scoreboard_recording(segment):
            self._loaded = False
            self._url = None
            self.player.setMedia(QMediaContent())
            self.setCurrentWidget(self.placeholder)
            return

        path = self.camera_manager.get_scoreboard_filepath(segment)
        log.info(f"Replay load scoreboard segment {segment}: {os.path.getsize(path) / 1e6:.1f} MB {path}")
        self._url = QUrl.fromLocalFile(path)
        self._loaded = True
        self._reload()
        self.setCurrentWidget(self.video)

    def _reload(self):
        self.player.setMedia(QMediaContent(self._url))
        self.player.play()
        self.player.pause()

    def _status_changed(self, status):
        # Same trick the camera player uses: after EndOfMedia the media has to
        # be reloaded before it can seek again. Park it on its last frame.
        if status == QMediaPlayer.EndOfMedia and self._loaded:
            self._pending_position = self.player.duration()
            self._reload()

    def _seekable_changed(self, seekable):
        if seekable and self._pending_position is not None:
            self.player.setPosition(self._pending_position)
            self._pending_position = None

    # ------------------------------------------------------------------ control

    def sync(self, position_ms, force=False):
        """Move to position_ms. `force` for explicit seeks (exact frame);
        otherwise only correct drift beyond DRIFT_TOLERANCE_MS."""
        if not self._loaded:
            return

        target = max(0, int(position_ms))
        duration = self.player.duration()
        if duration > 0:
            target = min(target, duration)

        if not self.player.isSeekable():
            # Still loading — apply once it becomes seekable.
            self._pending_position = target
            return

        if force or abs(self.player.position() - target) > self.DRIFT_TOLERANCE_MS:
            self.player.setPosition(target)

    def set_playing(self, playing):
        if not self._loaded:
            return
        if playing:
            self.player.play()
        else:
            self.player.pause()


def _rgba(hex_color, alpha):
    """'#2F6FE4', 0.2 -> 'rgba(47, 111, 228, 51)' for Qt stylesheets."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r}, {g}, {b}, {int(alpha * 255)})"


class ClickSeekSlider(QSlider):
    """Clicking anywhere on the groove jumps there (and keeps dragging from
    there), instead of QSlider's default page step towards the click."""

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or self.maximum() <= self.minimum():
            return super().mousePressEvent(event)
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        x = event.pos().x() - groove.x() - handle.width() // 2
        span = groove.width() - handle.width()
        value = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), x, span)
        self.setValue(value)
        # The handle is now under the mouse: the base class starts a normal drag
        # (sliderPressed -> pause, sliderReleased -> resume).
        super().mousePressEvent(event)
        self.sliderMoved.emit(value)


class ReplayScreen(QWidget):
    """Camera video full screen behind everything. On top of it: the recorded
    scoreboard (top right, always shown), the segment buttons (top left) and
    the seek slider (bottom bar). The segment buttons and the slider hide after
    a few seconds without mouse movement and come back only on mouse movement
    (keyboard / ShuttleXpress shortcuts never show them)."""

    AUTO_HIDE_MS = 2500
    FADE_MS = 200
    MARGIN = 16
    BAR_HEIGHT = 40

    OVERLAY_STYLE = f"""
        QFrame#overlay, QFrame#bottomBar {{
            background: transparent;
            border: none;
        }}
        QPushButton {{
            background-color: rgba(0, 0, 0, 90);
            border: 1px solid rgba(255, 255, 255, 70);
            border-radius: 6px;
            padding: 0;
        }}
        QPushButton:hover {{
            background-color: {COLORS['accent']};
            border-color: {COLORS['accent']};
        }}
        QPushButton:disabled {{
            background-color: rgba(255, 255, 255, 10);
            border-color: rgba(255, 255, 255, 20);
        }}
        QSlider {{
            background: transparent;
        }}
        QSlider::groove:horizontal {{
            height: 6px;
            background: rgba(255, 255, 255, 110);
            border-radius: 3px;
        }}
        QSlider::sub-page:horizontal {{
            background: {COLORS['accent']};
            border-radius: 3px;
        }}
        QSlider::handle:horizontal {{
            background: white;
            width: 16px;
            height: 16px;
            margin: -5px 0;
            border-radius: 8px;
        }}
    """

    def __init__(self):
        super().__init__()
        self.camera_manager: CameraManager = Injector.find(CameraManager)

        self.current_page = 1

        # --- background: the camera video, full screen ---
        self.videoWidget = ZoomableVideoWidget(0)
        self.videoWidget.mediaPlayer.setPlaylist = QMediaPlaylist()
        # Default is 1000 ms while playing — too coarse to catch scoreboard drift.
        self.videoWidget.mediaPlayer.setNotifyInterval(100)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(self.videoWidget)

        # --- top left: previous / next segment ---
        self.segment_bar = QFrame(self)
        self.segment_bar.setObjectName("overlay")
        self.segment_bar.setStyleSheet(self.OVERLAY_STYLE)
        segment_layout = QHBoxLayout(self.segment_bar)
        segment_layout.setContentsMargins(0, 0, 0, 0)
        segment_layout.setSpacing(6)

        self.segmentBack = QPushButton()
        self.segmentBack.setIcon(self.style().standardIcon(QStyle.SP_ArrowBack))
        self.segmentBack.clicked.connect(self.seg_back)
        self.segmentNext = QPushButton()
        self.segmentNext.setIcon(self.style().standardIcon(QStyle.SP_ArrowForward))
        self.segmentNext.clicked.connect(self.seg_next)
        for button in (self.segmentBack, self.segmentNext):
            button.setFixedSize(30, 30)
            button.setIconSize(button.size() * 0.6)
            segment_layout.addWidget(button)

        # What the coach asked for (the clicked request button(s)), as small
        # labels in the button colours next to the segment buttons.
        self.translations: TranslationManager = Injector.find(TranslationManager)
        self.requests = []
        self.request_labels = []
        self.request_layout = QHBoxLayout()
        self.request_layout.setContentsMargins(6, 0, 0, 0)
        self.request_layout.setSpacing(6)
        segment_layout.addLayout(self.request_layout)
        self.translations.language_changed.connect(lambda _: self._show_requests())

        # --- bottom: seek slider only ---
        self.bottom_bar = QFrame(self)
        self.bottom_bar.setObjectName("bottomBar")
        self.bottom_bar.setStyleSheet(self.OVERLAY_STYLE)
        bar_layout = QHBoxLayout(self.bottom_bar)
        bar_layout.setContentsMargins(24, 0, 24, 0)

        self.slider = ClickSeekSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self.set_position)
        self.slider.sliderPressed.connect(self.sliderPressed)
        self.slider.sliderReleased.connect(self.sliderReleased)
        bar_layout.addWidget(self.slider)

        # --- top right: recorded scoreboard, synced to the camera player ---
        self.scoreboard = ScoreboardPlayer(self)
        # Click = big in the middle (the referee shows the scoreboard to the
        # coaches), click again = back to the corner.
        self.scoreboard_big = False
        self.scoreboard.clicked.connect(self.toggle_scoreboard)
        # The (enlarged) scoreboard covers the video: its right-drags still
        # seek frames, like on the video itself.
        self.scoreboard.video.viewport().installEventFilter(self)
        self.scoreboard.placeholder.installEventFilter(self)
        self._scoreboard_anim = QPropertyAnimation(self.scoreboard, b"geometry", self)
        self._scoreboard_anim.setDuration(220)
        self._scoreboard_anim.setEasingCurve(QEasingCurve.OutCubic)

        # --- auto-hide of the segment buttons and the slider ---
        self.auto_hidden = [self.segment_bar, self.bottom_bar]
        self._fades = []
        for widget in self.auto_hidden:
            effect = QGraphicsOpacityEffect(widget)
            effect.setOpacity(1.0)
            widget.setGraphicsEffect(effect)
            fade = QPropertyAnimation(effect, b"opacity", self)
            fade.setDuration(self.FADE_MS)
            fade.finished.connect(lambda w=widget, e=effect: w.setVisible(e.opacity() > 0))
            self._fades.append(fade)
        self.overlays_shown = True
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.setInterval(self.AUTO_HIDE_MS)
        self.hide_timer.timeout.connect(self._auto_hide)
        # Mouse movement anywhere over the video brings the controls back
        self.videoWidget.viewport().setMouseTracking(True)
        self.videoWidget.viewport().installEventFilter(self)

        # Replay is driven by the keyboard / ShuttleXpress (keys handled in
        # MainWindow.keyPressEvent). A focused control kept the keys for itself:
        # after clicking the slider, Left/Right moved the slider instead of
        # stepping frames; a clicked button took Space and the arrows.
        self.setFocusPolicy(Qt.NoFocus)
        for child in self.findChildren(QWidget):
            child.setFocusPolicy(Qt.NoFocus)

        self.videoWidget.mediaPlayer.stateChanged.connect(self.mediastate_changed)
        self.videoWidget.mediaPlayer.positionChanged.connect(self.position_changed)
        self.videoWidget.mediaPlayer.durationChanged.connect(self.duration_changed)
        self.videoWidget.mediaPlayer.seekableChanged.connect(self.seekable_changed)
        self.videoWidget.mediaPlayer.mediaStatusChanged.connect(self._media_status_changed)
        # Exact-frame follow for every explicit seek (slider, frame/second steps,
        # camera switch restore, segment load).
        self.videoWidget.seeked.connect(lambda pos: self.scoreboard.sync(pos, force=True))

        self.isPlaying = False
        self.duration = 0
        self.position = None
        self._start_pending = False
        self._new_media_loading = False

    # ------------------------------------------------------------------ overlays

    def resizeEvent(self, event):
        super().resizeEvent(event)
        m = self.MARGIN
        self.bottom_bar.setGeometry(0, self.height() - self.BAR_HEIGHT, self.width(), self.BAR_HEIGHT)
        self.segment_bar.adjustSize()
        self.segment_bar.move(m, m)
        self._scoreboard_anim.stop()
        self.scoreboard.setGeometry(self._scoreboard_rect())
        for widget in (self.bottom_bar, self.segment_bar, self.scoreboard):
            widget.raise_()

    SCOREBOARD_BIG_FRACTION = 0.8   # of the screen, when enlarged

    def _scoreboard_rect(self):
        """Corner (small) or centre (big) position of the scoreboard."""
        w, h = ScoreboardPlayer.WIDTH, ScoreboardPlayer.HEIGHT
        if not self.scoreboard_big:
            return QRect(self.width() - w - self.MARGIN, self.MARGIN, w, h)
        big_w = min(self.width() * self.SCOREBOARD_BIG_FRACTION,
                    self.height() * self.SCOREBOARD_BIG_FRACTION * w / h)
        big_h = big_w * h / w
        return QRect(int((self.width() - big_w) / 2), int((self.height() - big_h) / 2),
                     int(big_w), int(big_h))

    def toggle_scoreboard(self, big=None):
        self.scoreboard_big = (not self.scoreboard_big) if big is None else big
        log.info(f"scoreboard {'enlarged' if self.scoreboard_big else 'back to the corner'}")
        self._scoreboard_anim.stop()
        self._scoreboard_anim.setStartValue(self.scoreboard.geometry())
        self._scoreboard_anim.setEndValue(self._scoreboard_rect())
        self.scoreboard.raise_()
        self._scoreboard_anim.start()

    def _scoreboard_scrub_event(self, obj, event):
        """Right-button press/drag/release on the scoreboard -> frame seek.
        Returns True when the event was used."""
        if obj not in (self.scoreboard.video.viewport(), self.scoreboard.placeholder):
            return False
        video = self.videoWidget
        t = event.type()
        if t == QEvent.MouseButtonPress and event.button() == Qt.RightButton:
            video.start_scrub(event.globalPos().x())
            return True
        if t == QEvent.MouseMove and video.scrubbing:
            video.scrub_to(event.globalPos().x())
            return True
        if t == QEvent.MouseButtonRelease and event.button() == Qt.RightButton:
            video.end_scrub()
            return True
        return False

    def eventFilter(self, obj, event):
        if self._scoreboard_scrub_event(obj, event):
            return True
        # Mouse movement shows the controls - except while scrubbing frames
        # with the right button (they would cover the picture being judged).
        if event.type() == QEvent.MouseMove and not event.buttons() & Qt.RightButton:
            self.reveal()
        return False

    def reveal(self):
        """Show the auto-hidden controls (and the cursor) and restart the timer."""
        self.videoWidget.viewport().unsetCursor()
        if not self.overlays_shown:
            self.overlays_shown = True
            self._fade(1.0)
        self.hide_timer.start()

    def _auto_hide(self):
        # Never pull the controls away from under the mouse or mid-drag
        if self.slider.isSliderDown() or any(w.underMouse() for w in self.auto_hidden):
            self.hide_timer.start()
            return
        self.overlays_shown = False
        self._fade(0.0)
        self.videoWidget.viewport().setCursor(Qt.BlankCursor)

    def _fade(self, target):
        for widget, fade in zip(self.auto_hidden, self._fades):
            fade.stop()
            if target > 0:
                widget.setVisible(True)
            fade.setStartValue(widget.graphicsEffect().opacity())
            fade.setEndValue(target)
            fade.start()

    # Method to play or pause the video
    def play_video(self):
        if self.videoWidget.mediaPlayer.state() == QMediaPlayer.PlayingState:
            self.videoWidget.pause_video()
            self.isPlaying = False
        else:
            self.videoWidget.play_video()
            self.isPlaying = True

    # Method to handle changes in media player state (playing or paused)
    def mediastate_changed(self, state):
        playing = state == QMediaPlayer.PlayingState

        # Scoreboard mirrors the camera player's play/pause, then snaps to it.
        self.scoreboard.set_playing(playing)
        self.scoreboard.sync(self.videoWidget.mediaPlayer.position(), force=not playing)

    # Method to handle changes in video position
    def position_changed(self, position):
        self.slider.setValue(position)
        self.scoreboard.sync(position)

    # Method to set the video position
    def set_position(self, position):
        self.videoWidget.set_position(position)

    def seekable_changed(self, *_):
        self._apply_start_position()

    def _media_status_changed(self, status):
        if status == QMediaPlayer.LoadingMedia and self._start_pending:
            self._new_media_loading = True
        self._apply_start_position()

    def _expect_new_media(self):
        """Call right before loading a file into the camera player."""
        self._start_pending = True
        self._new_media_loading = False

    def _apply_start_position(self):
        """After a load: go to the remembered position (camera switch) or,
        for a fresh replay, replay_start_from_end_s before the end. Waits
        until the player is seekable AND knows the new file's duration - the
        player can report seekable first, and the old code then seeked to
        "0 - N s" (= the start) or used the previous file's duration -, and
        until the file finished loading."""
        player = self.videoWidget.mediaPlayer
        # A seek sent while the file is still loading is dropped by the
        # player when loading finishes (first replay opened at 0 s).
        # Right after a load the player still reports the PREVIOUS file as
        # loaded/seekable: only act once the new file went through Loading.
        loaded = player.mediaStatus() in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia)
        if (not self._start_pending or not self._new_media_loading
                or not player.isSeekable() or not loaded):
            return
        if self.position:
            target = self.position
        else:
            duration = player.duration()
            if duration <= 0:
                return          # duration_changed calls back here
            # Open shortly before the end (the incident just happened); the
            # lead time is a core setting.
            back_ms = int(float(self.camera_manager.replay_start_from_end_s) * 1000)
            target = max(0, duration - back_ms)
        self._start_pending = False
        self.set_position(target)


    # Method to handle changes in video duration
    def duration_changed(self, duration):
        self.slider.setRange(0, duration)
        self.duration = duration
        self._apply_start_position()

    def sliderPressed(self):
        self.isPlayingOnSlide = False
        if self.videoWidget.mediaPlayer.state() == QMediaPlayer.PlayingState:
            self.isPlayingOnSlide = True

        self.videoWidget.pause_video()

    def sliderReleased(self):
        if self.isPlayingOnSlide:
            self.videoWidget.play_video()

        self.scoreboard.sync(self.videoWidget.mediaPlayer.position(), force=True)

    def frame_forward(self):
        self.videoWidget.frame_forward()

    def frame_backward(self):
        self.videoWidget.frame_backward()

    def sec_forward(self):
        self.videoWidget.sec_forward()

    def sec_backward(self):
        self.videoWidget.sec_backward()

    # Change camera angle
    def next_page(self):
        self.current_page += 1
        if self.current_page == self.camera_manager.camera_count +1: self.current_page = 1
        self.position = self.videoWidget.mediaPlayer.position()
        self._expect_new_media()
        self.videoWidget.load_video(self.current_page, self.videoWidget.mediaPlayer.position())
        if self.isPlaying:
            self.videoWidget.play_video()
        # Scoreboard is shared by all cameras — it is NOT reloaded here; it
        # follows when seekable_changed restores self.position on the camera.

    def seg_back(self):
        self.update_seg(self.videoWidget.segments - 1)

    def seg_next(self):
        self.update_seg(self.videoWidget.segments + 1)

    def update_seg(self, segments, position=None):
        self.segmentNext.setDisabled(self.camera_manager.segments <= segments)
        self.segmentBack.setDisabled(segments <= 0)
        self.videoWidget.set_segments(segments)
        self.position = None
        self._expect_new_media()
        # Opening the replay / changing segment: zoom 1x, picture centred
        self.videoWidget.zoom_reset()
        self.scoreboard.load_segment(segments)
        self.videoWidget.load_video(1, position)
        self.current_page = 1

    def set_requests(self, requests):
        """[(side, reason), ...] from the main screen; [] when the replay was
        opened another way (replay key, core)."""
        self.requests = list(requests or [])
        self._show_requests()

    def _show_requests(self):
        from interface.main_screen import SIDE_COLORS
        for label in self.request_labels:
            self.request_layout.removeWidget(label)
            label.deleteLater()
        self.request_labels = []
        for side, reason in self.requests:
            # coloured by WHICH coach asked (blue/red), unofficial review amber
            color = "amber" if side == "none" else side
            c = SIDE_COLORS.get(color, SIDE_COLORS["blue"])
            # one line: a hyphen at a line break joins the word ("Zeit-\nproblem")
            text = self.translations.tr(reason).replace("-\n", "").replace("\n", " ")
            label = QLabel(text)
            label.setStyleSheet(f"""
                QLabel {{
                    background-color: {_rgba(c['base'], 0.22)};
                    color: white;
                    border: 1px solid {c['base']};
                    border-radius: 6px;
                    padding: 0 10px;
                    font-size: 15px;
                    font-weight: 700;
                }}
            """)
            label.setFixedHeight(30)
            # Measure with the stylesheet applied, or a label added while the
            # bar is visible collapses to a sliver.
            label.ensurePolished()
            label.setFixedWidth(label.sizeHint().width())
            self.request_layout.addWidget(label)
            label.show()   # a layout ignores not-yet-shown widgets when sizing
            self.request_labels.append(label)
        self.segment_bar.layout().activate()
        self.segment_bar.adjustSize()

    def start(self):
        if self.scoreboard_big:          # every replay starts with it in the corner
            self.scoreboard_big = False
            self._scoreboard_anim.stop()
            self.scoreboard.setGeometry(self._scoreboard_rect())
        self.position = None
        self.update_seg(self.camera_manager.segments)
        self.reveal()

    def stop_video(self):
        pass