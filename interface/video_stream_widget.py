import logging

from PyQt5.QtWidgets import QWidget, QVBoxLayout, QLabel
import gi
from PyQt5.QtGui import QPixmap, QImage
from PyQt5.QtCore import Qt, pyqtSignal
gi.require_version('Gst', '1.0')
from gi.repository import Gst, GLib

log = logging.getLogger(__name__)


class VideoStreamWidget(QWidget):
    # QPixmap may only be created on the GUI thread; the old code built it in
    # the GStreamer streaming thread (undefined behaviour / random crashes on
    # X11). The frame now travels as a QImage copy through a queued signal.
    _frame_ready = pyqtSignal(QImage)

    def __init__(self, pipeline_description, w, h):
        super().__init__(None)
        log.debug(f"Preview pipeline: {pipeline_description}")
        self.pipeline_description = pipeline_description
        self.w = w
        self.h = h

        self.label = QLabel("Initializing video...")
        self.label.setFixedSize(self.w, self.h)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setStyleSheet("""
            QLabel {
                background-color: #1B1F24;
                color: #9AA3AE;
                border: 1px solid #2A2F37;
                border-radius: 8px;
                font-size: 12px;
            }
        """)
        self.pipeline = None
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)
        self.setLayout(layout)

        self._frame_ready.connect(self._show_frame, Qt.QueuedConnection)

    def start(self):
        try:
            self.pipeline = Gst.parse_launch(self.pipeline_description)
        except GLib.Error as exc:
            log.error(f"Preview pipeline failed: {exc.message}")
            self.label.setText("Preview unavailable")
            return
        self.appsink = self.pipeline.get_by_name("sink")
        self.appsink.set_property("emit-signals", True)
        self.appsink.set_property("sync", False)
        # Never let a slow GUI hold shm buffers of the core: keep only the newest frame.
        self.appsink.set_property("max-buffers", 1)
        self.appsink.set_property("drop", True)
        self.appsink.connect("new-sample", self.on_new_sample)

        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            log.warning("Preview pipeline could not start (shm socket missing?)")
            self.label.setText("No signal")

    def on_new_sample(self, sink):
        # Runs on the GStreamer streaming thread
        sample = sink.emit("pull-sample")
        if sample:
            buffer = sample.get_buffer()
            success, map_info = buffer.map(Gst.MapFlags.READ)
            if success:
                try:
                    image = QImage(map_info.data, self.w, self.h, self.w * 3, QImage.Format_RGB888).copy()
                finally:
                    buffer.unmap(map_info)
                self._frame_ready.emit(image)
        return Gst.FlowReturn.OK

    def _show_frame(self, image):
        self.label.setPixmap(QPixmap.fromImage(image))

    def stop(self):
        if self.pipeline:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)