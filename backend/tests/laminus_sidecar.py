"""An in-process fake Laminus sidecar behind an httpx mock transport (fixture `sidecar`), shared by the slicing-provider tests."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest


URL = "http://laminus.test"


_RAW_CATALOG = {
    "machine": [{"name": "Printer A", "uuid": "m-1"}],
    "process": [{"name": "0.20mm Standard", "uuid": "p-1", "compatible_printers": ["Printer A"]}],
    "filament": [{"name": "PLA @A", "uuid": "f-1", "compatible_printers": ["Printer A"]},
                 {"name": "PETG @A", "uuid": "f-2", "compatible_printers": ["Printer B"]}],
}


@pytest.fixture
def sidecar():
    """Patch every httpx.Client the adapter's sidecar client builds onto a fake Laminus.
    `sc.handler` overrides; `sc.requests` records; `sc.client_kwargs` records constructor kwargs."""
    sc = SimpleNamespace(handler=None, requests=[], client_kwargs=[], status="completed", gcode=b"G1 X0\n")
    real_client = httpx.Client

    def default(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok", "orcaslicer_version": "2.3.2"})
        if path == "/api/v1/profiles":
            data = [{**e, "type": kind} for kind, es in _RAW_CATALOG.items() for e in es]
            return httpx.Response(200, json={"data": data, "page": {"limit": 200, "next_cursor": None}})
        if path == "/api/v1/profiles/merged-config":
            body = json.loads(request.content)
            return httpx.Response(200, json={"machine_uuid": body["machine_uuid"], "layer_height": "0.2"})
        if path == "/api/v1/jobs":
            return httpx.Response(202, json={"id": "job-1", "status": "pending"})
        if path == "/api/v1/slice/prepared":
            return httpx.Response(200, json={"job_id": "job-1"})
        if path == "/api/v1/jobs/job-1":
            if sc.status == "failed":
                return httpx.Response(200, json={"status": "failed", "error": "bad geometry"})
            return httpx.Response(200, json={"status": "completed", "artifact": {"name": "out.gcode", "available": True}})
        if path == "/api/v1/jobs/job-1/artifact":
            return httpx.Response(200, content=sc.gcode)
        if path == "/api/v1/pack":
            return httpx.Response(200, content=b"PACKED")
        if path == "/api/v1/pack/mixed":
            return httpx.Response(200, content=b"MIXED")
        if path == "/api/v1/projects/inspect":
            return httpx.Response(200, json={"objects": [{"id": 3, "name": "Gear", "instances": 2}, {"id": 8, "name": "Axle"}]})
        return httpx.Response(404)

    def record(request):
        sc.requests.append(request)

    def factory(*args, **kwargs):
        sc.client_kwargs.append(dict(kwargs))
        kwargs.pop("transport", None)
        transport = httpx.MockTransport(sc.handler or default)
        hooks = {"request": [record]}
        return real_client(*args, transport=transport, event_hooks=hooks, **kwargs)

    with patch("app.services.providers.laminus.sidecar_client.httpx.Client", factory):
        yield sc


def _orca_catalog():
    """A catalog shaped like Laminus' over a real OrcaSlicer tree: vendor bundles under rel_path, universal presets with []."""
    from app.services.providers.laminus.adapter import catalog_from_legacy

    def f(name, rel, compat, source="system", **kw):
        return {"name": name, "uuid": rel, "rel_path": rel, "source": source, "compatible_printers": compat, **kw}
    return catalog_from_legacy({
        "machine": [f("Elegoo Centauri Carbon 0.4 nozzle", "Elegoo/machine/ECC/cc.json", [])],
        "process": [],
        "filament": [
            f("Elegoo PLA @ECC", "Elegoo/filament/ECC/pla.json", ["Elegoo Centauri Carbon 0.4 nozzle"]),
            f("Bambu PLA @X1C", "BBL/filament/pla.json", ["Bambu Lab X1 Carbon 0.4 nozzle"]),
            f("Generic PLA @System", "OrcaFilamentLibrary/filament/pla.json", []),          # Orca's universal library
            f("Elegoo Generic PETG", "Elegoo/filament/petg.json", []),                    # universal within its own bundle
            f("Creality Generic PLA", "Creality/filament/pla.json", []),                  # another vendor's universal
            f("My PLA", "default/filament/my.json", [], source="user"),                   # a user preset
            f("My PLA", "other/filament/my.json", [], source="user"),                     # same name twice: offered once
            f("fdm_filament_pla", "OrcaFilamentLibrary/filament/base.json", [], instantiation="false"),   # abstract base
        ]})
