# app/camera_manager.py
from PyQt5.QtCore import pyqtSignal, QObject, QTimer
import os
import re
import glob
import logging
import time
import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo, GLib

from config import records_path
from app.injector import singleton
from app.settings_manager import SettingsManager, Setting
from app.stream_stats import FrameCounter

log = logging.getLogger(__name__)


class _RecStream:
    """One recorded source (0 = scoreboard, 1..n = cameras) of the live pipeline."""

    def __init__(self, idx, path):
        self.idx = idx
        self.label = "Scoreboard" if idx == 0 else f"Camera {idx}"
        self.path = path
        self.shm_in = FrameCounter()      # frames received from the core's shmsink
        self.encoded = FrameCounter()     # frames out of the encoder (-> avimux -> file)
        self.eos = False                  # EOS reached the filesink = file finalized
        self.error = None
        self.last_size = 0
        self.stalled = {"shm_in": False, "encoded": False}


@singleton
class CameraManager(SettingsManager, QObject):
    is_recording_stream = pyqtSignal(bool)
    recording_error     = pyqtSignal(str)      # human readable, forwarded to the core
    diagnostics_stats   = pyqtSignal(dict)     # every STATS_INTERVAL_MS while recording

    # Scoreboard recording size. The replay panel shows it at a fixed
    # 250 px width -> 250 x 141 logical px at 16:9. x2 for HiDPI / zoomed
    # displays gives ~500 x 281; 480 x 270 is the nearest standard 16:9 size.
    SCOREBOARD_WIDTH  = 480
    SCOREBOARD_HEIGHT = 270

    STATS_INTERVAL_MS = 1000
    STALL_MS          = 500     # no frame for this long = stalled
    EOS_TIMEOUT_S     = 3.0     # was 1 s: too short when the encoder is busy, and the AVI
                                # index is only written on EOS
    SOCKET_WAIT_S     = 1.5     # core may be mid-rebuild (sockets briefly missing)

    # Defaults — overridden when core sends a 'settings' message
    fps            = Setting(30)
    res_height     = Setting(720)
    camera_count   = Setting(1)
    delete_records = Setting(True)
    auto_record    = Setting(False)
    is_scoreboard  = Setting(False)   # pushed from core's CameraSettings.is_scoreboard
    replay_start_from_end_s = Setting(10.0)   # a replay opens this many seconds before the end

    def __init__(self):
        SettingsManager.__init__(self)
        QObject.__init__(self)

        self.is_recording = False
        self.fight_num    = "0"
        self.match_id     = None   # scoreboard match this recording belongs to (None = manual)
        self.segments     = 0
        self.pipeline     = None

        self._streams: dict[int, _RecStream] = {}
        self._stats_timer = None
        self._started_at = 0.0

        if not Gst.is_initialized():
            Gst.init(None)

    @property
    def res_width(self):
        return self.res_height // 9 * 16

    def add_camera(self):
        self.camera_count += 1

    def remove_camera(self):
        if self.camera_count > 1:
            self.camera_count -= 1

    # ------------------------------------------------------------------ bus

    def handle_message(self, bus, message):
        # Errors/warnings are handled synchronously in _on_sync_message (works
        # even if no GLib main loop dispatches this watch). Here only EOS.
        if message.type == Gst.MessageType.EOS:
            log.debug("GStreamer EOS (bus watch)")

    def _on_sync_message(self, bus, message):
        """Runs on the GStreamer streaming thread that posted the message."""
        t = message.type
        if t not in (Gst.MessageType.ERROR, Gst.MessageType.WARNING):
            return
        src = message.src.get_name() if message.src else "?"
        if t == Gst.MessageType.ERROR:
            err, dbg = message.parse_error()
        else:
            err, dbg = message.parse_warning()
        stream = self._stream_for_element(src)
        prefix = f"{stream.label}: " if stream else ""

        if t == Gst.MessageType.WARNING:
            log.warning(f"GStreamer warning {prefix}[{src}] {err.message} | {dbg}")
            return

        hint = ""
        if dbg and "socket has closed" in dbg:
            hint = (" -> the core closed this shm socket (core GStreamer pipeline was "
                    "stopped/rebuilt). This file ends HERE; the source records nothing "
                    "more until the next start_cameras().")
        elif src.startswith("ivr_in") and "open" in f"{err.message} {dbg or ''}".lower():
            hint = " -> shm socket missing: core pipeline not running for this camera?"
        log.error(f"GStreamer ERROR {prefix}[{src}] {err.message} | {dbg}{hint}")
        if stream:
            if stream.error:          # follow-up errors ("Internal data stream error")
                return
            stream.error = f"{err.message} ({dbg.splitlines()[-1] if dbg else ''})"
        self.recording_error.emit(f"{prefix}{err.message}{hint}")

    def _stream_for_element(self, name):
        for prefix in ("ivr_in", "ivr_enc", "ivr_out"):
            if name.startswith(prefix):
                try:
                    return self._streams.get(int(name[len(prefix):]))
                except ValueError:
                    return None
        return None

    # ------------------------------------------------------------------ start / stop

    def start_cameras(self) -> bool:
        # All branches (cameras + scoreboard) live in ONE pipeline, so they
        # share one clock and start at the same running time. `videorate`
        # on every branch turns that into a constant frame rate: AVI has no
        # per-frame timestamps, so without it any frame dropped by the leaky
        # queue would shorten that file and shift it against the others.
        # With it, position X ms means the same moment in every file.
        if self.pipeline is not None:
            # Previously the old pipeline was silently overwritten: it kept
            # running (leaked), kept its shm connections and its encoders.
            log.error(f"start_cameras() while a recording pipeline already exists "
                      f"(is_recording={self.is_recording}) — stopping the old one first")
            self.stop_cameras()

        cam_indices = list(range(1, self.camera_count + 1))
        missing = self._wait_for_sockets(cam_indices)
        for idx in missing:
            log.error(f"Camera {idx}: shm socket {self._shm_socket(idx)} does not exist — "
                      f"NOT recording this camera (core pipeline down for it?)")
        cam_indices = [i for i in cam_indices if i not in missing]
        if not cam_indices:
            self._fail("No camera shm socket available — nothing to record")
            return False

        self._streams = {}
        pipe: str = ""

        if self._scoreboard_available():
            self._streams[0] = _RecStream(0, self.get_scoreboard_filepath(self.segments))
            pipe += (
                f"{self._shmsrc(0)} name=ivr_in0 ! "
                f"video/x-raw,width=1280,height=720,framerate=30/1,"
                f"format=NV12,interlace-mode=progressive ! "
                # Plain CPU scaling: at 480x270 it costs next to nothing and
                # avoids VA-memory caps negotiation with the software encoder.
                f"queue leaky=downstream ! videorate ! videoscale ! videoconvert ! "
                f"video/x-raw,width={self.SCOREBOARD_WIDTH},height={self.SCOREBOARD_HEIGHT},"
                f"framerate={self.fps}/1,format=I420 ! "
                # MJPEG: every frame is a keyframe, so replay seeks (frame
                # steps included) land exactly where the camera player is.
                f"jpegenc name=ivr_enc0 quality=85 ! avimux ! "
                f"filesink name=ivr_out0 location={self._streams[0].path} "
            )

        for idx in cam_indices:
            self._streams[idx] = _RecStream(idx, self.get_filepath(idx, self.segments))
            pipe += (
                f"{self._shmsrc(idx)} name=ivr_in{idx} ! "
                f"video/x-raw,width={self.res_width},height={self.res_height},"
                f"framerate={self.fps}/1,format=NV12,interlace-mode=progressive ! "
                f"queue leaky=downstream ! videorate ! vapostproc ! "
                f"vah264enc name=ivr_enc{idx} bitrate=4000 ! avimux ! "
                f"filesink name=ivr_out{idx} location={self._streams[idx].path} "
            )

        log.info(f"Starting recording fight={self.fight_num} segment={self.segments} "
                 f"sources={[s.label for s in self._streams.values()]}")
        log.debug(f"Recording pipeline: {pipe}")

        try:
            pipeline = Gst.parse_launch(pipe)
        except GLib.Error as exc:
            self._fail(f"Could not build recording pipeline: {exc.message}")
            log.error(f"Failed pipeline string: {pipe}")
            return False

        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self.handle_message)
        bus.enable_sync_message_emission()
        bus.connect("sync-message", self._on_sync_message)
        self.pipeline = pipeline
        self._attach_probes()

        ret = pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            msg = bus.timed_pop_filtered(0, Gst.MessageType.ERROR)
            reason = msg.parse_error()[0].message if msg else "unknown"
            self._teardown()
            self._fail(f"Recording pipeline failed to start: {reason}")
            return False

        self._started_at = time.monotonic()
        self.is_recording = True
        self._start_stats_timer()
        log.info(f"Recording started (state change: {ret.value_nick})")
        self.is_recording_stream.emit(True)
        return True

    def stop_cameras(self):
        if not self.pipeline:
            log.debug("stop_cameras(): no pipeline")
            return
        t0 = time.monotonic()
        log.info(f"Stopping recording fight={self.fight_num} segment={self.segments}")
        self.pipeline.send_event(Gst.Event.new_eos())

        bus = self.pipeline.get_bus()
        got_eos = False
        deadline = t0 + self.EOS_TIMEOUT_S
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            msg = bus.timed_pop_filtered(int(remaining * Gst.SECOND),
                                         Gst.MessageType.EOS | Gst.MessageType.ERROR)
            if msg is None:
                break
            if msg.type == Gst.MessageType.EOS:
                got_eos = True
                break
            # ERROR is already logged by the sync handler; keep waiting for EOS.

        took = time.monotonic() - t0
        unfinished = [s.label for s in self._streams.values() if not s.eos]
        if got_eos:
            log.info(f"EOS after {took:.2f}s — all files finalized")
        else:
            log.error(f"EOS NOT reached after {took:.2f}s. Not finalized: {unfinished or 'none?'} "
                      f"— their AVI index is missing, replay may not play/seek for them")

        self._send_stats(final=True)
        self._teardown()
        for s in self._streams.values():
            size = os.path.getsize(s.path) if os.path.exists(s.path) else -1
            level = logging.INFO if size > 64 * 1024 and not s.error else logging.WARNING
            log.log(level, f"  {s.label}: {s.shm_in.frames} frames in, {s.encoded.frames} encoded, "
                           f"file {size / 1e6:.1f} MB{' ERROR: ' + s.error if s.error else ''} -> {s.path}")

        self.is_recording = False
        self.is_recording_stream.emit(False)

    def _teardown(self):
        self._stop_stats_timer()
        if self.pipeline:
            bus = self.pipeline.get_bus()
            try:
                bus.remove_signal_watch()
                bus.disable_sync_message_emission()
            except Exception:
                pass
            self.pipeline.set_state(Gst.State.NULL)
        self.pipeline = None

    def _fail(self, message):
        log.error(message)
        self.is_recording = False
        self.recording_error.emit(message)

    def stop(self):
        if self.is_recording or self.pipeline:
            self.stop_cameras()

    def _wait_for_sockets(self, indices):
        deadline = time.monotonic() + self.SOCKET_WAIT_S
        missing = [i for i in indices if not os.path.exists(self._shm_socket(i))]
        if missing:
            log.warning(f"shm sockets missing for cameras {missing}, waiting up to {self.SOCKET_WAIT_S}s "
                        f"(core pipeline restarting?)")
        while missing and time.monotonic() < deadline:
            time.sleep(0.05)
            missing = [i for i in missing if not os.path.exists(self._shm_socket(i))]
        return missing

    # ------------------------------------------------------------------ diagnostics

    def _attach_probes(self):
        for idx, s in self._streams.items():
            src = self.pipeline.get_by_name(f"ivr_in{idx}")
            enc = self.pipeline.get_by_name(f"ivr_enc{idx}")
            out = self.pipeline.get_by_name(f"ivr_out{idx}")
            if src:
                src.get_static_pad("src").add_probe(
                    Gst.PadProbeType.BUFFER, self._count_probe, s.shm_in)
            if enc:
                enc.get_static_pad("src").add_probe(
                    Gst.PadProbeType.BUFFER, self._count_probe, s.encoded)
            if out:
                out.get_static_pad("sink").add_probe(
                    Gst.PadProbeType.EVENT_DOWNSTREAM, self._eos_probe, s)

    @staticmethod
    def _count_probe(pad, info, counter):
        buf = info.get_buffer()
        counter.hit(buf.get_size() if buf else 0)
        return Gst.PadProbeReturn.OK

    @staticmethod
    def _eos_probe(pad, info, stream):
        ev = info.get_event()
        if ev and ev.type == Gst.EventType.EOS:
            stream.eos = True
        return Gst.PadProbeReturn.OK

    def _start_stats_timer(self):
        if self._stats_timer is None:
            self._stats_timer = QTimer(self)
            self._stats_timer.timeout.connect(self._send_stats)
        self._stats_timer.start(self.STATS_INTERVAL_MS)
        self._summary_counter = 0

    def _stop_stats_timer(self):
        if self._stats_timer is not None:
            self._stats_timer.stop()

    def _send_stats(self, final=False):
        uptime = time.monotonic() - self._started_at
        out = {"recording": not final and self.is_recording, "fight_num": self.fight_num,
               "segment": self.segments, "uptime_s": round(uptime, 1), "streams": {}}
        for idx, s in self._streams.items():
            shm_in = s.shm_in.read()
            enc = s.encoded.read()
            size = os.path.getsize(s.path) if os.path.exists(s.path) else 0
            growth = size - s.last_size
            s.last_size = size
            if not final:
                self._check_stall(s, "shm_in", shm_in, uptime)
                self._check_stall(s, "encoded", enc, uptime)
            out["streams"][str(idx)] = {
                "label": s.label, "shm_in": shm_in, "encoded": enc,
                "file_bytes": size, "file_growth": growth, "error": s.error,
                "stalled": dict(s.stalled),
            }
        self._summary_counter = getattr(self, "_summary_counter", 0) + 1
        if final or self._summary_counter % 10 == 0:
            log.debug("stats " + "  ".join(
                f"{v['label']}: in {v['shm_in']['fps']}fps/gap{v['shm_in']['max_gap_ms']}ms "
                f"enc {v['encoded']['fps']}fps file {v['file_bytes'] / 1e6:.1f}MB"
                for v in out["streams"].values()))
        self.diagnostics_stats.emit(out)

    def _check_stall(self, s, stage, snap, uptime):
        since = snap["ms_since_last"]
        what = {"shm_in": "from the core shm socket", "encoded": "out of the encoder"}[stage]
        stalled = (since is None and uptime > 3) or (since is not None and since > self.STALL_MS)
        if stalled and not s.stalled[stage]:
            s.stalled[stage] = True
            detail = "never received a frame" if since is None else f"no frame for {since} ms"
            log.warning(f"STALL {s.label}: {detail} {what}")
        elif not stalled and s.stalled[stage]:
            s.stalled[stage] = False
            log.warning(f"RESUMED {s.label}: frames flowing again {what} (max gap {snap['max_gap_ms']} ms)")

    # ------------------------------------------------------------------ paths

    def get_filepath(self, idx, segment):
        return f"{records_path}/id{self.fight_num}_camera{idx}_segment{segment}.avi"

    def get_scoreboard_filepath(self, segment):
        return f"{records_path}/id{self.fight_num}_scoreboard_segment{segment}.avi"

    def has_recording(self, segment=None):
        """True if at least one camera file of the segment exists (default: the
        current one), i.e. a replay can be opened without a running recording."""
        segment = self.segments if segment is None else segment
        return any(os.path.exists(self.get_filepath(idx, segment))
                   for idx in range(1, self.camera_count + 1))

    _RECORD_FILE = re.compile(r"^id(?P<fight>.+)_camera(?P<cam>\d+)_segment(?P<seg>\d+)\.avi$")
    MIN_PLAYABLE_BYTES = 64 * 1024     # smaller = a recording that never really started

    def load_last_recording(self) -> bool:
        """Point fight_num/segments at the newest recording on disk, so a replay
        can be opened when nothing is recording (e.g. after an IVR restart,
        when fight_num/segments were reset). Returns False if there is none.
        Only call while not recording."""
        if self.is_recording:
            return False
        newest = {}   # fight -> (latest mtime, highest playable segment)
        for path in glob.glob(os.path.join(records_path, "*.avi")):
            m = self._RECORD_FILE.match(os.path.basename(path))
            if not m:
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            if st.st_size < self.MIN_PLAYABLE_BYTES:
                continue
            fight, seg = m.group("fight"), int(m.group("seg"))
            mtime, best_seg = newest.get(fight, (0.0, -1))
            newest[fight] = (max(mtime, st.st_mtime), max(best_seg, seg))
        if not newest:
            log.info("No previous recording found on disk")
            return False
        fight, (_, seg) = max(newest.items(), key=lambda kv: kv[1][0])
        self.fight_num = fight
        self.segments = seg
        log.info(f"Loaded last recording from disk: fight={fight} segments 0..{seg}")
        return True

    def has_scoreboard_recording(self, segment):
        return os.path.exists(self.get_scoreboard_filepath(segment))

    def _shm_socket(self, idx):
        return f"/tmp/camera{idx}_shm_socket"

    def _shmsrc(self, idx):
        return f"shmsrc socket-path={self._shm_socket(idx)} do-timestamp=true is-live=true"

    def _scoreboard_available(self):
        # Core only creates camera0's socket when is_scoreboard is on. Both
        # checks matter: a shmsrc pointing at a missing socket errors out the
        # whole pipeline and would stop the camera recordings with it.
        if not self.is_scoreboard:
            return False
        if not os.path.exists(self._shm_socket(0)):
            log.warning("Scoreboard enabled but no scoreboard socket found — recording cameras only.")
            return False
        return True

    def input_problems(self):
        """Labels of the sources that have no video input right now.
        Recording: sources whose shm input stalled or errored. Not recording:
        sources whose core shm socket does not exist."""
        if self.is_recording:
            return [s.label for s in self._streams.values()
                    if s.stalled["shm_in"] or s.error]
        expected = list(range(1, self.camera_count + 1))
        if self.is_scoreboard:
            expected.insert(0, 0)
        return ["Scoreboard" if i == 0 else f"Camera {i}"
                for i in expected if not os.path.exists(self._shm_socket(i))]

    def new_segment(self):
        self.segments += 1

    def reset_segments(self):
        self.segments = 0

    def release_records(self):
        if self.delete_records:
            removed = 0
            for path in glob.glob(os.path.join(records_path, '*')):
                try:
                    os.remove(path)
                    removed += 1
                except Exception as e:
                    log.warning(f"Failed to remove {path}: {e}")
            log.info(f"Released records: deleted {removed} files")