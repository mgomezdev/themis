"""Happy Hare MMU `mmu` object assumptions behind reported per-tool filament on generic Klipper printers (BIZ-277), read-only.

The generic Moonraker client reads `ttg_map` (tool -> gate, -1 unknown / -2 bypass) and, per gate, `gate_status` (0 = empty),
`gate_material`, `gate_vendor`, `gate_color` (hex without `#`, a color name, or blank) and `gate_filament_name`, as parallel lists.
A printer without Happy Hare is skipped: the client then uses the user's declared slots."""
import httpx
import pytest

from app.plugins._protocols.moonraker.mmu import FILAMENT_FIELDS, positions_from_mmu
from app.plugins.moonraker.client import MoonrakerClient


@pytest.fixture
def client(moonraker_cfg) -> MoonrakerClient:
    from urllib.parse import urlparse
    u = urlparse(moonraker_cfg["url"])
    return MoonrakerClient(ip_address=u.hostname, port=u.port or 7125, api_key=moonraker_cfg["api_key"])


def _mmu(client) -> dict:
    r = httpx.get(f"{client._http_base}/printer/objects/query", params={"mmu": ""}, headers=client._headers(), timeout=15)
    r.raise_for_status()
    status = r.json()["result"]["status"]
    if "mmu" not in status:
        pytest.skip("No Happy Hare `mmu` object on this printer: the client uses declared slots, as it assumes")
    return status["mmu"]


def test_mmu_reports_the_filament_fields_as_lists(client):
    mmu = _mmu(client)
    print("mmu:", {k: mmu.get(k) for k in FILAMENT_FIELDS})
    for key in FILAMENT_FIELDS:
        assert isinstance(mmu.get(key), list), key


def test_gate_lists_cover_every_gate_and_the_ttg_map_points_into_them(client):
    mmu = _mmu(client)
    gates = len(mmu["gate_status"])
    for key in FILAMENT_FIELDS[1:]:
        assert len(mmu[key]) == gates, key
    assert all(isinstance(g, int) and (g in (-1, -2) or 0 <= g < gates) for g in mmu["ttg_map"])
    assert all(s in (-1, 0, 1, 2) for s in mmu["gate_status"])


def test_gate_colors_are_hex_without_hash_or_names(client):
    import re
    for color in _mmu(client)["gate_color"]:
        assert isinstance(color, str) and not color.startswith("#"), color
        assert color == "" or re.fullmatch(r"[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", color) or color.isalpha(), color


def test_the_client_reads_one_position_per_tool(client):
    mmu = _mmu(client)
    positions = positions_from_mmu(mmu)
    assert [p["id"] for p in positions] == [f"T{i}" for i in range(len(mmu["ttg_map"]))]
    assert all(p["reported"] for p in positions)
