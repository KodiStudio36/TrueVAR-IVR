# app/session_log.py
"""Per-session logging for the IVR app.

Call setup() as the FIRST thing in main.py, before anything imports
app.camera_manager (that import instantiates the singleton and calls
Gst.init, after which GST_DEBUG_FILE can no longer be redirected).

Every app start gets its own folder:

    logs/session-20261123-121530/
        ivr.log      Python log: WS messages in/out, screen + recording
                     actions, pipeline strings, GStreamer errors, stalls,
                     unhandled exceptions with tracebacks
        gst.log      GStreamer's own debug log (warnings + errors)
        crash.log    native crash dump (segfault/abort in GStreamer, VA
                     driver or Qt) with the Python stack of every thread

Unhandled exceptions: PyQt5 >= 5.5 calls qFatal() -> abort() for an
exception escaping a slot *unless* sys.excepthook was replaced. So one bad
WebSocket message used to kill the whole app silently. With setup() the
traceback is logged and the app keeps running.
"""
import faulthandler
import logging
import logging.handlers
import os
import platform
import shutil
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

log = logging.getLogger("app.session")

KEEP_SESSIONS = 40
_DEFAULT_GST_DEBUG = "2"          # 2 = warnings + errors; raise e.g. "2,shmsrc:5" when digging

session_dir: Path | None = None
_crash_file = None
_forwarder = None


def setup(log_dir: str | os.PathLike | None = None, gst_debug: str | None = None) -> Path:
    global session_dir, _crash_file

    base = Path(log_dir or os.environ.get("TRUEVAR_IVR_LOG_DIR")
                or Path(__file__).resolve().parent.parent / "logs")
    session_dir = base / f"session-{datetime.now():%Y%m%d-%H%M%S}"
    session_dir.mkdir(parents=True, exist_ok=True)
    _prune(base)

    # --- GStreamer native log (must happen before Gst.init) ---
    if "GST_DEBUG" not in os.environ:
        os.environ["GST_DEBUG"] = gst_debug or _DEFAULT_GST_DEBUG
    os.environ.setdefault("GST_DEBUG_NO_COLOR", "1")
    os.environ.setdefault("GST_DEBUG_FILE", str(session_dir / "gst.log"))

    # --- Python logging ---
    fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname)-7s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    file_handler = logging.handlers.RotatingFileHandler(
        session_dir / "ivr.log", maxBytes=20 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(logging.DEBUG)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    console.setLevel(logging.INFO)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)
    root.addHandler(console)
    for noisy in ("websockets", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # --- native crashes ---
    _crash_file = open(session_dir / "crash.log", "w", buffering=1)
    faulthandler.enable(file=_crash_file, all_threads=True)

    # --- unhandled Python exceptions (main thread, Qt slots, other threads) ---
    def _excepthook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logging.getLogger("app.unhandled").critical(
            "Unhandled exception (app kept alive)", exc_info=(exc_type, exc, tb)
        )
    sys.excepthook = _excepthook

    def _thread_hook(args):
        logging.getLogger("app.unhandled").critical(
            f"Unhandled exception in thread {args.thread.name if args.thread else '?'}",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
    threading.excepthook = _thread_hook

    _install_qt_message_handler()

    log.info("=" * 70)
    log.info(f"IVR session started  pid={os.getpid()}  logs={session_dir}")
    log.info(f"python {platform.python_version()}  {platform.platform()}")
    log.info(f"GST_DEBUG={os.environ.get('GST_DEBUG')}  argv={sys.argv}")
    log.info("=" * 70)
    return session_dir


def _install_qt_message_handler():
    try:
        from PyQt5.QtCore import qInstallMessageHandler, QtMsgType
    except Exception:
        return
    qlog = logging.getLogger("app.qt")
    levels = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }

    def handler(msg_type, context, message):
        qlog.log(levels.get(msg_type, logging.INFO), message)
    qInstallMessageHandler(handler)


def _prune(base: Path):
    try:
        sessions = sorted(p for p in base.glob("session-*") if p.is_dir())
        for old in sessions[:-KEEP_SESSIONS]:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        pass


# ---------------------------------------------------------------------- forwarding to core

class WsForwardHandler(logging.Handler):
    """Sends INFO+ log records to the core as WS event 'log' so they show up
    in the dashboard's live log. Records produced while no core is connected
    are buffered (last 300) and flushed on the next connection."""

    # The WS layer logs every message it sends; forwarding those would loop.
    _SKIP_PREFIXES = ("app.websocket_manager", "websockets", "asyncio")

    def __init__(self, ws_manager):
        super().__init__(level=logging.INFO)
        self._ws = ws_manager
        self._pending = deque(maxlen=300)
        self._lock = threading.Lock()
        self._local = threading.local()

    def emit(self, record):
        if record.name.startswith(self._SKIP_PREFIXES) or getattr(self._local, "busy", False):
            return
        try:
            self._local.busy = True
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + "".join(logging.Formatter().formatException(record.exc_info).splitlines(True)[-6:])
            payload = {"level": record.levelname.lower(), "logger": record.name,
                       "msg": msg, "ts": record.created}
            with self._lock:
                self._pending.append(payload)
            self.flush_pending()
        except Exception:
            pass
        finally:
            self._local.busy = False

    def flush_pending(self):
        with self._lock:
            while self._pending:
                if not self._ws.send_event("log", self._pending[0]):
                    return
                self._pending.popleft()


def install_ws_forwarding(ws_manager):
    global _forwarder
    if _forwarder is not None:
        return _forwarder
    _forwarder = WsForwardHandler(ws_manager)
    logging.getLogger().addHandler(_forwarder)
    ws_manager.add_connect_hook(_forwarder.flush_pending)
    return _forwarder