"""A Bambu printer's MQTT broker on a real socket, without the TLS layer: it accepts the login and records what is published.
`acks=False` (the default) is how the real printer behaves: a QoS 1 publish may never get its PUBACK."""
from __future__ import annotations

import json
import socket
import struct
import threading

_CONNECT, _PUBLISH, _SUBSCRIBE, _PINGREQ, _DISCONNECT = 1, 3, 8, 12, 14


class VirtualBambuBroker:
    def __init__(self, *, acks: bool = False, silent: bool = False) -> None:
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
                        published.append(json.loads(body[end + (2 if qos else 0):]))
                        if qos and self.acks:
                            conn.sendall(b"\x40\x02" + body[end:end + 2])
                    elif kind == _DISCONNECT:
                        self.goodbyes += 1
                        return
            except (OSError, IndexError):
                return


def install(monkeypatch, broker: VirtualBambuBroker) -> None:
    """Point `BambuMQTTClient` (any instance at 127.0.0.1) at `broker`, over plain TCP."""
    from app.plugins.bambu import client as bambu
    monkeypatch.setattr(bambu, "MQTT_PORT", broker.port)
    monkeypatch.setattr(bambu.mqtt.Client, "tls_set", lambda self, **kw: None)
    monkeypatch.setattr(bambu.mqtt.Client, "tls_insecure_set", lambda self, value: None)
