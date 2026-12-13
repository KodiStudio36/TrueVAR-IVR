import asyncio
import json
import logging
import threading
from typing import Callable, List, Optional, Set

try:
    import websockets
    _WS_AVAILABLE = True
except ImportError:
    _WS_AVAILABLE = False

from PyQt5.QtCore import QObject, pyqtSignal
from app.injector import singleton

log = logging.getLogger(__name__)

# High-rate events: logged at DEBUG only (file), not INFO.
_QUIET_EVENTS = {"diagnostics", "log"}


@singleton
class WebSocketManager(QObject):
    """Asyncio WebSocket server on a background daemon thread.

    Incoming data is forwarded to the Qt thread via signals.
    Outgoing data is scheduled on the asyncio loop via run_coroutine_threadsafe.
    Every message in both directions is written to the session log.
    """

    # Emitted on the Qt thread when the core sends a message
    settings_received = pyqtSignal(dict)       # full settings dict
    event_received    = pyqtSignal(str, dict)  # (event_name, extra_data)

    HOST = 'localhost'
    PORT = 8765

    def __init__(self, host: str = HOST, port: int = PORT):
        super().__init__()
        self._host = host
        self._port = port
        self._clients: Set = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._connect_hooks: List[Callable[[], None]] = []

    # ------------------------------------------------------------------ startup

    def start(self):
        """Spawn the background thread and start listening."""
        if not _WS_AVAILABLE:
            log.error("'websockets' is not installed — WebSocket disabled.")
            return
        try:
            from app import session_log
            session_log.install_ws_forwarding(self)
        except Exception:
            log.exception("Could not install log forwarding to core")
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="ws-server"
        )
        self._thread.start()

    @property
    def is_connected(self) -> bool:
        """True while at least one core client is connected."""
        return bool(self._clients)

    def add_connect_hook(self, fn: Callable[[], None]):
        """fn() runs on the asyncio thread every time the core connects."""
        self._connect_hooks.append(fn)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except OSError:
            # Typically "address already in use": an old IVR process still
            # owns the port and the core will talk to THAT one instead.
            log.critical(f"WebSocket server could not bind ws://{self._host}:{self._port} "
                         f"— is another IVR instance still running?", exc_info=True)
        except Exception:
            log.exception("WebSocket server crashed")

    async def _serve(self):
        async with websockets.serve(self._handler, self._host, self._port):
            log.info(f"WebSocket listening on ws://{self._host}:{self._port}")
            await asyncio.Future()  # run forever

    # ------------------------------------------------------------------ handler

    async def _handler(self, websocket, path=""):
        self._clients.add(websocket)
        addr = getattr(websocket, 'remote_address', '?')
        log.info(f"Core connected: {addr} (clients: {len(self._clients)})")
        for hook in self._connect_hooks:
            try:
                hook()
            except Exception:
                log.exception("connect hook failed")
        reason = "closed"
        try:
            async for raw in websocket:
                self._dispatch(raw)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
        finally:
            self._clients.discard(websocket)
            code = getattr(websocket, "close_code", None)
            log.warning(f"Core disconnected: {addr} ({reason}, close_code={code}, "
                        f"clients left: {len(self._clients)})")

    def _dispatch(self, raw: str):
        """Parse JSON and emit the right Qt signal (runs on asyncio thread)."""
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            log.warning(f"Non-JSON message ignored: {raw!r}")
            return

        try:
            msg_type = msg.get('type')
            if msg_type == 'settings':
                data = msg.get('data', {}) or {}
                log.info(f"<- settings {json.dumps({k: v for k, v in data.items() if k != 'key_binds'})}")
                self.settings_received.emit(data)
            elif msg_type == 'event':
                event = msg.get('event', '')
                data = msg.get('data', {}) or {}
                level = logging.DEBUG if event in _QUIET_EVENTS else logging.INFO
                log.log(level, f"<- event {event} {json.dumps(data) if data else ''}")
                self.event_received.emit(event, data)
            else:
                log.warning(f"Unknown message type: {msg_type!r}  raw={raw[:200]!r}")
        except Exception:
            log.exception(f"Failed to dispatch message {raw[:200]!r}")

    # ------------------------------------------------------------------ outbound

    def send_event(self, event: str, data: Optional[dict] = None) -> bool:
        """Broadcast an event to all connected clients (thread-safe).
        Returns False when nothing could be sent (no core connected)."""
        if not self._loop or not self._clients:
            if event not in _QUIET_EVENTS:
                log.warning(f"-> event {event} DROPPED (core not connected)")
            return False
        payload = json.dumps({'type': 'event', 'event': event, 'data': data or {}})
        level = logging.DEBUG if event in _QUIET_EVENTS else logging.INFO
        log.log(level, f"-> event {event} {json.dumps(data) if data else ''}")
        asyncio.run_coroutine_threadsafe(self._broadcast(payload, event), self._loop)
        return True

    async def _broadcast(self, message: str, event: str = ""):
        targets = list(self._clients)
        results = await asyncio.gather(
            *[c.send(message) for c in targets],
            return_exceptions=True,
        )
        for exc in results:
            if isinstance(exc, Exception):
                log.warning(f"Send of '{event}' failed: {exc}")