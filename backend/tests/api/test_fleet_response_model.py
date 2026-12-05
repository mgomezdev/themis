"""The fleet response model must pass through a printer that reports no live status yet (CI e2e regression: a freshly added
printer has no `state`/`progress`/... keys, and requiring them turned GET /fleet into a 500)."""
from app.api.schemas.fleet import FleetPrinterOut

_NO_LIVE_STATUS = {
    "id": 1, "name": "P", "printer_type": "mock", "enabled": True, "queue_on": False, "queue_paused_reason": None,
    "configured": True, "config_error": None, "awaiting_plate_clear": False, "no_snapshots_while_idle": False,
    "schedule_id": None, "schedule_paused": False, "loaded_filaments": [], "topology": None, "topology_revision": 1,
    "topology_error": None, "plugin_id": "mock", "dormant": False, "dormant_reason": None, "connected": True,
    "capabilities": {"gcode": True}, "alarm_count": 0, "alarm_severity": None, "waived_parts": 0, "waiver_flag": False,
    "waiver_stopped": False,
}


def test_printer_without_live_status_round_trips_unchanged():
    out = FleetPrinterOut.model_validate(_NO_LIVE_STATUS).model_dump(mode="json", exclude_unset=True)
    assert out == _NO_LIVE_STATUS          # absent live keys stay absent; nothing is added as null
