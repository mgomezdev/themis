from __future__ import annotations
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Callable, Awaitable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, get_args, Literal

from ..closed_values import coerce_closed
import asyncio

if TYPE_CHECKING:
    from .filament_matching import SlotUse
    from ..plugins.printer_topology import PrinterTopology
    from .discovery_net import Network


@dataclass
class PrinterCapabilities:
    file_upload: bool = False
    bed_levelling: bool = False
    flow_calibration: bool = False
    vibration_cali: bool = False
    layer_inspect: bool = False
    timelapse: bool = False
    chamber_light: bool = False
    gcode: bool = False
    pause_resume: bool = False
    skip_objects: bool = False
    multi_nozzle: bool = False
    tool_select: bool = False     # make a tool the active one (select_tool); multi-tool printers
    file_models: bool = False
    file_history: bool = False
    file_timelapse: bool = False
    camera: bool = False
    fan_control: bool = False
    temp_control: bool = False
    # Console (BIZ-164). Z jog, home-all and the bed setpoint are the baseline; these gate the rest.
    axis_jog: bool = False        # X/Y jog
    home_axes: bool = False       # home a single axis
    nozzle_temp: bool = False     # nozzle setpoint
    chamber_temp: bool = False    # chamber setpoint
    direct_upload: bool = False   # upload (and optionally start) a file outside the queue
    # File browser (BIZ-169): list what is stored on the printer; delete / download are separate because
    # not every protocol exposes them.
    file_browser: bool = False
    file_delete: bool = False
    file_download: bool = False
    # Recordings: timelapses (or other videos) the printer stored itself. How they are listed and fetched is the plugin's
    # own business (list_recordings / open_recording); core only proxies the stream.
    recordings: bool = False
    recording_delete: bool = False
    # A filament slot's material can be set on the printer itself (set_slot_filament).
    slot_filament_write: bool = False


PrintObjectState = Literal["printing", "skipped", "done"]


class SkipObjectsUnsupported(Exception):
    """The printer plugin does not implement skipping objects (capability `skip_objects` is False)."""


@dataclass(frozen=True)
class SlotFilament:
    """The filament core wants a printer slot to be set to. The plugin maps it to its own material codes."""
    type: str
    subtype: str | None = None
    color: str | None = None                # as in `services/filament_color.py`: may hold several hexes
    nozzle_temp_c: int | None = None        # the spool's own printing temperature, when the inventory has one


class SlotFilamentError(Exception):
    """The printer's slot was not set. The message is a whole sentence, shown to the user. `unreachable` = the printer doesn't answer,
    so trying its other slots now is pointless."""

    def __init__(self, message: str, *, unreachable: bool = False) -> None:
        super().__init__(message)
        self.unreachable = unreachable


@dataclass
class StartPrintOptions:
    plate_id: int = 1
    slot_plan: list[dict] | None = None
    loaded_filaments: list[dict] | None = None
    gcode_path: str | None = None


@dataclass
class PrintUsage:
    """What the printer measured for its current or last print (BIZ-436): filament length fed (mm, all tools) and elapsed seconds."""
    filament_mm: float
    duration_s: float = 0.0
    active_s: float | None = None   # start to end without pauses, warm-up and calibration included; None = not measured


class CameraUnavailable(Exception):
    """A client's camera cannot be served; the message is user-facing (e.g. a missing tool)."""


class CommandRejected(Exception):
    """The printer answered a command and refused it, or did not answer it in time. The message is user-facing (the printer's
    own reason where the protocol gives one, e.g. "the file was not found on the printer"). A plugin raises it from a command
    method instead of returning False when it knows why; the API answers 502 with the message, and the queue records it as the
    start-failure reason. False still means "rejected, reason unknown"."""


class FileTooLargeError(Exception):
    """A download was aborted because it would exceed the caller's size cap."""


class RecordingUnavailable(Exception):
    """A printer's recordings (or one recording) can't be served right now; the message is user-facing (e.g. "still being
    generated", "no timelapse storage on this printer"). Not an error in the plugin: a state the user can act on."""


class RangeNotSatisfiable(Exception):
    """The requested byte range lies outside the recording. `size` is its full length when the printer said so."""

    def __init__(self, size: int | None = None) -> None:
        super().__init__("Requested range not satisfiable")
        self.size = size


Severity = Literal["info", "warning", "error", "fatal"]
SEVERITIES: tuple[Severity, ...] = get_args(Severity)           # ascending


_SEVERITY_SYNONYMS: dict[str, Severity] = {
    "critical": "fatal", "err": "error", "failure": "fatal", "emergency": "fatal", "alert": "fatal",
    "warn": "warning", "caution": "warning",
    "notice": "info", "debug": "info", "informational": "info", "ok": "info",
}


def normalize_severity(value: object) -> Severity:
    """A plugin-reported severity as a member of SEVERITIES. Case-insensitive; common synonyms map explicitly (`critical` -> `fatal`,
    `warn` -> `warning`, `notice` -> `info`). Anything else FAILS SAFE to the highest severity, never `info`: a serious alarm in an
    unknown vocabulary must not be demoted. The unknown case logs a one-time warning."""
    key = value.strip().lower() if isinstance(value, str) else None
    for known in SEVERITIES:
        if key == known:
            return known
    if key is not None and key in _SEVERITY_SYNONYMS:
        return _SEVERITY_SYNONYMS[key]
    coerce_closed(value, (), SEVERITIES[-1], what="alarm severity")        # the one-time warning
    return SEVERITIES[-1]


@dataclass(frozen=True)
class Alarm:
    """A problem a printer currently reports, in the shape every vendor is normalised to. `code` is the stable
    identity (a printer re-reporting the same code is the same alarm); `message` is human text."""
    code: str
    severity: str                       # one of SEVERITIES
    message: str
    source: str | None = None           # "hms" | "klipper" | "sdcp" …
    help_url: str | None = None

    def __post_init__(self) -> None:
        # A plugin reports its own severity and nothing downstream validates it: normalise it (synonyms mapped, an unknown one fails
        # safe to the highest) here, at the single place every vendor's alarm is built, so the stored row and every response carry a
        # member of SEVERITIES.
        object.__setattr__(self, "severity", normalize_severity(self.severity))


@dataclass
class DiscoveredPrinter:
    """A printer found on the network, ready to pre-fill the add form (secrets such as access codes stay blank)."""
    printer_type: str
    ip: str
    model: str | None = None
    name: str | None = None
    serial: str | None = None
    connection_config: dict = field(default_factory=dict)
    note: str | None = None                  # e.g. "Requires an API key"


@dataclass
class PrinterFile:
    """One entry in a printer's storage. `id` is what the other file operations (print/delete/download) take
    back — a path in the vendor's own addressing — while `name` is for display."""
    id: str
    name: str
    size: int
    modified_at: str | None = None          # UTC ISO-8601 when the protocol reports it
    is_dir: bool = False
    metadata: dict | None = None            # {"estimated_seconds", "filament_grams", "filament_mm", "slicer"} when known


RECORDING_STATUSES: tuple[str, ...] = ("ready", "processing", "failed")


@dataclass
class PrinterRecording:
    """One recording stored on a printer. `id` is the plugin's own opaque handle (a path, a task id…), handed back to
    open/delete verbatim; core never parses it. `status` is "ready" (openable), "processing" (still being generated) or
    "failed" — the last two are listed so the user knows they exist, but not opened."""
    id: str
    name: str                                 # display / download file name
    size: int | None = None                   # bytes, when the protocol says
    created_at: str | None = None             # UTC ISO-8601
    status: str = "ready"
    has_thumbnail: bool = False
    print_name: str | None = None             # the print it recorded, when known
    print_seconds: int | None = None          # how long that print ran, when known


@dataclass
class RecordingStream:
    """An open recording (or its thumbnail): what core proxies to the browser chunk by chunk. `chunks` is a blocking
    iterator (core iterates it off the event loop) and `close` releases the upstream connection — always called, also when
    the browser goes away mid-stream, and possibly more than once, so it must be idempotent. With a byte range honoured, `status_code` is 206 and `content_range` is set; a printer
    that ignores ranges answers 200 with the whole file, which is still correct HTTP."""
    chunks: Iterator[bytes]
    close: Callable[[], None]
    content_type: str = "application/octet-stream"
    content_length: int | None = None
    status_code: int = 200
    content_range: str | None = None
    accept_ranges: bool = False
    filename: str | None = None


@dataclass
class ConnectionField:
    name: str
    label: str
    field_type: str  # "text" | "password" | "number"
    required: bool = True
    default: str | int | None = None
    placeholder: str = ""
    help_text: str = ""
    quick_add: bool = False  # shown as an input on the scan's quick-add row (BIZ-369); the IP always comes from the scan
    connects: bool = True    # used to connect; False = a per-print option (editing it never voids a confirmed setup)


class AbstractPrinterClient(ABC):
    printer_type: ClassVar[str]
    # True for tool-changer printers whose filament->tool routing is baked into the 3MF at slice time (Snapmaker U1).
    # The rewrite itself is the slicing provider's job (SlicingProvider.apply_tool_mapping); the vendor only declares the need.
    slice_tool_mapping: ClassVar[bool] = False
    # Event callbacks the printer manager wires after construction (clients call them via run_coroutine_threadsafe). Annotations
    # only: a client that never sets one simply lacks the attribute, as before.
    _on_state_change: Callable[..., Any] | None
    _on_print_complete: Callable[..., Any] | None
    _on_filament_change: Callable[..., Any] | None

    @classmethod
    def slice_tool_for_position(cls, pinned_position: int | None, plan: list[SlotUse], loaded: list[dict[str, Any]], multicolor: bool = False) -> int | None:
        """Optional plugin translation from neutral selected positions to a slicer tool."""
        return None

    def subscribe_topology(self, callback: Callable[[], Awaitable[None]]) -> None:
        self._topology_callback = callback

    def notify_topology_changed(self) -> None:
        callback = getattr(self, '_topology_callback', None)
        loop = getattr(self, '_loop', None)
        if callback is not None and loop is not None:
            import asyncio
            asyncio.run_coroutine_threadsafe(callback(), loop)

    def refresh_topology(self, configuration: dict) -> PrinterTopology:
        """Return the plugin's complete current topology without reconnecting. No core defaults."""
        raise NotImplementedError("This printer plugin does not implement topology refresh")

    # --- Connection lifecycle (must implement) ---

    @property
    @abstractmethod
    def connected(self) -> bool: ...

    @abstractmethod
    def connect(self, loop: asyncio.AbstractEventLoop | None = None) -> None: ...

    @abstractmethod
    def disconnect(self, timeout: int = 0) -> None: ...

    # --- Print control (must implement) ---

    @abstractmethod
    def start_print(self, file_name: str, options: StartPrintOptions | None = None) -> bool: ...

    @abstractmethod
    def stop_print(self) -> bool: ...

    @abstractmethod
    def pause_print(self) -> bool: ...

    @abstractmethod
    def resume_print(self) -> bool: ...

    # --- Command interface ---

    @abstractmethod
    def send_gcode(self, gcode: str) -> bool: ...

    @abstractmethod
    def request_status_update(self) -> None: ...

    def home(self) -> bool:
        return False

    def jog(self, axis: str, distance_mm: float) -> bool:
        return False

    def home_axes(self, axes: str) -> bool:
        return False

    def jog_z(self, distance_mm: float, force: bool = False) -> bool:
        return False

    def set_chamber_light(self, on: bool) -> bool:
        return False

    def set_fan_speeds(self, model_pct: int, aux_pct: int, box_pct: int) -> bool:
        return False

    def set_bed_temp(self, celsius: int) -> bool:
        return False

    def set_nozzle_temp(self, celsius: int, tool: int | None = None) -> bool:
        """Nozzle setpoint. `tool` (0-based) targets one tool of a multi-tool printer; None = the plugin's default (every tool of a
        multi-tool printer, or its only nozzle)."""
        return False

    def select_tool(self, tool: int) -> bool:
        """Make tool `tool` (0-based) the active one (capability `tool_select`)."""
        return False

    def set_chamber_temp(self, celsius: int) -> bool:
        return False

    @property
    def gcode_supported(self) -> bool:
        return False

    # --- Print artifact requirements (overridable per printer plugin) ---

    print_artifact_kind = None    # preferred output when a model needs conversion

    # Whether the printer can be handed a plain .gcode file (pre-sliced job, BIZ-188). Vendors that only ingest a
    # sliced archive (Bambu: .gcode.3mf) set this False until a raw-gcode start has been verified on hardware.
    raw_gcode_supported: bool = False
    # Whether the printer also accepts pre-generated .gcode.3mf files.
    sliced_archive_supported: bool = False

    # --- Capabilities and lifecycle hooks ---

    def serialize_state(self, printer_id: int) -> dict[str, Any]:
        """The vendor's normalized status dict (see printers.md for the keys). The manager overlays `connected`,
        `capabilities` and `awaiting_plate_clear`. Default: identity only; vendors with telemetry override."""
        return {"id": printer_id, "printer_type": self.printer_type, "connected": self.connected}

    def get_capabilities(self) -> PrinterCapabilities:
        return PrinterCapabilities()

    def dispatch_exclusion(self) -> str | None:
        """A vendor's own reason this printer must take no queue work right now (a door open, a firmware update running,
        a vendor-side lock ...), as a short sentence for a person; None = no objection. The queue skips the printer while
        it returns one, and the dispatch explainer shows it (BIZ-411). Must be cheap and non-blocking: read cached state."""
        return None

    @property
    def is_idle(self) -> bool:
        return False

    @property
    def is_printing(self) -> bool:
        return False

    # --- Alarms (BIZ-157) ---

    def get_alarms(self) -> list[Alarm]:
        """The problems the printer reports RIGHT NOW (empty = healthy). Called on every state update, so it must
        be a cheap read of already-parsed state. Default: this vendor reports none."""
        return []

    # --- Network discovery (classmethods; BIZ-153) ---

    @classmethod
    async def discover_host(cls, net: Network, ip: str) -> DiscoveredPrinter | None:
        """Probe ONE address for this vendor's printer using its documented discovery signature. `net` is a
        `discovery_net.Network`. Default: this vendor can't be discovered."""
        return None

    @classmethod
    def parse_announcement(cls, ip: str, datagram: bytes) -> DiscoveredPrinter | None:
        """Parse a passively heard multicast announcement (same-subnet discovery). Default: none."""
        return None

    # --- Connection field descriptor (classmethod) ---

    def apply_options(self, connection_config: dict) -> None:
        """Take up edited per-print options (`ConnectionField.connects=False`) without reconnecting. Default: nothing."""

    @classmethod
    def connection_fields(cls) -> list[ConnectionField]:
        return []

    # --- File management (optional no-ops) ---

    @property
    def file_upload_supported(self) -> bool:
        return False

    @property
    def camera_mjpeg_url(self) -> str | None:
        return None

    @property
    def camera_rtsp_url(self) -> str | None:
        return None

    @property
    def camera_configured(self) -> bool:
        """Whether this printer has a camera source set up. Default: a URL is stored; a plugin whose feed isn't URL-based
        (a vendor SDK, a local device) overrides this and `camera_stream`/`camera_snapshot`."""
        return bool(self.camera_mjpeg_url or self.camera_rtsp_url)

    def camera_unavailable_reason(self) -> str | None:
        """Why this client's camera cannot be served right now (user-facing), or None."""
        return None

    async def camera_stream(self) -> AsyncGenerator[bytes, None]:
        """Multipart-JPEG chunks of the live feed, which the camera hub fans out to viewers. The client produces its own feed
        (a vendor needing a transcode does it here); default: proxy the MJPEG URL."""
        url = self.camera_mjpeg_url
        if not url:
            raise CameraUnavailable("No camera URL configured")
        from .camera_proxy import stream_mjpeg
        async for chunk in stream_mjpeg(url):
            yield chunk

    async def camera_snapshot(self) -> bytes | None:
        """One JPEG frame, or None when the client has no camera source. Default: grab one from the MJPEG URL."""
        url = self.camera_mjpeg_url
        if not url:
            return None
        from .camera_proxy import grab_jpeg_frame
        return await grab_jpeg_frame(url)

    # --- Camera feed activation (optional) ---
    # A printer that only serves its feed after being asked (Elegoo SDCP Cmd 386) overrides these; core calls start before the
    # first viewer's stream opens, ping every ~45 s while it stays open when `video_stream_keepalive` is True, and stop once the
    # last viewer has gone. Blocking calls: core runs them off the event loop.

    video_stream_keepalive: ClassVar[bool] = False

    def start_video_stream(self) -> str | None:
        """Ask the printer to start serving its live feed. Returns the feed URL when the printer reported one. Default: nothing to do."""
        return None

    def ping_video_stream(self) -> None:
        """Keep a printer-side stream alive (only called when `video_stream_keepalive`)."""
        return None

    def stop_video_stream(self) -> None:
        """The last viewer left: the printer may stop serving its feed."""
        return None

    def connection_problem(self) -> str | None:
        """A known reason the connection does not work (a rejected key, firmware not ready), user-facing, or None. The test
        connection reports it before probing the control port."""
        return None

    def control_endpoint(self) -> tuple[str, int] | None:
        """Host/port of the primary control channel, used by the add-printer
        'test connection' to give a useful reachability hint on failure.
        None ⇒ no probe."""
        return None

    def upload_file(self, data: bytes, filename: str) -> bool:
        return False

    def list_files(self, directory: str = "/") -> list[PrinterFile]:
        return []

    def delete_file(self, file_id: str) -> bool:
        return False

    def download_file(self, file_id: str, max_bytes: int | None = None) -> bytes | None:
        """Fetch a stored file's bytes (None = unsupported or failed). Raises FileTooLargeError as soon as more
        than `max_bytes` have arrived, without buffering the rest."""
        return None

    def storage_info(self) -> dict | None:
        return None

    def print_usage(self) -> PrintUsage | None:
        """Measured filament length of the current or last print, or None when the printer doesn't measure it. Core reads it as the
        print ends (complete, failed, cancelled); inventory uses it when the plugin sent no usage report. Non-blocking (cached state)."""
        return None

    def print_tracking(self) -> dict[str, Any] | None:
        """What this client needs to keep measuring the running print after Themis restarts (JSON-able, opaque to core), or None.
        Core saves it on the job and hands it to the next run's client through `resume_print_tracking`. Non-blocking."""
        return None

    def resume_print_tracking(self, saved: dict[str, Any]) -> None:
        """Take up a print an earlier run of Themis started, from what `print_tracking` returned then. Non-blocking."""

    # --- Recordings (capability `recordings`; delete: `recording_delete`) ---
    # Blocking calls: core runs them off the event loop. Ids come from list_recordings and are handed back verbatim; a plugin
    # validates them itself and never turns one into a fetch of anything but its own printer.

    def list_recordings(self) -> list[PrinterRecording]:
        """Every recording the printer holds, newest first where the protocol orders them. Raises RecordingUnavailable for a
        state the user can act on; any other exception means "couldn't look" (never return [] for that)."""
        return []

    def open_recording(self, recording_id: str, byte_range: str | None = None) -> RecordingStream | None:
        """Open a recording's video for streaming. `byte_range` is a single validated `bytes=start-end` HTTP range or None.
        None = no such recording; RecordingUnavailable = it exists but isn't ready; RangeNotSatisfiable = range outside it."""
        return None

    def open_recording_thumbnail(self, recording_id: str) -> RecordingStream | None:
        """A still image for the recording, or None when there is none."""
        return None

    def delete_recording(self, recording_id: str) -> bool:
        return False

    def get_loaded_filaments(self) -> list:
        return []

    def set_slot_filament(self, position_id: str, filament: SlotFilament) -> None:
        """Set what the printer believes is in a topology position (capability `slot_filament_write`). Blocking; returns only once the
        printer confirmed it, else raises SlotFilamentError. Core refreshes the topology afterwards."""
        raise SlotFilamentError("This printer's filament slots can't be set from Themis.")

    # --- Skip objects on the active print (capability `skip_objects`, BIZ-396) ---
    # Labels are the neutral object labels the slice emitted (`jobs.plate_objects`); core never sees a vendor id. Each plugin
    # translates them to its own ids or commands. Blocking calls: core runs them off the event loop.

    def print_object_states(self, labels: list[str]) -> dict[str, PrintObjectState] | None:
        """The live state of each of these labels on the current print, as far as the printer reports it: `printing`
        (not yet finished, not skipped), `skipped` or `done`. A label the printer doesn't know is left out. None = the printer
        can't say right now (no print, not connected). Raises SkipObjectsUnsupported when the plugin has no such feature."""
        raise SkipObjectsUnsupported("This printer does not support skipping objects")

    def skip_objects(self, labels: list[str]) -> bool:
        """Stop printing these objects; the rest of the print continues. Labels the printer doesn't know are refused by
        the plugin (False), never forwarded. True = the printer accepted the command. Raises SkipObjectsUnsupported when
        the plugin has no such feature."""
        raise SkipObjectsUnsupported("This printer does not support skipping objects")

    # --- File ID validation (call before any external file_id input) ---

    def _validate_file_id(self, file_id: str) -> None:
        decoded = file_id
        for _ in range(10):
            new = urllib.parse.unquote(decoded)
            if new == decoded:
                break
            decoded = new
        if any(c in decoded for c in ("\x00", "\n", "\r")):
            raise ValueError(f"Invalid file_id: {file_id!r}")
        if ".." in decoded:
            raise ValueError(f"Invalid file_id (path traversal): {file_id!r}")
        if decoded.startswith("/") or decoded.startswith("~"):
            raise ValueError(f"Invalid file_id (absolute path): {file_id!r}")
        if decoded.startswith("\\\\"):
            raise ValueError(f"Invalid file_id (UNC path): {file_id!r}")
        if len(decoded) >= 2 and decoded[1] == ":":
            raise ValueError(f"Invalid file_id (Windows drive): {file_id!r}")
