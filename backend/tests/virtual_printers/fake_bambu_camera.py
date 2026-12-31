"""A P1/A1 camera port (:6000) without the TLS layer: an 80-byte login, then `frames` behind 16-byte headers, then silence."""
from __future__ import annotations

import asyncio
import struct

ACCESS_CODE = "12345678"


class VirtualBambuCamera:
    def __init__(self, frames: list[bytes], access_code: str = ACCESS_CODE) -> None:
        self.frames = frames
        self.access_code = access_code
        self.repeat_every: float | None = None            # keep re-sending the last frame, this many seconds apart
        self.hang_up = False                              # close the connection after the frames
        self.logins: list[tuple[str, str]] = []
        self.closed = asyncio.Event()                     # a logged-in client hung up
        self.port = 0
        self._server: asyncio.Server | None = None

    async def __aenter__(self) -> VirtualBambuCamera:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    async def stop(self) -> None:
        if self._server:
            self._server.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            size, kind, _flags, _zero, user, code = struct.unpack("<4I32s32s", await reader.readexactly(80))
            login = user.rstrip(b"\0").decode(), code.rstrip(b"\0").decode()
            self.logins.append(login)
            if (size, kind) != (0x40, 0x3000) or login != ("bblp", self.access_code):
                return
            for jpeg in self.frames:
                writer.write(struct.pack("<4I", len(jpeg), 0, 1, 0) + jpeg)
            await writer.drain()
            if self.hang_up:
                return
            while self.repeat_every and not reader.at_eof():
                writer.write(struct.pack("<4I", len(self.frames[-1]), 0, 1, 0) + self.frames[-1])
                await writer.drain()
                await asyncio.sleep(self.repeat_every)
            await reader.read()                           # until the client closes
            self.closed.set()
        except (OSError, asyncio.IncompleteReadError):
            self.closed.set()
        finally:
            writer.close()


def install(monkeypatch, printer: VirtualBambuCamera) -> None:
    """Point the client at 127.0.0.1 to `printer`, over plain TCP."""
    from app.plugins.bambu import camera
    monkeypatch.setattr(camera, "JPEG_PORT", printer.port)
    monkeypatch.setattr(camera, "_tls", lambda: None)
