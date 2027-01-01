"""A Bambu printer's MQTT broker on a real socket, without the TLS layer: it accepts the login and records what is published.
`acks=False` (the default) is how the real printer behaves: a QoS 1 publish may never get its PUBACK.

With a `report` it also answers like a P1S (firmware 01.07.00.00): `pushall` gives the whole report, and `ams_filament_setting` gives the
sent message back with a `result` and changes that tray. Each slot-write answer can be made to fail with `slot_writes`."""
from __future__ import annotations

import copy
import json
import socket
import struct
import threading
from typing import Literal

_CONNECT, _PUBLISH, _SUBSCRIBE, _PINGREQ, _DISCONNECT = 1, 3, 8, 12, 14


class VirtualBambuBroker:
    def __init__(self, *, acks: bool = False, silent: bool = False, report: dict | None = None) -> None:
        self.report = copy.deepcopy(report)               # the `print` object of the printer's full status, changed by slot writes
        self.slot_writes: Literal["accept", "refuse", "ignore"] = "accept"
        self.acks = acks
        self.silent = silent                              # accept TCP but never answer the login
        self.sessions: list[list[dict]] = []              # per accepted login, the payloads published in it
        self.goodbyes = 0                                 # DISCONNECT packets received
        self._conns: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def drop(self) -> None:
        """Cut every open connection, as a network drop does."""
        for conn in self._conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._conns.clear()

    def close(self) -> None:
        try:
            self._listener.shutdown(socket.SHUT_RDWR)      # a blocked accept() would keep the port open past close()
        except OSError:
            pass
        self._listener.close()
        self.drop()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            self._conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        published: list[dict] = []
        with conn, conn.makefile("rb") as stream:
            try:
                while head := stream.read(1):
                    kind, length, shift = head[0] >> 4, 0, 0
                    while True:
                        byte = stream.read(1)[0]
                        length |= (byte & 0x7F) << shift
                        shift += 7
                        if not byte & 0x80:
                            break
                    body = stream.read(length)
                    if kind == _CONNECT and not self.silent:
                        self.sessions.append(published)
                        conn.sendall(b"\x20\x02\x00\x00")
                    elif kind == _SUBSCRIBE:
                        conn.sendall(b"\x90\x03" + body[:2] + b"\x01")
                    elif kind == _PINGREQ:
                        conn.sendall(b"\xd0\x00")
                    elif kind == _PUBLISH:
                        end = 2 + struct.unpack("!H", body[:2])[0]
                        qos = head[0] >> 1 & 3
                        message = json.loads(body[end + (2 if qos else 0):])
                        published.append(message)
                        if self.report is not None:
                            self._answer(conn, message)
                        if qos and self.acks:
                            conn.sendall(b"\x40\x02" + body[end:end + 2])
                    elif kind == _DISCONNECT:
                        self.goodbyes += 1
                        return
            except (OSError, IndexError):
                return

    def _answer(self, conn: socket.socket, message: dict) -> None:
        if (message.get("pushing") or {}).get("command") == "pushall":
            self._send(conn, {"print": {**self.report, "command": "push_status", "sequence_id": "1"}})
        sent = message.get("print") or {}
        if sent.get("command") != "ams_filament_setting" or self.slot_writes == "ignore":
            return
        if self.slot_writes == "refuse":
            self._send(conn, {"print": {**sent, "result": "fail", "reason": "not allowed"}})
            return
        fields = {k: sent[k] for k in ("tray_info_idx", "tray_type", "tray_color")}
        self.tray(sent).update(fields, nozzle_temp_min=str(sent["nozzle_temp_min"]), nozzle_temp_max=str(sent["nozzle_temp_max"]))
        self._send(conn, {"print": {**sent, "result": "success", "reason": "success"}})

    def tray(self, sent: dict) -> dict:
        """The tray of the report that a slot write names."""
        if sent["ams_id"] == 255:
            return self.report["vt_tray"]
        unit = next(u for u in self.report["ams"]["ams"] if u["id"] == str(sent["ams_id"]))
        return next(t for t in unit["tray"] if t["id"] == str(sent["tray_id"]))

    @staticmethod
    def _send(conn: socket.socket, message: dict) -> None:
        topic, payload = b"device/X/report", json.dumps(message).encode()
        body = struct.pack("!H", len(topic)) + topic + payload
        length, head = len(body), bytearray([_PUBLISH << 4])
        while True:
            length, byte = length >> 7, length & 0x7F
            head.append(byte | (0x80 if length else 0))
            if not length:
                break
        conn.sendall(bytes(head) + body)


def install(monkeypatch, broker: VirtualBambuBroker) -> None:
    """Point `BambuMQTTClient` (any instance at 127.0.0.1) at `broker`, over plain TCP."""
    from app.plugins.bambu import client as bambu
    monkeypatch.setattr(bambu, "MQTT_PORT", broker.port)
    monkeypatch.setattr(bambu.mqtt.Client, "tls_set", lambda self, **kw: None)
    monkeypatch.setattr(bambu.mqtt.Client, "tls_insecure_set", lambda self, value: None)


def ams_report(**over) -> dict:
    """A P1S with one AMS: a described PLA, a spool nobody has described yet, an empty slot, and a Bambu spool with its tag."""
    tray = {"tag_uid": "0" * 16, "tray_uuid": "0" * 32, "tray_sub_brands": "", "cali_idx": -1}
    return {
        "gcode_state": "FINISH", "nozzle_diameter": "0.4",
        "ams": {"tray_exist_bits": "b", "tray_now": "255", "ams": [{"id": "0", "tray": [
            {**tray, "id": "0", "tray_type": "PLA", "tray_color": "FFFFFFFF", "tray_info_idx": "GFSNL02",
             "nozzle_temp_min": "205", "nozzle_temp_max": "245"},
            {**tray, "id": "1"},
            {"id": "2"},
            {**tray, "id": "3", "tray_type": "PETG", "tray_color": "000000FF", "tray_info_idx": "GFG00", "tag_uid": "A1B2C3D4E5F60708",
             "tray_uuid": "A1B2C3D4" * 4},
        ]}]},
        "vt_tray": {**tray, "id": "254", "tray_type": "", "tray_color": "00000000", "tray_info_idx": ""},
        **over}
