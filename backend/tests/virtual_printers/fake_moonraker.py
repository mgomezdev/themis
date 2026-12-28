"""A virtual Moonraker/Klipper printer (BIZ-433), following the Moonraker web API and JSON-RPC docs.

* HTTP, at the `httpx.get/delete/post/stream` surface the clients use: the file manager (root `gcodes`,
  `/server/files/directory?extended=true`, `/server/files/gcodes/<path>`, `timelapse`), print control, G-code scripts,
  `/printer/objects/query|list`, `/server/info`, `/printer/info`, `/machine/system_info` and the webcam on port 80.
* The WebSocket's JSON-RPC (`send`): `server.info`, `printer.info`, `machine.system_info`, `printer.objects.list|query|subscribe`
  and `server.webcams.list`. Replies and `notify_status_update` pushes (only the changed keys, only of subscribed objects) go to the
  client in process (`connect`) or over a real socket (`serve`).
* Klipper's object model (`objects`), and the print timeline: start -> printing -> complete / cancelled / error, a klippy shutdown,
  a Klipper restart, a filament runout. `u1_objects()` is a Snapmaker U1-shaped object set (four extruders, `print_task_config`).
* G-code scripts have Klipper's effects on that model (`_run_gcode`): homing, absolute/relative moves inside the axis limits, heater
  targets, `T<n>` macros, `M220`. A bad move or an invalid mux value (an unknown heater) is refused and aborts the rest of the
  script, as Klipper does; an unknown command is NOT an error in Klipper (it only answers `// Unknown command:"X"`), so it is
  recorded in `unknown_gcode` and the script carries on.
* Subscriptions are global here (`subscribed`, every connection gets every push); real Moonraker keeps them per connection.
* `autoplay_tick` (socket mode): a print moves on by itself (`print_ticks` ticks to complete), Moonraker's once-a-second
  `notify_proc_stat_update` is pushed every tick, and heater temperatures drift, so a subscriber sees partial status diffs."""
from __future__ import annotations

import contextlib
import json
import re
import threading
import urllib.parse
from collections.abc import Iterator
from typing import Any

import httpx

from . import http_range

MJPEG = "multipart/x-mixed-replace; boundary=frame"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"


def u1_objects(*, tools: int = 4, fan: bool = False, sensors: tuple[str, ...] = ("e0_filament", "e1_filament", "e2_filament", "e3_filament")) -> dict:
    """A Snapmaker U1-shaped Klipper object set: `tools` extruders selected by native T0..Tn commands (as on a real U1, whose
    only tool macros are the extended slots T4..T31), `print_task_config` for each tool (T0 PLA red,
    T1 PETG, T2 empty, T3 PLA), `gcode_move`, `exclude_object`, filament switch sensors. `fan` adds a part-cooling fan (unconfirmed on
    the real U1, BIZ-434)."""
    names = ["extruder" if i == 0 else f"extruder{i}" for i in range(tools)]
    settings: dict[str, Any] = {n: {"nozzle_diameter": 0.4} for n in names}
    settings.update({f"gcode_macro t{i}": {"gcode": f"SWITCH_OF_EXTENDED_EXTRUDER INDEX={i}"} for i in range(tools, 32)})
    settings["exclude_object"] = {}
    settings["stepper_x"] = {"position_min": 0.0, "position_max": 271.0}      # a live U1's limits (U-30)
    settings["stepper_y"] = {"position_min": 0.0, "position_max": 335.0}
    settings["stepper_z"] = {"position_min": -6.0, "position_max": 275.0}
    objs: dict[str, Any] = {
        "configfile": {"settings": settings},
        "webhooks": {"state": "ready", "state_message": "Printer is ready"},
        "print_stats": {"state": "standby", "filename": "", "message": "", "print_duration": 0.0, "total_duration": 0.0,
                        "filament_used": 0.0, "info": {"current_layer": None, "total_layer": None}},
        "display_status": {"progress": 0.0, "message": None},
        "heater_bed": {"temperature": 24.0, "target": 0.0},
        "toolhead": {"extruder": "extruder", "homed_axes": "", "position": [0.0, 0.0, 0.0, 0.0],
                     "axis_minimum": [0.0, 0.0, -6.0, 0.0], "axis_maximum": [271.0, 335.0, 275.0, 0.0]},
        "gcode_move": {"speed_factor": 1.0, "extrude_factor": 1.0, "absolute_coordinates": True},
        "exclude_object": {"objects": [], "excluded_objects": [], "current_object": None},
        "print_task_config": {
            "filament_exist": [True, True, False, True][:tools] + [False] * max(0, tools - 4),
            "filament_type": ["PLA", "PETG", "NONE", "PLA"][:tools] + ["NONE"] * max(0, tools - 4),
            "filament_vendor": ["Snapmaker", "Generic", "NONE", "Polymaker"][:tools] + ["NONE"] * max(0, tools - 4),
            "filament_sub_type": ["Basic", "", "", "Matte"][:tools] + [""] * max(0, tools - 4),
            "filament_color_rgba": ["FF0000FF", "00FF00FF", "00000000", "FFFFFFFF"][:tools] + ["00000000"] * max(0, tools - 4),
            "auto_bed_leveling": False, "flow_calibrate": False, "extruders_used": [False] * 4,
        },
    }
    objs["pause_resume"] = {"is_paused": False}
    objs["exception_manager"] = {"exceptions": []}      # standing faults only; a one-shot one is never listed
    for n in names:
        objs[n] = {"temperature": 24.0, "target": 0.0}
    for s in sensors:
        objs[f"filament_switch_sensor {s}"] = {"filament_detected": True, "enabled": True}
    if fan:
        objs["fan"] = {"speed": 0.0, "rpm": None}
    return objs


U1_HOME_POSITION = (135.4879, 136.2194, 10.0)   # where a live U1's G28 ends (X, Y, Z)
U1_CANCEL_Z = 200.0                              # where a live U1's cancel leaves Z (motors off: homed_axes "")


class VirtualMoonraker:
    def __init__(self, files: dict[str, dict] | None = None, api_key: str | None = None, objects: dict | None = None,
                 ip: str = "192.0.2.20", port: int = 7125) -> None:
        self.ip, self.port = ip, port
        # path (relative to gcodes) -> {"data": bytes, "modified": float, "meta": {estimated_time, ...}}
        self.files = files or {}
        self.objects: dict = objects if objects is not None else {}
        self.api_key = api_key
        self.started: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.rpc: list[tuple[str, dict]] = []      # JSON-RPC (method, params) as received over the WebSocket
        self.webcams: list[dict] = []              # server.webcams.list entries
        self.webcam_port80 = True                  # the U1's own MJPEG/snapshot server on port 80 (/webcam/...)
        self.camera_requests: list[tuple[str, dict]] = []
        self.printer_info = {"state": "ready", "state_message": "Printer is ready", "hostname": "snapmaker-u1",
                             "software_version": "v0.12.0-snapmaker-u1", "cpu_info": "4 core ARM"}
        self.system_info: dict = {"product_info": {"machine_type": "Snapmaker U1", "device_name": "U1",
                                                   "serial_number": "U1SN0001", "firmware_version": "0.0.0"},
                                  "cpu_info": {"serial_number": "a1b2c3d4"}, "distribution": {"name": "Debian"}}
        self.klippy_state = "ready"
        self.disk_usage = {"total": 30_000_000_000, "used": 5_000_000_000, "free": 25_000_000_000}
        self.client: Any = None                    # in-process WebSocket peer (connect)
        self.muted = False                         # stop delivering anything (the link went silent)
        self.subscribed: set[str] = set()
        self._conns: list[Any] = []                # socket mode: open connections
        self._conns_lock = threading.Lock()
        self.connections = 0                       # socket mode: connections accepted so far
        self.rejected_handshakes = 0               # socket mode: handshakes refused for a wrong API key
        self.gcode_scripts: list[str] = []
        # Klipper `exclude_object` ([exclude_object] configured): object names as Klipper holds them — upper-cased when the
        # G-code's EXCLUDE_OBJECT_DEFINE ran — and the ones excluded so far. None = the section is not configured.
        self.exclude_objects: list[str] | None = None
        self.excluded_objects: list[str] = []
        self.fail_paths: dict[str, int] = {}  # path -> HTTP status to answer with (error injection)
        self.refuse_gcode: str | None = None    # a G-code script containing this is refused (Klipper's error for a bad move)
        # The `timelapse` root moonraker-timelapse registers: path -> {"data": bytes, "modified": float}. None = no such root.
        self.timelapse: dict[str, dict] | None = None
        self.lock = threading.RLock()               # socket mode: the autoplay thread, the socket handlers and HTTP share the model
        self.autoplay_tick: float | None = None     # socket mode: seconds per autoplay tick; None = nothing moves by itself
        self.print_ticks = 100                      # autoplay: ticks from start to complete
        self._played = 0
        self.unknown_gcode: list[str] = []          # commands Klipper would answer with `// Unknown command`

    # ------------------------------------------------------------------ Klipper object model
    @property
    def _is_u1(self) -> bool:
        return "print_task_config" in self.objects

    @property
    def print_state(self) -> str:
        return str((self.objects.get("print_stats") or {}).get("state") or "standby")

    @print_state.setter
    def print_state(self, value: str) -> None:
        self.update(print_stats={"state": value})

    def update(self, **changes: dict) -> None:
        """Merge `changes` into the object model (`name={key: value}`; a name with a space is passed through `**{...}`) and push
        the changed keys to subscribers, as Moonraker does."""
        with self.lock:
            self._update(changes)

    def _update(self, changes: dict) -> None:
        pushed: dict[str, dict] = {}
        for name, values in changes.items():
            current = self.objects.setdefault(name, {})
            diff = {k: v for k, v in values.items() if current.get(k) != v}
            current.update(values)
            if diff and name in self.subscribed:
                pushed[name] = diff
        if pushed:
            self.notify("notify_status_update", [pushed, 1.0])

    def notify(self, method: str, params: list | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._deliver(msg)

    # ------------------------------------------------------------------ print timeline
    def start_print(self, filename: str, *, filament_used: float = 0.0) -> None:
        self._played = 0
        self.update(print_stats={"state": "printing", "filename": filename, "message": "", "print_duration": 0.0,
                                 "total_duration": 0.0, "filament_used": filament_used}, display_status={"progress": 0.0})

    def progress(self, fraction: float, *, filament_used: float | None = None, duration: float | None = None) -> None:
        ps: dict[str, Any] = {}
        if filament_used is not None:
            ps["filament_used"] = filament_used
        if duration is not None:
            ps["print_duration"] = ps["total_duration"] = duration
        if ps:
            self.update(print_stats=ps)
        self.update(display_status={"progress": fraction})

    def _clear_print_preferences(self) -> None:
        """The U1 firmware drops the per-print preferences when a print ends."""
        if self._is_u1:
            self.update(print_task_config={"auto_bed_leveling": False, "flow_calibrate": False, "extruders_used": [False] * 4})

    def finish_print(self) -> None:
        self._clear_print_preferences()
        self.update(display_status={"progress": 1.0})
        self.update(print_stats={"state": "complete"})

    def fail_print(self, message: str = "Move out of range: 300.000 0.000 0.200 [0.000]") -> None:
        """A G-code error mid-print: Klipper's print_stats `error` with the message (the machine itself stays ready)."""
        self._clear_print_preferences()
        self.update(print_stats={"state": "error", "message": message})

    def klippy_shutdown(self, message: str = "MCU 'mcu' shutdown: Timer too close") -> None:
        """Klipper shut down (an MCU fault): Moonraker announces it; status objects stop updating."""
        self.klippy_state = "shutdown"
        self.printer_info = {**self.printer_info, "state": "shutdown", "state_message": message}
        self.objects.setdefault("webhooks", {}).update({"state": "shutdown", "state_message": message})
        self.notify("notify_klippy_shutdown")

    def klippy_restart(self) -> None:
        """FIRMWARE_RESTART: Klipper disconnects, its print_stats come back as standby, then it is ready again."""
        self.klippy_state = "startup"
        self.notify("notify_klippy_disconnected")
        self.objects.setdefault("print_stats", {}).update({"state": "standby", "filename": "", "message": "",
                                                          "print_duration": 0.0, "total_duration": 0.0, "filament_used": 0.0})
        self.objects.setdefault("webhooks", {}).update({"state": "ready", "state_message": "Printer is ready"})
        self.printer_info = {**self.printer_info, "state": "ready", "state_message": "Printer is ready"}
        self.klippy_state = "ready"
        self.notify("notify_klippy_ready")

    def tangle(self, tool: int = 0) -> None:
        """The U1's filament tangle, as a live one reported it: a one-shot level-2 exception pushed once (never listed in
        `exception_manager`), then a pause with an empty `print_stats.message`."""
        self.notify("notify_exception_notification", [{"id": 523, "index": tool, "code": 38, "level": 2,
                                                       "message": "detect filament tangled!", "timestamp": 0.0}])
        self.update(print_stats={"state": "paused"})

    def runout(self, sensor: str = "e0_filament", *, pause: bool = True) -> None:
        """A filament switch sensor reports no filament; its runout_gcode pauses the print."""
        self.update(**{f"filament_switch_sensor {sensor}": {"filament_detected": False}})
        if pause and self.print_state == "printing":
            self.update(print_stats={"state": "paused"})

    # ------------------------------------------------------------------ JSON-RPC (WebSocket)
    def _rpc_result(self, method: str, params: dict) -> Any:
        if method == "server.info":
            return {"klippy_connected": True, "klippy_state": self.klippy_state, "moonraker_version": "v0.9.3-virtual",
                    "components": ["file_manager", "webcam", "machine"]}
        if method == "printer.info":
            return dict(self.printer_info)
        if method == "machine.system_info":
            return {"system_info": self.system_info}
        if method == "printer.objects.list":
            return {"objects": list(self.objects)}
        if method in ("printer.objects.query", "printer.objects.subscribe"):
            wanted = (params or {}).get("objects") or {}
            if method == "printer.objects.subscribe":
                self.subscribed = {k for k in wanted if k in self.objects}
            return {"eventtime": 1.0, "status": {k: json.loads(json.dumps(self.objects[k])) for k in wanted if k in self.objects}}
        if method == "server.webcams.list":
            return {"webcams": list(self.webcams)}
        raise KeyError(method)

    def send(self, text: str) -> None:
        """The client sent a JSON-RPC request over the WebSocket."""
        msg = json.loads(text)
        method, params, rid = msg.get("method", ""), msg.get("params") or {}, msg.get("id")
        with self.lock:
            self.rpc.append((method, params))
            try:
                reply: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "result": self._rpc_result(method, params)}
            except KeyError:
                reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            self._deliver(reply)

    def methods(self) -> list[str]:
        return [m for m, _ in self.rpc]

    def close(self) -> None:          # the client closing its (in-process) socket
        pass

    def _deliver(self, msg: dict) -> None:
        if self.muted:
            return
        text = json.dumps(msg)
        with self._conns_lock:
            conns = list(self._conns)
        for c in conns:
            with contextlib.suppress(Exception):
                c.send(text)
        if not conns and self.client is not None:
            self.client._on_ws_message(None, text)

    # ------------------------------------------------------------------ socket mode
    @contextlib.contextmanager
    def serve(self) -> Iterator[int]:
        """Serve the Moonraker WebSocket on 127.0.0.1 (path /websocket; a wrong API key is refused with 401 at the handshake).
        Yields the port."""
        from websockets.sync.server import serve

        def check(conn: Any, request: Any) -> Any:
            if request.path != "/websocket":
                return conn.respond(404, "Not Found\n")
            if self.api_key and request.headers.get("X-Api-Key") != self.api_key:
                self.rejected_handshakes += 1
                return conn.respond(401, "Unauthorized\n")
            return None

        def handler(conn: Any) -> None:
            with self._conns_lock:
                self._conns.append(conn)
                self.connections += 1
            try:
                for text in conn:
                    self.send(text if isinstance(text, str) else text.decode())
            except Exception:
                pass
            finally:
                with self._conns_lock:
                    if conn in self._conns:
                        self._conns.remove(conn)

        server = serve(handler, "127.0.0.1", 0, process_request=check)
        port = server.socket.getsockname()[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stop = threading.Event()
        player = threading.Thread(target=self._autoplay, args=(stop,), daemon=True) if self.autoplay_tick else None
        if player:
            player.start()
        try:
            yield port
        finally:
            stop.set()
            if player:
                player.join(timeout=5)
            server.shutdown()
            self.drop()
            thread.join(timeout=5)

    def _autoplay(self, stop: threading.Event) -> None:
        tick = float(self.autoplay_tick or 0.01)
        n = 0
        while not stop.wait(tick):
            n += 1
            with self.lock:
                self.notify("notify_proc_stat_update", [{"moonraker_stats": {"time": n, "cpu_usage": 1.0, "memory": 1}}])
                bed = self.objects.get("heater_bed")
                if bed is not None:                          # sensor noise: a subscriber sees partial diffs
                    self.update(heater_bed={"temperature": round(float(bed.get("temperature", 24.0)) + (0.01 if n % 2 else -0.01), 2)})
                if self.print_state == "printing":
                    self._played += 1
                    ps = self.objects["print_stats"]
                    self.update(print_stats={"print_duration": float(ps.get("print_duration") or 0) + tick,
                                             "total_duration": float(ps.get("total_duration") or 0) + tick})
                    if self._played >= self.print_ticks:
                        self.finish_print()
                    else:
                        self.update(display_status={"progress": round(self._played / self.print_ticks, 3)})

    def drop(self) -> None:
        """Socket mode: close every open connection (the printer rebooted, Wi-Fi blipped)."""
        with self._conns_lock:
            conns, self._conns = list(self._conns), []
        for c in conns:
            with contextlib.suppress(Exception):
                c.close()

    @property
    def open_connections(self) -> int:
        with self._conns_lock:
            return len(self._conns)

    # ------------------------------------------------------------------ HTTP
    def _resp(self, req: httpx.Request, status: int, body) -> httpx.Response:
        return httpx.Response(status, json=body, request=req) if isinstance(body, (dict, list)) \
            else httpx.Response(status, content=body, request=req)

    def handle(self, method: str, url: str, params: dict | None = None, headers: dict | None = None,
               files: dict | None = None, **_) -> httpx.Response:
        with self.lock:
            return self._handle(method, url, params, headers, files)

    def _handle(self, method: str, url: str, params: dict | None, headers: dict | None, files: dict | None) -> httpx.Response:
        req = httpx.Request(method, url, params=params)
        parsed = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(parsed.path)
        self.requests.append((method, path))
        if path in self.fail_paths:
            return self._resp(req, self.fail_paths[path], {"error": {"code": self.fail_paths[path], "message": "injected failure"}})
        if path.startswith("/webcam/"):                 # the camera server (the U1 serves it on port 80, outside Moonraker)
            self.camera_requests.append((path, dict(headers or {})))
            if parsed.port not in (None, 80) or not self.webcam_port80:
                return self._resp(req, 404, b"Not Found")
            if path == "/webcam/stream.mjpg":
                return httpx.Response(200, headers={"content-type": MJPEG},
                                      content=b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + JPEG + b"\r\n", request=req)
            if path == "/webcam/snapshot.jpg":
                return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG, request=req)
            return self._resp(req, 404, b"Not Found")
        if self.api_key and (headers or {}).get("X-Api-Key") != self.api_key:
            return self._resp(req, 401, {"error": {"code": 401, "message": "Unauthorized"}})

        if method == "GET" and path == "/printer/objects/query" and self.objects:
            keys = params or self.objects
            return self._resp(req, 200, {'result': {'status': {key: self.objects[key] for key in keys if key in self.objects}, 'eventtime': 1.0}})
        if method == "GET" and path == "/printer/objects/list":
            return self._resp(req, 200, {"result": {"objects": list(self.objects)}})
        if method == "GET" and path == "/printer/info":
            return self._resp(req, 200, {"result": dict(self.printer_info)})
        if method == "GET" and path == "/server/webcams/list":
            return self._resp(req, 200, {"result": {"webcams": list(self.webcams)}})
        if method == "GET" and path == "/machine/system_info":
            return self._resp(req, 200, {"result": {"system_info": self.system_info}})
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
                                                    "disk_usage": dict(self.disk_usage),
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
                return http_range.serve(req, self.files[rel]["data"], "application/octet-stream", headers)
            if method == "DELETE":
                del self.files[rel]
                return self._resp(req, 200, {"result": {"item": {"path": rel, "root": "gcodes"}, "action": "delete_file"}})

        if method == "GET" and path == "/server/info":
            return self._resp(req, 200, {"result": {"klippy_state": self.klippy_state, "moonraker_version": "v0.9.3-virtual"}})

        if method == "POST" and path == "/server/files/upload":
            name, data = files["file"][0], files["file"][1]
            self.files[name] = {"data": data, "modified": 1_759_100_000.0}
            return self._resp(req, 201, {"item": {"path": name, "root": "gcodes"}, "action": "create_file"})

        if method == "POST" and path == "/printer/print/start":
            name = (params or {}).get("filename", "")
            if self.print_state in ("printing", "paused"):      # Klipper's virtual_sdcard refuses a second file
                if "print_task_config" in self.objects:           # a U1 refuses it with a 200 (seen on a live U1)
                    return self._resp(req, 200, {"result": {"state": "error",
                                                            "message": "Printer is not ready to start a new print job."}})
                return self._resp(req, 400, {"error": {"code": 400, "message": "SD busy"}})
            if name not in self.files:
                return self._resp(req, 400, {"error": {"code": 400, "message": f"Unable to open file \"{name}\""}})
            self.started.append(name)
            self.start_print(name)
            return self._resp(req, 200, {"result": "ok"})
        transitions = {"/printer/print/pause": ("printing", "paused"), "/printer/print/resume": ("paused", "printing"),
                       "/printer/print/cancel": (None, "cancelled")}
        if method == "POST" and path in transitions:
            needs, to = transitions[path]
            if "pause_resume" in self.objects:       # Klipper's pause_resume: PAUSE sets it even on an idle printer (live U1)
                self.update(pause_resume={"is_paused": path.endswith("/pause")})
            if self.print_state not in ("printing", "paused") or (needs is not None and self.print_state != needs):
                # Klipper: PAUSE/RESUME/CANCEL_PRINT with nothing to act on answer 200 and leave print_stats alone
                return self._resp(req, 200, {"result": "ok"})
            self.print_state = to
            if to == "cancelled":
                self._clear_print_preferences()
            if to == "cancelled" and self._is_u1:    # the U1's cancel drops the bed to Z=200 and turns the motors off (live U1)
                pos = list(self.objects.setdefault("toolhead", {}).get("position") or [0.0, 0.0, 0.0, 0.0])
                pos[2] = U1_CANCEL_Z
                self.update(toolhead={"homed_axes": "", "position": pos})
            return self._resp(req, 200, {"result": "ok"})
        if method == "GET" and path == "/server/files/metadata":
            f = self.files.get((params or {}).get("filename", ""))
            if f is None:
                return self._resp(req, 404, {"error": {"code": 404, "message": "Metadata not available"}})
            return self._resp(req, 200, {"result": {"filename": params["filename"], **f.get("meta", {})}})
        if method == "POST" and path == "/printer/gcode/script":
            script = (params or {}).get("script", "")
            self.gcode_scripts.append(script)
            if self.refuse_gcode and self.refuse_gcode in script:     # Klipper aborts a script at the first error
                return self._resp(req, 400, {"error": {"code": 400, "message": "Move out of range"}})
            if script.startswith("EXCLUDE_OBJECT "):
                return self._exclude(req, script)
            error = self._run_gcode(script) if self.objects else None
            if error:
                return self._resp(req, 400, {"error": {"code": 400, "message": error}})
            return self._resp(req, 200, {"result": "ok"})
        return self._resp(req, 404, {"error": {"code": 404, "message": f"Not found: {method} {path}"}})


    # ------------------------------------------------------------------ G-code (Klipper's effects on the object model)
    _PASSIVE = frozenset({"G4", "M400", "M84", "M18", "M82", "M83", "M106", "M107", "M117", "M118", "M221", "M204", "BED_MESH_CLEAR",
                          "SAVE_GCODE_STATE", "RESTORE_GCODE_STATE", "SET_VELOCITY_LIMIT", "SET_PRESSURE_ADVANCE", "TURN_OFF_HEATERS"})

    def _run_gcode(self, script: str) -> str | None:
        """Run a script line by line on the object model; the first error stops it (later lines never run). Returns Klipper's
        error message, or None."""
        for raw in script.splitlines():
            line = raw.split(";", 1)[0].strip()
            if not line:
                continue
            cmd, *args = line.split()
            cmd = cmd.upper()
            words = {a[0].upper(): a[1:] for a in args if a and "=" not in a}
            named = {k.upper(): v for k, _, v in (a.partition("=") for a in args if "=" in a)}
            error = self._gcode_line(cmd, words, named)
            if error:
                return error
        return None

    def _gcode_line(self, cmd: str, words: dict, named: dict) -> str | None:
        th, gm = self.objects.setdefault("toolhead", {}), self.objects.setdefault("gcode_move", {})
        settings = (self.objects.get("configfile") or {}).get("settings") or {}
        pos = list(th.get("position") or [0.0, 0.0, 0.0, 0.0])
        if cmd == "G28":
            axes = [a for a in "XYZ" if a in words] or list("XYZ")
            homed = "".join(a for a in "xyz" if a in th.get("homed_axes", "") or a.upper() in axes)
            # a full G28 on a U1 ends over the bed centre at Z=10 (live U1, U-30); a partial one is unverified there, so it keeps 0
            full_u1 = self._is_u1 and len(axes) == 3
            for a in axes:
                pos["XYZ".index(a)] = U1_HOME_POSITION["XYZ".index(a)] if full_u1 else 0.0
            self.update(toolhead={"homed_axes": homed, "position": pos})
        elif cmd in ("G90", "G91"):
            self.update(gcode_move={"absolute_coordinates": cmd == "G90"})
        elif cmd in ("G0", "G1"):
            lo, hi = th.get("axis_minimum") or [0.0] * 4, th.get("axis_maximum") or [270.0] * 4   # fallback: a generic bed, not the U1
            new = list(pos)
            for i, a in enumerate("XYZ"):
                if a not in words:
                    continue
                if a.lower() not in th.get("homed_axes", ""):
                    return "Must home axis first: " + " ".join(f"{v:.3f}" for v in new)
                v = float(words[a])
                new[i] = new[i] + v if gm.get("absolute_coordinates") is False else v
            if any(not lo[i] <= new[i] <= hi[i] for i in range(3)):
                return "Move out of range: " + " ".join(f"{v:.3f}" for v in new)
            self.update(toolhead={"position": new})
        elif cmd == "SET_KINEMATIC_POSITION":
            for i, a in enumerate("XYZ"):
                if a in named:
                    pos[i] = float(named[a])
            homed = "".join(a for a in "xyz" if a in th.get("homed_axes", "") or a.upper() in named)
            self.update(toolhead={"position": pos, "homed_axes": homed})
        elif cmd in ("M140", "M190"):
            self.update(heater_bed={"target": float(words.get("S", 0) or 0)})
        elif cmd in ("M104", "M109"):
            self.update(**{str(th.get("extruder") or "extruder"): {"target": float(words.get("S", 0) or 0)}})
        elif cmd == "SET_HEATER_TEMPERATURE":
            heater = named.get("HEATER", "")
            if heater not in self.objects or "target" not in self.objects[heater]:
                return f"The value '{heater}' is not valid for HEATER"
            self.update(**{heater: {"target": float(named.get("TARGET", 0) or 0)}})
        elif cmd in ("SET_PRINT_PREFERENCES", "SET_PRINT_USED_EXTRUDERS") and self._is_u1:
            if self.print_state in ("printing", "paused"):
                return "[print_task_config] not allow to set preferences during printing!"
            if cmd == "SET_PRINT_USED_EXTRUDERS":
                tools = [int(v) for v in named["EXTRUDERS"].split(",")]
                self.update(print_task_config={"extruders_used": [i in tools for i in range(4)]})
            else:
                keys = {"BED_LEVEL": "auto_bed_leveling", "FLOW_CALIBRATE": "flow_calibrate"}
                self.update(print_task_config={keys[k]: v == "1" for k, v in named.items() if k in keys})
        elif cmd == "M220":
            self.update(gcode_move={"speed_factor": float(words.get("S", 100) or 100) / 100})
        elif re.fullmatch(r"T\d+", cmd) and ("extruder" if cmd == "T0" else f"extruder{cmd[1:]}") in self.objects and (
                "print_task_config" in self.objects or f"gcode_macro {cmd.lower()}" in settings):     # native on the U1, else a macro
            self.update(toolhead={"extruder": "extruder" if cmd == "T0" else f"extruder{cmd[1:]}"})
        elif cmd not in self._PASSIVE and f"gcode_macro {cmd.lower()}" not in settings:
            self.unknown_gcode.append(cmd)          # Klipper's cmd_default: `// Unknown command:"X"`, not an error
        return None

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


def connect(server: VirtualMoonraker, client: Any) -> Any:
    """Wire `client` to `server` in process: its WebSocket is the server (requests answered at once, pushes delivered to
    `client._on_ws_message`), and the session opens as Moonraker's would (subscribe, query, webcams)."""
    server.client = client
    client._ws = server
    client._on_ws_open(server)
    return client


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
