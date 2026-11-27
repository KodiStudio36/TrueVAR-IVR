import sys
import logging
import signal
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

# Session logs (logs/session-*/ivr.log, gst.log, crash.log) + an excepthook that
# keeps the app alive when a slot raises (PyQt5 otherwise aborts the process,
# leaving the running recording without its AVI index). Must run before
# app.camera_manager is imported (Gst.init reads GST_DEBUG_FILE).
try:
    from app import session_log
    session_log.setup()
except Exception:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)-8s] %(name)s: %(message)s",
    )
    logging.getLogger(__name__).exception("Session log setup failed — logging to stdout only")

log = logging.getLogger(__name__)


def main():
    app = QApplication(sys.argv)

    app.setApplicationName("truevar_ivr")
    app.setDesktopFileName("truevar_ivr")

    # @singleton decorators fire on import and self-register in Injector.
    # Import dependency-free managers first so MainManager finds them already registered.
    from app.camera_manager    import CameraManager
    from app.key_bind_manager  import KeyBindManager   # noqa: F401
    from app.websocket_manager import WebSocketManager
    from app.main_manager      import MainManager      # noqa: F401
    from app.injector          import Injector
    from interface.main_window import MainWindow

    Injector.find(WebSocketManager).start()

    window = MainWindow()
    window.setWindowTitle("Instant Video Replay")
    window.show()

    # The core stops the IVR with SIGTERM (plugin stop/restart, IVR settings
    # change, core shutdown). In Qt5 app.quit() alone does NOT run closeEvent,
    # so the recording was never sent EOS and every file of it lost its AVI
    # index. Close the window first: closeEvent finalizes the recording.
    def shutdown(signum, _frame):
        log.warning(f"Received signal {signum} -> finalizing recording and quitting")
        window.close()
        app.quit()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    # Safety net for any other quit path (stop() is a no-op without a pipeline).
    app.aboutToQuit.connect(Injector.find(CameraManager).stop)

    # Python signal handlers only run when the interpreter gets control; the Qt
    # event loop is C++, so wake Python up regularly.
    signal_pump = QTimer()
    signal_pump.timeout.connect(lambda: None)
    signal_pump.start(200)

    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
