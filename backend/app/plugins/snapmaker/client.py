from __future__ import annotations

from .._protocols.slot_tools import SlotTools

import logging
from dataclasses import dataclass, field
from typing import ClassVar

import httpx  # noqa: F401  (the transport lives in plugins/_protocols/moonraker; tests patch `<this module>.httpx.*`)

from ...services.filament_tuple import canon_subtype, split_type
from ...services.abstract_printer_client import PrinterCapabilities, DiscoveredPrinter
from typing import Any

from .._protocols.moonraker.client import DEFAULT_PORT, MoonrakerClientBase, MoonrakerState
from .._protocols.moonraker.status import MoonrakerStatus
from .._protocols.payload import PayloadModel
from ...services.discovery_net import Network
from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

# Vendor-only Klipper object the U1 firmware adds: its per-tool filament setup.
_SUBSCRIBE_OBJECTS = {"print_task_config": None}


class PrintTaskConfig(PayloadModel):
    """The U1's per-tool filament setup: one list entry per tool (T0..T3). Entries are read positionally and only by truthiness /
    `str()`, so an element of any JSON type is tolerated; a field that is not a list is dropped."""
    filament_exist: list[Any] | None = None
    filament_type: list[Any] | None = None
    filament_vendor: list[Any] | None = None
    filament_sub_type: list[Any] | None = None
    filament_color_rgba: list[Any] | None = None


class SnapmakerStatus(MoonrakerStatus):
    print_task_config: PrintTaskConfig | None = None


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


@dataclass
class SnapmakerState(MoonrakerState):
    """The U1 is a four-tool printer: its extruder lists start at four entries and it tracks the per-tool filament setup."""
    extruder_temps: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    extruder_targets: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    task_config: dict = field(default_factory=dict)   # print_task_config, merged (notifications carry changed keys only)
    trays: list = field(default_factory=list)         # loaded filaments per tool, derived from task_config


def serialize_snapmaker(state: SnapmakerState, printer_id: int) -> dict:
    conn = bool(getattr(state, "connected", False) and getattr(state, "klippy_ready", False))
    return {
        "printer_type": "snapmaker_extended",
        "id": printer_id,
        "connected": conn,
        "state": getattr(state, "state", "unknown"),
        "current_print": getattr(state, "current_print", None),
        "progress": getattr(state, "progress", 0.0) * 100.0,  # Klipper display_status.progress is 0..1; the API is 0..100
        "remaining_time": getattr(state, "remaining_time", 0) or 0,
        "layer_num": getattr(state, "layer_num", 0),
        "total_layers": getattr(state, "total_layers", 0),
        "temperatures": getattr(state, "temperatures", {}),
        "fan_model": 0,
        "fan_aux": 0,
        "fan_box": 0,
        "speed_factor": 1.0,
        "klippy_state": "ready" if conn else "disconnected",
        "cover_url": None,
    }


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
                 on_state_change: Callable[[Any], None] | None = None, on_print_complete: Callable[[Any], None] | None = None) -> None:
        super().__init__(ip_address, port, api_key, on_state_change, on_print_complete, toolheads=4)

    def _new_state(self) -> SnapmakerState:
        return SnapmakerState()

    def _extra_objects(self) -> dict:
        return dict(_SUBSCRIBE_OBJECTS)

    def _apply_extra(self, status: dict) -> bool:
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
        return await cls._discover_moonraker(net, ip, "Moonraker / Klipper")

    def serialize_state(self, printer_id: int) -> dict:
        return serialize_snapmaker(self.state, printer_id)

    def _topology_positions(self, status: dict[str, Any], configuration: dict[str, Any], names: Iterable[str]) -> list[dict[str, Any]]:
        cfg = status.get('print_task_config')
        if cfg is None:
            raise ValueError('Printer did not report its filament setup')
        trays = _trays_from_task_config(cfg)
        return [{'id': str(i), 'filament': None if tray.get('empty') else tray, 'reported': True} for i, tray in enumerate(trays)]

    def get_capabilities(self) -> PrinterCapabilities:
        return PrinterCapabilities(
            pause_resume=True, gcode=True, camera=True, temp_control=True,
            axis_jog=True, home_axes=True, nozzle_temp=True, direct_upload=True,
            file_browser=True, file_delete=True, file_download=True,
            recordings=True, recording_delete=True,      # Moonraker `timelapse` root, from the shared base
            skip_objects=self._exclude_supported(),       # Klipper `exclude_object`, from the shared base (BIZ-396)
        )

    @property
    def camera_mjpeg_url(self) -> str | None:
        # Verified on a U1: /webcam/stream is a 404; the MJPEG endpoint is /webcam/stream.mjpg (Moonraker's webcam
        # entry only advertises webrtc + /webcam/snapshot.jpg).
        return f"http://{self._ip}/webcam/stream.mjpg"

    def set_fan_speeds(self, model_pct: int, aux_pct: int, box_pct: int) -> bool:
        return False        # unverified on the U1 firmware
