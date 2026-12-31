"""Responses of `/api/v1/fleet`."""
from __future__ import annotations

from typing import Literal

from pydantic import JsonValue

from .common import ApiModel, JsonObject, Number, OpenModel
from .literals import Severity
from ...ids import JobId, PrinterId


class FleetPrinterOut(OpenModel):
    """One printer's stored settings merged with its live telemetry. Serve with `response_model_exclude_unset=True`: an offline
    printer's live block has fewer keys than a connected one's, and a key it does not report must stay absent (not become `null`).
    A plugin may report keys beyond the ones named here; they pass through."""
    id: PrinterId
    name: str
    printer_type: str
    enabled: bool
    queue_on: bool
    queue_paused_reason: str | None
    holds: list[str] = []          # BIZ-413/414: reasons it claims no queue work although its queue is on
    hold_kind: Literal["external", "alarm", "halt", "offline"] | None = None   # BIZ-414: Themis' own hold (resume-hold ends it)
    configured: bool
    config_error: str | None
    awaiting_plate_clear: bool
    no_snapshots_while_idle: bool
    schedule_id: int | None        # BIZ-403: the availability schedule switching its queue on/off (None = always available)
    schedule_paused: bool          # a person switched the queue off: schedule events are ignored until resumed
    loaded_filaments: list[JsonValue]
    topology: JsonObject | None
    topology_revision: int
    topology_error: str | None
    plugin_id: str | None
    dormant: bool
    dormant_reason: str | None
    # live telemetry. Every key is optional: a printer with no live status yet (just added, still connecting) reports only
    # `connected` and `capabilities`, an offline one a few more, and an absent key must stay absent (exclude_unset), never 500.
    connected: bool | None = None
    state: str | None = None    # normally a `PrinterState` value, but a plugin's own string must not turn the fleet into a 500
    progress: Number | None = None
    remaining_time: Number | None = None
    layer_num: Number | None = None
    total_layers: Number | None = None
    temperatures: JsonObject | None = None
    capabilities: dict[str, bool] | None = None
    current_print: str | None = None
    fan_model: Number | None = None
    fan_aux: Number | None = None
    fan_box: Number | None = None
    speed_factor: Number | None = None
    klippy_state: str | None = None
    status_reason: str | None = None   # why it is paused or in error, in the printer's words
    cover_url: str | None = None
    active_tool: int | None = None    # 0-based active tool of a multi-tool printer, when the plugin reports it
    idle: bool | None = None    # connected and the client's own is_idle (plate-cleared refuses a connected printer that is not idle)
    # fleet-level decoration
    alarm_count: int
    alarm_severity: Severity | None
    waived_parts: int
    waiver_flag: bool
    waiver_stopped: bool


class AnalyticsRange(ApiModel):
    start: str
    end: str
    days: int


class AnalyticsTotals(ApiModel):
    completed: int
    failed: int
    cancelled: int
    success_rate: float | None
    print_seconds: Number
    filament_grams: float
    filament_cost: float | None


class AnalyticsPrinter(AnalyticsTotals):
    printer_id: PrinterId
    name: str
    utilization_pct: float


class AnalyticsMaterial(ApiModel):
    material: str
    grams: float
    jobs: int


class FleetAnalyticsOut(ApiModel):
    range: AnalyticsRange
    totals: AnalyticsTotals
    printers: list[AnalyticsPrinter]
    materials: list[AnalyticsMaterial]


class ForecastBlockOut(ApiModel):
    start: str
    end: str
    reason: str


class ForecastItemOut(ApiModel):
    job_id: JobId | None           # null: a print with no Themis job (started outside Themis)
    name: str
    status: str
    start: str
    end: str
    estimated: bool                # no print-time estimate: a placeholder length
    draggable: bool                # false while the job holds its printer (slicing, uploading, printing, paused)
    planned: bool                  # placed here because it is planned for this printer


class ForecastLaneOut(ApiModel):
    printer_id: PrinterId
    name: str
    online: bool
    unavailable: list[ForecastBlockOut]
    items: list[ForecastItemOut]


class ForecastUnplacedOut(ApiModel):
    job_id: JobId
    name: str
    reason: str


class FleetForecastOut(ApiModel):
    generated_at: str
    horizon_end: str
    lanes: list[ForecastLaneOut]
    unplaced: list[ForecastUnplacedOut]
