"""A minimal, independent Bambu MQTT client for the Bambu contract suite (`test_bambu_contract.py`).

It does not use `BambuMQTTClient`'s connection: the contract checks the printer's wire behaviour, so a bug in the client must not
be able to hide a protocol difference. It speaks the same MQTT the client does (topics `device/<serial>/report` and
`device/<serial>/request`, JSON payloads) over one of two transports:

  lan    the printer itself, `<ip>:8883`, TLS with the printer's self-signed certificate (not verified), user `bblp`, password
         the access code from the printer's screen. What `BambuMQTTClient` uses today.
  cloud  Bambu's broker (`us.mqtt.bambulab.com:8883`, `cn.mqtt.bambulab.com` in China), TLS verified, user `u_<user id>`,
         password a Bambu account access token (see `bambu_cloud.py`). Themis has no cloud transport yet: this is what one
         would use.

It keeps every message (both directions, timestamped) and can write them to a JSONL capture (credentials never appear in it:
they travel in the MQTT CONNECT, which is not captured), keeps the merged report the printer pushes (a `pushall` answer plus
every later delta, merged key by key under each top-level section), and notes observations (`note(key, value)`) that it writes
to a findings file as they come.
"""
from __future__ import annotations

import itertools
import json
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

# MQTT 3.1.1 CONNACK return codes (paho reports these as `rc` in on_connect)
CONNACK = {0: "accepted", 1: "bad protocol version", 2: "client id rejected", 3: "server unavailable",
           4: "bad username or password", 5: "not authorised"}


@dataclass
class Message:
    t: float                     # monotonic seconds since the probe was created
    direction: str               # "in" (printer -> us) or "out"
    topic: str
    data: dict[str, Any]

    def section(self) -> str:
        """The top-level key of a Bambu payload (`print`, `info`, `system`, `pushing`, ...), or "" for anything else."""
        return next(iter(self.data), "") if len(self.data) == 1 else ""

    def body(self) -> dict[str, Any]:
        b = self.data.get(self.section())
        return b if isinstance(b, dict) else {}

    @property
    def command(self) -> str:
        return str(self.body().get("command") or "")


@dataclass
class BambuProbe:
    host: str
    serial: str
    username: str
    password: str
    port: int = 8883
    tls: str | None = "insecure"  # "insecure" (LAN: self-signed), "verify" (cloud), None (plain TCP: the virtual printer)
    transport: str = "lan"
    capture: Path | None = None
    findings: Path | None = None  # rewritten on every note(), so an interrupted run keeps what it saw
    scale: float = 1.0            # multiplies every wait/observe window (the virtual-printer run shrinks them)
    keepalive: int = 60
    messages: list[Message] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)
    report: dict[str, dict[str, Any]] = field(default_factory=dict)    # merged state per section ("print", "info", ...)

    def __post_init__(self) -> None:
        self._cond = threading.Condition()
        self._client: mqtt.Client | None = None
        self._ids = itertools.count(1)
        self._t0 = time.monotonic()
        self._capture_fh = self.capture.open("a", encoding="utf-8") if self.capture else None
        self.connack_rc: int | None = None
        self.suback_qos: list[int] | None = None
        self.disconnects: list[tuple[float, int]] = []     # (t, rc) for every drop the probe saw

    # ------------------------------------------------------------------ topics
    @property
    def report_topic(self) -> str:
        return f"device/{self.serial}/report"

    @property
    def request_topic(self) -> str:
        return f"device/{self.serial}/request"

    # ------------------------------------------------------------------ connection
    def _new_client(self, username: str, password: str) -> mqtt.Client:
        c = mqtt.Client(client_id=f"themis-contract-{next(self._ids)}-{int(time.time() * 1000) % 100000}")
        c.username_pw_set(username, password)
        if self.tls == "insecure":
            c.tls_set(cert_reqs=ssl.CERT_NONE)
            c.tls_insecure_set(True)
        elif self.tls == "verify":
            c.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        return c

    def connect(self, timeout: float = 15.0) -> BambuProbe:
        """Connect, subscribe to the report topic and wait for the SUBACK. Raises if either is refused."""
        c = self._new_client(self.username, self.password)
        connected, subscribed = threading.Event(), threading.Event()

        def on_connect(cl, _u, _flags, rc):
            self.connack_rc = rc
            connected.set()
            if rc == 0:
                cl.subscribe(self.report_topic, qos=1)

        def on_subscribe(_cl, _u, _mid, granted):
            self.suback_qos = list(granted)
            subscribed.set()

        def on_disconnect(_cl, _u, rc):
            self.disconnects.append((round(time.monotonic() - self._t0, 3), rc))

        c.on_connect, c.on_subscribe, c.on_disconnect, c.on_message = on_connect, on_subscribe, on_disconnect, self._on_message
        c.connect(self.host, self.port, keepalive=self.keepalive)
        c.loop_start()
        self._client = c
        if not connected.wait(timeout):
            raise ConnectionError(f"no CONNACK from {self.host}:{self.port} within {timeout} s")
        if self.connack_rc != 0:
            raise ConnectionError(f"CONNACK {self.connack_rc} ({CONNACK.get(self.connack_rc or 0, '?')})")
        if not subscribed.wait(timeout):
            raise ConnectionError(f"no SUBACK for {self.report_topic} within {timeout} s")
        return self

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected()

    def reconnect(self, timeout: float = 15.0) -> None:
        self.close(keep_capture=True)
        self.connect(timeout)

    def close(self, keep_capture: bool = False) -> None:
        if self._client is not None:
            self._client.disconnect()
            self._client.loop_stop()
            self._client = None
        if not keep_capture and self._capture_fh is not None:
            self._capture_fh.close()
            self._capture_fh = None

    def try_connect(self, username: str, password: str, timeout: float = 15.0, hold: float = 0.0) -> dict[str, Any]:
        """A separate short-lived connection with the given credentials (wrong-credential and second-session checks): returns
        `{"rc": CONNACK code or None, "dropped": bool, "error": str | None}`. With `hold` it stays connected that long first."""
        c = self._new_client(username, password)
        got, out = threading.Event(), {"rc": None, "dropped": False, "error": None}

        def on_connect(_cl, _u, _flags, rc):
            out["rc"] = rc
            got.set()

        def on_disconnect(_cl, _u, rc):
            out["dropped"] = True
            got.set()

        c.on_connect, c.on_disconnect = on_connect, on_disconnect
        try:
            c.connect(self.host, self.port, keepalive=30)
            c.loop_start()
            got.wait(timeout)
            if out["rc"] == 0 and hold:
                time.sleep(self.s(hold))
        except Exception as exc:       # a refused TLS handshake or a closed socket is also a refusal
            out["error"] = repr(exc)
        finally:
            try:
                c.disconnect()
                c.loop_stop()
            except Exception:
                pass
        return out

    # ------------------------------------------------------------------ messages
    def _on_message(self, _cl, _u, msg: mqtt.MQTTMessage) -> None:
        try:
            data = json.loads(msg.payload)
        except Exception:
            data = {"_unparsed": msg.payload[:200].decode("utf-8", "replace")}
        if not isinstance(data, dict):
            data = {"_non_object": data}
        self._add(Message(time.monotonic() - self._t0, "in", msg.topic, data))

    def _add(self, msg: Message) -> None:
        with self._cond:
            self.messages.append(msg)
            if msg.direction == "in" and msg.topic == self.report_topic:
                for section, body in msg.data.items():
                    if isinstance(body, dict):
                        self.report.setdefault(section, {}).update(body)
            self._cond.notify_all()
        if self._capture_fh is not None:
            self._capture_fh.write(json.dumps({"t": round(msg.t, 3), "dir": msg.direction, "topic": msg.topic,
                                               "msg": msg.data}) + "\n")
            self._capture_fh.flush()

    def publish(self, payload: dict[str, Any]) -> int:
        """Publish on the request topic (QoS 1, as the client does). Returns the mark before it, for `wait_message(since=)`."""
        assert self._client is not None, "not connected"
        mark = self.mark()
        self._add(Message(time.monotonic() - self._t0, "out", self.request_topic, payload))
        self._client.publish(self.request_topic, json.dumps(payload), qos=1)
        return mark

    def sequence_id(self) -> str:
        return str(20000 + next(self._ids))

    def request(self, section: str, command: str, timeout: float = 10.0, **fields: Any) -> Message | None:
        """Publish `{section: {command, sequence_id, **fields}}` and wait for the printer's echo of it on the report topic (same
        section, command and sequence_id). None when nothing came back."""
        seq = self.sequence_id()
        mark = self.publish({section: {"command": command, "sequence_id": seq, **fields}})
        return self.wait_message(lambda m: m.direction == "in" and m.section() == section and m.command == command
                                 and str(m.body().get("sequence_id")) == seq, timeout, since=mark)

    def pushall(self, timeout: float = 15.0) -> Message | None:
        """Ask for the full report and wait for it: a `print.push_status` that carries `gcode_state` (deltas usually do not)."""
        mark = self.publish({"pushing": {"command": "pushall", "version": 1, "push_target": 1, "sequence_id": self.sequence_id()}})
        return self.wait_message(lambda m: m.direction == "in" and m.section() == "print" and m.command == "push_status"
                                 and "gcode_state" in m.body(), timeout, since=mark)

    def mark(self) -> int:
        with self._cond:
            return len(self.messages)

    def since(self, mark: int) -> list[Message]:
        with self._cond:
            return list(self.messages[mark:])

    def reports(self, since: int = 0) -> list[Message]:
        return [m for m in self.since(since) if m.direction == "in" and m.topic == self.report_topic]

    def wait_message(self, pred: Callable[[Message], bool], timeout: float, since: int | None = None) -> Message | None:
        start = self.mark() if since is None else since
        deadline = time.monotonic() + self.s(timeout)
        with self._cond:
            while True:
                for m in self.messages[start:]:
                    if pred(m):
                        return m
                start = len(self.messages)
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(min(left, 0.5))

    def get(self, key: str, default: Any = None, section: str = "print") -> Any:
        with self._cond:
            return (self.report.get(section) or {}).get(key, default)

    def wait_report(self, pred: Callable[[dict[str, Any]], bool], timeout: float, section: str = "print") -> bool:
        """Wait until the merged report section satisfies `pred`."""
        deadline = time.monotonic() + self.s(timeout)
        with self._cond:
            while True:
                if pred(dict(self.report.get(section) or {})):
                    return True
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 0.5))

    def s(self, seconds: float) -> float:
        return seconds * self.scale

    def observe(self, seconds: float) -> None:
        time.sleep(self.s(seconds))

    # ------------------------------------------------------------------ findings
    def note(self, key: str, value: Any) -> None:
        self.notes[key] = value
        print(f"  [{key}] {json.dumps(value, default=str)[:400]}")
        self.write_findings()

    def write_findings(self) -> None:
        if self.findings is None:
            return
        self.findings.write_text(json.dumps({"transport": self.transport, "broker": f"{self.host}:{self.port}",
                                             "serial": self.serial, "observations": self.notes}, indent=2, default=str),
                                 encoding="utf-8")
