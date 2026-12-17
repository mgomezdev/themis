"""A virtual Bambu printer behind a minimal MQTT 3.1.1 broker on a real socket (plain TCP; the real printer adds TLS).

It encodes what `BambuMQTTClient` and the Bambu contract suite (`protocol_verification/test_bambu_contract.py`) assume about a
P1-series printer, so CI can run that suite, both transports, against it:

* credentials: LAN `bblp` + access code, cloud `u_<uid>` + token; anything else gets CONNACK 5. Only
  `device/<serial>/report` may be subscribed (anything else: SUBACK 0x80).
* `pushing.pushall` → one full `print.push_status`; afterwards only changed keys (P1 firmware sends deltas): the nozzle
  temperature drifts every tick, so a delta carrying only `nozzle_temper` arrives on its own, and every other tick an `ams`
  delta carries only `tray_now`.
* fans as 0–15 gear strings, `tray_color` as 8-hex RGBA, ids as strings, `lights_report` per light node.
* commands echo on the report topic with `sequence_id` and `result` (`info.get_version` with a module list); unknown ones are
  ignored. `print.gcode_line` understands M140 (bed target), M106 P1 (part fan), M400.
* `print.project_file` with `url: ftp://<name>` prints a file in the FTPS storage (`fake_bambu_ftps.VirtualBambuStorage`) or in
  `sd_files`: PREPARE → RUNNING → FINISH, as long as the archive's G4 dwells add up to, scaled by `time_scale`. Pause/resume/stop
  apply while printing; a stopped print ends FAILED.
* `http_get` answers the cloud's bound-device list (install with `monkeypatch.setattr(httpx, "get", printer.http_get)`).
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import socket
import struct
import threading
import time
import zipfile
from collections.abc import Iterator
from copy import deepcopy
from typing import Any

import httpx

SERIAL = "01P00A000000001"
ACCESS_CODE = "12345678"
UID = "1234567890"
TOKEN = "virtual-cloud-token"


# ------------------------------------------------------------------------------------------------------------- MQTT framing

def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _packet(kind: int, flags: int, body: bytes) -> bytes:
    return bytes([(kind << 4) | flags]) + _varint(len(body)) + body


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack("!H", len(b)) + b


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def _read_packet(sock: socket.socket) -> tuple[int, int, bytes]:
    first = _read_exact(sock, 1)[0]
    mult, length = 1, 0
    while True:
        b = _read_exact(sock, 1)[0]
        length += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    return first >> 4, first & 0x0F, _read_exact(sock, length) if length else b""


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.i = data, 0

    def u8(self) -> int:
        self.i += 1
        return self.data[self.i - 1]

    def u16(self) -> int:
        self.i += 2
        return struct.unpack("!H", self.data[self.i - 2:self.i])[0]

    def str(self) -> str:
        n = self.u16()
        self.i += n
        return self.data[self.i - n:self.i].decode()

    def rest(self) -> bytes:
        return self.data[self.i:]


class _Session:
    def __init__(self, sock: socket.socket) -> None:
        self.sock, self.lock, self.topics = sock, threading.Lock(), set()

    def send(self, data: bytes) -> None:
        with self.lock:
            self.sock.sendall(data)


# ------------------------------------------------------------------------------------------------------------ the printer

def _tray(i: int, kind: str, color: str) -> dict:
    return {"id": str(i), "tray_type": kind, "tray_sub_brands": f"{kind} Basic" if kind else "", "tray_color": color,
            "tray_info_idx": "GFA00" if kind else "", "tray_uuid": "0" * 32, "tag_uid": "0" * 16, "remain": 80 if kind else -1}


class VirtualBambu:
    def __init__(self, serial: str = SERIAL, access_code: str = ACCESS_CODE, uid: str = UID, token: str = TOKEN,
                 storage: Any = None) -> None:
        self.serial, self.access_code, self.uid, self.token = serial, access_code, uid, token
        self.storage = storage                       # a fake_bambu_ftps.VirtualBambuStorage (LAN uploads land there)
        self.sd_files: dict[str, bytes] = {}         # files "already on the printer" (the cloud print-file path)
        self.time_scale = 0.02                       # virtual print seconds → real seconds
        self.tick = 0.05
        self.state: dict[str, Any] = {
            "gcode_state": "IDLE", "stg_cur": 255, "print_type": "idle", "subtask_name": "", "gcode_file": "",
            "mc_percent": 0, "mc_remaining_time": 0, "layer_num": 0, "total_layer_num": 0, "print_error": 0,
            "nozzle_temper": 24.5, "nozzle_target_temper": 0.0, "bed_temper": 23.0, "bed_target_temper": 0.0,
            "chamber_temper": 5.0, "cooling_fan_speed": "0", "big_fan1_speed": "0", "big_fan2_speed": "0",
            "heatbreak_fan_speed": "0", "nozzle_diameter": "0.4", "wifi_signal": "-40dBm", "hms": [],
            "lights_report": [{"node": "chamber_light", "mode": "off"}],
            "ams": {"ams": [{"id": "0", "humidity": "4", "temp": "24.0",
                             "tray": [_tray(0, "PLA", "FFFFFFFF"), _tray(1, "PETG", "000000FF"), _tray(2, "", ""),
                                      _tray(3, "PLA", "FF0000FF")]}],
                    "tray_now": "255", "tray_tar": "255", "version": 3},
            "vt_tray": {"id": "254", "tray_type": "", "tray_color": "00000000", "tray_info_idx": ""},
        }
        self.requests: list[dict] = []               # every request received, in order
        self.started: list[str] = []                 # every file a project_file actually started
        self.rejected_connects = 0
        self._lock = threading.RLock()
        self._sessions: list[_Session] = []
        self._job: dict[str, Any] | None = None      # {"name", "seconds", "t", "phase"}
        self._stop = threading.Event()
        self._drift = 0

    # ---- broker -----------------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def serve(self) -> Iterator[int]:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.2)
        threads = [threading.Thread(target=self._accept, args=(srv,), daemon=True),
                   threading.Thread(target=self._ticker, daemon=True)]
        for t in threads:
            t.start()
        try:
            yield srv.getsockname()[1]
        finally:
            self._stop.set()
            srv.close()
            for s in list(self._sessions):
                with contextlib.suppress(OSError):
                    s.sock.close()
            for t in threads:
                t.join(2)

    def _accept(self, srv: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = srv.accept()
            except (TimeoutError, OSError):
                continue
            threading.Thread(target=self._session, args=(sock,), daemon=True).start()

    def _credentials_ok(self, user: str | None, password: str | None) -> bool:
        return (user, password) in (("bblp", self.access_code), (f"u_{self.uid}", self.token))

    def _session(self, sock: socket.socket) -> None:
        s = _Session(sock)
        try:
            kind, _flags, body = _read_packet(sock)
            if kind != 1:
                return
            r = _Reader(body)
            r.str(), r.u8()                                            # protocol name, level
            flags = r.u8()
            r.u16()                                                    # keepalive
            r.str()                                                    # client id
            if flags & 0x04:
                r.str(), r.str()                                       # will topic, will message
            user = r.str() if flags & 0x80 else None
            password = r.str() if flags & 0x40 else None
            if not self._credentials_ok(user, password):
                self.rejected_connects += 1
                s.send(_packet(2, 0, b"\x00\x05"))
                return
            s.send(_packet(2, 0, b"\x00\x00"))
            with self._lock:
                self._sessions.append(s)
            while not self._stop.is_set():
                kind, flags, body = _read_packet(sock)
                if kind == 3:                                          # PUBLISH
                    r = _Reader(body)
                    topic = r.str()
                    qos = (flags >> 1) & 3
                    if qos:
                        pid = r.u16()
                        s.send(_packet(4, 0, struct.pack("!H", pid)))
                    if topic == f"device/{self.serial}/request":
                        try:
                            payload = json.loads(r.rest())
                        except ValueError:
                            continue
                        if isinstance(payload, dict):
                            self._handle(payload)
                elif kind == 8:                                        # SUBSCRIBE
                    r = _Reader(body)
                    pid, codes = r.u16(), bytearray()
                    while r.i < len(body):
                        topic, _qos = r.str(), r.u8()
                        if topic == f"device/{self.serial}/report":
                            s.topics.add(topic)
                            codes.append(0)                            # granted at QoS 0
                        else:
                            codes.append(0x80)
                    s.send(_packet(9, 0, struct.pack("!H", pid) + bytes(codes)))
                elif kind == 10:                                       # UNSUBSCRIBE
                    s.send(_packet(11, 0, body[:2]))
                elif kind == 12:                                       # PINGREQ
                    s.send(_packet(13, 0, b""))
                elif kind == 14:                                       # DISCONNECT
                    return
        except (ConnectionError, OSError, IndexError, struct.error):
            return
        finally:
            with self._lock:
                if s in self._sessions:
                    self._sessions.remove(s)
            with contextlib.suppress(OSError):
                sock.close()

    def _report(self, payload: dict) -> None:
        topic = f"device/{self.serial}/report"
        data = _packet(3, 0, _str(topic) + json.dumps(payload).encode())
        with self._lock:
            sessions = [s for s in self._sessions if topic in s.topics]
        for s in sessions:
            with contextlib.suppress(OSError):
                s.send(data)

    # ---- the printer ------------------------------------------------------------------------------------------------
    def _set(self, **changes: Any) -> None:
        """Apply changes and push only the keys whose value changed (a P1 delta report)."""
        with self._lock:
            delta = {k: v for k, v in changes.items() if self.state.get(k) != v}
            self.state.update(delta)
        if delta:
            self._report({"print": {"command": "push_status", "msg": 1, "sequence_id": "0", **deepcopy(delta)}})

    def _echo(self, section: str, req: dict, result: str = "success", **extra: Any) -> None:
        self._report({section: {**req, "result": result, **extra}})

    def _handle(self, payload: dict) -> None:
        with self._lock:
            self.requests.append(payload)
        section, req = next(iter(payload.items()))
        if not isinstance(req, dict):
            return
        cmd = req.get("command")
        if section == "pushing" and cmd == "pushall":
            with self._lock:
                full = deepcopy(self.state)
            self._report({"print": {"command": "push_status", "msg": 0, "sequence_id": str(req.get("sequence_id", "0")), **full}})
        elif section == "info" and cmd == "get_version":
            self._echo("info", req, module=[{"name": "ota", "sw_ver": "01.04.00.00", "hw_ver": "", "sn": self.serial},
                                             {"name": "mc", "sw_ver": "00.00.24.27", "hw_ver": "MC07", "sn": "virtual-mc"},
                                             {"name": "ams/0", "sw_ver": "00.00.06.40", "hw_ver": "AMS08", "sn": "virtual-ams"}])
        elif section == "system" and cmd == "ledctrl":
            node, mode = req.get("led_node"), req.get("led_mode")
            with self._lock:
                lights = deepcopy(self.state["lights_report"])
            if any(e["node"] == node for e in lights):
                self._set(lights_report=[{**e, "mode": mode} if e["node"] == node else e for e in lights])
            self._echo("system", req)
        elif section == "print":
            self._print_command(cmd, req)

    def _print_command(self, cmd: Any, req: dict) -> None:
        with self._lock:
            state = self.state["gcode_state"]
        busy = state in ("PREPARE", "RUNNING", "PAUSE")
        if cmd == "gcode_line":
            for line in str(req.get("param") or "").splitlines():
                if m := re.match(r"\s*M140\s+S(\d+(?:\.\d+)?)", line):
                    self._set(bed_target_temper=float(m.group(1)))
                elif m := re.match(r"\s*M106\s+P1\s+S(\d+)", line):
                    self._set(cooling_fan_speed=str(round(min(255, int(m.group(1))) / 255 * 15)))
            self._echo("print", req)
        elif cmd == "project_file":
            name = str(req.get("url") or "").removeprefix("ftp://").lstrip("/")
            data = (self.storage.files.get(name) if self.storage is not None else None) or self.sd_files.get(name)
            if busy or data is None:
                self._echo("print", req, result="fail", reason="busy" if busy else "file not found")
                if data is None and not busy:
                    self._set(print_error=0x0500C010)
                return
            seconds = self._dwell_seconds(data, str(req.get("param") or ""))
            with self._lock:
                self._job = {"name": name, "seconds": seconds, "t": time.monotonic(), "phase": "PREPARE", "elapsed": 0.0}
                self.started.append(name)
            self._set(gcode_state="PREPARE", print_type="local", subtask_name=name.removesuffix(".gcode.3mf").removesuffix(".3mf"),
                      gcode_file=str(req.get("param") or ""), mc_percent=0, print_error=0, stg_cur=2)
            self._echo("print", req)
        elif cmd in ("pause", "resume", "stop"):
            job = self._job
            if job is None or not busy:
                self._echo("print", req, result="fail", reason="no print")
                return
            if cmd == "pause" and state == "RUNNING":
                job["phase"] = "PAUSE"
                self._set(gcode_state="PAUSE")
            elif cmd == "resume" and state == "PAUSE":
                job["phase"], job["t"] = "RUNNING", time.monotonic()
                self._set(gcode_state="RUNNING")
            elif cmd == "stop":
                with self._lock:
                    self._job = None
                self._set(gcode_state="FAILED", stg_cur=255, print_type="idle")
            self._echo("print", req)
        # anything else: ignored, as the firmware does with commands it does not know

    @staticmethod
    def _dwell_seconds(data: bytes, plate: str) -> float:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                gcode = z.read(plate or "Metadata/plate_1.gcode").decode("utf-8", "replace")
        except (zipfile.BadZipFile, KeyError):
            return 60.0
        ms = sum(int(m.group(1)) for m in re.finditer(r"^G4 P(\d+)", gcode, re.M))
        return ms / 1000 or 60.0

    def _ticker(self) -> None:
        while not self._stop.wait(self.tick):
            self._drift ^= 1
            self._set(nozzle_temper=24.5 + 0.1 * self._drift)        # a delta with only the nozzle temperature
            if self._drift:                                           # an `ams` delta with only `tray_now`, no unit list
                with self._lock:
                    now_tray = "0" if self.state["ams"]["tray_now"] == "255" else "255"
                    self.state["ams"]["tray_now"] = now_tray
                self._report({"print": {"command": "push_status", "msg": 1, "sequence_id": "0", "ams": {"tray_now": now_tray}}})
            job = self._job
            if job is None:
                continue
            now = time.monotonic()
            if job["phase"] == "PREPARE" and now - job["t"] > 0.3:
                job["phase"], job["t"] = "RUNNING", now
                self._set(gcode_state="RUNNING", stg_cur=0)
            elif job["phase"] == "RUNNING" and job is self._job:
                job["elapsed"] += now - job["t"]
                job["t"] = now
                total = max(1.0, job["seconds"] * self.time_scale)
                pct = min(100, int(job["elapsed"] / total * 100))
                if pct >= 100:
                    with self._lock:
                        self._job = None
                    self._set(gcode_state="FINISH", mc_percent=100, mc_remaining_time=0, stg_cur=255)
                else:
                    self._set(mc_percent=pct, mc_remaining_time=max(0, int((total - job["elapsed"]) / self.time_scale / 60)))

    # ---- the cloud's HTTP API -----------------------------------------------------------------------------------------
    def http_get(self, url: str, headers: dict | None = None, **_: Any) -> httpx.Response:
        req = httpx.Request("GET", url)
        if (headers or {}).get("Authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"message": "unauthorized"}, request=req)
        if url.endswith("/v1/iot-service/api/user/bind"):
            return httpx.Response(200, request=req, json={"message": "success", "devices": [
                {"dev_id": self.serial, "name": "Virtual P1S", "online": True, "print_status": "ACTIVE",
                 "dev_model_name": "C12", "dev_product_name": "P1S", "dev_access_code": self.access_code,
                 "nozzle_diameter": 0.4}]})
        if url.endswith("/v1/design-user-service/my/preference"):
            return httpx.Response(200, request=req, json={"uid": int(self.uid), "name": "virtual"})
        return httpx.Response(404, json={"message": "not found"}, request=req)
