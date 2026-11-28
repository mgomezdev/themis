"""app/enums.py pins the stored values: a member must equal the literal already in the database and on the wire."""
import json
import re
from pathlib import Path

import pytest

from app.enums import EstimateStatus, JobStatus, PrinterState

APP = Path(__file__).resolve().parent.parent / "app"

# Today's stored literals. Changing one needs a data migration, not an edit here.
EXPECTED = {
    JobStatus: {"queued", "blocked", "slicing", "sliced", "uploading", "printing", "paused", "complete", "failed", "cancelled"},
    EstimateStatus: {"pending", "done", "failed"},
    PrinterState: {"IDLE", "RUNNING", "PAUSE", "FINISH", "FAILED", "unknown"},
}


@pytest.mark.parametrize("enum", EXPECTED)
def test_member_values_are_todays_literals(enum):
    assert {m.value for m in enum} == EXPECTED[enum]
    for m in enum:
        assert m == m.value and isinstance(m, str)
        assert json.dumps(m) == json.dumps(m.value)       # the wire form is the bare string


def _sources():
    return [(p, p.read_text(encoding="utf-8")) for p in APP.rglob("*.py") if "migrations" not in p.parts and p.name != "enums.py"]


@pytest.mark.parametrize("enum", [JobStatus, EstimateStatus])
def test_code_uses_exactly_the_members_the_enum_declares(enum):
    used = set()
    for _, text in _sources():
        used |= set(re.findall(rf"\b{enum.__name__}\.([A-Z_]+)\b", text))
    assert used <= {m.name for m in enum}                  # nothing references a member that doesn't exist
    # every member is written or compared somewhere (estimate "done"/"failed" are written by raw SQL in queue/estimates.py)
    raw_sql_only = {"DONE", "FAILED"} if enum is EstimateStatus else set()
    assert {m.name for m in enum} - raw_sql_only <= used


def test_raw_sql_estimate_literals_are_declared_members():
    text = (APP / "services/queue/estimates.py").read_text(encoding="utf-8")
    written = set(re.findall(r"estimate_status='(\w+)'", text))
    assert written == {m.value for m in EstimateStatus}


def test_no_raw_job_status_literals_remain():
    pat = re.compile(r"\b(?:Job|job|j)\.status\s*(?:==|!=|=(?!=))\s*[\"']|\bJob\.status\.(?:in_|not_in)\(\s*[\[\(][\"']")
    offenders = [f"{p.relative_to(APP)}:{n}" for p, t in _sources() for n, line in enumerate(t.splitlines(), 1) if pat.search(line)]
    assert offenders == []
