"""A Moonraker file_manager, at the `httpx.get/delete/post` surface the Snapmaker client uses. Endpoints and
response shapes follow the Moonraker web API docs (root `gcodes`, `/server/files/directory?extended=true`,
`/server/files/gcodes/<path>`, `/printer/print/start`)."""
from __future__ import annotations

import urllib.parse

import httpx

from . import http_range


class VirtualMoonraker:
    def __init__(self, files: dict[str, dict] | None = None, api_key: str | None = None) -> None:
        # path (relative to gcodes) -> {"data": bytes, "modified": float, "meta": {estimated_time, ...}}
        self.files = files or {}
        self.objects: dict = {}
        self.api_key = api_key
        self.started: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.print_state = "standby"          # Klipper print_stats.state, driven by start/pause/resume/cancel
        self.gcode_scripts: list[str] = []
        # Klipper `exclude_object` ([exclude_object] configured): object names as Klipper holds them — upper-cased when the
        # G-code's EXCLUDE_OBJECT_DEFINE ran — and the ones excluded so far. None = the section is not configured.
        self.exclude_objects: list[str] | None = None
        self.excluded_objects: list[str] = []
        self.fail_paths: dict[str, int] = {}  # path -> HTTP status to answer with (error injection)
        # The `timelapse` root moonraker-timelapse registers: path -> {"data": bytes, "modified": float}. None = no such root.
        self.timelapse: dict[str, dict] | None = None

    def _resp(self, req: httpx.Request, status: int, body) -> httpx.Response:
        return httpx.Response(status, json=body, request=req) if isinstance(body, (dict, list)) \
            else httpx.Response(status, content=body, request=req)

    def handle(self, method: str, url: str, params: dict | None = None, headers: dict | None = None,
               files: dict | None = None, **_) -> httpx.Response:
        req = httpx.Request(method, url, params=params)
        parsed = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(parsed.path)
        self.requests.append((method, path))
        if path in self.fail_paths:
            return self._resp(req, self.fail_paths[path], {"error": {"code": self.fail_paths[path], "message": "injected failure"}})
        if self.api_key and (headers or {}).get("X-Api-Key") != self.api_key:
            return self._resp(req, 401, {"error": {"code": 401, "message": "Unauthorized"}})

        if method == "GET" and path == "/printer/objects/query" and self.objects:
            keys = params or self.objects
            return self._resp(req, 200, {'result': {'status': {key: self.objects[key] for key in keys if key in self.objects}, 'eventtime': 1.0}})
        if method == "GET" and path == "/server/files/directory":
            root = (params or {}).get("path", "gcodes")
            if root != "gcodes" and not root.startswith("gcodes/"):
                return self._resp(req, 404, {"error": {"code": 404, "message": "Root not found"}})
            rel = root[len("gcodes"):].strip("/")
            prefix = f"{rel}/" if rel else ""
            dirs, files = {}, []
            for p, f in sorted(self.files.items()):
                if not p.startswith(prefix):
                    continue
                rest = p[len(prefix):]
                if "/" in rest:
                    dirs.setdefault(rest.split("/")[0], {"modified": f["modified"], "size": 4096,
                                                         "permissions": "rw", "dirname": rest.split("/")[0]})
                else:
                    entry = {"modified": f["modified"], "size": len(f["data"]), "permissions": "rw", "filename": rest}
                    if (params or {}).get("extended") == "true":
                        entry.update(f.get("meta", {}))
                    files.append(entry)
            if rel and not dirs and not files:
                return self._resp(req, 404, {"error": {"code": 404, "message": f"Directory {root} does not exist"}})
            return self._resp(req, 200, {"result": {"dirs": list(dirs.values()), "files": files,
                                                    "disk_usage": {"total": 1, "used": 1, "free": 1},
                                                    "root_info": {"name": "gcodes", "permissions": "rw"}}})

        if method == "GET" and path == "/server/files/list":
            root = (params or {}).get("root", "gcodes")
            store = self.files if root == "gcodes" else self.timelapse if root == "timelapse" else None
            if store is None:                    # Moonraker: `Invalid root request: <root>`
                return self._resp(req, 400, {"error": {"code": 400, "message": f"Invalid root request: {root}"}})
            return self._resp(req, 200, {"result": [
                {"path": p, "modified": f["modified"], "size": len(f["data"]), "permissions": "rw"} for p, f in sorted(store.items())]})
        if path.startswith("/server/files/timelapse/"):
            rel = path[len("/server/files/timelapse/"):]
            if self.timelapse is None or rel not in self.timelapse:
                return self._resp(req, 404, {"error": {"code": 404, "message": "File not found"}})
            if method == "GET":
                kind = "video/mp4" if rel.endswith(".mp4") else "image/jpeg" if rel.endswith(".jpg") else "application/octet-stream"
                return http_range.serve(req, self.timelapse[rel]["data"], kind, headers)
            if method == "DELETE":
                del self.timelapse[rel]
                return self._resp(req, 200, {"result": {"item": {"path": rel, "root": "timelapse"}, "action": "delete_file"}})

        if path.startswith("/server/files/gcodes/"):
            rel = path[len("/server/files/gcodes/"):]
            if rel not in self.files:
                return self._resp(req, 404, {"error": {"code": 404, "message": "File not found"}})
            if method == "GET":
                return self._resp(req, 200, self.files[rel]["data"])
            if method == "DELETE":
                del self.files[rel]
                return self._resp(req, 200, {"result": {"item": {"path": rel, "root": "gcodes"}, "action": "delete_file"}})

        if method == "GET" and path == "/server/info":
            return self._resp(req, 200, {"result": {"klippy_state": "ready", "moonraker_version": "v0.9.3-virtual"}})

        if method == "POST" and path == "/server/files/upload":
            name, data = files["file"][0], files["file"][1]
            self.files[name] = {"data": data, "modified": 1_759_100_000.0}
            return self._resp(req, 201, {"item": {"path": name, "root": "gcodes"}, "action": "create_file"})

        if method == "POST" and path == "/printer/print/start":
            self.started.append((params or {}).get("filename", ""))
            self.print_state = "printing"
            return self._resp(req, 200, {"result": "ok"})
        transitions = {"/printer/print/pause": ("printing", "paused"), "/printer/print/resume": ("paused", "printing"),
                       "/printer/print/cancel": (None, "cancelled")}
        if method == "POST" and path in transitions:
            needs, to = transitions[path]
            if needs is not None and self.print_state != needs:
                return self._resp(req, 400, {"error": {"code": 400, "message": f"Klippy Request Error: not {needs}"}})
            self.print_state = to
            return self._resp(req, 200, {"result": "ok"})
        if method == "POST" and path == "/printer/gcode/script":
            script = (params or {}).get("script", "")
            self.gcode_scripts.append(script)
            if script.startswith("EXCLUDE_OBJECT "):
                return self._exclude(req, script)
            return self._resp(req, 200, {"result": "ok"})
        return self._resp(req, 404, {"error": {"code": 404, "message": f"Not found: {method} {path}"}})


    def _exclude(self, req: httpx.Request, script: str) -> httpx.Response:
        """Klipper's `EXCLUDE_OBJECT NAME=<name>`: names are matched upper-cased; an unknown one is a gcode error."""
        if self.exclude_objects is None:
            return self._resp(req, 400, {"error": {"code": 400, "message": "Unknown command:\"EXCLUDE_OBJECT\""}})
        name = script.split("NAME=", 1)[1].strip().upper() if "NAME=" in script else ""
        if name not in self.exclude_objects:
            return self._resp(req, 400, {"error": {"code": 400, "message": f"Unknown object name: {name}"}})
        if name not in self.excluded_objects:
            self.excluded_objects.append(name)
        return self._resp(req, 200, {"result": "ok"})

    def exclude_object_status(self) -> dict:
        """The `exclude_object` status Moonraker pushes (`objects` with name/center/polygon, `excluded_objects`)."""
        return {"objects": [{"name": n, "center": [0.0, 0.0], "polygon": [[0, 0], [1, 0], [1, 1]]} for n in self.exclude_objects or []],
                "excluded_objects": list(self.excluded_objects), "current_object": None}


class _StreamCtx:
    def __init__(self, resp: httpx.Response) -> None:
        self._r = resp

    def __enter__(self):
        return self._r

    def __exit__(self, *exc):
        return False


def install(monkeypatch, server: VirtualMoonraker):
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kw: _StreamCtx(server.handle(method, url, **kw)))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: server.handle("GET", url, **kw))
    monkeypatch.setattr(httpx, "delete", lambda url, **kw: server.handle("DELETE", url, **kw))
    monkeypatch.setattr(httpx, "post", lambda url, **kw: server.handle("POST", url, **kw))


def status_frame(**objects) -> str:
    """A `notify_status_update` WebSocket frame carrying these Klipper objects (what Moonraker pushes after subscribe)."""
    import json
    return json.dumps({"jsonrpc": "2.0", "method": "notify_status_update", "params": [objects, 1.0]})


class FakeWebSocket:
    """Captures what a client sends over the Moonraker WebSocket (JSON-RPC)."""
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    def send(self, text: str) -> None:
        import json
        self.sent.append(json.loads(text))

    def close(self) -> None:
        self.closed = True

    def methods(self) -> list[str]:
        return [m["method"] for m in self.sent]


def make_client(api_key: str | None = None):
    from app.plugins.snapmaker.client import SnapmakerExtendedClient
    return SnapmakerExtendedClient(ip_address="192.0.2.20", api_key=api_key)


def happy_hare_mmu(gates: list[dict | None], ttg_map: list[int] | None = None, **extra) -> dict:
    """A Happy Hare `mmu` printer object (BIZ-277), shaped as its `get_status` (`extras/mmu/mmu_gate_maps.py`): per-gate parallel
    lists and the tool-to-gate map. A gate is `{"material", "vendor", "color", "name", "status"}` (status default 1 = available);
    None = an empty gate (status 0). `ttg_map` defaults to tool n -> gate n. `extra` adds non-filament fields (`action`…)."""
    g = [x or {} for x in gates]
    return {
        "num_gates": len(gates),
        "ttg_map": list(range(len(gates))) if ttg_map is None else ttg_map,
        "gate_status": [(x.get("status", 1) if gates[i] else 0) for i, x in enumerate(g)],
        "gate_material": [x.get("material", "") for x in g],
        "gate_vendor": [x.get("vendor", "") for x in g],
        "gate_color": [x.get("color", "") for x in g],
        "gate_filament_name": [x.get("name", "") for x in g],
        "gate_spool_id": [-1] * len(gates),
        "action": "Idle", "tool": -1, "gate": -1, "filament_pos": 0,
        **extra,
    }
