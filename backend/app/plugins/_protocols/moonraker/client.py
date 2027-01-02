"""Moonraker/Klipper transport shared by every Moonraker-protocol printer plugin (BIZ-148).

Status streams over the Moonraker WebSocket (`printer.objects.subscribe`, JSON-RPC); control and files go over Moonraker HTTP
(`httpx`). The protocol-level behaviour lives here once; a plugin subclasses it for what is genuinely its own — the printer-type
key, how many toolheads/extruders it has, vendor-only Klipper objects (`_extra_objects` / `_apply_extra`), the camera and its
capabilities. Everything optional (fans, chamber, cameras, filament sensors, extra extruders) is tolerated when absent: Moonraker
simply omits unknown objects, and nothing here treats a missing one as a failure.

Authoritative signals: `print_stats.state` (standby/printing/paused/complete/cancelled/error) is the print state; the transition to
`complete` fires the print-complete callback exactly once; `webhooks.state` + `print_stats.message` feed the normalised alarms."""
from __future__ import annotations

from ....enums import PrinterState
from ..gcode_controls import GcodeControls

import asyncio
import copy
import itertools
import json
import logging
import os
import re
import socket
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from typing import Callable, ClassVar, Any
from urllib.parse import urlsplit

import httpx
import websocket

from ....services.abstract_printer_client import (
    AbstractPrinterClient, Alarm, ConnectionField, DiscoveredPrinter, FileTooLargeError, PrinterCapabilities, PrinterFile,
    PrintObjectState, PrintUsage, PrinterRecording, RecordingStream, RecordingUnavailable, SkipObjectsUnsupported, StartPrintOptions,
)
from . import files as mfiles
from . import recordings as mrec
from ..http_media import guess_type, open_http_media
from ..payload import PayloadWarnings, decode_payload, present
from .alarms import klipper_alarms, runout_alarms
from ..backoff import reconnect_delay
from .status import Heater, MoonrakerStatus, RpcResult
from ....services.discovery_net import Network
from ...printer_topology import PrinterTopology
from collections.abc import AsyncGenerator, Iterable

logger = logging.getLogger(__name__)

DEFAULT_PORT = 7125
PING_INTERVAL = 30
# Moonraker pushes `notify_proc_stat_update` every second, so a link with nothing for this long is dead even when TCP says otherwise.
STALE_TIMEOUT = 2.5 * PING_INTERVAL
# Moonraker answers a G-code script, pause, resume or cancel only once Klipper has run it, after whatever script is already running
# (a calibration, say). Nothing interrupts that, so giving up early reports a failure for a command the printer still carries out.
# A U1's G28 takes 77 s.
SCRIPT_TIMEOUT = 300
_TICK = 5.0
_JOIN_TIMEOUT = 5.0
# Optional Klipper objects found with `printer.objects.list` and subscribed when present (BIZ-438/439).
_SENSOR_PREFIXES = ("filament_switch_sensor ", "filament_motion_sensor ")
_CHAMBER_PREFIXES = ("temperature_sensor ", "heater_generic ", "temperature_fan ")
# Klipper print_stats.state -> Themis normalized state string.
NORM_STATE = {
    "standby": PrinterState.IDLE,
    "printing": PrinterState.RUNNING,
    "paused": PrinterState.PAUSE,
    "complete": PrinterState.FINISH,
    "cancelled": PrinterState.FAILED,
    "error": PrinterState.FAILED,
}
MAX_EXTRUDERS = 8


def extruder_names(count: int) -> tuple[str, ...]:
    """Klipper object names of the first `count` extruders: extruder, extruder1, extruder2… This is only the pre-connect guess of
    which objects to subscribe to; a topology refresh reads the real extruders from Klipper's config, unclamped (BIZ-277)."""
    declared = int(count or 1)
    count = max(1, min(declared, MAX_EXTRUDERS))
    if count != declared:
        logger.warning("Declared toolhead count %s is outside 1..%s; subscribing to %s until the topology refresh reads Klipper's config",
                       declared, MAX_EXTRUDERS, count)
    return tuple("extruder" if i == 0 else f"extruder{i}" for i in range(count))


def _refusal(r: httpx.Response) -> str | None:
    """The message of a refusal sent with a 2xx: a U1 answers a start it will not run with HTTP 200 and
    `{"result": {"state": "error", "message": ...}}` (seen on a live U1). None when the reply is a success."""
    try:
        result = r.json().get("result")
    except (ValueError, AttributeError):
        return None
    if isinstance(result, dict) and result.get("state") == "error":
        return str(result.get("message") or "error")
    return None


@dataclass
class MoonrakerState:
    connected: bool = False
    klippy_ready: bool = False
    print_state: str = "standby"          # raw Klipper print_stats.state
    filename: str | None = None
    progress: float = 0.0                 # 0..1 (display_status.progress)
    print_duration: float = 0.0
    layer_num: int = 0
    total_layers: int = 0
    bed_temp: float = 0.0
    bed_target: float = 0.0
    extruder_temps: list = field(default_factory=lambda: [0.0])
    extruder_targets: list = field(default_factory=lambda: [0.0])
    active_extruder: int = 0
    homed_axes: str = ""                  # toolhead.homed_axes, e.g. "xyz"
    fan_speed: float | None = None        # part-cooling fan 0..1, None = the printer has no `fan` object
    klippy_state: str | None = None       # webhooks.state
    klippy_message: str | None = None     # webhooks.state_message
    print_message: str | None = None      # print_stats.message
    # Klipper `exclude_object` (BIZ-396): None = the printer never reported it ([exclude_object] not configured). Names are
    # as Klipper holds them (it upper-cases them when the G-code defines them).
    exclude_objects: list[str] | None = None
    excluded_objects: list[str] = field(default_factory=list)
    speed_factor: float = 1.0             # gcode_move.speed_factor
    chamber_temp: float | None = None     # None = the printer has no chamber sensor
    chamber_target: float | None = None
    filament_used: float = 0.0            # print_stats.filament_used, mm of the current/last print (BIZ-436)
    total_duration: float = 0.0           # print_stats.total_duration, s (includes pauses)
    # Identity (BIZ-437): printer.info + machine.system_info.
    hostname: str | None = None
    firmware: str | None = None
    serial: str | None = None
    model: str | None = None
    auth_failed: bool = False             # Moonraker answered the WebSocket handshake 401/403: the API key is wrong
    # A klippy shutdown/disconnect during a print: the print is over and failed, whatever Klipper reports after its restart.
    # Cleared when the next print starts (BIZ-435).
    failure_latched: bool = False
    # Filament sensors (BIZ-439): sensor name -> filament detected (None until reported).
    sensors: dict = field(default_factory=dict)
    cover_url: str | None = None
    raw: dict = field(default_factory=dict)

    @property
    def state(self) -> str:
        return NORM_STATE.get(self.print_state, self.print_state.upper())

    @property
    def current_print(self) -> str | None:
        return self.filename or None

    @property
    def remaining_time(self) -> int:
        if 0.001 < self.progress < 1.0:
            return int(self.print_duration * (1.0 - self.progress) / self.progress / 60.0)
        return 0

    @property
    def temperatures(self) -> dict:
        n = len(self.extruder_temps)
        i = self.active_extruder if 0 <= self.active_extruder < n else 0
        out = {
            "nozzle": self.extruder_temps[i],
            "nozzle_target": self.extruder_targets[i],
            "bed": self.bed_temp,
            "bed_target": self.bed_target,
            "extruders": [{"index": j, "temp": self.extruder_temps[j], "target": self.extruder_targets[j]} for j in range(n)],
        }
        if self.chamber_temp is not None:
            out["chamber"] = self.chamber_temp
            if self.chamber_target is not None:
                out["chamber_target"] = self.chamber_target
        return out


def _close_ws(ws: Any, *, polite: bool) -> None:
    """End `run_forever` on another thread. `WebSocketApp.close()` alone does not reliably wake a thread blocked in its select loop,
    so the raw socket is also shut down. `polite` sends the close frame first."""
    if not isinstance(ws, websocket.WebSocketApp):
        try:
            ws.close()                       # anything else that stands in for the socket (tests' in-process fake)
        except Exception:
            pass
        return
    ws.keep_running = False
    conn = getattr(ws, "sock", None)
    raw = getattr(conn, "sock", None)
    if polite and conn is not None:
        try:
            # Send the close frame only. `conn.close()` would wait for the reply, then shut down and close the fd back to back
            # from this thread; closing the fd drops it from the reader's epoll set, and a reader not yet scheduled loses the
            # wakeup and sits out ping_timeout. Shutting down (below) without closing wakes it; `_run_ws` closes the fd after.
            conn.send_close()
        except Exception:
            logger.debug("Moonraker close frame failed", exc_info=True)
    if raw is not None:
        try:
            raw.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _log_callback_failure(fut: Any) -> None:
    if fut.cancelled():
        return
    exc = fut.exception()
    if exc is not None:
        logger.error("Moonraker state callback failed", exc_info=exc)


# One G-code token: no whitespace, and none of what ends a Klipper argument or starts a comment (`;`, `#`, `*`).
_SAFE_NAME = re.compile(r"[^\s;#*]{1,512}")


def _apply_exclude_object(state: MoonrakerState, raw: object) -> None:
    """Klipper's `exclude_object` status: `objects` [{name, center, polygon}], `excluded_objects` [name]. Updates are
    partial (only changed keys), so a missing key keeps the last value."""
    if not isinstance(raw, dict):
        return
    if state.exclude_objects is None:
        state.exclude_objects = []
    objects = raw.get("objects")
    if isinstance(objects, list):
        state.exclude_objects = [o["name"] for o in objects if isinstance(o, dict) and isinstance(o.get("name"), str)]
    excluded = raw.get("excluded_objects")
    if isinstance(excluded, list):
        state.excluded_objects = [n for n in excluded if isinstance(n, str)]


def serialize_moonraker(state: MoonrakerState, printer_id: int, printer_type: str) -> dict:
    conn = bool(getattr(state, "connected", False) and getattr(state, "klippy_ready", False))
    fan = getattr(state, "fan_speed", None)
    return {
        "printer_type": printer_type,
        "id": printer_id,
        "connected": conn,
        "state": getattr(state, "state", "unknown"),
        "current_print": getattr(state, "current_print", None),
        "progress": getattr(state, "progress", 0.0) * 100.0,  # Klipper display_status.progress is 0..1; the API is 0..100
        "remaining_time": getattr(state, "remaining_time", 0) or 0,
        "layer_num": getattr(state, "layer_num", 0),
        "total_layers": getattr(state, "total_layers", 0),
        "temperatures": getattr(state, "temperatures", {}),
        "fan_model": int(round(fan * 100)) if fan is not None else 0,
        "fan_aux": 0,
        "fan_box": 0,
        "speed_factor": getattr(state, "speed_factor", 1.0),
        "klippy_state": "ready" if conn else "disconnected",
        "cover_url": getattr(state, "cover_url", None),
        "active_tool": getattr(state, "active_extruder", 0),
        "hostname": getattr(state, "hostname", None),
        "firmware": getattr(state, "firmware", None),
        "serial": getattr(state, "serial", None),
        "model": getattr(state, "model", None),
    }


class MoonrakerClientBase(GcodeControls, AbstractPrinterClient):
    """Generic Moonraker client. Subclasses set `printer_type` and may override the hooks marked below."""

    print_artifact_kind = "gcode"
    raw_gcode_supported = True

    # Log/thread label ("Snapmaker", "Moonraker"…).
    label: ClassVar[str] = "Moonraker"

    def __init__(
        self,
        ip_address: str,
        port: int | str = DEFAULT_PORT,
        api_key: str | None = None,
        on_state_change: Callable | None = None,
        on_print_complete: Callable | None = None,
        toolheads: int | str = 1,
    ) -> None:
        self._ip = ip_address
        self._port = int(port) if port else DEFAULT_PORT
        self._api_key = (api_key or "").strip() or None
        try:
            n = int(toolheads or 1)
        except (TypeError, ValueError):
            n = 1
        self._extruders = extruder_names(n)
        self._on_state_change = on_state_change
        self._on_print_complete = on_print_complete
        self._payload_warnings = PayloadWarnings(logger)    # throttled "dropped malformed field" warnings
        self._on_filament_change = None          # wired by PrinterManager.connect_printer: persists loaded_filaments
        self.state = self._new_state()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ws: websocket.WebSocketApp | None = None
        self._loop = None
        self._threads: list[threading.Thread] = []
        # None until the session's first status: connecting to a printer resting in `complete` must not fire completion.
        self._prev_print_state: str | None = None
        self._awaiting_status = False              # a session is open and print_stats hasn't arrived: `standby` may be only the default
        self._usage_file: str | None = None        # the file this client started (BIZ-436): only its print's counters are reported
        self._usage_seen = False                   # Klipper reported that file printing, so the counters were reset for it
        self._warmup_s: float | None = None        # of that print, the seconds before its first extrusion (heating, calibration)
        self._warmup_lost = False                  # paused or disconnected before the warm-up was read: it can't be known
        self._min_total_s = 0.0                    # a resumed print has run at least this long; less is another run of the file
        self._resumed_cold = False                 # resumed with no warm-up saved: readable only if extrusion hasn't begun
        self._rpc_id = itertools.count(1)
        self._topology_observed = {}
        self._webcam_url: str | None = None   # discovered via server.webcams.list (None = none advertised / not asked yet)
        self._snapshot_url: str | None = None
        self._sensor_raw: dict[str, dict] = {}         # filament sensor -> last enabled / filament_detected seen
        self._optional_objects: dict[str, None] = {}   # chamber / filament sensors found by printer.objects.list
        self._last_message_at: float | None = None
        self._messages_received = 0
        self._last_published: str | None = None        # what the last state-change callback carried (BIZ-435)
        self._cover_for: str | None = None             # the file whose thumbnail `cover_url` was looked up for

    # ---- hooks for subclasses ----
    def _new_state(self) -> MoonrakerState:
        n = len(self._extruders)
        return MoonrakerState(extruder_temps=[0.0] * n, extruder_targets=[0.0] * n)

    def _extra_objects(self) -> dict:
        """Vendor-only Klipper objects to subscribe to besides the standard ones."""
        return {}

    _status_model: ClassVar[type[MoonrakerStatus]] = MoonrakerStatus    # a vendor subclass extends it with its own objects

    def _apply_extra(self, status: dict) -> bool:
        """Apply vendor-only parts of a status update (caller holds the lock). True = loaded filaments changed."""
        return False

    def _apply_notification(self, method: str, params: object) -> bool:
        """A vendor-only Moonraker notification (caller holds the lock). True = what core sees may have changed."""
        return False

    # ---- standard subscription ----
    def _subscribe_objects(self) -> dict:
        objs = {"configfile": None, "print_stats": None, "webhooks": None, "display_status": None, "heater_bed": None, "toolhead": None, "fan": None,
                "exclude_object": None, "gcode_move": None}
        objs.update({name: None for name in self._extruders})
        objs.update(self._optional_objects)
        objs.update(self._extra_objects())
        return objs

    def get_alarms(self) -> list[Alarm]:
        with self._lock:
            s = self.state
            return klipper_alarms({"state": s.klippy_state, "state_message": s.klippy_message},
                                  {"state": s.print_state, "message": s.print_message}) \
                + runout_alarms(s.sensors, printing=s.print_state in ("printing", "paused"))

    # ---- discovery (Moonraker web API: GET /server/info, GET /printer/info) ----
    @classmethod
    async def _discover_moonraker(cls, net: Network, ip: str, model: str) -> DiscoveredPrinter | None:
        """Moonraker answers `GET /server/info` on :7125 with `result.moonraker_version`; with an API key configured
        and the caller untrusted it answers 401/403 — still a Moonraker, flagged as needing a key."""
        status, body = await net.http_get_json(f"http://{ip}:{DEFAULT_PORT}/server/info", 1.0)
        cfg = {"ip_address": ip, "port": DEFAULT_PORT}
        if status in (401, 403):
            return DiscoveredPrinter(printer_type=cls.printer_type, ip=ip, model=model, connection_config=cfg,
                                     note="Requires an API key")
        result = (body or {}).get("result")
        if status != 200 or not isinstance(result, dict) or "moonraker_version" not in result:
            return None
        _s, info = await net.http_get_json(f"http://{ip}:{DEFAULT_PORT}/printer/info", 1.0)
        hostname = ((info or {}).get("result") or {}).get("hostname")
        return DiscoveredPrinter(printer_type=cls.printer_type, ip=ip, model=model, name=hostname, connection_config=cfg)

    @classmethod
    def base_connection_fields(cls) -> list[ConnectionField]:
        return [
            ConnectionField(name="ip_address", label="IP Address", field_type="text", placeholder="192.168.0.x"),
            ConnectionField(name="port", label="Moonraker port", field_type="number", default=DEFAULT_PORT, required=False),
            ConnectionField(name="api_key", label="API key", field_type="password", required=False,
                            help_text="Only if Moonraker requires an API key; leave blank for an open LAN printer."),
        ]

    @classmethod
    def connection_fields(cls) -> list[ConnectionField]:
        return cls.base_connection_fields()

    def serialize_state(self, printer_id: int) -> dict:
        return serialize_moonraker(self._snapshot(), printer_id, self.printer_type)

    def refresh_topology(self, configuration: dict) -> PrinterTopology:
        from ...printer_topology import PrinterTopology
        response = httpx.get(f"{self._http_base}/printer/objects/query", params={'configfile': '', **{k: '' for k in self._extra_objects()}},
                             headers=self._headers(), timeout=10)
        response.raise_for_status()
        status = response.json()['result']['status']
        settings = status['configfile']['settings']
        names = sorted((name for name in settings if name == 'extruder' or (name.startswith('extruder') and name[8:].isdigit())),
                       key=lambda name: 0 if name == 'extruder' else int(name[8:]))
        fitted = configuration.get('fitted_nozzle_mm')
        sizes = configuration.get('nozzle_sizes_mm') or ([fitted] * len(names) if fitted else None)
        if sizes is not None and len(sizes) != len(names):
            raise ValueError('Provide one nozzle size per configured tool')
        tools = [{'id': name, 'nozzle_mm': sizes[i] if sizes is not None else settings[name]['nozzle_diameter']} for i, name in enumerate(names)]
        positions = self._topology_positions(status, configuration, names)
        topology = PrinterTopology.model_validate({'tools': tools, 'positions': positions, 'swapping': len(positions) > 1})
        if tuple(names) != tuple(self._extruders):
            with self._lock:
                self._extruders = tuple(names)
                self.state.extruder_temps = [0.0] * len(names)
                self.state.extruder_targets = [0.0] * len(names)
            self._ws_send('printer.objects.subscribe', {'objects': self._subscribe_objects()})
        return topology

    def _topology_positions(self, status: dict[str, Any], configuration: dict[str, Any], names: Iterable[str]) -> list[dict[str, Any]]:
        return configuration.get('positions') or [{'id': name, 'filament': None} for name in names]

    def _fan_controllable(self) -> bool:
        """Whether a part-cooling fan command is offered: the printer reported a `fan` object. A plugin whose firmware's fan is
        unverified overrides this."""
        state = getattr(self, "state", None)
        if state is None:
            return False
        with self._lock:
            return state.fan_speed is not None

    def get_capabilities(self) -> PrinterCapabilities:
        initialised = hasattr(self, "_ip")              # capability probes may run on an unconnected, uninitialised client
        extruders = getattr(self, "_extruders", ())
        return PrinterCapabilities(
            pause_resume=True, gcode=True, camera=initialised and self.camera_configured, temp_control=True,
            axis_jog=True, home_axes=True, nozzle_temp=True, direct_upload=True,
            file_browser=True, file_delete=True, file_download=True,
            recordings=True, recording_delete=True,
            multi_nozzle=len(extruders) > 1, fan_control=self._fan_controllable(),
            tool_select=len(extruders) > 1 and initialised and bool(self._selectable_tools()),
            skip_objects=self._exclude_supported(),
        )

    # ---- skip objects: Klipper `exclude_object` (BIZ-396) ----
    def _exclude_supported(self) -> bool:
        state = getattr(self, "state", None)          # capability probes may run on an unconnected, uninitialised client
        if state is None:
            return False
        with self._lock:
            return state.exclude_objects is not None

    def _klipper_names(self, labels: list[str]) -> dict[str, str]:
        """Each slice label → the name Klipper holds for it (case-insensitive, as Klipper upper-cases names). A label that
        is ambiguous (two labels differing only in case) or unknown to the printer is left out."""
        with self._lock:
            names = list(self.state.exclude_objects or [])
        by_upper = {n.upper(): n for n in names}
        counts: dict[str, int] = {}
        for label in labels:
            counts[label.upper()] = counts.get(label.upper(), 0) + 1
        return {label: by_upper[label.upper()] for label in labels if counts[label.upper()] == 1 and label.upper() in by_upper}

    def print_object_states(self, labels: list[str]) -> dict[str, PrintObjectState] | None:
        if not self._exclude_supported():
            raise SkipObjectsUnsupported("This printer has no [exclude_object] section configured")
        with self._lock:
            active = self.state.print_state in ("printing", "paused")
            excluded = {n.upper() for n in self.state.excluded_objects}
        if not active:
            return None
        # Klipper reports no per-object completion, so an object is `printing` until it is excluded.
        return {label: ("skipped" if name.upper() in excluded else "printing") for label, name in self._klipper_names(labels).items()}

    def skip_objects(self, labels: list[str]) -> bool:
        if not self._exclude_supported():
            raise SkipObjectsUnsupported("This printer has no [exclude_object] section configured")
        names = self._klipper_names(labels)
        if not labels or len(names) != len(labels) or any(not _SAFE_NAME.fullmatch(n) for n in names.values()):
            return False      # only names the printer itself reported, one G-code token each, are ever sent
        sent = [self.send_gcode(f"EXCLUDE_OBJECT NAME={names[label]}") for label in labels]    # try every one: a refusal
        return all(sent)                                                                        # of one doesn't stop the rest

    # ---- state properties ----
    @property
    def connected(self) -> bool:
        with self._lock:
            return self.state.connected and self.state.klippy_ready

    @property
    def is_idle(self) -> bool:
        # `error` too: the print is over (it failed), and core's reconcile must see it to fail the job (BIZ-435).
        with self._lock:
            return not self._awaiting_status and self.state.print_state in ("standby", "complete", "cancelled", "error")

    @property
    def is_printing(self) -> bool:
        with self._lock:
            return self.state.print_state in ("printing", "paused")

    @property
    def file_upload_supported(self) -> bool:
        return True

    @property
    def camera_mjpeg_url(self) -> str | None:
        return self._webcam_url

    @property
    def camera_rtsp_url(self) -> str | None:
        return None

    def control_endpoint(self) -> tuple[str, int]:
        return (self._ip, self._port)

    def connection_problem(self) -> str | None:
        with self._lock:
            auth_failed, linked, klippy = self.state.auth_failed, self.state.connected, self.state.klippy_state
        if auth_failed:
            return (f"Moonraker at {self._ip}:{self._port} rejected the API key. Check the key in the printer's connection settings "
                    f"(or clear it if Moonraker trusts this network).")
        if linked and klippy not in (None, "ready"):
            return f"Moonraker answered, but Klipper is not ready (state: {klippy}). Check the printer's screen or the Klipper log."
        return None

    # ---- HTTP helpers ----
    @property
    def _http_base(self) -> str:
        return f"http://{self._ip}:{self._port}"

    def _headers(self) -> dict:
        return {"X-Api-Key": self._api_key} if self._api_key else {}

    # ---- connection lifecycle ----
    def connect(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Start the WebSocket and watchdog threads. Idempotent: a second call while they run only updates the loop."""
        with self._lock:
            self._loop = loop
            if any(t.is_alive() for t in self._threads):
                return
            self._stop_event = threading.Event()       # a fresh one per session: an old thread still exiting keeps its own
            stop = self._stop_event
            name = f"{self.label.lower()}-{self._ip}"
            self._threads = [threading.Thread(target=self._run_ws, args=(stop,), name=name, daemon=True),
                             threading.Thread(target=self._run_watchdog, args=(stop,), name=f"{name}-wd", daemon=True)]
            threads = list(self._threads)
        for t in threads:
            t.start()

    def _run_ws(self, stop: threading.Event | None = None) -> None:
        stop = stop or self._stop_event
        url = f"ws://{self._ip}:{self._port}/websocket"
        header = [f"X-Api-Key: {self._api_key}"] if self._api_key else None
        attempt = 0
        while not stop.is_set():
            opened: list[Any] = []                    # the session's WebSocket, kept past teardown so its fd can be closed

            def on_open(w: websocket.WebSocketApp, opened: list[Any] = opened) -> None:
                opened.append(w.sock)
                self._on_ws_open(w)

            ws = websocket.WebSocketApp(
                url, header=header,
                on_open=on_open, on_message=self._on_ws_message,
                on_close=self._on_ws_close, on_error=self._on_ws_error,
            )
            received_before = self._messages_received
            with self._lock:                          # disconnect() sets stop under the same lock: no session starts after it
                if stop.is_set():
                    break
                self._last_message_at = None
                self._ws = ws
            logger.info("%s %s: opening Moonraker WebSocket %s", self.label, self._ip, url)
            ws.run_forever(ping_interval=PING_INTERVAL, ping_timeout=10)
            for conn in opened:
                # A polite `_close_ws` sends the close frame, which marks the connection closed, so teardown's `close()`
                # returns early and never releases the fd. Close it here, on this thread, now that the reader has exited.
                conn.shutdown()
            with self._lock:
                if self._ws is ws:                    # never clear a newer session's socket
                    self._ws = None
            self._mark_disconnected()                 # a session that ended without a close frame (refused, reset)
            if stop.is_set():
                break
            if self._messages_received != received_before:
                attempt = 0                           # that session worked: start the backoff over
            stop.wait(reconnect_delay(attempt))
            attempt += 1

    def _run_watchdog(self, stop: threading.Event) -> None:
        while not stop.wait(_TICK):
            self.check_staleness()

    def check_staleness(self, now: float | None = None) -> bool:
        """Drop the socket (the WebSocket thread then reconnects) when nothing has arrived for STALE_TIMEOUT. True when it did."""
        last = self._last_message_at
        now = time.monotonic() if now is None else now
        if last is None or now - last < STALE_TIMEOUT:
            return False
        logger.warning("%s %s: no message for %.0f s, reconnecting", self.label, self._ip, now - last)
        self._last_message_at = None
        self._mark_disconnected()
        ws = self._ws
        if ws is not None:
            _close_ws(ws, polite=False)          # a dead link would block a close handshake
        return True

    def disconnect(self, timeout: int = 0) -> None:
        with self._lock:
            stop = self._stop_event
            threads, self._threads = self._threads, []
            stop.set()
            ws = self._ws
        try:
            asyncio.get_running_loop()
            on_loop = True                       # called on the event loop: never stall it; the threads exit on their own
        except RuntimeError:
            on_loop = False
        if ws:
            _close_ws(ws, polite=not on_loop)    # polite: send a close frame first
        self._mark_disconnected()
        me = threading.current_thread()
        join_timeout = 0.1 if on_loop else (timeout or _JOIN_TIMEOUT)
        for t in threads:
            if t is not me and t.is_alive():
                t.join(timeout=join_timeout)

    def _mark_disconnected(self) -> None:
        with self._lock:
            was = self.state.connected
            self.state.connected = False
            if self._warmup_s is None and self._usage_seen:
                self._warmup_lost = True
            self.state.klippy_ready = False
        if was:
            logger.warning("%s %s: Moonraker WebSocket disconnected", self.label, self._ip)
            self._fire_state_change()

    # ---- WebSocket JSON-RPC ----
    def _next_id(self) -> int:
        return next(self._rpc_id)

    def _ws_send(self, method: str, params: dict | None = None) -> None:
        ws = self._ws
        if ws is None:
            return
        msg = {"jsonrpc": "2.0", "method": method, "id": self._next_id()}
        if params is not None:
            msg["params"] = params
        try:
            ws.send(json.dumps(msg))
        except Exception:
            logger.exception("%s %s: WebSocket send failed (%s)", self.label, self._ip, method)

    def _on_ws_open(self, ws: websocket.WebSocketApp) -> None:
        self._prev_print_state = None             # a new session seeds from its first status (no stale completion)
        self._awaiting_status = True
        self._last_message_at = time.monotonic()
        with self._lock:
            self.state.connected = True
            self.state.auth_failed = False
            # Re-learnt from the subscription: a printer whose [exclude_object] was removed stops offering skip.
            self.state.exclude_objects, self.state.excluded_objects = None, []
        logger.info("%s %s: Moonraker WebSocket connected", self.label, self._ip)
        self._ws_send("server.info")
        self._ws_send("printer.info")              # klippy state + hostname / Klipper version
        self._ws_send("machine.system_info")       # product identity (model, serial, firmware) where the OS reports one
        self._ws_send("printer.objects.list")      # optional hardware (chamber, filament sensors): re-subscribes when found
        objs = self._subscribe_objects()
        self._ws_send("printer.objects.subscribe", {"objects": objs})
        self._ws_send("printer.objects.query", {"objects": objs})
        self._ws_send("server.webcams.list")       # camera discovery; an install without the webcam component just errors

    def _on_ws_close(self, ws: websocket.WebSocketApp, *_: object) -> None:
        self._mark_disconnected()

    def _on_ws_error(self, ws: websocket.WebSocketApp, error: object) -> None:
        status = getattr(error, "status_code", None)
        if status in (401, 403):
            with self._lock:
                self.state.auth_failed = True
            logger.warning("%s %s: Moonraker rejected the API key (HTTP %s)", self.label, self._ip, status)
            self._fire_state_change()
            return
        logger.warning("%s %s: WebSocket error: %s", self.label, self._ip, error)

    def _latch_failure(self, why: str) -> None:
        """Klipper went away mid-print (caller holds the lock): the print is over and failed (BIZ-435)."""
        if self.state.print_state in ("printing", "paused"):
            self.state.print_state = "error"
            self.state.print_message = why
            self.state.failure_latched = True

    def _on_ws_message(self, ws: websocket.WebSocketApp, message: str) -> None:
        self._last_message_at = time.monotonic()
        self._messages_received += 1
        try:
            data = json.loads(message)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        method = data.get("method")
        if method == "notify_status_update":
            params = data.get("params") or []
            if params and isinstance(params[0], dict):
                self._apply_status(params[0])
        elif method == "notify_klippy_ready":
            with self._lock:
                self.state.klippy_ready = True
                self.state.klippy_state, self.state.klippy_message = "ready", None
            self._fire_state_change()
            # A restarted Klipper has a fresh object model: subscribe again (Moonraker drops the old subscription).
            objs = self._subscribe_objects()
            self._ws_send("printer.objects.subscribe", {"objects": objs})
            self._ws_send("printer.objects.query", {"objects": objs})
        elif method in ("notify_klippy_disconnected", "notify_klippy_shutdown"):
            shutdown = method == "notify_klippy_shutdown"
            with self._lock:
                self.state.klippy_ready = False
                if shutdown:
                    self.state.klippy_state = "shutdown"
                self._latch_failure("Klipper shut down during the print" if shutdown else "Klipper restarted during the print")
            self._fire_state_change()
            if shutdown:
                # Moonraker doesn't push `webhooks` updates once Klippy is gone: ask for the reason (`printer.info`
                # → state + state_message) so the alarm says WHY, not just "shutdown".
                self._ws_send("printer.info", {})
        elif isinstance(method, str):
            with self._lock:
                changed = self._apply_notification(method, data.get("params"))
            if changed:
                self._fire_state_change()
        elif "result" in data:
            result = data["result"]
            if isinstance(result, dict):
                rpc, _ = decode_payload(RpcResult, result, printer=f"{self.label} {self._ip}", warnings=self._payload_warnings, field="result")
                if rpc is None:
                    return
                if present(rpc, "state_message") and rpc.state in ("startup", "ready", "shutdown", "error"):
                    with self._lock:                               # `printer.info` reply
                        self.state.klippy_state, self.state.klippy_message = rpc.state, rpc.state_message
                        if rpc.hostname:
                            self.state.hostname = rpc.hostname
                        if rpc.software_version and not self.state.firmware:
                            self.state.firmware = rpc.software_version
                    self._fire_state_change()
                if present(rpc, "klippy_state"):
                    with self._lock:
                        self.state.klippy_ready = (rpc.klippy_state == "ready")
                    self._fire_state_change()
                if rpc.system_info is not None:
                    self._apply_system_info(rpc.system_info)
                if rpc.objects is not None:
                    self._apply_object_list(rpc.objects)
                if rpc.status is not None:
                    self._apply_status(rpc.status)
                if rpc.webcams is not None:
                    self._apply_webcams(rpc.webcams)

    def _apply_system_info(self, info: dict) -> None:
        product = info.get("product_info")
        if not isinstance(product, dict):
            return
        def text(*keys: str) -> str | None:
            for k in keys:
                v = product.get(k)
                if isinstance(v, (str, int, float)) and str(v).strip():
                    return str(v).strip()
            return None
        with self._lock:
            self.state.model = text("machine_type", "device_name") or self.state.model
            self.state.serial = text("serial_number") or self.state.serial
            self.state.firmware = text("firmware_version") or self.state.firmware
        self._fire_state_change()

    def _apply_object_list(self, objects: list) -> None:
        """Subscribe to the optional objects this printer actually has (chamber, filament sensors)."""
        found: dict[str, None] = {}
        for name in objects:
            if not isinstance(name, str):
                continue
            if name.startswith(_SENSOR_PREFIXES):
                found[name] = None
            elif name.startswith(_CHAMBER_PREFIXES) and "chamber" in name.split(" ", 1)[1].lower():
                found.setdefault(name, None)
        chamber = [n for n in found if n.startswith(_CHAMBER_PREFIXES)]
        for extra in chamber[1:]:
            found.pop(extra)                         # one chamber reading
        if found == self._optional_objects:
            return
        self._optional_objects = found
        objs = self._subscribe_objects()
        self._ws_send("printer.objects.subscribe", {"objects": objs})
        self._ws_send("printer.objects.query", {"objects": dict(found)})

    def _apply_webcams(self, webcams: list) -> None:
        """First enabled webcam's MJPEG stream (Moonraker's `stream_url`, relative to the host). A webcam list with only a
        webrtc-style stream or no entry at all leaves the camera unsupported rather than guessing a URL."""
        url = snapshot = None
        for cam in webcams:
            if not isinstance(cam, dict) or cam.get("enabled") is False:
                continue
            service = str(cam.get("service") or "").lower()
            stream = cam.get("stream_url")
            if snapshot is None and cam.get("snapshot_url"):
                snapshot = self._absolute(str(cam["snapshot_url"]))
            if stream and service in ("", "mjpegstreamer", "mjpegstreamer-adaptive", "uv4l-mjpeg"):
                url = self._absolute(str(stream))
                snapshot = self._absolute(str(cam["snapshot_url"])) if cam.get("snapshot_url") else snapshot
                break
        self._webcam_url = url
        self._snapshot_url = snapshot

    def _absolute(self, path: str) -> str:
        """A webcam URL as Moonraker advertises it (usually host-relative, served by the printer's web server on port 80)."""
        return path if path.startswith("http") else f"http://{self._ip}{path if path.startswith('/') else '/' + path}"

    def _apply_status(self, raw_status: dict) -> None:
        who = f"{self.label} {self._ip}"
        decoded, status = decode_payload(self._status_model, raw_status, printer=who, warnings=self._payload_warnings, field="status")
        if decoded is None:
            return
        observed = {k: status[k] for k in ('configfile', 'print_task_config') if k in status}
        if observed and any(self._topology_observed.get(k) != value for k, value in observed.items()):
            self._topology_observed = {**self._topology_observed, **observed}      # replaced, not changed: other threads read it
            self.notify_topology_changed()
        # Validated before the lock is taken, so that an API read never waits for it.
        names = [n for n in (*self._extruders, *self._optional_objects) if status.get(n) and not n.startswith(_SENSOR_PREFIXES)]
        heaters = {n: decode_payload(Heater, status[n], printer=who, warnings=self._payload_warnings, field=n, prefix=f"{n}.")[0]
                   for n in names if isinstance(status[n], dict)}
        with self._lock:
            self.state.raw = status
            wh = decoded.webhooks
            if wh:
                if present(wh, "state"):
                    self.state.klippy_state = wh.state
                if present(wh, "state_message"):
                    self.state.klippy_message = wh.state_message
            ps = decoded.print_stats
            if ps:
                self._awaiting_status = False
                if present(ps, "state") and ps.state == "printing":
                    self.state.failure_latched = False           # a new print: the last one's failure is history
                if not self.state.failure_latched:               # latched: keep the failure and its reason
                    if present(ps, "message"):
                        self.state.print_message = ps.message or None
                    if present(ps, "state"):
                        self.state.print_state = ps.state
                if present(ps, "filename"):
                    self.state.filename = ps.filename or None
                if self.state.print_state in ("printing", "paused") and self._usage_file and self.state.filename == self._usage_file:
                    if not self._usage_seen:
                        self._warmup_lost = False                      # a new print: nothing carries over
                    self._usage_seen = True
                if present(ps, "print_duration"):
                    self.state.print_duration = ps.print_duration or 0.0
                if present(ps, "filament_used"):
                    self.state.filament_used = float(ps.filament_used or 0.0)
                if present(ps, "total_duration"):
                    self.state.total_duration = float(ps.total_duration or 0.0)
                self._track_warmup()
                info = ps.info
                if info and info.current_layer is not None:
                    self.state.layer_num = info.current_layer
                if info and info.total_layer is not None:
                    self.state.total_layers = info.total_layer
            ds = decoded.display_status
            if ds and ds.progress is not None:
                self.state.progress = ds.progress
            hb = decoded.heater_bed
            if hb:
                if present(hb, "temperature"):
                    self.state.bed_temp = hb.temperature
                if present(hb, "target"):
                    self.state.bed_target = hb.target
            for i, name in enumerate(self._extruders):
                ex = heaters.get(name)
                if ex and i < len(self.state.extruder_temps):
                    if present(ex, "temperature"):
                        self.state.extruder_temps[i] = ex.temperature
                    if present(ex, "target"):
                        self.state.extruder_targets[i] = ex.target
            th = decoded.toolhead
            if th and th.extruder and th.extruder in self._extruders:
                self.state.active_extruder = self._extruders.index(th.extruder)
            if th and present(th, "homed_axes"):
                self.state.homed_axes = (th.homed_axes or "").lower()
            fan = decoded.fan
            if fan and fan.speed is not None:
                self.state.fan_speed = fan.speed
            gm = decoded.gcode_move
            if gm and gm.speed_factor is not None:
                self.state.speed_factor = float(gm.speed_factor)
            for name in self._optional_objects:
                obj = status.get(name)
                if not isinstance(obj, dict):
                    continue
                if name.startswith(_SENSOR_PREFIXES):
                    key = name.split(" ", 1)[1]           # partial diffs: merge each key, then derive the reading
                    raw = self._sensor_raw.setdefault(key, {"enabled": True, "filament_detected": None})
                    for k in ("enabled", "filament_detected"):
                        if isinstance(obj.get(k), bool):
                            raw[k] = obj[k]
                    self.state.sensors[key] = raw["filament_detected"] if raw["enabled"] else None
                else:
                    ch = heaters.get(name)
                    if ch and present(ch, "temperature"):
                        self.state.chamber_temp = ch.temperature
                    if ch and present(ch, "target"):
                        self.state.chamber_target = ch.target
            _apply_exclude_object(self.state, status.get("exclude_object"))
            trays_changed = self._apply_extra(status)
            cur = self.state.print_state
            trays_now = list(getattr(self.state, "trays", []))
            filename = self.state.filename
        if trays_changed:
            self._fire_trays_change(trays_now)
        if filename != self._cover_for:
            self._lookup_cover(filename)
        self._fire_state_change()
        prev, self._prev_print_state = self._prev_print_state, cur
        if prev is not None and cur == "complete" and prev != "complete":
            self._fire_print_complete()
        if cur == "complete" and prev != "complete" and self._extra_objects():
            self._ws_send("printer.objects.query", {"objects": self._extra_objects()})   # re-read the tool data at the end (BIZ-436)

    def _lookup_cover(self, filename: str | None) -> None:
        """`cover_url`: the largest thumbnail Moonraker extracted from the printing file's metadata. Off the WebSocket thread;
        only for an open printer (a keyed Moonraker would refuse the browser's image request)."""
        self._cover_for = filename
        with self._lock:
            self.state.cover_url = None
        if not filename or self._api_key:
            return

        def look() -> None:
            try:
                r = httpx.get(f"{self._http_base}/server/files/metadata", params={"filename": filename}, timeout=10)
                r.raise_for_status()
                thumbs = (r.json().get("result") or {}).get("thumbnails") or []
                best = max((t for t in thumbs if isinstance(t, dict) and t.get("relative_path")),
                           key=lambda t: int(t.get("width") or 0), default=None)
            except Exception:
                logger.debug("%s %s: no thumbnail for %s", self.label, self._ip, filename, exc_info=True)
                return
            if best is None or self._cover_for != filename:
                return
            folder = filename.rsplit("/", 1)[0] + "/" if "/" in filename else ""
            url = f"{self._http_base}{self._gcodes_url_path(folder + str(best['relative_path']))}"
            with self._lock:
                self.state.cover_url = url
            self._fire_state_change()

        threading.Thread(target=look, name=f"{self.label.lower()}-cover-{self._ip}", daemon=True).start()

    def _snapshot(self) -> MoonrakerState:
        """A copy of the state for another thread (a callback, an API read): its lists and dicts are not shared with the live state."""
        with self._lock:
            snap = copy.copy(self.state)
            for f in fields(snap):
                value = getattr(snap, f.name)
                if isinstance(value, (list, dict)):
                    setattr(snap, f.name, copy.copy(value))
        return snap

    def _dispatch(self, callback: Callable | None, arg: object) -> None:
        loop = self._loop
        if callback is None or loop is None or loop.is_closed():
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(callback(arg), loop)
        except RuntimeError:                       # the loop shut down between the check and the call
            logger.debug("%s %s: event loop gone, dropped a callback", self.label, self._ip)
            return
        fut.add_done_callback(_log_callback_failure)

    def _published_view(self) -> str:
        """What a state-change event tells core: the serialised state, the link, idleness, capabilities and alarms."""
        state = self.serialize_state(0)
        return json.dumps([state, self.connected, self.is_idle, asdict(self.get_capabilities()),
                           [asdict(a) for a in self.get_alarms()]], sort_keys=True, default=str)

    def _fire_state_change(self) -> None:
        """Publish a state change, only when something core sees changed (BIZ-435): a temperature tick that rounds the same,
        or a status frame of fields nobody reads, is not an event."""
        if not (self._on_state_change and self._loop):
            return
        try:
            view = self._published_view()
        except Exception:
            logger.debug("%s %s: state view failed", self.label, self._ip, exc_info=True)
            view = None
        if view is not None and view == self._last_published:
            return
        self._last_published = view
        self._dispatch(self._on_state_change, self._snapshot())

    def _fire_trays_change(self, trays: list) -> None:
        self._dispatch(self._on_filament_change, list(trays))

    def get_loaded_filaments(self) -> list:
        with self._lock:
            return list(getattr(self.state, "trays", []))

    def _fire_print_complete(self) -> None:
        self._dispatch(self._on_print_complete, self._snapshot())

    def request_status_update(self) -> None:
        self._ws_send("printer.objects.query", {"objects": self._subscribe_objects()})

    # ---- HTTP control (httpx) ----
    def _post(self, path: str, params: dict | None = None, timeout: float = 30) -> bool:
        try:
            r = httpx.post(f"{self._http_base}{path}", params=params, headers=self._headers(),
                           timeout=httpx.Timeout(timeout, connect=10))
            r.raise_for_status()
        except Exception:
            logger.exception("%s %s: POST %s failed", self.label, self._ip, path)
            return False
        refusal = _refusal(r)
        if refusal is not None:
            logger.warning("%s %s: POST %s refused: %s", self.label, self._ip, path, refusal)
            return False
        return True

    def upload_file(self, data: bytes, filename: str) -> bool:
        try:
            files = {"file": (filename, data, "application/octet-stream")}
            r = httpx.post(f"{self._http_base}/server/files/upload",
                           files=files, data={"root": "gcodes"}, headers=self._headers(), timeout=120)
            r.raise_for_status()
            return True
        except Exception:
            logger.exception("%s %s: gcode upload failed (%s)", self.label, self._ip, filename)
            return False

    # ---- file browser (Moonraker file_manager API; root "gcodes") ----
    @staticmethod
    def _gcodes_url_path(file_id: str) -> str:
        return mfiles.gcodes_url_path(file_id)

    def list_files(self, directory: str = "/") -> list[PrinterFile]:
        """One directory of the gcodes root with slicer metadata inline (`extended=true`). Failures raise (httpx errors /
        KeyError): callers must be able to tell "empty" from "couldn't look"."""
        rel, path = mfiles.directory_query(directory)
        r = httpx.get(f"{self._http_base}/server/files/directory", params={"path": path, "extended": "true"},
                      headers=self._headers(), timeout=30)
        r.raise_for_status()
        return mfiles.parse_directory(r.json()["result"], rel)

    def delete_file(self, file_id: str) -> bool:
        try:
            self._validate_file_id(file_id)               # nothing is sent for a refused id
            r = httpx.delete(f"{self._http_base}{self._gcodes_url_path(file_id)}", headers=self._headers(), timeout=30)
            r.raise_for_status()
            return True
        except Exception:
            logger.exception("%s %s: delete of %s failed", self.label, self._ip, file_id)
            return False

    def download_file(self, file_id: str, max_bytes: int | None = None) -> bytes | None:
        try:
            self._validate_file_id(file_id)               # nothing is sent for a refused id
            chunks: list[bytes] = []
            total = 0
            with httpx.stream("GET", f"{self._http_base}{self._gcodes_url_path(file_id)}",
                              headers=self._headers(), timeout=120) as r:
                r.raise_for_status()
                for chunk in r.iter_bytes():
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise FileTooLargeError(f"{file_id} is larger than {max_bytes} bytes")
                    chunks.append(chunk)
            return b"".join(chunks)
        except FileTooLargeError:
            raise
        except Exception:
            logger.exception("%s %s: download of %s failed", self.label, self._ip, file_id)
            return None

    # ---- recordings (Moonraker `timelapse` root; see recordings.py) ----
    def list_recordings(self) -> list[PrinterRecording]:
        r = httpx.get(f"{self._http_base}/server/files/list", params={"root": mrec.ROOT}, headers=self._headers(), timeout=30)
        if r.status_code in (400, 404):
            raise RecordingUnavailable(mrec.UNAVAILABLE)
        r.raise_for_status()
        result = r.json().get("result")
        return mrec.parse_listing(result if isinstance(result, list) else [])

    def open_recording(self, recording_id: str, byte_range: str | None = None) -> RecordingStream | None:
        name = recording_id.rsplit("/", 1)[-1]
        if not name.lower().endswith(mrec.VIDEO_EXTENSIONS):
            return None                         # only videos are recordings; the root's previews are not opened as one
        return open_http_media(f"{self._http_base}{mrec.url_path(recording_id)}", headers=self._headers(),
                               byte_range=byte_range, filename=name, default_type=guess_type(name, "video/mp4"))

    def open_recording_thumbnail(self, recording_id: str) -> RecordingStream | None:
        mrec.url_path(recording_id)              # validate before deriving anything from it
        for candidate in mrec.thumbnail_candidates(recording_id):
            stream = open_http_media(f"{self._http_base}{mrec.url_path(candidate)}", headers=self._headers(), timeout=20,
                                     filename=candidate.rsplit("/", 1)[-1], default_type=guess_type(candidate, "image/jpeg"))
            if stream is not None:
                return stream
        return None

    def delete_recording(self, recording_id: str) -> bool:
        if not recording_id.lower().endswith(mrec.VIDEO_EXTENSIONS):
            return False
        path = mrec.url_path(recording_id)       # a bad id is the caller's error (ValueError → 422), not the printer's
        try:
            r = httpx.delete(f"{self._http_base}{path}", headers=self._headers(), timeout=30)
            r.raise_for_status()
        except Exception:
            logger.exception("%s %s: delete of recording %s failed", self.label, self._ip, recording_id)
            return False
        stem = os.path.splitext(recording_id)[0]
        try:                                     # foo.mp4 and foo.mkv share foo.jpg: keep it while a sibling video remains
            if any(os.path.splitext(r.id)[0] == stem for r in self.list_recordings()):
                return True
        except Exception:
            return True                          # can't tell: leaving a stray preview beats deleting a sibling's
        for candidate in mrec.thumbnail_candidates(recording_id):      # its preview goes with it (best effort, usually 1 of 3)
            try:
                httpx.delete(f"{self._http_base}{mrec.url_path(candidate)}", headers=self._headers(), timeout=30)
            except Exception:
                logger.debug("%s %s: preview %s not removed", self.label, self._ip, candidate, exc_info=True)
        return True

    def start_print(self, file_name: str, options: StartPrintOptions | None = None) -> bool:
        with self._lock:
            before = self._usage_file, self._usage_seen
            self._usage_file, self._usage_seen, self._min_total_s = file_name, False, 0.0
            self._warmup_s, self._warmup_lost, self._resumed_cold = None, False, False
        if self._post("/printer/print/start", params={"filename": file_name}):
            return True
        with self._lock:      # refused: the print already running (maybe ours) keeps its usage tracking
            if self._usage_file == file_name and not self._usage_seen:
                self._usage_file, self._usage_seen = before
        return False

    def stop_print(self) -> bool:
        return self._post("/printer/print/cancel", timeout=SCRIPT_TIMEOUT)

    def pause_print(self) -> bool:
        return self._post("/printer/print/pause", timeout=SCRIPT_TIMEOUT)

    def resume_print(self) -> bool:
        return self._post("/printer/print/resume", timeout=SCRIPT_TIMEOUT)

    def send_gcode(self, gcode: str) -> bool:
        return self._post("/printer/gcode/script", params={"script": gcode}, timeout=SCRIPT_TIMEOUT)

    def set_bed_temp(self, celsius: int) -> bool:
        return self.send_gcode(f"M140 S{int(celsius)}")

    # ---- console (BIZ-438) ----
    def _tool_macros(self) -> set[int]:
        """Tool numbers with a `T<n>` G-code macro in Klipper's config (how a multi-tool Klipper printer selects a tool)."""
        cfg = self._topology_observed.get("configfile")
        settings = cfg.get("settings") if isinstance(cfg, dict) else None
        if not isinstance(settings, dict):
            return set()
        out: set[int] = set()
        for name in settings:
            if isinstance(name, str) and name.lower().startswith("gcode_macro t") and name[13:].isdigit():
                out.add(int(name[13:]))
        return out

    def _selectable_tools(self) -> set[int]:
        """The physical tools `T<n>` selects. A macro beyond the extruders (the U1 has T4..T31) is not one. A plugin whose firmware
        has native `T<n>` commands overrides this."""
        return self._tool_macros() & set(range(len(self._extruders)))

    def select_tool(self, tool: int) -> bool:
        tool = int(tool)
        if tool not in self._selectable_tools():
            return False
        return self.send_gcode(f"T{tool}")

    def set_nozzle_temp(self, celsius: int, tool: int | None = None) -> bool:
        c = int(celsius)
        if tool is None and len(self._extruders) == 1:
            return self.send_gcode(f"M104 S{c}")
        if tool is not None and not 0 <= int(tool) < len(self._extruders):
            return False
        # M104 heats only the active tool: name each heater (every tool of a multi-tool printer unless one is given).
        heaters = self._extruders if tool is None else (self._extruders[int(tool)],)
        return self.send_gcode("\n".join(f"SET_HEATER_TEMPERATURE HEATER={h} TARGET={c}" for h in heaters))

    def jog(self, axis: str, distance_mm: float) -> bool:
        """One script (a relative move inside G91/G90). Klipper aborts a script at an error, so the G90 is resent then."""
        axis = axis.upper()
        if axis not in ("X", "Y", "Z"):
            return False
        if self.send_gcode(f"G91\nG1 {axis}{float(distance_mm):g}\nG90"):
            return True
        self.send_gcode("G90")              # never leave the printer in relative mode
        return False

    def jog_z(self, distance_mm: float, force: bool = False) -> bool:
        """`force` moves an unhomed Z: Klipper refuses a move on an unhomed axis (and has no Marlin M211), so the current position
        is declared Z=0 first (`SET_KINEMATIC_POSITION`). Klipper's position_min still refuses a move below that."""
        with self._lock:
            homed = "z" in self.state.homed_axes
        if not force or homed:
            return self.jog("Z", distance_mm)
        if self.send_gcode(f"SET_KINEMATIC_POSITION Z=0\nG91\nG1 Z{float(distance_mm):g}\nG90"):
            return True
        self.send_gcode("G90")
        return False

    # ---- camera (BIZ-439) ----
    def _camera_headers(self, url: str) -> dict:
        """The API key goes with a camera request only to Moonraker itself (its port), never to a separate stream server."""
        a, b = urlsplit(url), urlsplit(self._http_base)
        same = (a.scheme, a.hostname, a.port, a.username) == (b.scheme, b.hostname, b.port, None)   # userinfo tricks don't pass
        return self._headers() if same else {}

    async def camera_stream(self) -> AsyncGenerator[bytes, None]:
        url = self.camera_mjpeg_url
        if not url:
            from ....services.abstract_printer_client import CameraUnavailable
            raise CameraUnavailable("No camera URL configured")
        from ....services.camera_proxy import stream_mjpeg
        async for chunk in stream_mjpeg(url, headers=self._camera_headers(url)):
            yield chunk

    async def camera_snapshot(self) -> bytes | None:
        """The advertised snapshot URL when the printer has one (one JPEG, cheaper than a frame off the stream)."""
        from ....services.camera_proxy import fetch_jpeg, grab_jpeg_frame
        snap = self._snapshot_url
        if snap:
            try:
                return await fetch_jpeg(snap, headers=self._camera_headers(snap))
            except Exception:
                logger.debug("%s %s: snapshot URL failed, grabbing a stream frame", self.label, self._ip, exc_info=True)
        url = self.camera_mjpeg_url
        if not url:
            return None
        return await grab_jpeg_frame(url, headers=self._camera_headers(url))

    # ---- measured usage (BIZ-436) ----
    def print_usage(self) -> PrintUsage | None:
        """Klipper's `print_stats.filament_used` (mm, every extruder together) and `total_duration` of the print this client started (`active_s`: warm-up + `print_duration`, so no pauses).
        None unless Klipper has reported that file printing (its counters were reset for it) and still names it: a reading left
        from an earlier print, or one taken before the start reached Klipper, or after a restart, is never someone else's usage."""
        with self._lock:
            mine = self._usage_seen and self._usage_file is not None and self.state.filename == self._usage_file
            mm, seconds = self.state.filament_used, self.state.total_duration
            printed, warmup = self.state.print_duration, self._warmup_s
            mine = mine and seconds >= self._min_total_s
        if not mine or mm <= 0:
            return None
        return PrintUsage(filament_mm=float(mm), duration_s=float(seconds), active_s=None if warmup is None else warmup + float(printed))

    def _track_warmup(self) -> None:
        """Reads the warm-up once: Klipper's `print_duration` leaves out both it and every pause, so the two add up to the
        time the print really took, however many later pauses or reconnects the client saw. Lock held."""
        if not self._usage_seen or self.state.filename != self._usage_file:
            return
        if self._resumed_cold:
            self._resumed_cold = False
            self._warmup_lost = self.state.print_duration > 0
        if self.state.print_duration > 0:
            if self._warmup_s is None and not self._warmup_lost:
                self._warmup_s = max(0.0, self.state.total_duration - self.state.print_duration)
        elif self.state.print_state == "paused":
            self._warmup_lost = True

    def print_tracking(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._usage_file:
                return None
            if not self._usage_seen:                # started, not yet reported: the counters are still the last print's
                return {"file": self._usage_file, "seen": False, "warmup_s": None, "total_s": 0.0}
            if self.state.filename != self._usage_file or self.state.total_duration < self._min_total_s:
                return None
            return {"file": self._usage_file, "seen": True, "warmup_s": self._warmup_s, "total_s": self.state.total_duration}

    def resume_print_tracking(self, saved: dict[str, Any]) -> None:
        with self._lock:
            if self._usage_file is not None or not saved.get("file"):
                return                              # this run started a print itself: that one wins
            self._usage_file, self._usage_seen = str(saved["file"]), bool(saved.get("seen"))
            self._warmup_s, self._warmup_lost = saved.get("warmup_s"), False
            self._resumed_cold = self._warmup_s is None
            self._min_total_s = float(saved.get("total_s") or 0.0)

    # ---- storage (BIZ-439) ----
    def storage_info(self) -> dict | None:
        """The gcodes root's disk usage (bytes): {"total", "used", "free"}. None when Moonraker doesn't report it."""
        try:
            r = httpx.get(f"{self._http_base}/server/files/directory", params={"path": "gcodes"}, headers=self._headers(), timeout=15)
            r.raise_for_status()
            usage = (r.json().get("result") or {}).get("disk_usage")
        except Exception:
            logger.debug("%s %s: disk usage unavailable", self.label, self._ip, exc_info=True)
            return None
        if not isinstance(usage, dict) or not all(isinstance(usage.get(k), (int, float)) for k in ("total", "used", "free")):
            return None
        return {k: int(usage[k]) for k in ("total", "used", "free")}

    def set_fan_speeds(self, model_pct: int, aux_pct: int, box_pct: int) -> bool:
        with self._lock:
            has_fan = self.state.fan_speed is not None
        if not has_fan:
            return False                       # no `fan` object: refuse rather than send an M106 the firmware may ignore
        return self.send_gcode(f"M106 S{round(max(0, min(100, int(model_pct))) * 255 / 100)}")
