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
    """

    # UI navigation
    show_settings_signal = pyqtSignal()
    hide_settings_signal = pyqtSignal()
    show_replay_signal   = pyqtSignal()
    hide_replay_signal   = pyqtSignal()

    # Recording control
    toggle_recording_signal = pyqtSignal()
    start_recording_signal  = pyqtSignal()
    stop_recording_signal   = pyqtSignal()

    # External screen state pushed by the core
    mirror_changed_signal = pyqtSignal(bool)

    _INBOUND_EVENT_MAP = {
        'start_recording':  'start_recording_signal',
        'stop_recording':   'stop_recording_signal',
        'toggle_recording': 'toggle_recording_signal',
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
        if is_recording:
            from app.camera_manager import CameraManager
            fight_num = Injector.find(CameraManager).fight_num
            self._ws.send_event('recording_started', {'fight_num': fight_num})
        else:
            self._ws.send_event('recording_stopped')

    def _on_diagnostics(self, stats: dict):
        self._ws.send_event('diagnostics', stats)

    def notify_replay_opened(self):
        self._ws.send_event('replay_opened')

    def notify_replay_closed(self):
        self._ws.send_event('replay_closed')

    def notify_error(self, message: str):
        self._ws.send_event('error', {'message': message})

    def toggle_external_screen(self):
        """Sent when toggle_external_screen_key is pressed. The core's external
        screen toggles mirroring; the new state comes back as mirror_changed."""
        self._ws.send_event('toggle_external_screen')

    def set_livestream_closeup(self, active: bool):
        self._ws.send_event('livestream_closeup', {'active': bool(active)})