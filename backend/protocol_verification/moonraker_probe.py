"""A minimal, independent Moonraker client for the Snapmaker U1 contract suite (`test_u1_contract.py`).

It does not use `SnapmakerExtendedClient`'s transport: the contract checks the printer's wire behaviour, so a bug in the client
must not be able to hide a protocol difference. It speaks Moonraker's JSON-RPC 2.0 over the WebSocket in the client's envelope
(`{"jsonrpc", "method", "id", "params"}`, the API key in an `X-Api-Key` header), keeps the status model Moonraker pushes (the
subscribe result plus every `notify_status_update` diff), keeps every message (both directions, timestamped) and can write
them to a JSONL capture, and notes observations (`note(key, value)`) that it writes to a findings file as they come. HTTP goes
through the module-level `httpx.get/post/delete/stream`, as the client's does.
"""
from __future__ import annotations

import itertools
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import websocket


@dataclass
class Message:
    t: float                     # monotonic seconds since the probe was created
    direction: str               # "in" (printer -> us) or "out"
    data: dict[str, Any]

    @property
    def method(self) -> str:
        return str(self.data.get("method") or "")


@dataclass
class Reply:
    message: Message
    result: Any                  # the JSON-RPC `result` (None when the reply is an error)
    error: dict[str, Any] | None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class MoonrakerProbe:
    url: str                     # http://<host>:7125
    api_key: str | None = None
    capture: Path | None = None
    findings: Path | None = None  # rewritten on every note(), so an interrupted run keeps what it saw
    scale: float = 1.0            # multiplies every wait/observe window (the virtual-printer run shrinks them)
    messages: list[Message] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)
    status: dict[str, dict[str, Any]] = field(default_factory=dict)   # subscribe result + every diff since

    def __post_init__(self) -> None:
        self.url = self.url.rstrip("/")
        self._ws: websocket.WebSocket | None = None
        self._cond = threading.Condition()
        self._reader: threading.Thread | None = None
        self._closed = threading.Event()
        self._ids = itertools.count(1)
        self._subscribe_id: int | None = None      # the pending printer.objects.subscribe: its reply resets `status`
        self._t0 = time.monotonic()
        self._capture_fh = self.capture.open("a", encoding="utf-8") if self.capture else None

    # ------------------------------------------------------------------ connection
    @property
    def host(self) -> str:
        return urlparse(self.url).hostname or ""

    @property
    def ws_url(self) -> str:
        u = urlparse(self.url)
        return f"ws://{u.hostname}:{u.port or 7125}/websocket"

    def headers(self, key: str | None = None) -> dict[str, str]:
        k = self.api_key if key is None else key
        return {"X-Api-Key": k} if k else {}

    def open_socket(self, api_key: str | None = None, timeout: float = 10.0) -> websocket.WebSocket:
        """A bare WebSocket handshake (the client's URL and header); raises websocket.WebSocketBadStatusException on a refusal."""
        h = self.headers(api_key)
        return websocket.create_connection(self.ws_url, timeout=timeout, header=[f"{k}: {v}" for k, v in h.items()] or None)

    def connect(self, timeout: float = 10.0) -> MoonrakerProbe:
        self._ws = self.open_socket(timeout=timeout)
        self._ws.settimeout(0.5)
        self._closed.clear()
        self._reader = threading.Thread(target=self._read, name=f"moonraker-probe-{self.host}", daemon=True)
        self._reader.start()
        return self

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._closed.is_set()

    def close(self) -> None:
        ws, self._ws = self._ws, None
        self._closed.set()
        if ws is not None:
            try:
                ws.close(timeout=1)
            except Exception:
                pass
        if self._reader is not None:
            self._reader.join(timeout=3)
        if self._capture_fh is not None:
            self._capture_fh.close()
            self._capture_fh = None

    def _read(self) -> None:
        while not self._closed.is_set():
            ws = self._ws
            if ws is None:
                break
            try:
                text = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception:
                self._closed.set()               # the printer closed the link (or the network dropped)
                with self._cond:
                    self._cond.notify_all()
                break
            if not text:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                data = {"_unparsed": text if isinstance(text, str) else repr(text)}
            self._add(Message(time.monotonic() - self._t0, "in", data if isinstance(data, dict) else {"_value": data}))

    def _add(self, msg: Message) -> None:
        with self._cond:
            if msg.direction == "in" and msg.method == "notify_status_update":
                params = msg.data.get("params") or []
                if params and isinstance(params[0], dict):
                    self._merge(params[0])
            elif msg.direction == "in" and self._subscribe_id is not None and msg.data.get("id") == self._subscribe_id:
                # the subscription's snapshot, applied in arrival order: no diff after it can be lost
                res = msg.data.get("result")
                st = res.get("status") if isinstance(res, dict) else None
                if isinstance(st, dict):
                    self.status = json.loads(json.dumps(st))
                self._subscribe_id = None
            self.messages.append(msg)
            self._cond.notify_all()
            if self._capture_fh is not None and msg.method != "notify_proc_stat_update":     # once a second: noise
                self._capture_fh.write(json.dumps({"t": round(msg.t, 3), "dir": msg.direction, "msg": msg.data}) + "\n")
                self._capture_fh.flush()

    def _merge(self, diff: dict[str, Any]) -> None:
        for name, values in diff.items():
            if isinstance(values, dict):
                self.status.setdefault(name, {}).update(values)

    # ------------------------------------------------------------------ JSON-RPC
    def send(self, method: str, params: dict[str, Any] | None = None) -> int:
        """Send one request in the client's envelope; returns its id."""
        if self._ws is None:
            raise RuntimeError("probe is not connected")
        rid = next(self._ids)
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": rid}
        if params is not None:
            msg["params"] = params
        if method == "printer.objects.subscribe":
            with self._cond:
                self._subscribe_id = rid
        self._add(Message(time.monotonic() - self._t0, "out", msg))
        self._ws.send(json.dumps(msg))
        return rid

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> Reply | None:
        """Send and wait for the reply carrying the same id. None = no answer within `timeout` (unscaled)."""
        mark = self.mark()
        rid = self.send(method, params)
        m = self.wait_message(lambda x: x.direction == "in" and x.data.get("id") == rid and not x.method, timeout, since=mark,
                              unscaled=True)
        if m is None:
            return None
        err = m.data.get("error")
        return Reply(m, m.data.get("result"), err if isinstance(err, dict) else ({"raw": err} if err is not None else None))

    def subscribe(self, objects: dict[str, Any]) -> dict[str, Any]:
        """`printer.objects.subscribe`: its status becomes the base the following diffs are merged into."""
        reply = self.rpc("printer.objects.subscribe", {"objects": objects})
        assert reply is not None and reply.ok, f"printer.objects.subscribe failed: {reply and reply.error}"
        st = (reply.result or {}).get("status") if isinstance(reply.result, dict) else None
        assert isinstance(st, dict), f"printer.objects.subscribe result has no `status` object: {reply.result!r}"
        return st                                  # `status` was reset from it as the reply arrived (`_add`)

    # ------------------------------------------------------------------ waiting
    def mark(self) -> int:
        with self._cond:
            return len(self.messages)

    def since(self, mark: int) -> list[Message]:
        with self._cond:
            return list(self.messages[mark:])

    def notifications(self, method: str, since: int = 0) -> list[Message]:
        return [m for m in self.since(since) if m.direction == "in" and m.method == method]

    def wait_message(self, pred: Callable[[Message], bool], timeout: float, since: int | None = None,
                     unscaled: bool = False) -> Message | None:
        start = self.mark() if since is None else since
        deadline = time.monotonic() + (timeout if unscaled else self.s(timeout))
        idx = start
        with self._cond:
            while True:
                while idx < len(self.messages):
                    m = self.messages[idx]
                    idx += 1
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0 or (self._closed.is_set() and idx >= len(self.messages)):
                    return None
                self._cond.wait(min(left, 0.25))

    def get(self, obj: str, key: str, default: Any = None) -> Any:
        with self._cond:
            return (self.status.get(obj) or {}).get(key, default)

    def wait_status(self, pred: Callable[[dict[str, dict[str, Any]]], bool], timeout: float) -> bool:
        """Wait (scaled) until the merged status satisfies `pred`. Moonraker pushes every change of a subscribed object, so no
        polling: a change that never arrives is itself a finding."""
        deadline = time.monotonic() + self.s(timeout)
        with self._cond:
            while True:
                try:
                    if pred(self.status):
                        return True
                except (KeyError, TypeError, IndexError):
                    pass
                left = deadline - time.monotonic()
                if left <= 0 or self._closed.is_set():
                    return False
                self._cond.wait(min(left, 0.25))

    def s(self, seconds: float) -> float:
        return seconds * self.scale

    def observe(self, seconds: float) -> None:
        """Let `seconds` (scaled) pass while messages are recorded."""
        self._closed.wait(self.s(seconds))

    # ------------------------------------------------------------------ HTTP (Moonraker's port unless an absolute URL)
    def _u(self, route: str) -> str:
        return route if route.startswith("http") else f"{self.url}{route}"

    def http_get(self, route: str, /, **params: Any) -> httpx.Response:
        """GET with the key; `params` are the query (Moonraker's own names, `path=` included)."""
        return httpx.get(self._u(route), params=params or None, headers=self.headers(), timeout=30)

    def http_post(self, route: str, /, **params: Any) -> httpx.Response:
        return httpx.post(self._u(route), params=params or None, headers=self.headers(),
                          timeout=300)             # a script is answered when it ends, and can't be interrupted

    def http_delete(self, route: str) -> httpx.Response:
        return httpx.delete(self._u(route), headers=self.headers(), timeout=30)

    def gcode(self, script: str) -> httpx.Response:
        """`POST /printer/gcode/script` exactly as the client sends it (the script as a query parameter)."""
        return self.http_post("/printer/gcode/script", script=script)

    def upload(self, name: str, data: bytes) -> httpx.Response:
        """The client's `upload_file`: multipart `file`, form field `root=gcodes`."""
        return httpx.post(f"{self.url}/server/files/upload", files={"file": (name, data, "application/octet-stream")},
                          data={"root": "gcodes"}, headers=self.headers(), timeout=120)

    # ------------------------------------------------------------------ findings
    def note(self, key: str, value: Any) -> None:
        self.notes[key] = value
        print(f"  [observed] {key}: {value!r}")
        self.write_findings()

    def write_findings(self) -> None:
        if self.findings is None:
            return
        self.findings.write_text(json.dumps({"url": self.url, "observations": self.notes}, indent=2, default=str), encoding="utf-8")


def error_message(resp: httpx.Response) -> str:
    """Moonraker's error text from an HTTP error body (`{"error": {"message"}}`), or the raw body."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    err = body.get("error") if isinstance(body, dict) else None
    return str(err.get("message")) if isinstance(err, dict) else str(body)[:200]
