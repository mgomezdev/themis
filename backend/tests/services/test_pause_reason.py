"""Why a printer paused, in its own words: the U1's raised exceptions become alarms, and a paused or failed printer's state
carries the worst one as `status_reason`."""
import json

import pytest

from app.plugins.snapmaker.alarms import exception_alarms
from app.services.abstract_printer_client import Alarm
from app.services.alarms import status_reason
from app.services.printer_manager import PrinterManager
from tests.virtual_printers import fake_moonraker as fake


@pytest.fixture
def u1(monkeypatch):
    server = fake.VirtualMoonraker(objects=fake.u1_objects())
    fake.install(monkeypatch, server)
    client = fake.connect(server, fake.make_client())
    server.start_print("plate_1.gcode")
    return server, client


def _reason(client) -> str | None:
    manager = PrinterManager()
    manager._clients[1] = client
    return manager.get_normalized_state(1)["status_reason"]


def test_a_tangle_pause_says_which_tool_and_why(u1):
    server, client = u1
    server.tangle(0)
    assert _reason(client) == "T0: Detect filament tangled!"
    assert [(a.code, a.severity) for a in client.get_alarms()] == [("U1_523_0_38", "warning")]


def test_the_reason_lasts_while_paused_and_goes_when_the_print_resumes(u1):
    server, client = u1
    server.tangle(1)
    server.update(heater_bed={"temperature": 55.0})            # later status frames keep it
    assert _reason(client) == "T1: Detect filament tangled!"
    server.print_state = "printing"
    assert _reason(client) is None and client.get_alarms() == []


def test_the_reason_goes_when_the_paused_print_is_cancelled(u1):
    server, client = u1
    server.tangle(0)
    server.print_state = "cancelled"
    assert client.get_alarms() == []


def test_a_fault_raised_just_before_the_pause_survives_a_printing_frame(u1):
    server, client = u1
    server.notify("notify_exception_notification", [{"id": 523, "index": 0, "code": 38, "level": 2, "message": "tangle"}])
    server.update(heater_bed={"temperature": 55.0})
    server.print_state = "paused"
    assert _reason(client) == "T0: Tangle"


def _raise(server, code: int, message: str, level: int = 2, tool: int = 0) -> None:
    server.notify("notify_exception_notification", [{"id": 523, "index": tool, "code": code, "level": level, "message": message}])


def test_the_newest_of_equal_faults_is_the_reason(u1):
    server, client = u1
    server.update(exception_manager={"exceptions": [{"id": 523, "index": 0, "code": 1, "level": 2, "message": "old standing"}]})
    _raise(server, 2, "earlier")
    server.tangle(1)
    assert _reason(client) == "T1: Detect filament tangled!"
    _raise(server, 3, "raised while paused")
    assert _reason(client) == "T0: Raised while paused"


def test_a_second_pause_after_a_resume_keeps_its_own_fault(u1):
    server, client = u1
    server.tangle(0)
    server.print_state = "printing"
    _raise(server, 7, "second")
    server.update(heater_bed={"temperature": 55.0})
    server.print_state = "paused"
    assert _reason(client) == "T0: Second"


@pytest.mark.parametrize("ended", ["error", "cancelled"])
def test_a_stop_level_fault_outlives_the_print_it_stopped(u1, ended):
    server, client = u1
    _raise(server, 9, "pause only")
    _raise(server, 10, "heater broke", level=3)
    server.print_state = ended
    assert _reason(client) == "T0: Heater broke"
    assert [a.message for a in client.get_alarms() if a.source == "snapmaker"] == ["T0: Heater broke"]
    server.print_state = "printing"              # the next print starts clean
    assert [a for a in client.get_alarms() if a.source == "snapmaker"] == []


def test_the_reason_is_null_when_alarms_cannot_be_read(u1, monkeypatch):
    server, client = u1
    server.tangle(0)
    monkeypatch.setattr(client, "get_alarms", lambda: 1 / 0)
    assert _reason(client) is None


def test_information_level_and_idle_faults_are_ignored(u1):
    server, client = u1
    server.notify("notify_exception_notification", [{"id": 523, "index": 0, "code": 1, "level": 1, "message": "note"}])
    assert client.get_alarms() == []
    server.print_state = "complete"
    server.notify("notify_exception_notification", [{"id": 523, "index": 0, "code": 38, "level": 2, "message": "late"}])
    assert client.get_alarms() == []


def test_standing_exceptions_come_from_the_status_object(u1):
    server, client = u1
    server.update(exception_manager={"exceptions": [{"id": 522, "index": 0, "code": 2, "level": 3, "message": "motion fault"}]})
    assert [(a.severity, a.message) for a in client.get_alarms()] == [("error", "Motion fault")]
    server.update(exception_manager={"exceptions": []})
    assert client.get_alarms() == []


def test_a_new_reason_reaches_the_state_change_view(u1):
    server, client = u1
    before = client._published_view()
    server.notify("notify_exception_notification", [{"id": 523, "index": 0, "code": 38, "level": 2, "message": "tangle"}])
    assert client._published_view() != before
    assert "T0: Tangle" in json.loads(client._published_view())[4][0]["message"]


def test_odd_fault_entries_are_skipped():
    assert exception_alarms([{}, {"id": "x", "index": 0, "code": 1}, {"id": 1, "index": 0, "code": 2, "level": None}]) == []


def test_status_reason_floor_and_worst():
    info, warn, err = (Alarm(code=s, severity=s, message=s) for s in ("info", "warning", "error"))
    assert status_reason("PAUSE", [info]) is None
    assert status_reason("PAUSE", [warn, err]) == "error"
    assert status_reason("FAILED", [warn]) is None        # a cancelled print with a leftover warning has no error reason
    assert status_reason("FAILED", [err]) == "error"
    assert status_reason("RUNNING", [err]) is None
