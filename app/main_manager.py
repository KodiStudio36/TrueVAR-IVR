import logging

from PyQt5.QtCore import QObject, pyqtSignal
from app.injector import singleton, Injector

log = logging.getLogger(__name__)


@singleton
class MainManager(QObject):
    """Routes WebSocket messages ↔ Qt UI signals.

    Inbound WS events  →  Qt signals  →  MainWindow slots
    CameraManager state  →  outbound WS events  →  core app

    Outbound commands (core publishes them as ivr.<event> on its bus):
        toggle_external_screen — external screen toggles mirror ↔ extended
        livestream_closeup   — {"active": bool} close-up on the livestream
        diagnostics          — per-source frame stats while recording (1 s)
        log                  — IVR log records for the dashboard (see session_log)

    Inbound state:
        mirror_changed       — {"is_mirror": bool} → mirror_changed_signal

    Recording lifecycle (driven by the core from the scoreboard):
        start_recording      — {"match_id": str|None} on match load (NEW_FIGHT)
        stop_recording       — {"delay_s": float, "match_id": str} after the winner
        suspend_recording    — core is about to rebuild its pipeline (shm sockets
                               close): finalize the files now, answered with
                               recording_suspended
        resume_recording     — core pipeline is back: continue as a new segment

    On every core (re)connect the app sends 'state' so the core never has to
    guess whether a recording is running.
    """

    # UI navigation
    show_settings_signal = pyqtSignal()
    hide_settings_signal = pyqtSignal()
    show_replay_signal   = pyqtSignal()
    hide_replay_signal   = pyqtSignal()

    # Recording control (start/stop carry the core's data dict)
    toggle_recording_signal  = pyqtSignal()
    start_recording_signal   = pyqtSignal(dict)
    stop_recording_signal    = pyqtSignal(dict)
    suspend_recording_signal = pyqtSignal()
    resume_recording_signal  = pyqtSignal()

    # External screen state pushed by the core
    mirror_changed_signal = pyqtSignal(bool)

    # Signals emitted with the message's data dict
    _INBOUND_DATA_EVENT_MAP = {
        'start_recording':  'start_recording_signal',
        'stop_recording':   'stop_recording_signal',
    }

    _INBOUND_EVENT_MAP = {
        'toggle_recording':  'toggle_recording_signal',
        'suspend_recording': 'suspend_recording_signal',
        'resume_recording':  'resume_recording_signal',
        'show_replay':      'show_replay_signal',
        'hide_replay':      'hide_replay_signal',
        'show_settings':    'show_settings_signal',
        'hide_settings':    'hide_settings_signal',
    }

    def __init__(self):
        super().__init__()
        # Lazy imports prevent circular dependencies at module load time
        from app.websocket_manager import WebSocketManager
        from app.camera_manager    import CameraManager

        self._ws: WebSocketManager = Injector.find(WebSocketManager)
        self._ws.event_received.connect(self._on_ws_event)
        self._ws.settings_received.connect(self._on_ws_settings)

        self.is_mirror = False
        # Set by MainWindow: returns the dict sent as 'state' on every connect.
        self.state_provider = None
        self._ws.add_connect_hook(self.send_state)

        # Mirror recording state to the core automatically
        cam: CameraManager = Injector.find(CameraManager)
        cam.is_recording_stream.connect(self._on_recording_changed)
        cam.recording_error.connect(self.notify_error)
        cam.diagnostics_stats.connect(self._on_diagnostics)

    # ------------------------------------------------------------------ inbound

    def _on_ws_event(self, event_name: str, data: dict):
        # The command is logged before it is dispatched, so a traceback right
        # after "Handling core command X" in ivr.log identifies the message that
        # broke the app. (Exceptions inside the connected MainWindow slots go to
        # sys.excepthook -> session_log, which logs them and keeps the app alive.)
        try:
            if event_name == 'mirror_changed':
                self.is_mirror = bool((data or {}).get('is_mirror', False))
                self.mirror_changed_signal.emit(self.is_mirror)
                return

            signal_attr = self._INBOUND_DATA_EVENT_MAP.get(event_name)
            if signal_attr:
                log.info(f"Handling core command '{event_name}' {data or ''}")
                getattr(self, signal_attr).emit(dict(data or {}))
                return

            signal_attr = self._INBOUND_EVENT_MAP.get(event_name)
            if signal_attr:
                log.info(f"Handling core command '{event_name}'")
                getattr(self, signal_attr).emit()
            else:
                log.warning(f"Unhandled inbound event: {event_name!r}")
        except Exception as exc:
            log.exception(f"Core command '{event_name}' raised {type(exc).__name__} — app kept alive")
            self.notify_error(f"IVR crashed handling '{event_name}': {type(exc).__name__}: {exc}")

    def _on_ws_settings(self, settings: dict):
        from app.camera_manager   import CameraManager
        from app.key_bind_manager import KeyBindManager

        try:
            cam = Injector.find(CameraManager)
            if cam.is_recording:
                # camera_count/fps changing mid-recording makes the replay look
                # for files that were never written.
                log.warning("Settings received while recording — applied, but they only "
                            "take effect for the next recording/segment")
            updated = cam.apply_settings(settings)
            log.info(f"Camera settings applied: { {k: getattr(cam, k) for k in updated} }")

            key_bind_data = settings.get('key_binds')
            if key_bind_data:
                Injector.find(KeyBindManager).apply_settings(key_bind_data)
        except Exception:
            log.exception("Applying settings from core failed")

    # ------------------------------------------------------------------ outbound

    def _on_recording_changed(self, is_recording: bool):
        from app.camera_manager import CameraManager
        cam = Injector.find(CameraManager)
        if is_recording:
            self._ws.send_event('recording_started', {'fight_num': cam.fight_num,
                                                      'match_id': cam.match_id,
                                                      'segment': cam.segments})
        else:
            self._ws.send_event('recording_stopped', {'fight_num': cam.fight_num,
                                                      'match_id': cam.match_id,
                                                      'segment': cam.segments})

    def send_state(self):
        """Runs on the WS thread when the core connects (connect hook)."""
        provider = self.state_provider
        if provider is None:
            return
        try:
            self._ws.send_event('state', provider())
        except Exception:
            log.exception("Could not send state to the core")

    def notify_recording_suspended(self, was_recording: bool):
        self._ws.send_event('recording_suspended', {'was_recording': bool(was_recording)})

    def _on_diagnostics(self, stats: dict):
        self._ws.send_event('diagnostics', stats)

    def notify_replay_opened(self, requests=None):
        """requests: [{"side": "blue"|"red"|"none", "reason": key, "label": English
        text}, ...] - what was clicked on the main screen; [] when the replay
        was opened with the key or by the core. The livestream shows the
        replay only for a coach's request."""
        self._ws.send_event('replay_opened', {'requests': list(requests or [])})

    def notify_replay_closed(self):
        self._ws.send_event('replay_closed')

    def notify_error(self, message: str):
        self._ws.send_event('error', {'message': message})

    def toggle_external_screen(self):
        """Sent when toggle_external_screen_key is pressed. The core's external
        screen toggles mirroring; the new state comes back as mirror_changed."""
        self._ws.send_event('toggle_external_screen')

    def stop_mirroring(self):
        """External screen back to extended (only if it is mirrored - the core
        never turns mirroring ON for this)."""
        self._ws.send_event('stop_mirroring')

    def set_livestream_closeup(self, active: bool):
        self._ws.send_event('livestream_closeup', {'active': bool(active)})