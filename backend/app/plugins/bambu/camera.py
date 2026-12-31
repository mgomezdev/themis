"""Bambu camera feeds. Core only fans out what the client produces; both vendor protocols live here (BIZ-251, BIZ-451).

* X1, P2 and H2 series: RTSP on :322, transcoded to MJPEG with ffmpeg.
* P1 and A1 series: no RTSP. A TLS socket on :6000 takes an 80-byte login, then sends JPEGs, each behind a 16-byte header whose
  first little-endian uint32 is the JPEG's length (https://github.com/Doridian/OpenBambuAPI/blob/main/video.md)."""
from __future__ import annotations

import asyncio
import contextlib
import functools
import shutil
import ssl
import struct
from collections.abc import AsyncGenerator

from ...config import get_ffmpeg_executable
from ...services.abstract_printer_client import CameraUnavailable

CHUNK_SIZE = 8192
JPEG_PORT = 6000
CONNECT_TIMEOUT = 10.0
FRAME_TIMEOUT = 15.0                   # a camera silent for this long is gone
MAX_FRAME_BYTES = 2_000_000            # a longer "length" means we lost the framing
_FRAME_HEADER = 16

# A serial number starts with its model's code. These models serve JPEGs on :6000; every other one has RTSP.
_JPEG_SERIAL_PREFIXES = ("01S", "01P", "030", "039")      # P1P, P1S, A1 mini, A1


def uses_jpeg_port(serial_number: str) -> bool:
    return serial_number.strip().upper().startswith(_JPEG_SERIAL_PREFIXES)


@functools.cache
def _tls() -> ssl.SSLContext | None:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                       # the printer's certificate is self-signed, as for MQTT and FTPS
    return ctx


def _login(access_code: str) -> bytes:
    return struct.pack("<4I32s32s", 0x40, 0x3000, 0, 0, b"bblp", access_code.encode())


async def stream_jpeg_port(ip: str, access_code: str) -> AsyncGenerator[bytes, None]:
    """Whole JPEG frames from a P1/A1 camera. The printer first repeats the last picture it had buffered, which can be hours old
    (a finished part still on the bed), so that picture is never passed on."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, JPEG_PORT, ssl=_tls()), CONNECT_TIMEOUT)
    except (OSError, asyncio.TimeoutError) as exc:
        raise CameraUnavailable(f"Could not reach the camera at {ip}:{JPEG_PORT}. Another app may be using it.") from exc
    buffered: bytes | None = None
    try:
        writer.write(_login(access_code))
        await writer.drain()
        live = False
        give_up_at = asyncio.get_running_loop().time() + FRAME_TIMEOUT
        while True:
            header = await asyncio.wait_for(reader.readexactly(_FRAME_HEADER), FRAME_TIMEOUT)
            size = int.from_bytes(header[:4], "little")
            if not 0 < size <= MAX_FRAME_BYTES:
                raise CameraUnavailable("The camera sent data Themis does not understand")
            jpeg = await asyncio.wait_for(reader.readexactly(size), FRAME_TIMEOUT)
            if buffered is None:
                buffered = jpeg
            elif live or jpeg != buffered:
                live = True
                yield jpeg
            elif asyncio.get_running_loop().time() > give_up_at:
                raise CameraUnavailable("The camera keeps sending the same old picture")
    except asyncio.TimeoutError as exc:
        raise CameraUnavailable("The camera stopped sending pictures") from exc
    except (OSError, asyncio.IncompleteReadError) as exc:
        hint = "" if buffered else " Check the access code, and that no other app is using the camera."
        raise CameraUnavailable(f"The printer closed the camera connection.{hint}") from exc
    finally:
        writer.close()                                    # few connections allowed: let this one end before the next starts
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), 1)


async def grab_jpeg_port(ip: str, access_code: str) -> bytes:
    frames = stream_jpeg_port(ip, access_code)
    try:
        return await anext(frames)
    finally:
        await frames.aclose()


def ffmpeg_available() -> bool:
    return bool(shutil.which(get_ffmpeg_executable()))


async def grab_rtsp_frame(rtsp_url: str, timeout: float = 12.0) -> bytes:
    """Grab a single JPEG frame from an RTSP (or RTSPS) stream via ffmpeg."""
    ffmpeg = get_ffmpeg_executable()
    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-rtsp_transport", "tcp",
        "-i", rtsp_url,
        "-vframes", "1",
        "-f", "image2",
        "-vcodec", "mjpeg",
        "pipe:1",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise ValueError("RTSP frame grab timed out")
    if proc.returncode != 0 or not stdout:
        raise ValueError(f"ffmpeg RTSP grab failed (exit {proc.returncode})")
    return stdout


async def stream_rtsp_ffmpeg(rtsp_url: str) -> AsyncGenerator[bytes, None]:
    ffmpeg = get_ffmpeg_executable()
    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-rtsp_transport", "tcp",
        "-i", rtsp_url,
        "-f", "mpjpeg",
        "-q:v", "5",
        "pipe:1",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdout is not None      # stdout=PIPE above
    try:
        while True:
            chunk = await proc.stdout.read(CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
