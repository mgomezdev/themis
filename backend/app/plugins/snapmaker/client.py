from __future__ import annotations

from .._protocols.slot_tools import SlotTools

import logging
import re
from dataclasses import dataclass, field
from typing import ClassVar

import httpx  # noqa: F401  (the transport lives in plugins/_protocols/moonraker; tests patch `<this module>.httpx.*`)

from ...services.filament_tuple import canon_subtype, split_type
from ...services.abstract_printer_client import Alarm, ConnectionField, DiscoveredPrinter, StartPrintOptions
from typing import Any

from .._protocols.moonraker.client import DEFAULT_PORT, MoonrakerClientBase, MoonrakerState, serialize_moonraker
from .._protocols.moonraker.status import MoonrakerStatus
from .alarms import exception_alarms
from .._protocols.payload import PayloadModel
from ...services.discovery_net import Network
from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

# Vendor-only Klipper objects the U1 firmware adds: its per-tool filament setup, and the faults that are still standing.
_SUBSCRIBE_OBJECTS = {"print_task_config": None, "exception_manager": None}
# A fault that is raised once and never listed (a filament tangle) reaches clients only as this Moonraker notification.
_EXCEPTION_NOTIFICATION = "notify_exception_notification"


class PrintTaskConfig(PayloadModel):
    """The U1's per-tool filament setup: one list entry per tool (T0..T3). Entries are read positionally and only by truthiness /
    `str()`, so an element of any JSON type is tolerated; a field that is not a list is dropped."""
    filament_exist: list[Any] | None = None
    filament_type: list[Any] | None = None
    filament_vendor: list[Any] | None = None
    filament_sub_type: list[Any] | None = None
    filament_color_rgba: list[Any] | None = None


class ExceptionList(PayloadModel):
    exceptions: list[Any] | None = None


class SnapmakerStatus(MoonrakerStatus):
    print_task_config: PrintTaskConfig | None = None
    exception_manager: ExceptionList | None = None


def _trays_from_task_config(cfg: dict) -> list[dict]:
    """One loaded-filament dict per tool (T0..T3), from Klipper `print_task_config` (the U1's per-tool filament
    setup: vendor/type/sub-type/colour and whether a spool is present; the slot's tuple is vendor, type, sub-type, colour,
    "Generic"/"NONE" vendor = unknown maker, a blank sub-type = plain). Positional on purpose: the queue resolves a job's
    `tool_index` as the list index, so an empty tool stays in the list as a typeless placeholder (type "")."""
    exist = cfg.get("filament_exist") or []
    types = cfg.get("filament_type") or []
    vendors = cfg.get("filament_vendor") or []
    subs = cfg.get("filament_sub_type") or []
    colors = cfg.get("filament_color_rgba") or []
    out: list[dict] = []
    for i in range(4):
        ftype = str(types[i]).strip() if i < len(types) and types[i] else ""
        if not (i < len(exist) and exist[i]) or ftype.upper() in ("", "NONE"):
            out.append({"slot": i, "filament_id": None, "name": "", "manufacturer": None, "type": "", "subtype": None, "color": "",
                        "empty": True})
            continue
        vendor = str(vendors[i]).strip() if i < len(vendors) and vendors[i] else ""
        sub = str(subs[i]).strip() if i < len(subs) and subs[i] else ""
        rgba = str(colors[i]).strip() if i < len(colors) and colors[i] else ""
        maker = "" if vendor.upper() in ("", "NONE", "GENERIC") else vendor      # the tool data names the maker; "Generic" is none
        base, ftype_sub = split_type(ftype)                                     # a type reported as "PLA-CF" carries its variant
        out.append({
            "slot": i,
            "filament_id": None,
            "name": " ".join(p for p in ("" if vendor.upper() == "NONE" else vendor, sub or ftype) if p),
            "manufacturer": maker or None,
            "type": base,
            "subtype": canon_subtype(sub, default=ftype_sub),
            "color": f"#{rgba[:6].upper()}" if len(rgba) >= 6 else "",
        })
    return out


# The U1 slicer profile's start G-code switches leveling on by itself, over whatever was set before the start (OrcaSlicer's
# "Snapmaker U1" machine_start_gcode).
_LEVELING_ON_LINE = re.compile(rb"^SET_PRINT_AUTO_BED_LEVELING[^\r\n]*", re.MULTILINE)
# Orca's footer: grams per tool, T0 first. Read from the end of the file (the config block after it is ~60 KB).
_USED_G_LINE = re.compile(rb"^; filament used \[g\] =([^\r\n]*)", re.MULTILINE)
_GCODE_TAIL_BYTES = 200_000


def _as_bool(v: object) -> bool:
    """A per-print option as stored: the printer form saves strings."""
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def _used_tools(gcode_tail: bytes) -> list[int]:
    """Tool indices the sliced file extrudes with; empty when the file does not say."""
    lines = _USED_G_LINE.findall(gcode_tail)
    if not lines:
        return []
    out: list[int] = []
    for tool, grams in enumerate(lines[-1].split(b",")[:4]):
        try:
            if float(grams) > 0:
                out.append(tool)
        except ValueError:
            return []
    return out


@dataclass
class SnapmakerState(MoonrakerState):
    """The U1 is a four-tool printer: its extruder lists start at four entries and it tracks the per-tool filament setup."""
    extruder_temps: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    extruder_targets: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    task_config: dict = field(default_factory=dict)   # print_task_config, merged (notifications carry changed keys only)
    trays: list = field(default_factory=list)         # loaded filaments per tool, derived from task_config
    raised: list = field(default_factory=list)        # one-shot faults of the running print, newest last
    standing: list = field(default_factory=list)      # `exception_manager.exceptions`: faults not yet cleared
    was_paused: bool = False                          # this print has paused: resuming it drops `raised`
    seen_state: str = "standby"                       # print_stats.state at the previous status frame


def serialize_snapmaker(state: SnapmakerState, printer_id: int) -> dict:
    return serialize_moonraker(state, printer_id, "snapmaker_extended")


def is_u1(system_info: dict | None, objects: list | None) -> bool:
    """Discovery fingerprint: the OS's product info names a Snapmaker U1, or Klipper has the U1 firmware's `print_task_config`."""
    product = (system_info or {}).get("product_info")
    if isinstance(product, dict):
        name = " ".join(str(product.get(k) or "") for k in ("machine_type", "device_name")).lower()
        if "snapmaker" in name and "u1" in name:
            return True
    return isinstance(objects, list) and "print_task_config" in objects


class SnapmakerExtendedClient(SlotTools, MoonrakerClientBase):
    """Moonraker/Klipper client for the Snapmaker U1 Extended firmware: the shared Moonraker transport
    (`plugins/_protocols/moonraker/client.py`) plus what is the U1's own — four tools, `print_task_config` filament setup, its camera
    endpoint, tool-mapping at slice time."""
    slice_tool_mapping = True    # filament->tool routing is baked into the 3MF at slice time (the slicing provider rewrites it)
    printer_type: ClassVar[str] = "snapmaker_extended"
    label = "Snapmaker"
    state: SnapmakerState
    _status_model = SnapmakerStatus

    def __init__(self, ip_address: str, port: int | str = DEFAULT_PORT, api_key: str | None = None,
                 on_state_change: Callable[[Any], None] | None = None, on_print_complete: Callable[[Any], None] | None = None,
                 bed_leveling: bool | str = True, flow_cali: bool | str = True) -> None:
        super().__init__(ip_address, port, api_key, on_state_change, on_print_complete, toolheads=4)
        self.apply_options({"bed_leveling": bed_leveling, "flow_cali": flow_cali})

    @classmethod
    def connection_fields(cls) -> list[ConnectionField]:
        return [
            *super().connection_fields(),
            ConnectionField(name="bed_leveling", label="Auto bed leveling", field_type="number", default=1, required=False,
                            connects=False, help_text="1 = level the bed before each print (default), 0 = skip."),
            ConnectionField(name="flow_cali", label="Flow (pressure advance) calibration", field_type="number", default=1,
                            required=False, connects=False,
                            help_text="1 = calibrate each tool the print uses before it starts (default), 0 = skip."),
        ]

    def apply_options(self, connection_config: dict) -> None:
        self.bed_leveling = _as_bool(connection_config.get("bed_leveling", True))
        self.flow_cali = _as_bool(connection_config.get("flow_cali", True))

    def upload_file(self, data: bytes, filename: str) -> bool:
        if not self.bed_leveling:
            data = _LEVELING_ON_LINE.sub(b"; Themis: bed leveling is off for this printer", data, count=1)
        return super().upload_file(data, filename)

    def start_print(self, file_name: str, options: StartPrintOptions | None = None) -> bool:
        if not self.is_printing:       # the firmware refuses these during a print; the start below then fails on its own
            self._set_print_preferences(file_name)
        return super().start_print(file_name, options)

    def _set_print_preferences(self, file_name: str) -> None:
        """What Orca's send window sets on U1 firmware before `print/start`; the firmware clears it when a print ends. The used
        tools matter: it skips a tool's calibration unless the tool is marked used. With the flag on it also ignores the file's
        SET_PRESSURE_ADVANCE, so calibration stays off when the tools are unknown. A refusal is logged, never blocks the print."""
        used = self._file_tools(file_name)
        scripts = [f"SET_PRINT_USED_EXTRUDERS EXTRUDERS={','.join(map(str, used))}"] if used else []
        scripts.append(f"SET_PRINT_PREFERENCES BED_LEVEL={int(self.bed_leveling)} FLOW_CALIBRATE={int(self.flow_cali and bool(used))}")
        for script in scripts:
            if not self.send_gcode(script):
                logger.warning("%s %s: could not set %r before printing %s", self.label, self._ip, script, file_name)

    def _file_tools(self, file_name: str) -> list[int]:
        try:
            r = httpx.get(f"{self._http_base}{self._gcodes_url_path(file_name)}",
                          headers={**self._headers(), "Range": f"bytes=-{_GCODE_TAIL_BYTES}"}, timeout=30)
            r.raise_for_status()
        except Exception:
            logger.warning("%s %s: could not read which tools %s uses", self.label, self._ip, file_name, exc_info=True)
            return []
        return _used_tools(r.content)

    def _new_state(self) -> SnapmakerState:
        return SnapmakerState()

    def _extra_objects(self) -> dict:
        return dict(_SUBSCRIBE_OBJECTS)

    def get_alarms(self) -> list[Alarm]:
        with self._lock:
            faults = [*reversed(self.state.raised), *reversed(self.state.standing)]    # newest first: it wins a tie
        return exception_alarms(faults) + super().get_alarms()

    def _apply_notification(self, method: str, params: object) -> bool:
        if method != _EXCEPTION_NOTIFICATION or self.state.print_state not in ("printing", "paused"):
            return False
        fault = params[0] if isinstance(params, list) and params else None
        if not isinstance(fault, dict):
            return False
        self.state.raised = [*self.state.raised, fault][-8:]
        return True

    def _apply_extra(self, status: dict) -> bool:
        listed = (status.get("exception_manager") or {}).get("exceptions")
        if isinstance(listed, list):
            self.state.standing = [f for f in listed if isinstance(f, dict)]
        # Nothing on the printer clears a one-shot fault. It lasts until its print resumes or a new one starts; a stop-level
        # one (3) also outlives the print it stopped, as long as the printer still reads error or cancelled.
        before, now = self.state.seen_state, self.state.print_state
        self.state.seen_state = now
        if now == "paused":
            self.state.was_paused = True
        elif now == "printing":
            if self.state.was_paused or before not in ("printing", "paused"):
                self.state.raised, self.state.was_paused = [], False
        else:
            self.state.was_paused = False
            self.state.raised = [f for f in self.state.raised if now in ("error", "cancelled") and f.get("level", 3) == 3]
        ptc = status.get("print_task_config")
        if not ptc:
            return False
        self.state.task_config = {**self.state.task_config, **ptc}
        trays = _trays_from_task_config(self.state.task_config)
        if trays != self.state.trays:
            self.state.trays = trays
            return True
        return False

    @classmethod
    async def discover_host(cls, net: Network, ip: str) -> DiscoveredPrinter | None:
        """Only a box that is a U1 (BIZ-437); any other Klipper printer is the generic Moonraker plugin's. A Moonraker that needs
        a key can't be fingerprinted, so the generic plugin offers it."""
        found = await cls._discover_moonraker(net, ip, "Snapmaker U1")
        if found is None or found.note:
            return None
        base = f"http://{ip}:{DEFAULT_PORT}"
        _s, sysinfo = await net.http_get_json(f"{base}/machine/system_info", 1.0)
        info = ((sysinfo or {}).get("result") or {}).get("system_info")
        if is_u1(info if isinstance(info, dict) else None, None):
            return found
        _s, listing = await net.http_get_json(f"{base}/printer/objects/list", 1.0)
        objects = ((listing or {}).get("result") or {}).get("objects")
        return found if is_u1(None, objects if isinstance(objects, list) else None) else None

    def serialize_state(self, printer_id: int) -> dict:
        return serialize_snapmaker(self.state, printer_id)

    def _topology_positions(self, status: dict[str, Any], configuration: dict[str, Any], names: Iterable[str]) -> list[dict[str, Any]]:
        cfg = status.get('print_task_config')
        if cfg is None:
            raise ValueError('Printer did not report its filament setup')
        trays = _trays_from_task_config(cfg)
        return [{'id': str(i), 'filament': None if tray.get('empty') else tray, 'reported': True} for i, tray in enumerate(trays)]

    def _selectable_tools(self) -> set[int]:
        # Verified on a U1: T0..T3 are native firmware commands, so the config has no macro for them (only T4..T31, its extended slots).
        return set(range(len(self._extruders)))

    def _fan_controllable(self) -> bool:
        return False        # the U1's fan objects are unverified until the hardware capture (BIZ-434)

    @property
    def camera_mjpeg_url(self) -> str | None:
        # An MJPEG stream Moonraker advertises wins. Otherwise the U1's own: verified on a U1, /webcam/stream is a 404 and the MJPEG
        # endpoint is /webcam/stream.mjpg (its webcam entry only advertises webrtc + /webcam/snapshot.jpg).
        return self._webcam_url or f"http://{self._ip}/webcam/stream.mjpg"

    def set_fan_speeds(self, model_pct: int, aux_pct: int, box_pct: int) -> bool:
        return False        # unverified on the U1 firmware
