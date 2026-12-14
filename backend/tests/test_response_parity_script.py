"""The response-parity tool (scripts/response_parity.py) and its recorder (tests/response_recorder.py): a parity check that can't fail is
no check, so each kind of drift it exists to catch is fed to it here."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from tests.response_recorder import normalise, recording_hooks, route_template

_SPEC = importlib.util.spec_from_file_location("response_parity", Path(__file__).parent.parent / "scripts" / "response_parity.py")
assert _SPEC and _SPEC.loader
parity = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(parity)


def _row(body, *, test="t::a", method="GET", route="/api/v1/printers/{printer_id}", url="/api/v1/printers/1", status=200):
    return {"test": test, "method": method, "route": route, "url": url, "status": status, "body": body}


def _write(directory: Path, rows, worker="gw0"):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{worker}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _run(tmp_path, before, after, *extra) -> int:
    _write(tmp_path / "b", before)
    _write(tmp_path / "a", after)
    return parity.main([str(tmp_path / "b"), str(tmp_path / "a"), *extra])


def test_identical_recordings_pass(tmp_path, capsys):
    rows = [_row({"id": 1, "name": "x"})]
    assert _run(tmp_path, rows, rows) == 0
    assert "parity: 1 responses compared, 0 differences, 0 out of scope" in capsys.readouterr().out


@pytest.mark.parametrize("before, after", [
    pytest.param({"id": 1, "name": "x"}, {"id": 1}, id="dropped-key"),
    pytest.param({"id": 1}, {"id": 1, "extra": None}, id="added-key"),
    pytest.param({"id": 1, "n": None}, {"id": 1}, id="null-became-absent"),
    pytest.param({"id": 1, "n": 1}, {"id": 1, "n": 1.0}, id="int-became-float"),
    pytest.param({"id": 1, "f": False}, {"id": 1, "f": 0}, id="bool-became-int"),
    pytest.param({"at": "<datetime Z>"}, {"at": "<datetime +00:00>"}, id="datetime-format"),
])
def test_any_body_drift_fails(tmp_path, before, after):
    assert _run(tmp_path, [_row(before)], [_row(after)]) == 1


def test_status_change_missing_and_extra_responses_fail(tmp_path):
    assert _run(tmp_path, [_row({"a": 1})], [_row({"a": 1}, status=500)]) == 1
    assert _run(tmp_path, [_row({"a": 1})], []) == 1
    assert _run(tmp_path, [], [_row({"a": 1})]) == 1


def test_key_order_is_not_a_difference(tmp_path):
    assert _run(tmp_path, [_row({"a": 1, "b": 2})], [_row({"b": 2, "a": 1})]) == 0


def test_repeated_calls_in_one_test_compare_in_order(tmp_path):
    assert _run(tmp_path, [_row({"n": 1}), _row({"n": 2})], [_row({"n": 1}), _row({"n": 3})]) == 1


def test_routes_glob_limits_the_comparison(tmp_path, capsys):
    printers = lambda body: _row(body)                                                                      # noqa: E731
    jobs = lambda body: _row(body, route="/api/v1/jobs/{job_id}", url="/api/v1/jobs/1")                     # noqa: E731
    before, after = [printers({"a": 1}), jobs({"a": 1})], [printers({"a": 1}), jobs({"a": 2})]
    assert _run(tmp_path, before, after, "--routes", "GET /api/v1/printers*") == 0
    assert "1 responses compared, 0 differences, 1 out of scope" in capsys.readouterr().out
    assert _run(tmp_path, before, after, "--routes", "GET /api/v1/jobs*") == 1


def test_also_before_absorbs_a_timing_flake_but_not_a_real_change(tmp_path):
    _write(tmp_path / "b", [_row({"connected": False})])
    _write(tmp_path / "b2", [_row({"connected": True})])
    flaky_after, changed_after = [_row({"connected": True})], [_row({"connected": "yes"})]
    _write(tmp_path / "a", flaky_after)
    assert parity.main([str(tmp_path / "b"), str(tmp_path / "a")]) == 1
    assert parity.main([str(tmp_path / "b"), str(tmp_path / "a"), "--also-before", str(tmp_path / "b2")]) == 0
    _write(tmp_path / "a", changed_after)
    assert parity.main([str(tmp_path / "b"), str(tmp_path / "a"), "--also-before", str(tmp_path / "b2")]) == 1


def test_nothing_compared_is_a_failure(tmp_path):
    """A glob that matches nothing (a typo) must not look like a pass."""
    assert _run(tmp_path, [_row({"a": 1})], [_row({"a": 1})], "--routes", "GET /nope*") == 1


def test_recordings_from_every_worker_are_read(tmp_path):
    for worker, test in (("gw0", "t::1"), ("gw1", "t::2")):
        _write(tmp_path, [_row({"a": 1}, test=test)], worker)
    assert len(parity.load(tmp_path)) == 2


def test_normalise_masks_volatile_values_but_keeps_their_shape():
    body = {"created_at": "2026-01-02T03:04:05.123456+00:00", "naive": "2026-01-02T03:04:05", "z": "2026-01-02T03:04:05Z",
            "ip": "198.51.2.7", "token": "abc", "id": "6d47da16-c599-4266-a2fb-a98f5a0c23d2", "hex": "3a950cf5e87645e4bfb90312bbd0811e",
            "key": "thm_rVZZ2cuLe2VdOhEy4D-1xnzeOtl", "n": [{"x": "2026-01-02T03:04:05Z"}], "plain": "hello", "num": 1.0}
    assert normalise(body) == {"created_at": "<datetime +00:00>", "naive": "<datetime naive>", "z": "<datetime Z>",
                               "ip": "<ip>", "token": "<masked>", "id": "<uuid>", "hex": "<uuid>", "key": "<api-key>", "n": [{"x": "<datetime Z>"}], "plain": "hello", "num": 1.0}


def test_recorder_is_off_without_the_env_var(monkeypatch):
    monkeypatch.delenv("THEMIS_RECORD_RESPONSES", raising=False)
    assert recording_hooks(object(), "t") == {}


def test_route_template_resolves_the_matched_path():
    from app.main import app
    assert route_template(app, "GET", "/api/v1/printers/12") == "/api/v1/printers/{printer_id}"
    assert route_template(app, "GET", "/no/such/path") == "/no/such/path"


async def test_recorder_writes_one_row_per_response(tmp_path, monkeypatch, session_factory):
    from httpx import ASGITransport, AsyncClient
    from app.main import app
    monkeypatch.setenv("THEMIS_RECORD_RESPONSES", str(tmp_path / "rec"))
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gwX")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                           event_hooks=recording_hooks(app, "t::rec")) as c:
        await c.get("/api/v1/printers/1")          # unauthenticated: a recorded 401 is enough to prove the hook
    rows = [json.loads(line) for line in (tmp_path / "rec" / "gwX.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["test"] == "t::rec" and rows[0]["method"] == "GET" and rows[0]["route"] == "/api/v1/printers/{printer_id}"
    assert rows[0]["status"] == 401
