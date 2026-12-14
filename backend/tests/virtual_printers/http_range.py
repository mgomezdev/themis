"""Serve bytes the way a static-file HTTP server does (Tornado's StaticFileHandler under Moonraker, the Elegoo mainboard's
server): a single `Range: bytes=a-b | a- | -n` answers 206 + Content-Range, a range outside the file 416, no range 200."""
from __future__ import annotations

import httpx


def serve(req: httpx.Request, data: bytes, content_type: str, headers: dict | None = None,
          honour_ranges: bool = True) -> httpx.Response:
    size = len(data)
    spec = ((headers or {}).get("Range") or "").strip().lower()
    base = {"content-type": content_type}
    if honour_ranges:
        base["accept-ranges"] = "bytes"
    if not (honour_ranges and spec.startswith("bytes=")):
        return httpx.Response(200, content=data, headers={**base, "content-length": str(size)}, request=req)
    first, _, last = spec[6:].partition("-")
    if first:
        start, end = int(first), min(int(last) if last else size - 1, size - 1)
    else:
        start, end = max(0, size - int(last)), size - 1
    if start >= size or start > end:
        return httpx.Response(416, content=b"", headers={"content-range": f"bytes */{size}"}, request=req)
    body = data[start:end + 1]
    return httpx.Response(206, content=body, request=req,
                          headers={**base, "content-length": str(len(body)), "content-range": f"bytes {start}-{end}/{size}"})
