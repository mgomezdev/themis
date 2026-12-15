"""Klipper `exclude_object` assumptions behind skip objects (BIZ-396), read-only.

The Moonraker client offers skip objects only when the printer reports an `exclude_object` object, reads its `objects[].name` and
`excluded_objects`, and matches the slice's labels to those names case-insensitively because Klipper upper-cases them when the
G-code's `EXCLUDE_OBJECT_DEFINE` runs. Sending `EXCLUDE_OBJECT` needs a sacrificial print, so it is a manual check (README)."""
import httpx
import pytest

from app.plugins.snapmaker.client import SnapmakerExtendedClient


@pytest.fixture
def client(moonraker_cfg) -> SnapmakerExtendedClient:
    from urllib.parse import urlparse
    u = urlparse(moonraker_cfg["url"])
    return SnapmakerExtendedClient(ip_address=u.hostname, port=u.port or 7125, api_key=moonraker_cfg["api_key"])


def _exclude_object(client) -> dict:
    r = httpx.get(f"{client._http_base}/printer/objects/query", params={"exclude_object": ""}, headers=client._headers(), timeout=15)
    r.raise_for_status()
    status = r.json()["result"]["status"]
    if "exclude_object" not in status:
        pytest.skip("[exclude_object] is not configured on this printer: skip objects stays off, as the client assumes")
    return status["exclude_object"]


def test_exclude_object_reports_objects_and_excluded_names(client):
    eo = _exclude_object(client)
    print("exclude_object:", eo)
    assert isinstance(eo["objects"], list) and isinstance(eo["excluded_objects"], list)
    for o in eo["objects"]:                       # filled while a print that defines objects runs; empty when idle
        assert isinstance(o["name"], str) and o["name"]


def test_object_names_are_upper_case_single_tokens(client):
    """The client sends `EXCLUDE_OBJECT NAME=<name>` with the printer's own name: one G-code token, as Klipper stored it."""
    eo = _exclude_object(client)
    for name in [o["name"] for o in eo["objects"]] + list(eo["excluded_objects"]):
        assert name == name.upper(), name
        assert not any(c.isspace() for c in name) and ";" not in name, name


def test_the_client_reads_the_same_names(client):
    from app.plugins._protocols.moonraker.client import _apply_exclude_object
    eo = _exclude_object(client)
    state = client._new_state()
    _apply_exclude_object(state, eo)
    assert state.exclude_objects == [o["name"] for o in eo["objects"]]
    assert state.excluded_objects == list(eo["excluded_objects"])
