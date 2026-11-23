# interface/main_window.py
from PyQt5.QtWidgets import QMainWindow, QStackedWidget, QLabel
from PyQt5.QtCore import QTimer, Qt, pyqtSlot
from PyQt5.QtGui import QKeySequence, QFont
from interface.main_screen import MainScreen
from interface.settings_screen import SettingsScreen
from interface.replay_screen import ReplayScreen
from interface.styles import APP_STYLESHEET, COLORS
from time import time
import logging

from app.injector import Injector
from app.key_bind_manager import KeyBindManager
from app.main_manager import MainManager
from app.camera_manager import CameraManager

log = logging.getLogger(__name__)

SCREEN_NAMES = {0: "main", 1: "settings", 2: "replay"}

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self.key_bind_manager: KeyBindManager = Injector.find(KeyBindManager)
        self.hub: MainManager = Injector.find(MainManager)
        self.camera_manager: CameraManager = Injector.find(CameraManager)

        self.last_replay_time = 0.0
        self.last_record_time = 0.0
        self.last_mirror_time = 0.0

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
        self.screen_manager.hide_replay_signal.connect(self.hide_replay)
        
        self.screen_manager.toggle_recording_signal.connect(self.toggle_recording)
        self.screen_manager.start_recording_signal.connect(self.start_recording)
        self.screen_manager.stop_recording_signal.connect(self.stop_recording)
        self.screen_manager.mirror_changed_signal.connect(self.update_screen_indicator)

        self.delayed_stop_timer = QTimer(self)
        self.delayed_stop_timer.setSingleShot(True)
        self.delayed_stop_timer.timeout.connect(self.stop_recording)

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
                    self.show_replay()

                elif self.current_screen == 2:
                    self.hide_replay()

                self.last_replay_time = current_time

        if key_sequence == QKeySequence(self.key_bind_manager.record_key) and self.current_screen == 0:
            if not self.camera_manager.auto_record:
                if current_time - self.last_record_time >= 2.0:
                    self.toggle_recording()

                    self.last_record_time = current_time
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

    def _state(self):
        return (f"screen={SCREEN_NAMES.get(self.current_screen, self.current_screen)} "
                f"recording={self.camera_manager.is_recording} segment={self.camera_manager.segments}")

    def show_settings(self):
        if self.current_screen == 2:
            # Settings on top of an open replay left the replay "open" forever:
            # replay_closed was never sent and recording never resumed.
            log.warning(f"show_settings refused: replay is open ({self._state()})")
            self.show_toast_message("Close the replay first")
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

    def show_replay(self):
        if self.current_screen == 2:
            log.info(f"show_replay ignored: already open ({self._state()})")
            return
        if self.camera_manager.is_recording:
            log.info(f"show_replay ({self._state()})")
            self.camera_manager.stop_cameras()
            self.replay_screen.start()
            self.stacked_widget.setCurrentWidget(self.replay_screen)
            self.current_screen = 2

            # emit start of ivr
            self.screen_manager.notify_replay_opened()
            self.update_closeup()
        else:
            log.warning(f"show_replay refused: not recording ({self._state()})")
            self.show_toast_message("Video Replay can't be open without recording")

    def hide_replay(self):
        if self.current_screen != 2:
            # Previously a stray hide_replay started a SECOND recording pipeline on
            # top of the running one (old one leaked, kept recording/holding shm).
            log.warning(f"hide_replay ignored: replay not open ({self._state()})")
            return
        log.info(f"hide_replay -> resume recording as a new segment ({self._state()})")
        self._leave_replay()
        self.camera_manager.new_segment()
        self.camera_manager.start_cameras()

    def _leave_replay(self):
        self.show_main()
        self.current_screen = 0

        # emit end of ivr
        self.screen_manager.notify_replay_closed()
        self.update_closeup()

    def toggle_recording(self):
        if not self.camera_manager.is_recording:
            self.start_recording()
        
        else:
            self.stop_recording()

    def start_recording(self):
        if self.camera_manager.is_recording:
            log.info(f"start_recording ignored: already recording ({self._state()})")
            return
        if self.current_screen == 2:
            # A new fight started while the last replay was still open. This used
            # to delete the files under the open player and start recording with
            # the replay still shown; closing it later then started a 2nd pipeline.
            log.warning(f"start_recording while replay is open -> closing replay first ({self._state()})")
            self._leave_replay()
        elif self.current_screen == 1:
            log.warning(f"start_recording while settings are open -> closing settings first ({self._state()})")
            self.hide_settings()

        self.camera_manager.release_records()
        self.camera_manager.reset_segments()

        self.camera_manager.fight_num = str(time())[6: 12]
        log.info(f"start_recording fight={self.camera_manager.fight_num} ({self._state()})")
        self.camera_manager.start_cameras()

    def stop_recording(self):
        if self.delayed_stop_timer.isActive():
            self.delayed_stop_timer.stop()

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

    def resizeEvent(self, event):
        """Repositions the indicator label when the window size changes."""
        
        # Make sure the indicator is positioned correctly in the top-right corner
        self.screen_indicator_label.adjustSize()
        
        # Calculate position: top-right corner with a 10px margin
        x = self.width() - self.screen_indicator_label.width() - 16
        y = 48
        
        self.screen_indicator_label.move(x, y)
        
        # Also reposition the toast label if needed (good practice for resize)
        self.toast_label.move(
            (self.width() - self.toast_label.width()) // 2,
            (self.height() - self.toast_label.height()) // 2
        )

        super().resizeEvent(event)

    def show_toast_message(self, message):
        """Show a temporary toast message."""
        self.toast_label.setText(message)
        self.toast_label.adjustSize()
        self.toast_label.move(
            (self.width() - self.toast_label.width()) // 2,
            (self.height() - self.toast_label.height()) // 2
        )
        self.toast_label.setVisible(True)

        # Hide the toast after 2 seconds
        QTimer.singleShot(2000, lambda: self.toast_label.setVisible(False))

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