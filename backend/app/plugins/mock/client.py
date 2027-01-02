"""Mock printer driver for E2E and integration testing.

Always reports as connected; accepts file uploads and print commands without
touching any real network. Exposes printer_type="mock" so test suites can
register a printer that the queue will immediately treat as eligible.

Usage — register via the Themis API:
    POST /api/v1/printers
    {"name": "Mock Printer", "printer_type": "mock", "connection_config": {}}
"""
from __future__ import annotations
from typing import TYPE_CHECKING, Any

from .._protocols.gcode_controls import GcodeControls

from ...services.abstract_printer_client import (
    AbstractPrinterClient, PrintObjectState, PrinterCapabilities, PrinterRecording, RecordingStream, RecordingUnavailable, StartPrintOptions,
)
from .._protocols.http_media import stream_bytes
import asyncio
from pathlib import Path

_RECORDINGS_DIR = Path(__file__).parent / "recordings"
# Demo timelapses (rendered once, shipped with the plugin): (id, print name, ISO time, print seconds, status)
_DEMO_RECORDINGS = (
    ("benchy_hull", "benchy_hull.gcode", "2026-12-13T21:42:00+00:00", 5280, "ready"),
    ("gear_set", "gear_set_v3.gcode", "2026-12-12T16:05:00+00:00", 9840, "ready"),
    ("vase_spiral", "vase_spiral.gcode", "2026-12-11T08:30:00+00:00", 3720, "ready"),
    ("night_run", "bracket_x4.gcode", "2026-12-14T00:10:00+00:00", 2400, "processing"),
)

if TYPE_CHECKING:
    from ..printer_topology import PrinterTopology


class MockPrinterClient(GcodeControls, AbstractPrinterClient):
    print_artifact_kind = "gcode"
    raw_gcode_supported = True
    printer_type = "mock"

    def __init__(self, **_ignored: object) -> None:
        self._printing = False
        self._skipped: set[str] = set()                 # labels skipped on the current print (BIZ-396)
        self._recordings = {r[0]: r for r in _DEMO_RECORDINGS}       # per printer, so a delete affects only this one

    def refresh_topology(self, configuration: dict[str, Any]) -> PrinterTopology:
        from ..printer_topology import PrinterTopology
        declared: dict[str, Any] = configuration.get('topology') or {
            'tools': [{'id': 'T0', 'nozzle_mm': .4}],
            'positions': [{'id': 'S0', 'filament': {'type': 'PLA'}}], 'swapping': False}
        fitted = configuration.get('fitted_nozzle_mm')
        sizes = configuration.get('nozzle_sizes_mm') or ([fitted] * len(declared['tools']) if fitted else None)
        if sizes is not None:
            if len(sizes) != len(declared['tools']):
                raise ValueError('Provide one size per virtual tool')
            declared = {**declared, 'tools': [{**tool, 'nozzle_mm': sizes[i]} for i, tool in enumerate(declared['tools'])]}
        if 'positions' in configuration:
            declared = {**declared, 'positions': configuration['positions'], 'swapping': len(configuration['positions']) > 1}
        return PrinterTopology.model_validate(declared)

    # --- Connection lifecycle ---

    @property
    def connected(self) -> bool:
        return True

    def connect(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        pass

    def disconnect(self, timeout: int = 0) -> None:
        self._printing = False

    # --- State ---

    @property
    def is_idle(self) -> bool:
        return not self._printing

    @property
    def is_printing(self) -> bool:
        return self._printing

    # --- Print control ---

    def start_print(self, file_name: str, options: StartPrintOptions | None = None) -> bool:
        self._printing = True
        self._skipped = set()
        return True

    def stop_print(self) -> bool:
        self._printing = False
        return True

    def pause_print(self) -> bool:
        return True

    def resume_print(self) -> bool:
        return True

    # --- Command interface ---

    def send_gcode(self, gcode: str) -> bool:
        return True

    def request_status_update(self) -> None:
        pass

    # --- Capabilities ---

    def get_capabilities(self) -> PrinterCapabilities:
        return PrinterCapabilities(
            file_upload=True,
            pause_resume=True,
            gcode=True,
            axis_jog=True, home_axes=True, nozzle_temp=True, chamber_temp=True, direct_upload=True,
            recordings=True, recording_delete=True,
            skip_objects=True,
        )

    # --- Skip objects (BIZ-396): every label of the print is known; skipped ones stay skipped until the next start ---

    def print_object_states(self, labels: list[str]) -> dict[str, PrintObjectState] | None:
        if not self._printing:
            return None
        return {label: ("skipped" if label in self._skipped else "printing") for label in labels}

    def skip_objects(self, labels: list[str]) -> bool:
        if not self._printing or not labels:
            return False
        self._skipped.update(labels)
        return True

    # --- Recordings: demo timelapses from the plugin's own folder (byte ranges honoured like an HTTP server) ---

    def list_recordings(self) -> list[PrinterRecording]:
        out: list[PrinterRecording] = []
        for rid, print_name, when, seconds, status in self._recordings.values():
            video = _RECORDINGS_DIR / f"{rid}.mp4"
            out.append(PrinterRecording(id=rid, name=f"{rid}.mp4", size=video.stat().st_size if video.exists() else None,
                                        created_at=when, status=status, has_thumbnail=(_RECORDINGS_DIR / f"{rid}.jpg").exists(),
                                        print_name=print_name, print_seconds=seconds))
        return sorted(out, key=lambda r: r.created_at or "", reverse=True)

    def _demo(self, recording_id: str, ext: str) -> Path | None:
        rec = self._recordings.get(recording_id)
        if rec is None:
            return None
        if rec[4] != "ready" and ext == "mp4":
            raise RecordingUnavailable("This timelapse is still being generated")
        path = _RECORDINGS_DIR / f"{recording_id}.{ext}"
        return path if path.exists() else None

    def open_recording(self, recording_id: str, byte_range: str | None = None) -> RecordingStream | None:
        path = self._demo(recording_id, "mp4")
        return stream_bytes(path.read_bytes(), byte_range, content_type="video/mp4", filename=path.name) if path else None

    def open_recording_thumbnail(self, recording_id: str) -> RecordingStream | None:
        path = self._demo(recording_id, "jpg")
        return stream_bytes(path.read_bytes(), content_type="image/jpeg", filename=path.name) if path else None

    def delete_recording(self, recording_id: str) -> bool:
        return self._recordings.pop(recording_id, None) is not None

    @property
    def file_upload_supported(self) -> bool:
        return True

    def upload_file(self, data: bytes, filename: str) -> bool:
        return True

    def set_chamber_temp(self, celsius: int) -> bool:
        return True
