from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import posixpath
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar

import httpx
import websocket

from ...enums import PrinterState
from .._protocols.payload import PayloadWarnings, decode_payload, present
from .._protocols.backoff import RECONNECT_MAX as _RECONNECT_MAX, RECONNECT_MIN as _RECONNECT_MIN, reconnect_delay  # noqa: F401  (tests read the bounds here)
from .status import AttributesMessage, Envelope, FanSpeedBlock, LightBlock, PrintInfoBlock, StatusMessage
from ...services.abstract_printer_client import (
    AbstractPrinterClient,
    CameraUnavailable,
    CommandRejected,
    ConnectionField,
    Alarm,
    DiscoveredPrinter,
    PrinterCapabilities,
    PrinterFile,
    PrinterRecording,
    RecordingStream,
    RecordingUnavailable,
    StartPrintOptions,
)
from .._protocols.http_media import guess_type, open_http_media, pin_to_host
import asyncio
from ...services.discovery_net import Network
from ..printer_topology import PrinterTopology

logger = logging.getLogger(__name__)


def _as_bool(v: object) -> bool:
    """Coerce a config value (which arrives as a string from the frontend) to bool."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


DEFAULT_PORT = 3030
_CAMERA_PORT = 3031
_ACK_TIMEOUT = 10.0
_KEEPALIVE_INTERVAL = 50.0   # seconds between GET_STATUS keepalives
_TICK = 5.0                  # how often the keepalive thread wakes to check staleness
# App-level staleness: the printer pushes status frames and answers the 50 s keepalive, so no message for this long means the
# link is dead even when the TCP socket (and the WebSocket ping) has not noticed yet (a pulled plug, a sleeping access point).
STALE_TIMEOUT = 2.5 * _KEEPALIVE_INTERVAL
_RGB_WAIT = 2.0              # how long set_chamber_light waits for a status frame that reports the accent colour
_JOIN_TIMEOUT = 2.0
_HISTORY_BATCH = 20          # task ids per Cmd 321 request
_LOCAL = "/local/"           # the printer's internal storage; PrinterFile ids are paths relative to it

# SDCP TimeLapseVideoStatus: 0 not shot, 1 file exists, 2 deleted, 3 generating, 4 generation failed. 0 and 2 are not recordings.
_TIMELAPSE_STATUS = {1: "ready", 3: "processing", 4: "failed"}
_TIMELAPSE_UNREADY = {3: "This timelapse is still being generated", 4: "The printer failed to generate this timelapse",
                      2: "This timelapse was deleted on the printer", 0: "No timelapse was recorded for this print"}
_TASK_ID_FORBIDDEN = set("/\\\x00\r\n?#%&")


class _Cmd:
    GET_STATUS = 0
    GET_ATTR = 1
    START_PRINT = 128
    SUSPEND_PRINT = 129
    STOP_PRINT = 130
    RESTORE_PRINT = 131
    GET_FILE_LIST = 258
    DELETE_FILE = 259
    GET_HISTORY = 320          # SDCP V3 "Retrieve Historical Tasks": Data.HistoryData = [task id, ...]
    GET_HISTORY_DETAIL = 321   # SDCP V3 "Retrieve Task Details": Data.Id = [task id, ...] -> Data.HistoryDetailList
    EDIT_VIDEO_STREAMING = 386
    EDIT_AXIS_NUMBER = 401
    EDIT_AXIS_ZERO = 402
    EDIT_STATUS_DATA = 403


_CMD_NAMES = {
    _Cmd.START_PRINT: "start", _Cmd.SUSPEND_PRINT: "pause", _Cmd.STOP_PRINT: "stop", _Cmd.RESTORE_PRINT: "resume",
    _Cmd.DELETE_FILE: "delete", _Cmd.EDIT_AXIS_NUMBER: "jog", _Cmd.EDIT_AXIS_ZERO: "home", _Cmd.EDIT_STATUS_DATA: "settings",
}

# SDCP V3 Cmd 128 (start print) Ack codes. From the spec; not yet confirmed on a Centauri Carbon (BIZ-425).
_START_ACK_REASONS = {
    1: "the printer is busy",
    2: "the file was not found on the printer",
    3: "the file failed its MD5 check",
    4: "the printer could not read the file",
    5: "the file's resolution does not match the printer",
    6: "the printer does not recognise the file format",
    7: "the file was sliced for a different printer model",
}

# PrintInfo.Status sub-state codes reported by the printer
_PRINT_INFO_STATE: dict[int, str] = {
    0:  "standby",
    1:  "warming_up",
    5:  "pausing",
    6:  "paused",
    8:  "cancelled",
    9:  "complete",
    13: "printing",
    14: "cancelled",
    20: "leveling",
}
_ACTIVE = frozenset({"printing", "warming_up", "leveling", "pausing", "paused"})

# Normalized state strings used by the rest of the app (matches Bambu convention)
_NORM_STATE: dict[str, str] = {
    "standby":   PrinterState.IDLE,
    "printing":  PrinterState.RUNNING,
    "warming_up":PrinterState.RUNNING,
    "leveling":  PrinterState.RUNNING,
    "pausing":   PrinterState.RUNNING,
    "paused":    PrinterState.PAUSE,
    "complete":  PrinterState.FINISH,
    "cancelled": PrinterState.FAILED,
}

_TEMP_MAP = {
    "TempOfNozzle":    "nozzle",
    "TempTargetNozzle":"nozzle_target",
    "TempOfHotbed":    "bed",
    "TempTargetHotbed":"bed_target",
    "TempOfBox":       "chamber",
    "TempTargetBox":   "chamber_target",
}

_FAN_KEYS = (("fan_model", "ModelFan"), ("fan_aux", "AuxiliaryFan"), ("fan_box", "BoxFan"))


def derive_print_state(codes: list, pi_status: object, prev: str | None) -> str:
    """The client's print state from one status frame. `prev` is the state before it (None for the first frame of a session).

    * A known `PrintInfo.Status` wins. (A real FINISH frame is `CurrentStatus [0]`, `PrintInfo.Status 9`.)
    * `CurrentStatus` 8 means complete only when `PrintInfo.Status` gives nothing usable (older documentation; unconfirmed).
    * An unknown sub-state seen while a print is under way (`CurrentStatus [1]`, or the previous frame was a print state) is
      still printing: reading it as idle would let the queue send another job onto a busy printer.
    * A cancel is latched: the printer may drop from cancelled back to standby within seconds, and the queue's reconcile
      would then record the cancelled job as complete. It stays cancelled until the next print starts (a print sub-state, or
      `CurrentStatus [1]`), or the session restarts.
    * Standby with `CurrentStatus [1]` is a print starting, so it reads as printing (not idle, which reconcile would close).
    """
    top = codes[0] if codes else 0
    if isinstance(pi_status, int) and not isinstance(pi_status, bool) and pi_status in _PRINT_INFO_STATE:
        state = _PRINT_INFO_STATE[pi_status]
    elif 8 in codes:
        state = "complete"
    elif top == 1 or (pi_status is not None and prev in _ACTIVE):
        state = "printing"
    else:
        state = "standby"
    if state == "standby" and top == 1:
        state = "printing"                                # a print starting: CurrentStatus [1] before its sub-state moves
    if state == "standby" and prev == "cancelled":
        state = "cancelled"
    return state


@dataclass
class ElegooState:
    connected: bool = False
    current_status: list = field(default_factory=list)
    error_number: int = 0
    print_state: str = "standby"
    filename: str | None = None
    task_id: str | None = None
    progress: float = 0.0
    layer_num: int | None = None
    total_layers: int | None = None
    current_ticks: float = 0.0
    total_ticks: float = 0.0
    print_speed_pct: int = 100
    temperatures: dict = field(default_factory=dict)
    fan_model: int = 0
    fan_aux: int = 0
    fan_box: int = 0
    chamber_light: bool = False
    rgb_light: list = field(default_factory=lambda: [0, 0, 0])
    rgb_reported: bool = False          # the printer has reported LightStatus.RgbLight this session
    video_url: str | None = None
    firmware_version: str | None = None
    machine_name: str | None = None
    mainboard_id: str = ""
    raw: dict = field(default_factory=dict, compare=False)

    # Compat shims so generic code that reads Bambu fields doesn't crash
    @property
    def raw_data(self) -> None:
        return None

    @property
    def state(self) -> str:
        return _NORM_STATE.get(self.print_state, self.print_state.upper())

    @property
    def current_print(self) -> str | None:
        return self.filename

    @property
    def remaining_time(self) -> int:
        if self.print_state != "complete" and self.total_ticks > 0 and self.current_ticks < self.total_ticks:
            return int((self.total_ticks - self.current_ticks) / 60)
        return 0


def _epoch_to_iso(value: Any) -> str | None:
    """SDCP `CreateTime` is epoch seconds; absent or 0 means the printer did not report one."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def serialize_elegoo(state: ElegooState, printer_id: int) -> dict:
    total_ticks = getattr(state, "total_ticks", 0)
    current_ticks = getattr(state, "current_ticks", 0)
    if getattr(state, "print_state", "") != "complete" and total_ticks > 0 and current_ticks < total_ticks:
        remaining_time = int((total_ticks - current_ticks) / 60)
    else:
        remaining_time = getattr(state, "remaining_time", 0) or 0
    return {
        "printer_type": "elegoo_centauri",
        "id": printer_id,
        "connected": state.connected,
        "state": getattr(state, "state", "unknown"),
        "current_print": getattr(state, "filename", None) or getattr(state, "current_print", None),
        "progress": getattr(state, "progress", 0.0),
        "remaining_time": remaining_time,
        "layer_num": getattr(state, "layer_num", None),
        "total_layers": getattr(state, "total_layers", None),
        "temperatures": getattr(state, "temperatures", {}),
        "fan_model": getattr(state, "fan_model", 0),
        "fan_aux": getattr(state, "fan_aux", 0),
        "fan_box": getattr(state, "fan_box", 0),
        "speed_factor": getattr(state, "print_speed_pct", 100) / 100.0,
        "klippy_state": "ready" if state.connected else "disconnected",
        "cover_url": None,
        # Vendor keys (pass through the open state models):
        "chamber_light": bool(getattr(state, "chamber_light", False)),
        "firmware_version": getattr(state, "firmware_version", None),
        "machine_name": getattr(state, "machine_name", None),
        "task_id": getattr(state, "task_id", None),
        "error_number": getattr(state, "error_number", 0),
    }


@dataclass
class _Reply:
    ack: int
    data: dict
    error: bool                          # arrived on sdcp/error/ rather than sdcp/response/


@dataclass
class _Waiter:
    event: threading.Event = field(default_factory=threading.Event)
    reply: _Reply | None = None
    dropped: bool = False                # released because the link closed, not answered


def _close_ws(ws: websocket.WebSocketApp, *, polite: bool) -> None:
    """End `run_forever` on another thread. `WebSocketApp.close()` alone does not reliably wake a thread blocked in its select
    loop, so the raw socket is also shut down (which always does). `polite` sends the close frame first."""
    ws.keep_running = False
    conn = getattr(ws, "sock", None)
    raw = getattr(conn, "sock", None)
    if polite and conn is not None:
        try:
            # Send the close frame only. `conn.close()` would wait for the reply (stalling the event loop when called there),
            # then shut down and close the fd back to back from this thread; closing the fd drops it from the reader's epoll
            # set, and a reader not yet scheduled loses the wakeup and sits out ping_timeout. Shutting down (below) without
            # closing wakes it; `_run_ws` closes the fd after.
            conn.send_close()
        except Exception:
            logger.debug("Elegoo close handshake failed", exc_info=True)
    if raw is not None:
        try:
            raw.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _rejection_reason(cmd: int, reply: _Reply) -> str:
    """User-facing text for a refused command, from the SDCP ack code."""
    what = _CMD_NAMES.get(cmd, f"Cmd {cmd}")
    if cmd == _Cmd.START_PRINT and reply.ack in _START_ACK_REASONS:
        return f"The printer refused to start the print: {_START_ACK_REASONS[reply.ack]} (code {reply.ack})"
    if reply.ack < 0:
        return f"The printer reported an error for the {what} command"
    return f"The printer refused the {what} command (code {reply.ack})"


def _relative_id(name: str, rel_dir: str) -> str:
    """A file-list entry's `name` as an id relative to /local/. Entries come back absolute (`/local/Benchy.gcode`, sometimes
    `/local//Benchy.gcode`) or bare (`Benchy.gcode`, relative to the listed directory); a name outside /local/ is dropped."""
    if name.startswith("/"):
        norm = posixpath.normpath(name)
        if norm != _LOCAL.rstrip("/") and not norm.startswith(_LOCAL):
            return ""
        rel = norm[len(_LOCAL):]
    else:
        rel = posixpath.normpath(posixpath.join(rel_dir, name)) if name else ""
    rel = rel.strip("/")
    if not rel or rel == "." or rel.startswith(".."):
        return ""
    return rel


class ElegooCentauriClient(AbstractPrinterClient):
    print_artifact_kind = "gcode"
    # Plain .gcode is what the Centauri prints (OrcaSlicer's ElegooLink uploads .gcode); a pre-sliced .gcode starts like a
    # sliced one. `.gcode.3mf` acceptance is unconfirmed, so sliced archives stay off (BIZ-425).
    raw_gcode_supported = True
    sliced_archive_supported = False
    video_stream_keepalive = True        # Cmd 386 streams stop after 60 s without a renewal
    printer_type: ClassVar[str] = "elegoo_centauri"

    def __init__(
        self,
        ip_address: str,
        port: int = DEFAULT_PORT,
        on_state_change: Callable | None = None,
        on_print_complete: Callable | None = None,
        bed_type: int | str = 4,
        bed_leveling: bool | str = True,
        timelapse: bool | str = False,
    ) -> None:
        self._ip = ip_address
        self._port = int(port)  # coerce — frontend sends strings
        # Per-printer print defaults sent with every start_print (see start_print).
        self._bed_type = int(bed_type)
        self._bed_leveling = _as_bool(bed_leveling)
        self._timelapse = _as_bool(timelapse)
        self._on_state_change = on_state_change
        self._on_print_complete = on_print_complete

        self._payload_warnings = PayloadWarnings(logger)    # throttled "dropped malformed field" warnings
        self.state = ElegooState()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._ws: websocket.WebSocketApp | None = None

        self._pending: dict[str, _Waiter] = {}          # RequestID -> waiter, guarded by _lock

        self._video_url_event = threading.Event()
        self._pending_video_url: str | None = None
        self._status_event = threading.Event()          # set on every parsed status frame
        # None until the first status frame of a session: that frame only seeds it, so connecting to a printer resting in
        # FINISH does not report a completion (and re-arm the plate gate) for a print that ended long ago.
        self._prev_print_state: str | None = None
        self._last_message_at: float | None = None      # monotonic; None = nothing received this session
        self._messages_received = 0
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------
    # ABC metadata
    # ------------------------------------------------------------------

    @classmethod
    async def discover_host(cls, net: Network, ip: str) -> DiscoveredPrinter | None:
        """SDCP discovery: the datagram `M99999` to UDP 3000 is answered with a JSON description (documented in the
        SDCP spec; usually sent as a broadcast, here unicast to each address so it works across VLANs)."""
        reply = await net.udp_request(ip, 3000, b"M99999", 1.0)
        return cls.parse_discovery_reply(ip, reply) if reply else None

    @staticmethod
    def parse_discovery_reply(ip: str, datagram: bytes) -> DiscoveredPrinter | None:
        try:
            d = json.loads(datagram.decode("utf-8", "replace"))["Data"]
        except Exception:
            return None
        if not isinstance(d, dict) or "MainboardID" not in d:
            return None
        found_ip = d.get("MainboardIP") or ip
        return DiscoveredPrinter(
            printer_type="elegoo_centauri", ip=ip, model=d.get("MachineName"), name=d.get("Name"),
            serial=d.get("MainboardID"), connection_config={"ip_address": ip, "port": DEFAULT_PORT},
            note=None if found_ip == ip else f"Printer reports its own address as {found_ip}",
        )

    @classmethod
    def connection_fields(cls) -> list[ConnectionField]:
        return [
            ConnectionField(
                name="ip_address",
                label="IP Address",
                field_type="text",
                placeholder="192.168.1.x",
            ),
            ConnectionField(
                name="port",
                label="Port",
                field_type="number",
                default=DEFAULT_PORT,
                required=False,
            ),
            ConnectionField(
                name="bed_type",
                label="Bed type",
                field_type="number",
                default=4,
                required=False, connects=False,
                help_text="Elegoo plate type code (PrintPlatformType) sent when starting a print.",
            ),
            ConnectionField(
                name="bed_leveling",
                label="Auto bed leveling",
                field_type="number",
                default=1,
                required=False, connects=False,
                help_text="1 = run bed-flatness calibration before each print, 0 = skip.",
            ),
            ConnectionField(
                name="timelapse",
                label="Timelapse",
                field_type="number",
                default=0,
                required=False, connects=False,
                help_text="1 = record a timelapse during the print, 0 = off.",
            ),
        ]

    def refresh_topology(self, configuration: dict) -> PrinterTopology:
        from ..printer_topology import PrinterTopology
        sizes = configuration.get('nozzle_sizes_mm') or [configuration.get('fitted_nozzle_mm')]
        if len(sizes) != 1 or not sizes[0]:
            raise ValueError('Supply the installed nozzle size; this device does not report it')
        positions = configuration.get('positions') or [{'id': 'spool', 'filament': None}]
        if len(positions) != 1:
            raise ValueError('This printer has one filament position')
        self.request_status_update()
        return PrinterTopology.model_validate({'tools': [{'id': 'T0', 'nozzle_mm': sizes[0]}], 'positions': positions, 'swapping': False})

    def serialize_state(self, printer_id: int) -> dict:
        return serialize_elegoo(self.state, printer_id)

    def get_capabilities(self) -> PrinterCapabilities:
        """What this client actually does; pinned key by key in tests (test_capability_snapshot)."""
        return PrinterCapabilities(
            camera=True,
            pause_resume=True,
            chamber_light=True,
            # Per-print options start_print sends (Calibration_switch / Tlp_Switch), as Bambu flags its own.
            bed_levelling=True,
            timelapse=True,
            file_upload=True,
            gcode=False,
            fan_control=True,
            # The bed setpoint (the console baseline). Nozzle/chamber setpoints have their own flags, off below.
            temp_control=True,
            # X/Y jog, single-axis homing and nozzle/chamber setpoints stay off until their SDCP payloads are confirmed on
            # hardware (BIZ-425): jog()/home_axes() implement the documented Cmd 401/402 forms but nothing routes to them yet.
            direct_upload=True,
            # SDCP file list + delete are implemented; download is not (no documented read command).
            file_browser=True,
            file_delete=True,
            # Timelapses from the SDCP print history. No delete: SDCP only deletes whole history records (Cmd 322).
            recordings=True,
        )

    def control_endpoint(self) -> tuple[str, int] | None:
        return (self._ip, self._port)        # the SDCP WebSocket; test-connection probes it on failure

    # ------------------------------------------------------------------
    # State properties
    # ------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        with self._lock:
            return self.state.connected

    @property
    def is_idle(self) -> bool:
        with self._lock:
            return self.state.print_state in ("standby", "complete", "cancelled")

    @property
    def is_printing(self) -> bool:
        with self._lock:
            return self.state.print_state in ("printing", "warming_up", "leveling", "pausing")

    @property
    def camera_mjpeg_url(self) -> str | None:
        # Centauri Carbon camera is always at port 3031/video; use video_url if
        # the printer returned one via Cmd 386, otherwise use the known fallback.
        with self._lock:
            return self.state.video_url or f"http://{self._ip}:{_CAMERA_PORT}/video"

    @property
    def camera_rtsp_url(self) -> str | None:
        return None

    @property
    def file_upload_supported(self) -> bool:
        return True

    @property
    def gcode_supported(self) -> bool:
        return False

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    def connect(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Start the WebSocket and keepalive threads. Idempotent: a second call while they run only updates the loop."""
        with self._lock:
            self._loop = loop
            if any(t.is_alive() for t in self._threads):
                return
            self._stop_event = threading.Event()       # a fresh one per session: an old thread still exiting keeps its own
            stop = self._stop_event
            self._threads = [
                threading.Thread(target=self._run_ws, args=(stop,), name=f"elegoo-{self._ip}", daemon=True),
                threading.Thread(target=self._run_sdcp_keepalive, args=(stop,), name=f"elegoo-ka-{self._ip}", daemon=True),
            ]
            threads = list(self._threads)
        for t in threads:
            t.start()

    def _run_ws(self, stop: threading.Event) -> None:
        url = f"ws://{self._ip}:{self._port}/websocket"
        attempt = 0
        while not stop.is_set():
            opened: list[Any] = []                       # the session's WebSocket, kept past teardown so its fd can be closed

            def on_open(w: websocket.WebSocketApp, opened: list[Any] = opened) -> None:
                opened.append(w.sock)
                self._on_ws_open(w)

            ws = websocket.WebSocketApp(
                url,
                on_open=on_open,
                on_message=self._on_ws_message,
                on_close=self._on_ws_close,
                on_error=self._on_ws_error,
            )
            received_before = self._messages_received
            self._last_message_at = None
            self._ws = ws
            ws.run_forever(ping_interval=30, ping_timeout=10)
            for conn in opened:
                # A polite `_close_ws` sends the close frame, which marks the connection closed, so teardown's `close()`
                # returns early and never releases the fd. Close it here, on this thread, now that the reader has exited.
                conn.shutdown()
            self._ws = None
            self._mark_disconnected()                    # a session that ended without a close frame (refused, reset)
            self._release_waiters()
            if stop.is_set():
                break
            if self._messages_received != received_before:
                attempt = 0                              # that session worked: start the backoff over
            stop.wait(reconnect_delay(attempt))
            attempt += 1

    def _run_sdcp_keepalive(self, stop: threading.Event) -> None:
        last_keepalive = time.monotonic()
        while not stop.wait(_TICK):
            now = time.monotonic()
            self.check_staleness(now)
            if self._ws is not None and now - last_keepalive >= _KEEPALIVE_INTERVAL:
                self._send(_Cmd.GET_STATUS, {}, wait_ack=False)
                last_keepalive = now

    def check_staleness(self, now: float | None = None) -> bool:
        """Mark the printer disconnected and drop the socket (the WebSocket thread then reconnects) when nothing has arrived
        for STALE_TIMEOUT. Returns True when it did."""
        last = self._last_message_at
        now = time.monotonic() if now is None else now
        if last is None or now - last < STALE_TIMEOUT:
            return False
        logger.warning("Elegoo %s: no message for %.0f s, reconnecting", self._ip, now - last)
        self._last_message_at = None
        self._mark_disconnected()
        ws = self._ws
        if ws is not None:
            _close_ws(ws, polite=False)        # a dead link would block a close handshake
        return True

    def disconnect(self, timeout: int = 0) -> None:
        with self._lock:
            stop = self._stop_event
            threads, self._threads = self._threads, []
        stop.set()
        ws = self._ws
        if ws:
            _close_ws(ws, polite=True)
        self._mark_disconnected()
        self._release_waiters()
        me = threading.current_thread()
        try:
            asyncio.get_running_loop()
            join_timeout = 0.1                            # called on the event loop: never stall it; the threads exit on their own
        except RuntimeError:
            join_timeout = timeout or _JOIN_TIMEOUT
        for t in threads:
            if t is not me and t.is_alive():
                t.join(timeout=join_timeout)

    def _mark_disconnected(self) -> None:
        """connected -> False, publishing the change once (also from disconnect(), so the UI never shows a removed link as live)."""
        with self._lock:
            was_connected = self.state.connected
            self.state.connected = False
            state = self.state
        if was_connected:
            self._dispatch(self._on_state_change, state)

    def _release_waiters(self) -> None:
        with self._lock:
            waiters = list(self._pending.values())
        for w in waiters:
            w.dropped = True
            w.event.set()

    def _dispatch(self, callback: Callable | None, state: ElegooState) -> None:
        loop = self._loop
        if callback is None or loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(callback(state), loop)
        except RuntimeError:                       # the loop shut down between the check and the call
            logger.debug("Elegoo %s: event loop gone, dropped a callback", self._ip)

    # ------------------------------------------------------------------
    # WebSocket event handlers
    # ------------------------------------------------------------------

    def _on_ws_open(self, ws: websocket.WebSocketApp) -> None:
        self._prev_print_state = None              # a new session seeds from its first frame (no stale completion)
        with self._lock:
            self.state.rgb_reported = False
        # Request current state and static attributes immediately on connect
        self._send(_Cmd.GET_STATUS, {}, wait_ack=False)
        self._send(_Cmd.GET_ATTR, {}, wait_ack=False)

    def _on_ws_close(self, ws: websocket.WebSocketApp, close_status_code: int | None, close_msg: str | None) -> None:
        self._mark_disconnected()
        self._release_waiters()

    def _on_ws_error(self, ws: websocket.WebSocketApp, error: object) -> None:
        # run_forever returns after an error and _run_ws reconnects with backoff. SDCP on the Centauri has no LAN
        # authentication that Themis knows of, so every failure here is "unreachable" (an auth mode is open in BIZ-425).
        logger.debug("Elegoo %s websocket error: %s", self._ip, error)

    def _on_ws_message(self, ws: websocket.WebSocketApp, message: str) -> None:
        self._last_message_at = time.monotonic()
        self._messages_received += 1
        try:
            data = json.loads(message)
        except Exception:
            return
        envelope, data = decode_payload(Envelope, data, printer=f"Elegoo {self._ip}", warnings=self._payload_warnings)
        if envelope is None:
            return
        topic = envelope.Topic or ""
        if "sdcp/status/" in topic or ("Status" in data and "Topic" not in data):
            self._parse_status_msg(data)
        elif "sdcp/attributes/" in topic:
            self._parse_attr_msg(data)
        elif "sdcp/response/" in topic:
            self._parse_response_msg(data, error=False)
        elif "sdcp/error/" in topic:
            self._parse_response_msg(data, error=True)
        elif "Status" in data:
            # Topic present but doesn't match known prefixes — still a status push
            self._parse_status_msg(data)

    # ------------------------------------------------------------------
    # Message parsers
    # ------------------------------------------------------------------

    def _parse_status_msg(self, raw_data: dict) -> None:
        msg, data = decode_payload(StatusMessage, raw_data, printer=f"Elegoo {self._ip}", warnings=self._payload_warnings)
        if msg is None or msg.Status is None:
            return
        status = msg.Status
        if not data.get("Status"):
            return

        new = ElegooState()

        # Carry forward fields that only arrive in GET_ATTR responses
        with self._lock:
            new.firmware_version = self.state.firmware_version
            new.machine_name = self.state.machine_name
            new.mainboard_id = self.state.mainboard_id
            new.rgb_light = list(self.state.rgb_light)
            new.rgb_reported = self.state.rgb_reported
            new.video_url = self.state.video_url

        new.connected = True
        new.raw = data

        codes = status.CurrentStatus if present(status, "CurrentStatus") else []
        if not isinstance(codes, list):
            codes = [codes]
        new.current_status = codes

        pi = status.PrintInfo or PrintInfoBlock()
        prev_state = self._prev_print_state
        new.print_state = derive_print_state(codes, pi.Status, prev_state)

        # PrintInfo fields (present during and after prints). Malformed values were already dropped by decode_payload.
        try:
            new.error_number = int(pi.ErrorNumber or 0)
        except (TypeError, ValueError):
            new.error_number = 0
        new.filename = pi.Filename or None
        new.task_id = pi.TaskId or None
        new.total_ticks = pi.TotalTicks
        new.current_ticks = pi.CurrentTicks
        new.total_layers = pi.TotalLayer or None
        new.layer_num = pi.CurrentLayer or None
        if new.total_ticks > 0:
            new.progress = min(new.current_ticks / new.total_ticks * 100.0, 100.0)
        else:
            new.progress = pi.Progress
        if new.print_state == "complete" and new.total_ticks > 0:
            new.progress = 100.0  # hardware: a finished print reports CurrentTicks just short of TotalTicks (99.4%)
        # Hardware key is PrintSpeedPct (verified on a Centauri Carbon); PrintSpeed kept as a fallback.
        new.print_speed_pct = pi.PrintSpeedPct if present(pi, "PrintSpeedPct") else pi.PrintSpeed

        # Temperatures
        temps = {}
        for sdcp_key, norm_key in _TEMP_MAP.items():
            if present(status, sdcp_key):
                temps[norm_key] = round(getattr(status, sdcp_key), 1)
        new.temperatures = temps

        # Fans
        fans = status.CurrentFanSpeed or FanSpeedBlock()
        new.fan_model = fans.ModelFan
        new.fan_aux = fans.AuxiliaryFan
        new.fan_box = fans.BoxFan

        # Lights — RgbLight only updated when present to preserve accent color
        lights = status.LightStatus or LightBlock()
        new.chamber_light = bool(lights.SecondLight)
        if lights.RgbLight is not None:
            new.rgb_light = list(lights.RgbLight)
            new.rgb_reported = True

        # Mainboard ID embedded in envelope
        if msg.Data and msg.Data.MainboardID:
            new.mainboard_id = msg.Data.MainboardID

        with self._lock:
            prev = self.state
            self.state = new
        self._prev_print_state = new.print_state
        self._status_event.set()

        if new != prev:
            self._dispatch(self._on_state_change, new)
        if new.print_state == "complete" and prev_state is not None and prev_state != "complete":
            self._dispatch(self._on_print_complete, new)

    def _parse_attr_msg(self, raw_data: dict) -> None:
        msg, _ = decode_payload(AttributesMessage, raw_data, printer=f"Elegoo {self._ip}", warnings=self._payload_warnings)
        if msg is None:
            return
        # Attributes arrive either top-level or nested under Data.Data
        attrs = msg.Attributes or (msg.Data.Data if msg.Data else None)
        if not attrs:
            return
        with self._lock:
            if attrs.MainboardID:
                self.state.mainboard_id = attrs.MainboardID
            if attrs.FirmwareVersion:
                self.state.firmware_version = attrs.FirmwareVersion
            if attrs.MachineName:
                self.state.machine_name = attrs.MachineName

    def _parse_response_msg(self, data: dict, error: bool = False) -> None:
        d = data.get("Data")
        if not isinstance(d, dict):
            return
        # Printer appends \x01 to RequestID in responses
        raw_rid = d.get("RequestID", "")
        request_id = raw_rid.rstrip("\x01") if isinstance(raw_rid, str) else ""

        if isinstance(d.get("MainboardID"), str) and d["MainboardID"]:
            with self._lock:
                self.state.mainboard_id = d["MainboardID"]

        inner = d.get("Data")
        inner = inner if isinstance(inner, dict) else {}
        # Result code lives at the envelope top level for most commands, but
        # print-control acks (start/stop/pause) nest it as Data.Data.Ack.
        ack = d.get("Result", d.get("Ack", inner.get("Ack", -1)))
        try:
            ack = int(ack)
        except (TypeError, ValueError):
            ack = -1
        if error and ack == 0:
            ack = -1                                   # an error frame is never a success, whatever code it carries

        # Cmd 386 (EDIT_VIDEO_STREAMING) response carries the live stream URL
        if d.get("Cmd") == _Cmd.EDIT_VIDEO_STREAMING and not error:
            video_url = str(inner.get("VideoUrl") or "").strip()
            if not video_url.startswith("http"):
                video_url = f"http://{self._ip}:{_CAMERA_PORT}/video"
            with self._lock:
                self.state.video_url = video_url
            self._pending_video_url = video_url
            self._video_url_event.set()

        with self._lock:
            waiter = self._pending.get(request_id)
            if waiter is not None:
                waiter.reply = _Reply(ack=ack, data=inner, error=error)
        if waiter is not None:
            waiter.event.set()

    # ------------------------------------------------------------------
    # Send helpers
    # ------------------------------------------------------------------

    def _post(self, cmd: int, data: dict, request_id: str) -> bool:
        ws = self._ws
        if not ws:
            return False
        with self._lock:
            mainboard_id = self.state.mainboard_id
        payload = {
            "Id": "",
            "Data": {
                "Cmd": cmd,
                "Data": data,
                "RequestID": request_id,
                "MainboardID": mainboard_id,
                "TimeStamp": int(time.time()),
                "From": 1,
            },
        }
        try:
            ws.send(json.dumps(payload))
        except Exception:
            logger.debug("Elegoo %s: send of Cmd %s failed", self._ip, cmd, exc_info=True)
            return False
        return True

    def _call(self, cmd: int, data: dict) -> _Reply | None:
        """Send and wait for the matching response. None = not connected, the send failed, or no answer within _ACK_TIMEOUT."""
        return self._exchange(cmd, data).reply

    def _exchange(self, cmd: int, data: dict) -> _Waiter:
        """Send and wait; the returned waiter says whether it was answered, dropped with the link, or (neither) timed out.
        A failed send counts as dropped."""
        request_id = uuid.uuid4().hex
        waiter = _Waiter()
        with self._lock:
            self._pending[request_id] = waiter
        try:
            if not self._post(cmd, data, request_id):
                waiter.dropped = True
                return waiter
            waiter.event.wait(timeout=_ACK_TIMEOUT)
            return waiter
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    def _send(self, cmd: int, data: dict, wait_ack: bool = True) -> bool:
        if not wait_ack:
            return self._post(cmd, data, uuid.uuid4().hex)
        reply = self._call(cmd, data)
        return reply is not None and reply.ack == 0

    def _send_with_response(self, cmd: int, data: dict) -> tuple[bool, dict]:
        """Send a command and return (accepted, response Data.Data)."""
        reply = self._call(cmd, data)
        if reply is None:
            return False, {}
        return reply.ack == 0, reply.data

    def _command(self, cmd: int, data: dict) -> bool:
        """A user- or queue-facing command. True = accepted; False = not connected; raises CommandRejected with the printer's
        reason when it refused (or never answered), so the caller can say why."""
        if self._ws is None:
            return False
        waiter = self._exchange(cmd, data)
        reply = waiter.reply
        what = _CMD_NAMES.get(cmd, f"Cmd {cmd}")
        if reply is None:
            if waiter.dropped:
                return False                              # not sent, or the link closed while waiting
            raise CommandRejected(f"The printer did not answer the {what} command within {_ACK_TIMEOUT:.0f} s")
        if reply.ack == 0:
            return True
        raise CommandRejected(_rejection_reason(cmd, reply))

    # ------------------------------------------------------------------
    # Print control
    # ------------------------------------------------------------------

    def request_status_update(self) -> None:
        self._send(_Cmd.GET_STATUS, {}, wait_ack=False)

    def send_gcode(self, gcode: str) -> bool:
        return False  # SDCP has no raw G-code channel

    def _local_path(self, file_id: str) -> str:
        """A file id (relative to /local/, as list_files returns them) as the printer's absolute path. Raises ValueError for an
        id that is not a plain relative path (the shared validator). A legacy absolute `/local/...` id is accepted."""
        rel = file_id[len(_LOCAL):].lstrip("/") if file_id.startswith(_LOCAL) else file_id
        self._validate_file_id(rel)
        if not rel or rel.endswith("/"):
            raise ValueError(f"Invalid file_id: {file_id!r}")
        return _LOCAL + rel

    def start_print(self, file_name: str, options: StartPrintOptions | None = None) -> bool:
        # The Centauri SDCP START_PRINT needs the on-printer "/local/" path plus the print parameters; a bare filename is
        # acked but the print never starts. (Matches OrcaSlicer's ElegooLink: Filename, StartLayer, Calibration_switch,
        # PrintPlatformType, Tlp_Switch.) Bed leveling / type / timelapse are per-printer settings (connection_fields):
        # StartPrintOptions carries nothing SDCP takes (one plate, one tool, no AMS mapping), so it is not read.
        return self._command(_Cmd.START_PRINT, {
            "Filename": self._local_path(file_name),
            "StartLayer": 0,
            "Calibration_switch": 1 if self._bed_leveling else 0,
            "PrintPlatformType": self._bed_type,
            "Tlp_Switch": 1 if self._timelapse else 0,
        })

    def stop_print(self) -> bool:
        """Cmd 130. During bed-flatness calibration the firmware acks the stop and acts on it once calibration ends (documented
        behaviour, timing unconfirmed): that is still an accepted stop, so it returns True and core cancels the job now."""
        with self._lock:
            levelling = self.state.print_state == "leveling"
        accepted = self._command(_Cmd.STOP_PRINT, {})
        if accepted and levelling:
            logger.info("Elegoo %s: stop accepted during bed calibration; the printer stops when calibration ends", self._ip)
        return accepted

    def pause_print(self) -> bool:
        return self._command(_Cmd.SUSPEND_PRINT, {})

    def resume_print(self) -> bool:
        return self._command(_Cmd.RESTORE_PRINT, {})

    # ------------------------------------------------------------------
    # Axis control (native SDCP, not G-code)
    # ------------------------------------------------------------------

    def get_alarms(self) -> list[Alarm]:
        from .alarms import sdcp_alarms
        with self._lock:
            return sdcp_alarms(self.state.error_number)

    def home(self) -> bool:
        return self._command(_Cmd.EDIT_AXIS_ZERO, {"Axis": "XYZ"})

    def home_axes(self, axes: str) -> bool:
        """Cmd 402 with one axis. Implemented to the documented form; `home_axes` stays off until confirmed (BIZ-425)."""
        axis = axes.strip().upper()
        if axis not in ("X", "Y", "Z"):
            return False
        return self._command(_Cmd.EDIT_AXIS_ZERO, {"Axis": axis})

    def jog(self, axis: str, distance_mm: float) -> bool:
        """Cmd 401 on X or Y. Implemented to the documented form; `axis_jog` stays off until confirmed (BIZ-425)."""
        axis = axis.strip().upper()
        if axis not in ("X", "Y", "Z"):
            return False
        return self._command(_Cmd.EDIT_AXIS_NUMBER, {"Axis": axis, "Step": distance_mm})

    def jog_z(self, distance_mm: float, force: bool = False) -> bool:
        # `force` (skip a vendor's own safety check) has no SDCP counterpart: the firmware applies its own limits either way.
        return self._command(_Cmd.EDIT_AXIS_NUMBER, {"Axis": "Z", "Step": distance_mm})

    # ------------------------------------------------------------------
    # Chamber light, fans, bed
    # ------------------------------------------------------------------

    def set_chamber_light(self, on: bool) -> bool:
        """Cmd 403 takes the whole LightStatus; per the SDCP docs SecondLight alone resets the RGB accent (unconfirmed, BIZ-425).
        Echo the accent the printer reported; if it has not reported one this session, ask for a status frame first. A printer
        that still reports none gets SecondLight alone: there is no colour to preserve, and a guessed value would be invented."""
        with self._lock:
            reported = self.state.rgb_reported
        if not reported:
            self._status_event.clear()
            self.request_status_update()
            self._status_event.wait(_RGB_WAIT)
        with self._lock:
            reported = self.state.rgb_reported
            rgb = list(self.state.rgb_light)
        light: dict[str, Any] = {"SecondLight": on}
        if reported:
            light["RgbLight"] = rgb
        success = self._command(_Cmd.EDIT_STATUS_DATA, {"LightStatus": light})
        if success:
            with self._lock:
                self.state.chamber_light = on
        return success

    def set_fan_speeds(self, model_pct: int, aux_pct: int, box_pct: int) -> bool:
        """Send only the fans that differ from what the printer last reported, so a stale value for one fan never overwrites
        a change made on the printer. When none differ, all three are sent (re-asserting the request)."""
        wanted = {"fan_model": int(model_pct), "fan_aux": int(aux_pct), "fan_box": int(box_pct)}
        with self._lock:
            current = {k: getattr(self.state, k) for k, _ in _FAN_KEYS}
        changed = {wire: wanted[k] for k, wire in _FAN_KEYS if wanted[k] != current[k]}
        if not changed:
            changed = {wire: wanted[k] for k, wire in _FAN_KEYS}
        return self._command(_Cmd.EDIT_STATUS_DATA, {"TargetFanSpeed": changed})

    def set_bed_temp(self, celsius: int) -> bool:
        return self._command(_Cmd.EDIT_STATUS_DATA, {"TempTargetHotbed": int(celsius)})

    # ------------------------------------------------------------------
    # Video streaming (Cmd 386)
    # ------------------------------------------------------------------

    def start_video_stream(self, timeout: float = 5.0) -> str:
        """Enable the MJPEG stream (Cmd 386) and return its URL. When the printer does not answer, the camera port is probed
        before falling back to the known URL: a port that refuses raises CameraUnavailable (the API answers 503 with it)
        instead of handing viewers a stream that never opens."""
        self._video_url_event.clear()
        self._pending_video_url = None
        self._send(_Cmd.EDIT_VIDEO_STREAMING, {"Enable": 1}, wait_ack=False)
        self._video_url_event.wait(timeout=timeout)
        url = self._pending_video_url
        if url is None:
            try:
                with socket.create_connection((self._ip, _CAMERA_PORT), timeout=2.0):
                    pass
            except OSError as exc:
                raise CameraUnavailable(f"The printer's camera (port {_CAMERA_PORT}) is not answering") from exc
            url = f"http://{self._ip}:{_CAMERA_PORT}/video"
        return f"{url}?t={int(time.time())}"

    def ping_video_stream(self) -> None:
        """Reset the printer's 60-second stream inactivity timer."""
        self._send(_Cmd.EDIT_VIDEO_STREAMING, {"Enable": 1}, wait_ack=False)

    def stop_video_stream(self) -> None:
        self._send(_Cmd.EDIT_VIDEO_STREAMING, {"Enable": 0}, wait_ack=False)

    # ------------------------------------------------------------------
    # File management
    # ------------------------------------------------------------------

    def upload_file(self, data: bytes, filename: str) -> bool:
        """SDCP chunked upload: 1 MiB multipart POSTs to /uploadFile/upload sharing one Uuid, each with its Offset and the whole
        file's MD5. A failure after the printer accepted part of the file deletes that partial file (best effort)."""
        url = f"http://{self._ip}:{self._port}/uploadFile/upload"
        md5 = hashlib.md5(data).hexdigest()
        chunk_size = 1024 * 1024  # 1MB per packet maximum as per SDCP spec
        total_size = len(data)
        transfer_uuid = uuid.uuid4().hex

        offset = 0
        while offset < total_size:
            chunk = data[offset:offset + chunk_size]
            failure: str | None = None
            try:
                resp = httpx.post(
                    url,
                    data={
                        "TotalSize": str(total_size),
                        "Uuid": transfer_uuid,
                        "Offset": str(offset),
                        "Check": "1",
                        "S-File-MD5": md5,
                    },
                    files={"File": (filename, io.BytesIO(chunk), "application/octet-stream")},
                    timeout=120.0,
                )
            except Exception:
                logger.exception("Upload POST to %s failed at offset %d (%s, %d bytes) — printer HTTP "
                                 "endpoint unreachable/refused", url, offset, filename, total_size)
                failure = "unreachable"
            else:
                try:
                    result = resp.json()
                except Exception:
                    logger.warning("Upload of %s at offset %d: non-JSON response (HTTP %s): %s",
                                   filename, offset, resp.status_code, resp.text[:300])
                    failure = "non-JSON response"
                else:
                    if not isinstance(result, dict) or (result.get("success") is not True and result.get("code") != "000000"):
                        logger.warning("Upload of %s at offset %d rejected by printer (HTTP %s): %s",
                                       filename, offset, resp.status_code, result)
                        failure = "rejected"
            if failure is not None:
                if offset > 0:
                    self._discard_partial(filename)
                return False
            offset += len(chunk)
        return True

    def _discard_partial(self, filename: str) -> None:
        try:
            path = self._local_path(filename)
        except ValueError:
            return
        if not self._send(_Cmd.DELETE_FILE, {"FileList": [path], "FolderList": []}):
            logger.warning("Elegoo %s: could not delete the partial upload %s", self._ip, path)

    def list_files(self, directory: str = "/") -> list[PrinterFile]:
        """One directory of /local/. `directory` is "/" or a directory id from a previous listing; ids are paths relative to
        /local/ (so the shared file-id validator applies and start_print/delete_file map them back)."""
        if directory in ("", "/"):
            rel_dir = ""
        else:
            rel_dir = directory.strip("/")
            self._validate_file_id(rel_dir)
        ok, resp = self._send_with_response(_Cmd.GET_FILE_LIST, {"Url": _LOCAL + (f"{rel_dir}/" if rel_dir else "")})
        if not ok:
            return []
        # Real Centauri entries (verified against hardware): {name, type, CreateTime (epoch s), FileSize,
        # LayerHeight, TotalLayers, EstFilamentLength}. There is no lowercase `size` key. `type` 0 = folder, 1 = file per
        # the SDCP V3 spec (the folder value is unconfirmed on a Centauri, BIZ-425).
        out: list[PrinterFile] = []
        for f in resp.get("FileList") or []:
            if not isinstance(f, dict):
                continue
            file_id = _relative_id(str(f.get("name") or ""), rel_dir)
            if not file_id:
                continue
            metadata: dict[str, Any] = {}
            length = f.get("EstFilamentLength")
            if isinstance(length, (int, float)) and not isinstance(length, bool) and length > 0:
                metadata["filament_mm"] = float(length)
            try:
                size = int(f.get("FileSize", 0) or 0)
            except (TypeError, ValueError):
                size = 0
            out.append(PrinterFile(
                id=file_id,
                name=posixpath.basename(file_id),
                size=size,
                modified_at=_epoch_to_iso(f.get("CreateTime")),
                is_dir=f.get("type") == 0,
                metadata=metadata or None,
            ))
        return out

    # ------------------------------------------------------------------
    # Recordings (timelapses): SDCP print history (Cmd 320 ids -> Cmd 321 details) carries each task's
    # TimeLapseVideoStatus/Url and Thumbnail; the files themselves come from the mainboard's HTTP server.
    # A recording's id is its TaskId; open re-reads the task, so the URL is always the printer's own.
    # ------------------------------------------------------------------

    def _history_details(self, task_ids: list[str]) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(task_ids), _HISTORY_BATCH):
            ok, resp = self._send_with_response(_Cmd.GET_HISTORY_DETAIL, {"Id": task_ids[i:i + _HISTORY_BATCH]})
            if not ok:
                raise RuntimeError("the printer did not answer the print-history detail request")
            out += [d for d in resp.get("HistoryDetailList") or [] if isinstance(d, dict)]
        return out

    def _task(self, recording_id: str) -> dict | None:
        if not recording_id or len(recording_id) > 128 or any(c in _TASK_ID_FORBIDDEN for c in recording_id):
            raise ValueError(f"Invalid recording id: {recording_id!r}")
        return next((d for d in self._history_details([recording_id]) if d.get("TaskId") == recording_id), None)

    def list_recordings(self) -> list[PrinterRecording]:
        ok, resp = self._send_with_response(_Cmd.GET_HISTORY, {})
        if not ok:
            raise RuntimeError("the printer did not answer the print-history request")
        ids = [i for i in resp.get("HistoryData") or [] if isinstance(i, str) and i]
        out: list[tuple[float, PrinterRecording]] = []
        for d in self._history_details(ids):
            status = _TIMELAPSE_STATUS.get(d.get("TimeLapseVideoStatus"))     # type: ignore[arg-type]
            task_id = d.get("TaskId")
            if status is None or not isinstance(task_id, str) or not task_id:
                continue
            task = str(d.get("TaskName") or "").strip()
            url = str(d.get("TimeLapseVideoUrl") or "")
            video = os.path.basename(url.split("?", 1)[0]) if url else ""
            stem = os.path.splitext(os.path.basename(task))[0] if task else task_id
            begin, end = d.get("BeginTime"), d.get("EndTime")
            seconds = int(end - begin) if isinstance(begin, (int, float)) and isinstance(end, (int, float)) and end > begin else None
            when = end if isinstance(end, (int, float)) and end else begin
            out.append((float(when) if isinstance(when, (int, float)) else 0.0, PrinterRecording(
                id=task_id, name=video or f"{stem}.mp4", status=status,
                created_at=_epoch_to_iso(when), has_thumbnail=bool(d.get("Thumbnail")),
                print_name=task or None, print_seconds=seconds)))
        out.sort(key=lambda t: t[0], reverse=True)
        return [r for _, r in out]

    def open_recording(self, recording_id: str, byte_range: str | None = None) -> RecordingStream | None:
        task = self._task(recording_id)
        if task is None:
            return None
        status = task.get("TimeLapseVideoStatus")
        if status != 1:
            raise RecordingUnavailable(_TIMELAPSE_UNREADY.get(status, "This timelapse is not available"))  # type: ignore[arg-type]
        url = pin_to_host(str(task.get("TimeLapseVideoUrl") or ""), self._ip, self._port)
        if url is None:
            raise RecordingUnavailable("The printer reported no address for this timelapse")
        name = os.path.basename(url.split("?", 1)[0]) or f"{recording_id}.mp4"
        return open_http_media(url, byte_range=byte_range, filename=name, default_type=guess_type(name, "video/mp4"))

    def open_recording_thumbnail(self, recording_id: str) -> RecordingStream | None:
        task = self._task(recording_id)
        url = pin_to_host(str(task.get("Thumbnail") or ""), self._ip, self._port) if task else None
        if url is None:
            return None
        name = os.path.basename(url.split("?", 1)[0])
        return open_http_media(url, timeout=20, filename=name or None, default_type=guess_type(name, "image/png"))

    def delete_file(self, file_id: str) -> bool:
        """Raises ValueError for an invalid id (the route answers 422)."""
        path = self._local_path(file_id)
        return self._command(_Cmd.DELETE_FILE, {"FileList": [path], "FolderList": []})
