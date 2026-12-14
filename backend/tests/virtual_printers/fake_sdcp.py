"""An Elegoo SDCP V3 mainboard at the WebSocket + HTTP surface the Centauri client uses: requests go out over `client._ws.send`,
responses come back through `client._on_ws_message` in the spec's envelope (`sdcp/response/<MainboardID>`, the result in
`Data.Data.Ack`, the RequestID echoed with the printer's trailing `\\x01`). Print history follows the spec's Cmd 320 / 321
examples; the mainboard's HTTP server (port 3030) serves the timelapse and thumbnail files, honouring byte ranges.
https://github.com/cbd-tech/SDCP-Smart-Device-Control-Protocol-V3.0.0"""
from __future__ import annotations

import json
import urllib.parse
from typing import Any

import httpx

from . import http_range

MAINBOARD = "ffffffff"


def task(task_id: str, name: str, *, status: int = 1, video: str | None = None, thumb: str | None = None,
         begin: int = 1_765_000_000, end: int = 1_765_003_600) -> dict[str, Any]:
    """A Cmd 321 HistoryDetailList entry (spec field names)."""
    return {"Thumbnail": thumb or "", "TaskName": name, "BeginTime": begin, "EndTime": end, "TaskStatus": 1,
            "SliceInformation": {}, "AlreadyPrintLayer": 200, "TaskId": task_id, "MD5": "", "CurrentLayerTalVolume": 0,
            "TimeLapseVideoStatus": status, "TimeLapseVideoUrl": video or "", "ErrorStatusReason": 0}


class VirtualSdcp:
    def __init__(self, ip: str = "192.0.2.40", port: int = 3030) -> None:
        self.ip, self.port = ip, port
        self.history: list[dict[str, Any]] = []          # Cmd 321 entries, in Cmd 320 order
        self.http_files: dict[str, bytes] = {}           # URL path on the mainboard's HTTP server -> bytes
        self.requests: list[tuple[int, dict]] = []       # (Cmd, Data) as received
        self.fetched: list[str] = []                      # every URL the HTTP side was asked for
        self.honour_ranges = True
        self.sent_headers: list[dict] = []                # request headers of each HTTP fetch
        self.open_streams = 0                             # HTTP responses entered and not yet closed
        self.client: Any = None

    # --- WebSocket side ---
    def _answer(self, cmd: int, request_id: str, data: dict[str, Any]) -> None:
        self.client._on_ws_message(None, json.dumps({
            "Id": "x", "Topic": f"sdcp/response/{MAINBOARD}",
            "Data": {"Cmd": cmd, "Data": {"Ack": 0, **data}, "RequestID": request_id + "\x01", "MainboardID": MAINBOARD,
                     "TimeStamp": 1_765_000_000}}))

    def send(self, text: str) -> None:
        msg = json.loads(text)["Data"]
        cmd, data, rid = msg["Cmd"], msg.get("Data") or {}, msg["RequestID"]
        self.requests.append((cmd, data))
        if cmd == 320:
            self._answer(cmd, rid, {"HistoryData": [t["TaskId"] for t in self.history]})
        elif cmd == 321:
            wanted = data.get("Id") or []
            self._answer(cmd, rid, {"HistoryDetailList": [t for t in self.history if t["TaskId"] in wanted]})
        else:
            self._answer(cmd, rid, {})

    def close(self) -> None:
        pass

    # --- HTTP side ---
    def http_stream(self, method: str, url: str, headers: dict | None = None, **_: Any):
        req = httpx.Request(method, url)
        self.fetched.append(url)
        self.sent_headers.append(dict(headers or {}))
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parts.path)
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


def install(monkeypatch, printer: VirtualSdcp):
    """A connected ElegooCentauriClient wired to `printer` (WebSocket + HTTP)."""
    from app.plugins.elegoo_centauri.client import ElegooCentauriClient
    client = ElegooCentauriClient(ip_address=printer.ip, port=printer.port)
    printer.client = client
    client._ws = printer                          # type: ignore[assignment]
    with client._lock:
        client.state.connected = True
        client.state.mainboard_id = MAINBOARD
    monkeypatch.setattr(httpx, "stream", printer.http_stream)
    return client
