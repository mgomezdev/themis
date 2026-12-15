"""A minimal, independent SDCP V3 client for the Elegoo contract suite (`test_elegoo_contract.py`).

It deliberately does not use `ElegooCentauriClient`: the contract checks the printer's wire behaviour, and a bug in the
client must not be able to hide a protocol difference. It sends requests in the client's exact envelope, keeps every frame
it sees (both directions, timestamped) and can write them to a JSONL capture for debugging, and it notes observations
(`note(key, value)`) that it writes to a findings file as they come.
"""
from __future__ import annotations

import hashlib
import io
import json
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import websocket


@dataclass
class Frame:
    t: float                     # monotonic seconds since the probe connected
    direction: str               # "in" (printer -> us) or "out"
    data: dict[str, Any]

    @property
    def topic(self) -> str:
        return str(self.data.get("Topic") or "")

    @property
    def kind(self) -> str:
        """"status", "attributes", "response", "error", "notice"… from `sdcp/<kind>/<MainboardID>`; "" when absent."""
        parts = self.topic.split("/")
        return parts[1] if len(parts) > 1 and parts[0] == "sdcp" else ""


@dataclass
class Reply:
    frame: Frame
    ack: int | None              # None = no ack field found where the client looks
    ack_path: str                # where it was found, first of "Data.Result", "Data.Ack", "Data.Data.Ack" (client order)
    payload: dict[str, Any]      # Data.Data (the command's own answer)

    @property
    def on_error_topic(self) -> bool:
        return self.frame.kind == "error"


def status_of(frame: Frame) -> dict[str, Any] | None:
    """A status frame's `Status` object, at the top level only, as the client reads it (C-04 notes any other placement)."""
    s = frame.data.get("Status")
    return s if isinstance(s, dict) else None


def print_code(status: dict[str, Any]) -> int | None:
    pi = status.get("PrintInfo")
    v = pi.get("Status") if isinstance(pi, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def current_codes(status: dict[str, Any]) -> list:
    v = status.get("CurrentStatus")
    return v if isinstance(v, list) else []


@dataclass
class SdcpProbe:
    host: str
    port: int = 3030
    capture: Path | None = None
    scale: float = 1.0           # multiplies every wait/observe window (the virtual-printer run shrinks them)
    frames: list[Frame] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)
    mainboard_id: str = ""
    findings: Path | None = None  # rewritten on every note(), so an interrupted run keeps what it saw

    def __post_init__(self) -> None:
        self._ws: websocket.WebSocket | None = None
        self._cond = threading.Condition()
        self._reader: threading.Thread | None = None
        self._closed = threading.Event()
        self._t0 = time.monotonic()
        self._capture_fh = self.capture.open("a", encoding="utf-8") if self.capture else None

    # ------------------------------------------------------------------ connection
    @property
    def ws_url(self) -> str:
        return f"ws://{self.host}:{self.port}/websocket"

    @property
    def http_base(self) -> str:
        return f"http://{self.host}:{self.port}"

    def connect(self, timeout: float = 10.0) -> SdcpProbe:
        self._ws = websocket.create_connection(self.ws_url, timeout=timeout)
        self._ws.settimeout(0.5)
        self._closed.clear()
        self._reader = threading.Thread(target=self._read, name=f"sdcp-probe-{self.host}", daemon=True)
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
            self._add(Frame(time.monotonic() - self._t0, "in", data if isinstance(data, dict) else {"_value": data}))

    def _add(self, frame: Frame) -> None:
        if frame.direction == "in" and not self.mainboard_id:      # learnt where the client learns it
            d, attrs = frame.data.get("Data"), frame.data.get("Attributes")
            for mb in (frame.data.get("MainboardID"), attrs.get("MainboardID") if isinstance(attrs, dict) else None,
                       d.get("MainboardID") if isinstance(d, dict) else None):
                if isinstance(mb, str) and mb:
                    self.mainboard_id = mb
                    break
        with self._cond:
            self.frames.append(frame)
            self._cond.notify_all()
        if self._capture_fh is not None:
            self._capture_fh.write(json.dumps({"t": round(frame.t, 3), "dir": frame.direction, "frame": frame.data}) + "\n")
            self._capture_fh.flush()

    # ------------------------------------------------------------------ requests
    def send(self, cmd: int, data: dict[str, Any] | None = None) -> str:
        """Send one request in `ElegooCentauriClient`'s envelope; returns its RequestID."""
        if self._ws is None:
            raise RuntimeError("probe is not connected")
        request_id = uuid.uuid4().hex
        payload = {"Id": "", "Data": {"Cmd": cmd, "Data": data or {}, "RequestID": request_id,
                                      "MainboardID": self.mainboard_id, "TimeStamp": int(time.time()), "From": 1}}
        self._add(Frame(time.monotonic() - self._t0, "out", payload))
        self._ws.send(json.dumps(payload))
        return request_id

    def request(self, cmd: int, data: dict[str, Any] | None = None, timeout: float = 10.0) -> Reply | None:
        """Send and wait for the frame answering it (matched by RequestID, trailing \\x01 allowed). None = no answer."""
        mark = self.mark()
        rid = self.send(cmd, data)
        frame = self.wait_frame(lambda f: f.direction == "in" and _request_id(f) == rid, timeout=timeout, since=mark,
                                unscaled=True)
        if frame is None:
            return None
        d = frame.data.get("Data") if isinstance(frame.data.get("Data"), dict) else {}
        inner = d.get("Data") if isinstance(d.get("Data"), dict) else {}
        # The client's order: Data.Result, then Data.Ack, then Data.Data.Ack, coerced with int().
        found = [(path, holder[key]) for path, holder, key in
                 (("Data.Result", d, "Result"), ("Data.Ack", d, "Ack"), ("Data.Data.Ack", inner, "Ack")) if key in holder]
        if len({repr(v) for _p, v in found}) > 1:
            self.note(f"ack.conflict.cmd{cmd}", found)
        if not found:
            return Reply(frame, None, "", inner)
        path, v = found[0]
        try:
            ack = None if isinstance(v, bool) else int(v)
        except (TypeError, ValueError):
            ack = None
        if ack is not None and not isinstance(v, int):
            self.note(f"ack.not_an_int.cmd{cmd}", v)
        return Reply(frame, ack, path, inner)

    # ------------------------------------------------------------------ waiting
    def mark(self) -> int:
        with self._cond:
            return len(self.frames)

    def since(self, mark: int) -> list[Frame]:
        with self._cond:
            return list(self.frames[mark:])

    def wait_frame(self, pred: Callable[[Frame], bool], timeout: float, since: int | None = None,
                   unscaled: bool = False) -> Frame | None:
        """The first frame from `since` on (default: from now) that matches, waiting up to `timeout` seconds."""
        start = self.mark() if since is None else since
        deadline = time.monotonic() + (timeout if unscaled else self.s(timeout))
        idx = start
        with self._cond:
            while True:
                while idx < len(self.frames):
                    f = self.frames[idx]
                    idx += 1
                    if pred(f):
                        return f
                left = deadline - time.monotonic()
                if left <= 0 or (self._closed.is_set() and idx >= len(self.frames)):
                    return None
                self._cond.wait(min(left, 0.25))

    def statuses(self, since: int = 0) -> list[tuple[float, dict[str, Any]]]:
        return [(f.t, s) for f in self.since(since) if f.direction == "in" and (s := status_of(f)) is not None]

    def status(self, timeout: float = 10.0) -> dict[str, Any]:
        """A fresh status: ask (Cmd 0) and return the next status frame."""
        mark = self.mark()
        self.send(0, {})
        f = self.wait_frame(lambda fr: fr.direction == "in" and status_of(fr) is not None, timeout, since=mark,
                            unscaled=True)
        if f is None:
            raise AssertionError(f"no status frame within {timeout:.0f} s of GET_STATUS (Cmd 0)")
        s = status_of(f)
        assert s is not None
        return s

    def wait_status(self, pred: Callable[[dict[str, Any]], bool], timeout: float, poll: float = 2.0,
                    since: int | None = None) -> dict[str, Any] | None:
        """Wait (scaled) for a status frame matching `pred`, asking for one every `poll` seconds (scaled) in case the printer
        does not push. Every frame seen stays in `frames`, so the whole timeline can be inspected afterwards."""
        start = self.mark() if since is None else since
        deadline = time.monotonic() + self.s(timeout)
        idx = start
        next_poll = 0.0
        while True:
            now = time.monotonic()
            if now >= next_poll and self.connected:
                self.send(0, {})
                next_poll = now + max(self.s(poll), 0.05)
            f = self.wait_frame(lambda fr: fr.direction == "in" and (s := status_of(fr)) is not None and pred(s),
                                timeout=max(0.0, min(next_poll, deadline) - time.monotonic()), since=idx, unscaled=True)
            if f is not None:
                return status_of(f)
            idx = self.mark()
            if time.monotonic() >= deadline or not self.connected:
                return None

    def s(self, seconds: float) -> float:
        return seconds * self.scale

    def observe(self, seconds: float) -> None:
        """Let `seconds` (scaled) pass while frames are recorded."""
        self._closed.wait(self.s(seconds))

    # ------------------------------------------------------------------ HTTP side (port 3030 unless given)
    def upload(self, name: str, data: bytes, *, chunk: int = 1 << 20, md5: str | None = None,
               stop_after: int | None = None) -> list[httpx.Response]:
        """`ElegooCentauriClient.upload_file`'s chunked POSTs to /uploadFile/upload. `md5` overrides the whole-file MD5 sent;
        `stop_after` sends only that many chunks (an interrupted upload). Returns every chunk's response."""
        url = f"{self.http_base}/uploadFile/upload"
        digest = md5 or hashlib.md5(data).hexdigest()
        transfer = uuid.uuid4().hex
        out = []
        offset = 0
        while offset < len(data) or (not data and not out):
            if stop_after is not None and len(out) >= stop_after:
                break
            piece = data[offset:offset + chunk]
            out.append(httpx.post(url, data={"TotalSize": str(len(data)), "Uuid": transfer, "Offset": str(offset),
                                             "Check": "1", "S-File-MD5": digest},
                                  files={"File": (name, io.BytesIO(piece), "application/octet-stream")}, timeout=120.0))
            offset += len(piece)
            if not piece:
                break
        return out

    def tcp_open(self, port: int, timeout: float = 2.0) -> bool:
        try:
            with socket.create_connection((self.host, port), timeout=timeout):
                return True
        except OSError:
            return False

    # ------------------------------------------------------------------ findings
    def note(self, key: str, value: Any) -> None:
        self.notes[key] = value
        print(f"  [observed] {key}: {value!r}")
        self.write_findings()

    def write_findings(self) -> None:
        if self.findings is None:
            return
        self.findings.write_text(json.dumps({"host": self.host, "port": self.port, "mainboard_id": self.mainboard_id,
                                             "observations": self.notes}, indent=2, default=str), encoding="utf-8")


def _request_id(frame: Frame) -> str | None:
    d = frame.data.get("Data")
    rid = d.get("RequestID") if isinstance(d, dict) else None
    return rid.rstrip("\x01") if isinstance(rid, str) else None


def upload_ok(resp: httpx.Response) -> bool:
    """The client's success rule for one upload chunk: JSON `success: true` or `code "000000"`."""
    try:
        body = resp.json()
    except ValueError:
        return False
    return isinstance(body, dict) and (body.get("success") is True or body.get("code") == "000000")
