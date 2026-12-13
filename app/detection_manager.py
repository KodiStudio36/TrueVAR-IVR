import json
import logging
import time

from PyQt5.QtCore import QObject, QTimer, pyqtSignal

import config
from app.injector import singleton, Injector

log = logging.getLogger(__name__)


# Problem checks, in priority order (the first active one is shown biggest).
CORE_DISCONNECTED = "core_disconnected"
NO_INPUT = "no_input"
NOT_RECORDING = "not_recording"
CHECKS = [CORE_DISCONNECTED, NO_INPUT, NOT_RECORDING]


@singleton
class DetectionManager(QObject):
    """Checks once a second for problems the operator must see, and emits the
    active ones as a list of (check, detail) tuples. Which checks run is set
    in the settings screen and kept in settings/detection.json.

    not_recording needs core detection: "a match started" is only known from
    the core, so it is meaningless while the core is not connected."""

    alerts_changed = pyqtSignal(list)

    INTERVAL_MS = 1000
    CORE_GRACE_S = 5.0       # core may take a moment to (re)connect
    RECORD_GRACE_S = 5.0     # start_recording -> recording takes a moment

    def __init__(self):
        super().__init__()
        self.enabled = {check: True for check in CHECKS}
        self._load()
        self.alerts = []
        self._timer = None
        self._disconnected_since = time.monotonic()
        self._match_active = False
        self._not_recording_since = None

    # ------------------------------------------------------------------ settings

    def is_enabled(self, check):
        if check == NOT_RECORDING and not self.enabled[CORE_DISCONNECTED]:
            return False
        return self.enabled[check]

    def set_enabled(self, check, on):
        self.enabled[check] = bool(on)
        log.info(f"detection {check} -> {'on' if on else 'off'}")
        self._save()
        self.check()

    def _load(self):
        try:
            with open(config.detection_settings_file, encoding="utf-8") as f:
                data = json.load(f)
            for check in CHECKS:
                if isinstance(data.get(check), bool):
                    self.enabled[check] = data[check]
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self):
        try:
            with open(config.detection_settings_file, "w", encoding="utf-8") as f:
                json.dump(self.enabled, f)
        except OSError:
            log.exception("Could not save the detection settings")

    # ------------------------------------------------------------------ running

    def start(self):
        """Call once the QApplication exists."""
        from app.camera_manager import CameraManager
        from app.main_manager import MainManager
        from app.websocket_manager import WebSocketManager
        self.cam = Injector.find(CameraManager)
        self.ws = Injector.find(WebSocketManager)
        self.hub = Injector.find(MainManager)
        self.hub.start_recording_signal.connect(self._on_match_started)
        self.hub.stop_recording_signal.connect(self._on_match_ended)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(self.INTERVAL_MS)
        self.check()

    def _on_match_started(self, _data=None):
        self._match_active = True
        self._not_recording_since = None

    def _on_match_ended(self, _data=None):
        self._match_active = False

    def check(self):
        if self._timer is None:
            return
        now = time.monotonic()
        alerts = []

        connected = self.ws.is_connected
        if connected:
            self._disconnected_since = None
        elif self._disconnected_since is None:
            self._disconnected_since = now
        if (self.is_enabled(CORE_DISCONNECTED) and not connected
                and now - self._disconnected_since >= self.CORE_GRACE_S):
            alerts.append((CORE_DISCONNECTED, ""))

        if self.is_enabled(NO_INPUT):
            missing = self.cam.input_problems()
            if missing:
                alerts.append((NO_INPUT, missing))

        if self.is_enabled(NOT_RECORDING) and connected and self._should_be_recording():
            if self._not_recording_since is None:
                self._not_recording_since = now
            if now - self._not_recording_since >= self.RECORD_GRACE_S:
                alerts.append((NOT_RECORDING, ""))
        else:
            self._not_recording_since = None

        if alerts != self.alerts:
            log.warning(f"alerts: {[a[0] for a in alerts] or 'none'}"
                        + "".join(f" {a[0]}={a[1]}" for a in alerts if a[1]))
            self.alerts = alerts
            self.alerts_changed.emit(list(alerts))

    def _should_be_recording(self):
        """A match is on and the IVR has no good reason not to record."""
        if not self._match_active or self.cam.is_recording:
            return False
        provider = self.hub.state_provider
        state = provider() if provider else {}
        # Replay open / core pipeline rebuild / match over: not recording is expected.
        return (state.get("screen", "main") == "main"
                and not state.get("suspended")
                and not state.get("session_ended")
                and not state.get("stop_pending"))
