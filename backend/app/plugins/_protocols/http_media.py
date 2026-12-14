"""Open a media file a printer serves over plain HTTP as a `RecordingStream`, for plugins whose recordings (and their thumbnails)
are HTTP downloads — Moonraker's file manager, Elegoo's mainboard HTTP server. Vendor-neutral: it knows HTTP, not printers.

The response is streamed, never buffered: the caller (core) iterates `chunks` and always calls `close`. A byte range is passed
through as a `Range` header and the printer's answer is reported faithfully — 206 + Content-Range when it honoured the range,
200 + the whole file when it ignored it. Redirects are not followed, so a printer can't bounce the fetch to another host."""
from __future__ import annotations

import logging
import mimetypes
import urllib.parse
from collections.abc import Iterator

import httpx

from ...services.abstract_printer_client import RangeNotSatisfiable, RecordingStream

logger = logging.getLogger(__name__)

CHUNK_BYTES = 64 * 1024


def guess_type(name: str, default: str = "application/octet-stream") -> str:
    kind, _ = mimetypes.guess_type(name)
    return kind or default


def pin_to_host(ref: str, host: str, default_port: int) -> str | None:
    """A URL on `host` for `ref` as a printer reported it: an absolute URL keeps only its port, path and query (its host is
    replaced by the printer's own, so a reported URL can never point Themis at another machine); a bare path is resolved
    against `http://host:default_port/`. None for an empty or non-HTTP reference."""
    ref = (ref or "").strip()
    if not ref or any(c in ref for c in "\x00\r\n"):
        return None
    if "://" in ref:
        parts = urllib.parse.urlsplit(ref)
        if parts.scheme not in ("http", "https"):
            return None
        try:
            port = parts.port
        except ValueError:
            return None
        netloc = f"{_bracket(host)}:{port}" if port else _bracket(host)
        return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    path = ref if ref.startswith("/") else f"/{ref}"
    return f"http://{_bracket(host)}:{default_port}{path}"


def _bracket(host: str) -> str:
    """An IPv6 literal goes in brackets inside a URL."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def open_http_media(url: str, *, headers: dict[str, str] | None = None, byte_range: str | None = None,
                    timeout: float = 60.0, filename: str | None = None,
                    default_type: str = "application/octet-stream") -> RecordingStream | None:
    """GET `url` as a stream. None when the printer answers 404; RangeNotSatisfiable on 416; any other non-2xx raises
    httpx.HTTPStatusError (connection errors propagate as httpx errors)."""
    req_headers = dict(headers or {})
    req_headers["Accept-Encoding"] = "identity"     # forwarded Content-Length must match the bytes we pass on
    if byte_range:
        req_headers["Range"] = byte_range
    ctx = httpx.stream("GET", url, headers=req_headers, timeout=timeout, follow_redirects=False)
    resp = ctx.__enter__()
    closed = False

    def close() -> None:
        nonlocal closed
        if not closed:
            closed = True
            try:
                ctx.__exit__(None, None, None)
            except Exception:                    # a half-read upstream that won't close cleanly is not the viewer's problem
                logger.debug("closing media stream %s failed", url, exc_info=True)

    try:
        if resp.status_code == 404:
            close()
            return None
        if resp.status_code == 416:
            size = _total_from_content_range(resp.headers.get("content-range"))
            close()
            raise RangeNotSatisfiable(size)
        if resp.status_code not in (200, 206):
            resp.raise_for_status()
            raise httpx.HTTPStatusError(f"unexpected status {resp.status_code}", request=resp.request, response=resp)
    except BaseException:
        close()
        raise

    partial = resp.status_code == 206
    length = resp.headers.get("content-length", "")
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip()
    if not ctype or ctype == "application/octet-stream":
        ctype = guess_type(filename or urllib.parse.urlsplit(url).path, default_type)

    def chunks() -> Iterator[bytes]:
        try:
            yield from resp.iter_bytes(CHUNK_BYTES)
        finally:
            close()

    return RecordingStream(
        chunks=chunks(), close=close, content_type=ctype,
        content_length=int(length) if length.isdigit() else None,
        status_code=206 if partial else 200,
        content_range=resp.headers.get("content-range") if partial else None,
        accept_ranges=partial or resp.headers.get("accept-ranges", "").lower() == "bytes",
        filename=filename,
    )


def _total_from_content_range(value: str | None) -> int | None:
    """`bytes */1234` → 1234."""
    if not value or "/" not in value:
        return None
    total = value.rsplit("/", 1)[1].strip()
    return int(total) if total.isdigit() else None


def stream_bytes(data: bytes, byte_range: str | None = None, *, content_type: str = "application/octet-stream",
                 filename: str | None = None) -> RecordingStream:
    """An in-memory file as a RecordingStream, honouring a single `bytes=a-b` / `bytes=a-` / `bytes=-n` range like an HTTP
    server would (for plugins that already hold the bytes, and the mock printer)."""
    size = len(data)
    start, end, partial = 0, size - 1, False
    if byte_range:
        spec = byte_range.strip().lower()
        if spec.startswith("bytes=") and "," not in spec:
            first, _, last = spec[6:].partition("-")
            if first.isdigit():
                start, end, partial = int(first), (int(last) if last.isdigit() else size - 1), True
            elif last.isdigit() and int(last) > 0:
                start, end, partial = max(0, size - int(last)), size - 1, True
            end = min(end, size - 1)
            if partial and (start >= size or start > end):
                raise RangeNotSatisfiable(size)
    body = data[start:end + 1]

    def chunks() -> Iterator[bytes]:
        for i in range(0, len(body), CHUNK_BYTES):
            yield body[i:i + CHUNK_BYTES]

    return RecordingStream(chunks=chunks(), close=lambda: None, content_type=content_type, content_length=len(body),
                           status_code=206 if partial else 200,
                           content_range=f"bytes {start}-{end}/{size}" if partial else None,
                           accept_ranges=True, filename=filename)
