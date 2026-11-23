# app/stream_stats.py
"""Frame counters fed by GStreamer pad probes (streaming threads) and read
by a 1 s Qt timer (main thread)."""
import threading
import time


class FrameCounter:
    __slots__ = ("frames", "bytes", "last", "max_gap", "_lock",
                 "_tick_frames", "_tick_time", "fps", "stalled_since")

    def __init__(self):
        self._lock = threading.Lock()
        self.frames = 0
        self.bytes = 0
        self.last = None            # time.monotonic() of the last buffer
        self.max_gap = 0.0          # biggest gap between buffers since last read
        self._tick_frames = 0
        self._tick_time = time.monotonic()
        self.fps = 0.0
        self.stalled_since = None

    def hit(self, size=0):
        now = time.monotonic()
        with self._lock:
            if self.last is not None:
                gap = now - self.last
                if gap > self.max_gap:
                    self.max_gap = gap
            self.last = now
            self.frames += 1
            self.bytes += size

    def read(self):
        """Snapshot + reset the per-interval values."""
        now = time.monotonic()
        with self._lock:
            dt = max(now - self._tick_time, 1e-6)
            self.fps = (self.frames - self._tick_frames) / dt
            self._tick_frames = self.frames
            self._tick_time = now
            gap = self.max_gap
            if self.last is not None:
                gap = max(gap, now - self.last)
            self.max_gap = 0.0
            since_last = None if self.last is None else now - self.last
        return {
            "frames": self.frames,
            "fps": round(self.fps, 1),
            "ms_since_last": None if since_last is None else int(since_last * 1000),
            "max_gap_ms": int(gap * 1000),
        }

    def ms_since_last(self):
        last = self.last
        return None if last is None else (time.monotonic() - last) * 1000