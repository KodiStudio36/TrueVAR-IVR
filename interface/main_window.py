# interface/main_window.py
from PyQt5.QtWidgets import QMainWindow, QStackedWidget, QLabel, QWidget
from PyQt5.QtCore import QTimer, Qt, pyqtSlot
from PyQt5.QtGui import QKeySequence, QFont
from interface.main_screen import MainScreen
from interface.settings_screen import SettingsScreen
from interface.replay_screen import ReplayScreen
from interface.styles import APP_STYLESHEET, COLORS
from interface.alert_banner import AlertBanner
from time import time
import logging

from app.injector import Injector
from app.key_bind_manager import KeyBindManager
from app.main_manager import MainManager
from app.camera_manager import CameraManager
from app.detection_manager import DetectionManager
from app.translations import STRINGS

log = logging.getLogger(__name__)

SCREEN_NAMES = {0: "main", 1: "settings", 2: "replay"}

# Record key: start/stop needs two presses within this window (a single
# accidental press used to start/stop the recording mid-fight).
DOUBLE_TAP_S = 0.8
# After a toggle, presses are ignored for this long (start/stop takes a moment
# and a third press must not arm the next toggle right away).
RECORD_COOLDOWN_S = 1.5

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self.key_bind_manager: KeyBindManager = Injector.find(KeyBindManager)
        self.hub: MainManager = Injector.find(MainManager)
        self.camera_manager: CameraManager = Injector.find(CameraManager)

        self.last_replay_time = 0.0
        self.last_record_time = 0.0
        self.last_record_tap = 0.0
        self.last_mirror_time = 0.0

        # Recording lifecycle (see start_recording / stop_recording):
        #   session_ended       the match is over (stopped after the winner, or by
        #                       a core stop): closing a replay must NOT resume
        #   suspended           recording paused while the core rebuilds its pipeline
        #   resume_after_replay closing the replay continues recording (new segment)
        self.session_ended = False
        self.suspended = False
        self.resume_after_replay = False

        # External screen state (pushed by the core) and whether we've asked
        # the livestream for a close-up of the replay.
        self.is_mirror = False
        self.closeup_active = False

        # Apply the shared modern dark theme app-wide
        self.setStyleSheet(APP_STYLESHEET)

        # Create the stacked layout
        self.stacked_widget = QStackedWidget(self)

        # Create instances of each screen
        self.main_screen = MainScreen()
        self.settings_screen = SettingsScreen()
        self.replay_screen = ReplayScreen()
        self.current_screen = 0

        self.screen_manager: MainManager = Injector.find(MainManager)
        self.screen_manager.show_settings_signal.connect(self.show_settings)
        self.screen_manager.hide_settings_signal.connect(self.hide_settings)
        self.screen_manager.show_replay_signal.connect(self.show_replay)
        # requests = [(side, reason), ...]: not used by the replay yet
        self.main_screen.replay_requested.connect(self._user_open_replay)
        self.screen_manager.hide_replay_signal.connect(self.hide_replay)
        
        self.screen_manager.toggle_recording_signal.connect(self.toggle_recording)
        self.screen_manager.start_recording_signal.connect(self._on_core_start_recording)
        self.screen_manager.stop_recording_signal.connect(self._on_core_stop_recording)
        self.screen_manager.suspend_recording_signal.connect(self.suspend_recording)
        self.screen_manager.resume_recording_signal.connect(self.resume_recording)
        self.screen_manager.mirror_changed_signal.connect(self.update_screen_indicator)
        self.screen_manager.state_provider = self.get_state

        # Match end: the core sends stop_recording with delay_s after the winner.
        self.delayed_stop_timer = QTimer(self)
        self.delayed_stop_timer.setSingleShot(True)
        self.delayed_stop_timer.timeout.connect(self._on_delayed_stop)

        self.stacked_widget.addWidget(self.main_screen)
        self.stacked_widget.addWidget(self.settings_screen)
        self.stacked_widget.addWidget(self.replay_screen)

        self.stacked_widget.setCurrentWidget(self.main_screen)

        self.screen_indicator_label = QLabel("Mirroring the screen", self)
        self.screen_indicator_label.setAlignment(Qt.AlignCenter)
        self.screen_indicator_label.setFont(QFont("Segoe UI", 10, QFont.DemiBold))
        self.screen_indicator_label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS['text_primary']};
                background-color: {COLORS['bg_card']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 6px 14px;
            }}
        """)
        self.screen_indicator_label.setVisible(False) # Start hidden
        
        self.toast_label = QLabel("", self)
        self.toast_label.setAlignment(Qt.AlignCenter)
        self.toast_label.setFont(QFont("Segoe UI", 13, QFont.DemiBold))
        self.toast_label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS['text_primary']};
                background-color: rgba(32, 36, 43, 0.95);
                border: 1px solid {COLORS['border']};
                border-radius: 10px;
                padding: 12px 20px;
            }}
        """)
        self.toast_label.setVisible(False)

        self.setCentralWidget(self.stacked_widget)

        # Problem alerts (yellow banner, main screen only: it would cover the
        # replay and the settings the operator uses to fix the problem)
        # While an alert is up, a see-through black layer covers the main
        # screen: it dims it and swallows the clicks, so no request button can
        # open the replay. (The settings key still works.)
        self.alert_dim = QWidget(self)
        self.alert_dim.setAttribute(Qt.WA_StyledBackground, True)
        self.alert_dim.setStyleSheet("background-color: rgba(0, 0, 0, 170);")
        self.alert_dim.hide()
        self.alert_banner = AlertBanner(self)
        self.detection: DetectionManager = Injector.find(DetectionManager)
        self.detection.alerts_changed.connect(self.update_alert_banner)
        self.stacked_widget.currentChanged.connect(lambda _: self.update_alert_banner())
        self.detection.start()

        # TODO: self.toggle_fullscreen()

        self.resizeEvent(None)

    def show_main(self):
        self.stacked_widget.setCurrentWidget(self.main_screen)

    def keyPressEvent(self, event):
        key_sequence = QKeySequence(event.modifiers() | event.key())
        current_time = time()

        if key_sequence == QKeySequence("F11"):
            self.toggle_fullscreen()

        if key_sequence == QKeySequence(self.key_bind_manager.settings_key):
            if self.current_screen == 0:
                self.show_settings()

            elif self.current_screen == 1:
                self.hide_settings()

        if key_sequence == QKeySequence(self.key_bind_manager.replay_key):
            if current_time - self.last_replay_time >= 2.0:
                if self.current_screen == 0:
                    self._user_open_replay()

                elif self.current_screen == 2:
                    self.hide_replay()
                    # Closed with the key: the coaches stop seeing the screen.
                    if self.is_mirror:
                        log.info("replay closed with the key -> stop mirroring the screen")
                        self.hub.stop_mirroring()

                self.last_replay_time = current_time

        if (key_sequence == QKeySequence(self.key_bind_manager.record_key)
                and self.current_screen == 0 and not event.isAutoRepeat()):
            if not self.camera_manager.auto_record:
                self._record_key_tapped(current_time)
            else:
                self.show_toast_message("Manual recording disabled (Auto-Record is ON)")

        if key_sequence == QKeySequence(self.key_bind_manager.toggle_external_screen_key):
            # Mirror <-> extended on the external screen. The core answers with
            # mirror_changed, which updates the badge and the livestream closeup.
            if current_time - self.last_mirror_time >= 1.0:
                self.hub.toggle_external_screen()
                self.last_mirror_time = current_time
                
        if key_sequence == QKeySequence(self.key_bind_manager.next_camera_key) and self.current_screen == 2:
            self.replay_screen.next_page()

        if key_sequence == QKeySequence(self.key_bind_manager.play_pause_key) and self.current_screen == 2:
            self.replay_screen.play_video()

        if key_sequence == QKeySequence(self.key_bind_manager.frame_forward_key) and self.current_screen == 2:
            self.replay_screen.frame_forward()

        if key_sequence == QKeySequence(self.key_bind_manager.frame_backward_key) and self.current_screen == 2:
            self.replay_screen.frame_backward()

        if key_sequence == QKeySequence(self.key_bind_manager.second_forward_key) and self.current_screen == 2:
            self.replay_screen.sec_forward()

        if key_sequence == QKeySequence(self.key_bind_manager.second_backward_key) and self.current_screen == 2:
            self.replay_screen.sec_backward()

        if key_sequence == QKeySequence(self.key_bind_manager.reset_zoom_key) and self.current_screen == 2:
            self.replay_screen.videoWidget.zoom_reset()

    # Every screen/recording action below can be reached from the keyboard AND
    # from a core WebSocket command (start_recording on START_FIGHT, show_replay
    # on the scoreboard's IVR request, ...). The WS path has no debounce and no
    # screen check of its own, so each action validates the current state and
    # logs what it did or why it refused.

    def _record_key_tapped(self, now):
        """Start/stop recording needs a double tap of the record key."""
        if now - self.last_record_time < RECORD_COOLDOWN_S:
            return
        if now - self.last_record_tap <= DOUBLE_TAP_S:
            self.last_record_tap = 0.0
            self.last_record_time = now
            self.toast_label.setVisible(False)
            log.info(f"record key double tap -> toggle recording ({self._state()})")
            self.toggle_recording()
            return
        self.last_record_tap = now
        action = "stop" if self.camera_manager.is_recording else "start"
        key = self.key_bind_manager.record_key
        self.show_toast_message(f"Press {key} again to {action} recording",
                                duration_ms=int(DOUBLE_TAP_S * 1000))

    def _state(self):
        cam = self.camera_manager
        return (f"screen={SCREEN_NAMES.get(self.current_screen, self.current_screen)} "
                f"recording={cam.is_recording} match={cam.match_id} segment={cam.segments}"
                f"{' suspended' if self.suspended else ''}{' ended' if self.session_ended else ''}")

    def get_state(self) -> dict:
        """Sent to the core on every connect (runs on the WS thread: reads only)."""
        cam = self.camera_manager
        return {
            "is_recording": bool(cam.is_recording),
            "fight_num": cam.fight_num,
            "match_id": cam.match_id,
            "segment": cam.segments,
            "screen": SCREEN_NAMES.get(self.current_screen, str(self.current_screen)),
            "suspended": self.suspended,
            "session_ended": self.session_ended,
            "stop_pending": self.delayed_stop_timer.isActive(),
        }

    def show_settings(self):
        if self.current_screen == 2:
            # Settings on top of an open replay left the replay "open" forever:
            # replay_closed was never sent and recording never resumed.
            log.warning(f"show_settings refused: replay is open ({self._state()})")
            self.show_toast_message("Close the replay first")
            return
        if self.suspended:
            log.info(f"show_settings refused: recording suspended for a core pipeline rebuild ({self._state()})")
            self.show_toast_message("Settings can't be open while recording")
            return
        if not self.camera_manager.is_recording:
            log.info(f"show_settings ({self._state()})")
            self.settings_screen.start()
            self.stacked_widget.setCurrentWidget(self.settings_screen)
            self.current_screen = 1
        else:
            log.info(f"show_settings refused: recording ({self._state()})")
            self.show_toast_message("Settings can't be open while recording")

    def hide_settings(self):
        if self.current_screen != 1:
            # From WS this used to jump from the replay to main without resuming
            # recording or telling the core the replay closed.
            log.warning(f"hide_settings ignored: settings not open ({self._state()})")
            return
        log.info(f"hide_settings ({self._state()})")
        self.settings_screen.stop()
        self.show_main()
        self.current_screen = 0

    def show_replay(self, requests=None):
        """requests: [(side, reason), ...] when opened from the request
        buttons - shown on the replay screen. None from the key / the core."""
        if self.current_screen == 2:
            log.info(f"show_replay ignored: already open ({self._state()})")
            return
        if self.current_screen == 1:
            log.warning(f"show_replay refused: settings are open ({self._state()})")
            self.show_toast_message("Close the settings first")
            return
        was_recording = self.camera_manager.is_recording
        if was_recording:
            log.info(f"show_replay ({self._state()})")
            self.camera_manager.stop_cameras()
        elif self.camera_manager.has_recording():
            # Recording already stopped (match ended / suspended for a core
            # rebuild): the finished files can still be reviewed.
            log.info(f"show_replay of the finished recording ({self._state()})")
        elif self.camera_manager.load_last_recording():
            # Nothing known in memory (IVR restarted, failed start): open the
            # newest recording on disk instead.
            log.info(f"show_replay of the last recording on disk ({self._state()})")
        else:
            log.warning(f"show_replay refused: nothing recorded ({self._state()})")
            self.show_toast_message("No recording to replay yet")
            return

        # Closing the replay continues the recording only if the match is still on.
        self.resume_after_replay = (was_recording or self.suspended) and not self.session_ended
        self.replay_screen.set_requests(requests or [])
        self.replay_screen.start()
        self.stacked_widget.setCurrentWidget(self.replay_screen)
        self.current_screen = 2
        self.place_screen_indicator()

        # emit start of ivr
        self.screen_manager.notify_replay_opened([
            {"side": side, "reason": reason, "label": STRINGS["en"].get(reason, reason)
                .replace("-\n", "").replace("\n", " ")}
            for side, reason in (requests or [])
        ])
        self.update_closeup()

    def hide_replay(self):
        if self.current_screen != 2:
            # Previously a stray hide_replay started a SECOND recording pipeline on
            # top of the running one (old one leaked, kept recording/holding shm).
            log.warning(f"hide_replay ignored: replay not open ({self._state()})")
            return
        self._leave_replay()
        if self.session_ended or not self.resume_after_replay:
            log.info(f"hide_replay -> recording NOT resumed (match ended / was not recording) ({self._state()})")
            return
        if self.suspended:
            # resume_recording from the core starts it once the pipeline is back
            log.info(f"hide_replay -> recording resumes when the core pipeline is back ({self._state()})")
            return
        log.info(f"hide_replay -> resume recording as a new segment ({self._state()})")
        self.resume_after_replay = False
        self.camera_manager.new_segment()
        self.camera_manager.start_cameras()

    def _leave_replay(self):
        self.show_main()
        self.current_screen = 0
        self.place_screen_indicator()

        # emit end of ivr
        self.screen_manager.notify_replay_closed()
        self.update_closeup()

    def toggle_recording(self):
        if not self.camera_manager.is_recording:
            self.start_recording()
        
        else:
            self.stop_recording()

    # ------------------------------------------------------------------ core-driven lifecycle

    def _on_core_start_recording(self, data: dict):
        """Core: a match was loaded on the scoreboard (NEW_FIGHT)."""
        match_id = data.get("match_id")
        self.start_recording(match_id=str(match_id) if match_id not in (None, "") else None)

    def _on_core_stop_recording(self, data: dict):
        """Core: the winner was decided -> stop after delay_s (0 = now)."""
        match_id = data.get("match_id")
        match_id = str(match_id) if match_id not in (None, "") else None
        cam_match = self.camera_manager.match_id
        if match_id is not None and cam_match is not None and match_id != cam_match:
            log.warning(f"stop_recording for match {match_id} ignored: recording match {cam_match} "
                        f"({self._state()})")
            return
        try:
            delay_s = max(0.0, float(data.get("delay_s") or 0))
        except (TypeError, ValueError):
            delay_s = 0.0
        if delay_s > 0:
            log.info(f"stop_recording scheduled in {delay_s:.1f}s ({self._state()})")
            self.delayed_stop_timer.start(int(delay_s * 1000))
        else:
            self.session_ended = True
            self.stop_recording()

    def _on_delayed_stop(self):
        log.info(f"match end delay elapsed -> stop recording ({self._state()})")
        self.session_ended = True
        self.stop_recording()

    def suspend_recording(self):
        """Core is about to stop its pipeline (shm sockets close). Finalize the
        files NOW, while the sources are still alive, so the AVI index gets
        written; the core waits for recording_suspended before it continues."""
        was_recording = self.camera_manager.is_recording
        if was_recording:
            log.warning(f"suspend_recording: core pipeline rebuild -> finalizing segment ({self._state()})")
            self.camera_manager.stop_cameras()
            self.suspended = True
        else:
            log.info(f"suspend_recording: nothing recording ({self._state()})")
        self.screen_manager.notify_recording_suspended(was_recording)

    def resume_recording(self):
        """Core pipeline is back: continue the suspended recording as a new segment."""
        if not self.suspended:
            log.info(f"resume_recording ignored: not suspended ({self._state()})")
            return
        self.suspended = False
        if self.session_ended:
            log.info(f"resume_recording ignored: match ended ({self._state()})")
            return
        if self.current_screen == 2:
            log.info(f"resume_recording: replay open -> resumes when it closes ({self._state()})")
            self.resume_after_replay = True
            return
        log.info(f"resume_recording -> new segment ({self._state()})")
        self.camera_manager.new_segment()
        self.camera_manager.start_cameras()

    # ------------------------------------------------------------------ start / stop

    def start_recording(self, match_id=None):
        cam = self.camera_manager
        same_match = match_id is not None and match_id == cam.match_id
        if same_match and not self.session_ended:
            # NEW_FIGHT repeated for the running match (scoreboard resent the
            # match data): never wipe its recording.
            log.info(f"start_recording ignored: match {match_id} already in progress ({self._state()})")
            return
        if cam.is_recording and match_id is None:
            log.info(f"start_recording ignored: already recording ({self._state()})")
            return

        # A pending stop belongs to the previous match: it must not stop this one.
        self.delayed_stop_timer.stop()
        if cam.is_recording:
            log.warning(f"start_recording for new match {match_id} while recording match "
                        f"{cam.match_id} -> finalizing the old recording first ({self._state()})")
            cam.stop_cameras()

        if self.current_screen == 2:
            # A new fight started while the last replay was still open. This used
            # to delete the files under the open player and start recording with
            # the replay still shown; closing it later then started a 2nd pipeline.
            log.warning(f"start_recording while replay is open -> closing replay first ({self._state()})")
            self._leave_replay()
        elif self.current_screen == 1:
            log.warning(f"start_recording while settings are open -> closing settings first ({self._state()})")
            self.hide_settings()

        self.session_ended = False
        self.suspended = False
        self.resume_after_replay = False
        cam.release_records()
        cam.reset_segments()

        cam.match_id = match_id
        cam.fight_num = str(time())[6: 12]
        log.info(f"start_recording fight={cam.fight_num} ({self._state()})")
        cam.start_cameras()

    def stop_recording(self):
        if self.delayed_stop_timer.isActive():
            self.delayed_stop_timer.stop()
        # A stop while suspended: nothing to resume later.
        self.suspended = False

        if self.camera_manager.is_recording:
            log.info(f"stop_recording ({self._state()})")
            self.camera_manager.stop_cameras()
        else:
            log.info(f"stop_recording ignored: not recording ({self._state()})")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    @pyqtSlot(bool)
    def update_screen_indicator(self, is_mirror):
        """Show or hide the 'Mirroring the screen' indicator."""
        self.is_mirror = is_mirror
        self.screen_indicator_label.setVisible(is_mirror)
        self.resizeEvent(None)   # badge size/position depends on visibility
        self.update_closeup()

    def update_closeup(self):
        """Livestream close-up of the replay while it is shown to the coaches:
        on when the screen is mirrored AND the replay is open, off otherwise.
        Only sends when the state actually changes."""
        want = self.is_mirror and self.current_screen == 2
        if want != self.closeup_active:
            self.closeup_active = want
            log.info(f"livestream closeup -> {want}")
            self.hub.set_livestream_closeup(want)

    def place_screen_indicator(self):
        """'Mirroring the screen': bottom-right just above the replay slider;
        on the other screens top-right (bottom-right would cover the red
        technical-review buttons)."""
        label = self.screen_indicator_label
        label.adjustSize()
        x = self.width() - label.width() - 16
        if self.current_screen == 2:
            slider_top = self.height() - self.replay_screen.bottom_bar.height()
            y = slider_top - label.height() - 4
        else:
            y = 48
        label.move(x, y)
        label.raise_()

    def resizeEvent(self, event):
        """Repositions the indicator label when the window size changes."""
        
        self.place_screen_indicator()
        
        # Also reposition the toast label if needed (good practice for resize)
        self.toast_label.move(
            (self.width() - self.toast_label.width()) // 2,
            (self.height() - self.toast_label.height()) // 2
        )

        if hasattr(self, "alert_banner"):
            self.alert_dim.setGeometry(self.rect())
            self.alert_banner.place()

        super().resizeEvent(event)

    def update_alert_banner(self, *_):
        alerts = self.detection.alerts
        self.alert_banner.set_alerts(alerts)
        show = bool(alerts) and self.stacked_widget.currentWidget() is self.main_screen
        if show:
            self.alert_dim.setGeometry(self.rect())
            self.alert_dim.raise_()
            self.alert_banner.place()          # raises the banner above the dim layer
            self.toast_label.raise_()
        self.alert_dim.setVisible(show)
        self.alert_banner.setVisible(show)

    def _user_open_replay(self, requests=None):
        """Replay opened by the operator (request buttons / replay key):
        not while an alert is shown. Commands from the core are not blocked."""
        if self.detection.alerts:
            log.warning(f"replay blocked: alert active {[a[0] for a in self.detection.alerts]} "
                        f"({self._state()})")
            return
        self.show_replay(requests)

    def show_toast_message(self, message, duration_ms=2000):
        """Show a temporary toast message."""
        self.toast_label.setText(message)
        self.toast_label.adjustSize()
        self.toast_label.move(
            (self.width() - self.toast_label.width()) // 2,
            (self.height() - self.toast_label.height()) // 2
        )
        self.toast_label.setVisible(True)

        # Hide the toast after duration_ms (only if no newer toast replaced it)
        self._toast_id = getattr(self, "_toast_id", 0) + 1
        toast_id = self._toast_id
        QTimer.singleShot(duration_ms, lambda: self._hide_toast(toast_id))

    def _hide_toast(self, toast_id):
        if toast_id == getattr(self, "_toast_id", 0):
            self.toast_label.setVisible(False)

    def closeEvent(self, event):
        # Don't leave the livestream stuck on the close-up
        if self.closeup_active:
            self.hub.set_livestream_closeup(False)
            self.closeup_active = False
        log.info(f"Main window closing ({self._state()})")
        # Stop all video streams on exit
        self.camera_manager.stop()
        self.settings_screen.stop()
        super().closeEvent(event)