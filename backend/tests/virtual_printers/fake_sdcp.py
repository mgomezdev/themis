"""A virtual Elegoo Centauri Carbon: an SDCP V3 mainboard at the WebSocket + HTTP surface `ElegooCentauriClient` uses.

Two ways to attach it:
* `install(monkeypatch, printer)` — in process: the client's `_ws.send` is the printer's `send`, and the printer answers by
  calling `client._on_ws_message`, synchronously. Fast; for command / parsing tests.
* `with printer.serve() as port:` — a real WebSocket server on 127.0.0.1 (`/websocket`), so the client's own threads connect,
  reconnect and time out against a socket. For lifecycle tests (connect, disconnect, drop, staleness).
  With `autoplay_tick` set, a started print also moves on by itself (calibration -> printing -> complete, cancelled ->
  standby), one phase step per tick: what `protocol_verification/test_elegoo_contract.py` waits for on a real printer.

Wire shapes follow the SDCP V3 spec (https://github.com/cbd-tech/SDCP-Smart-Device-Control-Protocol-V3.0.0) and what the
Centauri Carbon was seen to send: responses on `sdcp/response/<MainboardID>` with the result in `Data.Data.Ack` and the
RequestID echoed with a trailing `\\x01`; status pushes on `sdcp/status/<MainboardID>` (a FINISH frame is `CurrentStatus [0]`,
`PrintInfo.Status 9`); file-list names like `/local//Benchy.gcode`. Print history follows the spec's Cmd 320 / 321 examples; the
mainboard's HTTP server (port 3030) takes chunked uploads and serves timelapse / thumbnail files, honouring byte ranges.

What it does NOT know (open in BIZ-425, needs the real printer): the full status-code set, the deferred-stop timing, real error
codes, the directory `type` value, Cmd 401/402/403 payload acceptance. Where it models those it follows the spec / docs, and
`protocol_verification/` holds the checks that would catch a difference.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import threading
import urllib.parse
from collections.abc import Iterator
from typing import Any

import httpx

from . import http_range

MAINBOARD = "ffffffff"

# PrintInfo.Status codes the virtual printer moves through (see the client's _PRINT_INFO_STATE).
IDLE, HEATING, PAUSING, PAUSED, CANCELLED, COMPLETE, PRINTING, LEVELING = 0, 1, 5, 6, 14, 9, 13, 20


def task(task_id: str, name: str, *, status: int = 1, video: str | None = None, thumb: str | None = None,
         begin: int = 1_765_000_000, end: int = 1_765_003_600) -> dict[str, Any]:
    """A Cmd 321 HistoryDetailList entry (spec field names)."""
    return {"Thumbnail": thumb or "", "TaskName": name, "BeginTime": begin, "EndTime": end, "TaskStatus": 1,
            "SliceInformation": {}, "AlreadyPrintLayer": 200, "TaskId": task_id, "MD5": "", "CurrentLayerTalVolume": 0,
            "TimeLapseVideoStatus": status, "TimeLapseVideoUrl": video or "", "ErrorStatusReason": 0}


class VirtualSdcp:
    def __init__(self, ip: str = "192.0.2.40", port: int = 3030) -> None:
        self.ip, self.port = ip, port
        # --- device state ---
        self.print_status = IDLE                 # PrintInfo.Status
        self.filename = ""
        self.task_id = ""
        self.total_ticks, self.current_ticks = 0.0, 0.0
        self.layer, self.total_layers = 0, 0
        self.error_number = 0
        self.temps: dict[str, float] = {"TempOfNozzle": 25.0, "TempTargetNozzle": 0.0, "TempOfHotbed": 25.0,
                                        "TempTargetHotbed": 0.0, "TempOfBox": 24.0, "TempTargetBox": 0.0}
        self.fans: dict[str, int] = {"ModelFan": 0, "AuxiliaryFan": 0, "BoxFan": 0}
        self.second_light = 0
        self.coords = [100.0, 100.0, 50.0]             # CurrenCoord (mm): homing zeroes an axis, jogging moves it
        self.rgb: list[int] | None = [255, 255, 255]   # None = this firmware never reports RgbLight
        self.attributes = {"Name": "Centauri Carbon", "MachineName": "Centauri Carbon", "FirmwareVersion": "V1.1.29",
                           "MainboardID": MAINBOARD}
        self.files: dict[str, dict[str, Any]] = {}     # "/local/<name>" -> {"data": bytes, "CreateTime": int, ...}
        self.deferred_stop = False                     # a stop acked during calibration, applied when it ends
        self.video_url = f"http://{ip}:3031/video"
        self.video_enabled = False
        # --- error injection ---
        self.reject: dict[int, int] = {}               # Cmd -> Ack code to answer with (non-zero = refused)
        self.error_topic: set[int] = set()             # Cmds answered on sdcp/error/ instead of sdcp/response/
        self.silent: set[int] = set()                  # Cmds never answered (the client times out)
        self.fail_upload_at: int | None = None         # reject the upload chunk at this offset
        self.upload_failure = "rejected"               # how fail_upload_at fails: "rejected" (JSON), "unreachable", "garbage"
        self.muted = False                             # socket mode: stop sending anything (keeps the socket open)
        # --- records ---
        self.history: list[dict[str, Any]] = []        # Cmd 321 entries, in Cmd 320 order
        self.http_files: dict[str, bytes] = {}         # URL path on the mainboard's HTTP server -> bytes
        self.requests: list[tuple[int, dict]] = []     # (Cmd, Data) as received
        self.request_mainboards: list[str] = []        # the MainboardID each request carried
        self.fetched: list[str] = []                   # every URL the HTTP side was asked for
        self.uploads: list[dict[str, str]] = []        # form fields of every upload POST
        self.honour_ranges = True
        self.sent_headers: list[dict] = []             # request headers of each HTTP fetch
        self.open_streams = 0                          # HTTP responses entered and not yet closed
        self.client: Any = None
        # --- autoplay (socket mode): the print moves on by itself, one step per tick ---
        self.autoplay_tick: float | None = None        # seconds per step; None = only the test moves the print on
        self.leveling_ticks, self.print_ticks, self.cancel_ticks = 25, 50, 5
        self._phase_ticks = 0
        self._autoplay_stop = threading.Event()
        self._lock = threading.RLock()                 # one command or autoplay step at a time
        self._partial: dict[str, bytearray] = {}       # upload Uuid -> bytes so far
        self._conns: list[Any] = []                    # socket mode: open connections
        self._conns_lock = threading.Lock()
        self.connections = 0                           # socket mode: connections accepted so far

    # ------------------------------------------------------------------ frames
    def status_frame(self) -> dict[str, Any]:
        printing = self.print_status in (HEATING, PAUSING, PAUSED, PRINTING, LEVELING)
        light: dict[str, Any] = {"SecondLight": self.second_light}
        if self.rgb is not None:
            light["RgbLight"] = list(self.rgb)
        return {"Id": "x", "Topic": f"sdcp/status/{MAINBOARD}", "Status": {
            "CurrentStatus": [1 if printing else 0],
            "PrintInfo": {"Status": self.print_status, "Filename": self.filename, "TaskId": self.task_id,
                          "TotalTicks": self.total_ticks, "CurrentTicks": self.current_ticks, "TotalLayer": self.total_layers,
                          "CurrentLayer": self.layer, "ErrorNumber": self.error_number, "PrintSpeedPct": 100, "Progress": 0},
            **self.temps,
            "CurrentFanSpeed": dict(self.fans),
            "LightStatus": light,
            "CurrenCoord": ",".join(f"{c:.2f}" for c in self.coords),
        }, "MainboardID": MAINBOARD, "TimeStamp": 1_765_000_000}

    def push_status(self) -> None:
        self._deliver(self.status_frame())

    def _deliver(self, frame: dict[str, Any]) -> None:
        text = json.dumps(frame)
        if self._conns or self.client is None:
            if self.muted:
                return
            with self._conns_lock:
                conns = list(self._conns)
            for c in conns:
                with contextlib.suppress(Exception):
                    c.send(text)
        else:
            self.client._on_ws_message(None, text)

    def _answer(self, cmd: int, request_id: str, data: dict[str, Any], ack: int = 0) -> None:
        topic = "error" if cmd in self.error_topic else "response"
        self._deliver({
            "Id": "x", "Topic": f"sdcp/{topic}/{MAINBOARD}",
            "Data": {"Cmd": cmd, "Data": {"Ack": ack, **data}, "RequestID": request_id + "\x01", "MainboardID": MAINBOARD,
                     "TimeStamp": 1_765_000_000}})

    # ------------------------------------------------------------------ commands
    def send(self, text: str) -> None:
        with self._lock:
            self._handle(text)

    def _handle(self, text: str) -> None:
        msg = json.loads(text)["Data"]
        cmd, data, rid = msg["Cmd"], msg.get("Data") or {}, msg["RequestID"]
        self.requests.append((cmd, data))
        self.request_mainboards.append(msg.get("MainboardID", ""))
        if cmd in self.silent:
            return
        if cmd in self.reject:
            self._answer(cmd, rid, {}, ack=self.reject[cmd])
            return
        handler = getattr(self, f"_cmd_{cmd}", None)
        ack, payload, push = handler(data) if handler else (0, {}, False)
        self._answer(cmd, rid, payload, ack)
        if push:
            self.push_status()

    def _cmd_0(self, data: dict) -> tuple[int, dict, bool]:          # GET_STATUS: no ack payload, a status push
        return 0, {}, True

    def _cmd_1(self, data: dict) -> tuple[int, dict, bool]:          # GET_ATTR
        self._deliver({"Id": "x", "Topic": f"sdcp/attributes/{MAINBOARD}", "Attributes": dict(self.attributes),
                       "MainboardID": MAINBOARD, "TimeStamp": 1_765_000_000})
        return 0, {}, False

    def _cmd_128(self, data: dict) -> tuple[int, dict, bool]:        # START_PRINT
        if self.print_status not in (IDLE, COMPLETE, CANCELLED):
            return 1, {}, False                                       # busy
        name = data.get("Filename", "")
        if name not in self.files:
            return 2, {}, False                                       # file not found
        self.filename, self.task_id = name.rsplit("/", 1)[-1], f"task-{len(self.history) + 1}"
        self.total_ticks, self.current_ticks, self.layer, self.total_layers = 3600.0, 0.0, 0, 100
        self.print_status = LEVELING if data.get("Calibration_switch") else PRINTING
        self._phase_ticks = 0
        return 0, {}, True

    def _cmd_129(self, data: dict) -> tuple[int, dict, bool]:        # SUSPEND_PRINT
        if self.print_status != PRINTING:
            return 1, {}, False
        self.print_status = PAUSED
        return 0, {}, True

    def _cmd_130(self, data: dict) -> tuple[int, dict, bool]:        # STOP_PRINT
        if self.print_status == LEVELING:                             # acked, applied once calibration ends (documented)
            self.deferred_stop = True
            return 0, {}, False
        if self.print_status not in (PRINTING, PAUSED, PAUSING, HEATING):
            return 1, {}, False
        self._end_task(CANCELLED)
        return 0, {}, True

    def _cmd_131(self, data: dict) -> tuple[int, dict, bool]:        # RESTORE_PRINT
        if self.print_status != PAUSED:
            return 1, {}, False
        self.print_status = PRINTING
        return 0, {}, True

    def _cmd_258(self, data: dict) -> tuple[int, dict, bool]:        # GET_FILE_LIST
        url = data.get("Url", "/local/")
        entries = []
        for path, f in sorted(self.files.items()):
            if path.startswith(url) and "/" not in path[len(url):]:
                entries.append({"name": path.replace("/local/", "/local//", 1), "type": 1, "CreateTime": f.get("CreateTime", 0),
                                "FileSize": len(f["data"]), "LayerHeight": 0, "TotalLayers": f.get("TotalLayers", 0),
                                "EstFilamentLength": f.get("EstFilamentLength", 0)})
        for d in sorted({p[len(url):].split("/", 1)[0] for p in self.files if p.startswith(url) and "/" in p[len(url):]}):
            entries.append({"name": f"{url}{d}", "type": 0, "CreateTime": 0, "FileSize": 0})
        return 0, {"FileList": entries}, False

    def _cmd_259(self, data: dict) -> tuple[int, dict, bool]:        # DELETE_FILE
        missing = [p for p in data.get("FileList", []) if p not in self.files]
        if missing:
            return 1, {"ErrData": missing}, False
        for p in data.get("FileList", []):
            del self.files[p]
        return 0, {}, False

    def _cmd_320(self, data: dict) -> tuple[int, dict, bool]:        # history ids
        return 0, {"HistoryData": [t["TaskId"] for t in self.history]}, False

    def _cmd_321(self, data: dict) -> tuple[int, dict, bool]:        # history details
        wanted = data.get("Id") or []
        return 0, {"HistoryDetailList": [t for t in self.history if t["TaskId"] in wanted]}, False

    def _cmd_386(self, data: dict) -> tuple[int, dict, bool]:        # EDIT_VIDEO_STREAMING
        self.video_enabled = bool(data.get("Enable"))
        return 0, {"VideoUrl": self.video_url if self.video_enabled else ""}, False

    def _cmd_401(self, data: dict) -> tuple[int, dict, bool]:        # EDIT_AXIS_NUMBER (jog)
        idx = "XYZ".index(str(data.get("Axis", "X")).upper()[:1])
        self.coords[idx] += float(data.get("Step", 0))
        return 0, {}, True

    def _cmd_402(self, data: dict) -> tuple[int, dict, bool]:        # EDIT_AXIS_ZERO (home)
        for axis in str(data.get("Axis", "XYZ")).upper():
            if axis in "XYZ":
                self.coords["XYZ".index(axis)] = 0.0
        return 0, {}, True

    def _cmd_403(self, data: dict) -> tuple[int, dict, bool]:        # EDIT_STATUS_DATA
        for key in ("TempTargetHotbed", "TempTargetNozzle", "TempTargetBox"):
            if key in data:
                self.temps[key] = float(data[key])
        for k, v in (data.get("TargetFanSpeed") or {}).items():
            self.fans[k] = int(v)
        light = data.get("LightStatus")
        if light is not None:
            self.second_light = int(bool(light.get("SecondLight")))
            # Documented firmware behaviour: LightStatus without RgbLight resets the accent to off.
            self.rgb = list(light["RgbLight"]) if "RgbLight" in light else ([0, 0, 0] if self.rgb is not None else None)
        return 0, {}, True

    # ------------------------------------------------------------------ the print moving on
    def _end_task(self, status: int) -> None:
        """The print ends (complete or cancelled): it joins the print history (Cmd 320/321), as a real task does."""
        if self.task_id:
            self.history.append(task(self.task_id, self.filename))
        self.print_status = status
        self._phase_ticks = 0

    def finish_calibration(self) -> None:
        """Bed calibration ends: a stop acked during it now takes effect, otherwise the print proper starts."""
        if self.deferred_stop:
            self._end_task(CANCELLED)
        else:
            self.print_status, self._phase_ticks = PRINTING, 0
        self.deferred_stop = False
        self.push_status()

    def finish_print(self) -> None:
        """The print completes (as captured: Filename/TaskId empty, CurrentTicks just short of TotalTicks)."""
        self._end_task(COMPLETE)
        self.current_ticks, self.layer = self.total_ticks * 0.994, self.total_layers
        self.filename, self.task_id = "", ""
        self.push_status()

    def step(self) -> None:
        """One autoplay step: calibration ends after `leveling_ticks`, a running print completes after `print_ticks`
        (a paused one waits), and a cancelled one drops back to standby after `cancel_ticks`."""
        with self._lock:
            if self.print_status not in (LEVELING, PRINTING, CANCELLED):
                return                                  # idle, paused, complete: nothing moves
            self._phase_ticks += 1
            if self.print_status == LEVELING and self._phase_ticks >= self.leveling_ticks:
                self.finish_calibration()
            elif self.print_status == PRINTING:
                self.current_ticks = self.total_ticks * min(1.0, self._phase_ticks / self.print_ticks)
                if self._phase_ticks >= self.print_ticks:
                    self.finish_print()
                else:
                    self.push_status()
            elif self.print_status == CANCELLED and self._phase_ticks >= self.cancel_ticks:
                self.go_idle()

    def _autoplay(self, tick: float) -> None:
        while not self._autoplay_stop.wait(tick):
            self.step()

    def go_idle(self) -> None:
        self.print_status, self.filename, self.task_id = IDLE, "", ""
        self.total_ticks = self.current_ticks = 0.0
        self.push_status()

    # ------------------------------------------------------------------ socket mode
    @contextlib.contextmanager
    def serve(self) -> Iterator[int]:
        """Serve the WebSocket on 127.0.0.1 (path /websocket). Yields the port."""
        from websockets.sync.server import serve

        def handler(conn: Any) -> None:
            if conn.request.path != "/websocket":
                conn.close(code=1008)
                return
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

        server = serve(handler, "127.0.0.1", 0)
        port = server.socket.getsockname()[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        player = None
        if self.autoplay_tick:
            self._autoplay_stop.clear()
            player = threading.Thread(target=self._autoplay, args=(self.autoplay_tick,), daemon=True)
            player.start()
        try:
            yield port
        finally:
            self._autoplay_stop.set()
            server.shutdown()
            self.drop()
            thread.join(timeout=5)
            if player is not None:
                player.join(timeout=5)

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

    # ------------------------------------------------------------------ HTTP side
    def http_post(self, url: str, data: dict | None = None, files: dict | None = None, **_: Any) -> httpx.Response:
        """POST /uploadFile/upload: one chunk of an SDCP chunked upload. The file appears in /local/ when the last chunk lands
        and the MD5 of the whole matches."""
        req = httpx.Request("POST", url)
        parts = urllib.parse.urlsplit(url)
        if parts.hostname != self.ip or parts.path != "/uploadFile/upload":
            return httpx.Response(404, content=b"not found", request=req)
        form = {k: str(v) for k, v in (data or {}).items()}
        self.uploads.append(form)
        name, stream, _ctype = (files or {})["File"]
        chunk = stream.read()
        offset, total, uid = int(form["Offset"]), int(form["TotalSize"]), form["Uuid"]
        if self.fail_upload_at is not None and offset == self.fail_upload_at:
            if self.upload_failure == "unreachable":
                raise httpx.ConnectError("connection refused", request=req)
            if self.upload_failure == "garbage":
                return httpx.Response(502, text="<html>Bad Gateway</html>", request=req)
            return httpx.Response(200, json={"code": "111111", "messages": [{"field": "common_field", "message": "error"}],
                                             "data": {}, "success": False}, request=req)
        buf = self._partial.setdefault(uid, bytearray())
        if offset != len(buf):
            return httpx.Response(200, json={"code": "111111", "success": False}, request=req)
        buf += chunk
        path = f"/local/{name}"
        self.files[path] = {"data": bytes(buf), "CreateTime": 1_765_000_000}      # a partial file exists on the printer too
        if len(buf) >= total:
            del self._partial[uid]
            if hashlib.md5(bytes(buf)).hexdigest() != form.get("S-File-MD5"):
                del self.files[path]
                return httpx.Response(200, json={"code": "111111", "success": False}, request=req)
        return httpx.Response(200, json={"code": "000000", "messages": None, "data": {}, "success": True}, request=req)

    def http_stream(self, method: str, url: str, headers: dict | None = None, **_: Any):
        req = httpx.Request(method, url)
        self.fetched.append(url)
        self.sent_headers.append(dict(headers or {}))
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parts.path)
        if parts.hostname == self.ip and parts.port == 3031 and path == "/video":
            if not self.video_enabled:                  # the camera server only listens once Cmd 386 enabled it (assumed)
                raise httpx.ConnectError("connection refused", request=req)
            part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8camera\xff\xd9\r\n"
            return _Ctx(httpx.Response(200, headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"},
                                       content=part * 3, request=req), self)
        if parts.hostname != self.ip or path not in self.http_files:
            resp = httpx.Response(404, content=b"not found", request=req)
        else:
            kind = "video/mp4" if path.endswith(".mp4") else "image/png" if path.endswith(".png") else "image/jpeg"
            resp = http_range.serve(req, self.http_files[path], kind, headers, honour_ranges=self.honour_ranges)
        return _Ctx(resp, self)


class _Ctx:
    def __init__(self, resp: httpx.Response, printer: VirtualSdcp) -> None:
        self.resp, self.printer = resp, printer

    def __enter__(self) -> httpx.Response:
        self.printer.open_streams += 1
        return self.resp

    def __exit__(self, *exc: Any) -> bool:
        self.printer.open_streams -= 1
        return False


def install(monkeypatch, printer: VirtualSdcp, **client_kwargs: Any):
    """A connected ElegooCentauriClient wired to `printer` in process (WebSocket + HTTP), with the printer's first status frame
    and attributes already delivered."""
    from app.plugins.elegoo_centauri.client import ElegooCentauriClient
    client = ElegooCentauriClient(ip_address=printer.ip, port=printer.port, **client_kwargs)
    printer.client = client
    client._ws = printer                          # type: ignore[assignment]
    monkeypatch.setattr(httpx, "stream", printer.http_stream)
    monkeypatch.setattr(httpx, "post", printer.http_post)
    printer.push_status()
    printer._cmd_1({})
    return client
