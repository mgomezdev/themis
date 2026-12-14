"""Recordings on a Moonraker host: the `timelapse` file root that moonraker-timelapse registers (Moonraker file_manager API).

* list   — `GET /server/files/list?root=timelapse` → flat `[{path, modified, size, permissions}]`. A host without the root answers
           400 ("Invalid root") or 404; that is reported as RecordingUnavailable, not an error.
* video  — `GET /server/files/timelapse/<path>` (Moonraker's static file handler; honours `Range`).
* thumb  — moonraker-timelapse renders a preview frame next to each video with the same stem (`<stem>.jpg`).
* delete — `DELETE /server/files/timelapse/<path>`.

A recording's id is its path inside the root (handed back verbatim; `.`/`..`/absolute refused)."""
from __future__ import annotations

import os
import re
import urllib.parse
from typing import Any

from ....services.abstract_printer_client import PrinterRecording
from .files import _iso

ROOT = "timelapse"
VIDEO_EXTENSIONS = (".mp4", ".mkv", ".webm", ".mov", ".avi")
THUMB_EXTENSIONS = (".jpg", ".jpeg", ".png")
UNAVAILABLE = "This printer has no timelapse storage (Moonraker has no `timelapse` root — is moonraker-timelapse installed?)"
# moonraker-timelapse names its output `timelapse_<print file stem>_<YYYYMMDD>_<HHMM>`
_NAME = re.compile(r"^timelapse_(?P<print>.+)_\d{8}_\d{4}$")


def url_path(recording_id: str) -> str:
    """`/server/files/timelapse/<quoted path>` — each segment quoted; empty, `.`/`..` and control characters refused."""
    if any(c in recording_id for c in "\x00\r\n\\"):
        raise ValueError(f"Invalid recording id: {recording_id!r}")
    segments = recording_id.split("/")
    if recording_id.startswith("/") or not all(segments) or any(s in (".", "..") for s in segments):
        raise ValueError(f"Invalid recording id: {recording_id!r}")
    return f"/server/files/{ROOT}/" + "/".join(urllib.parse.quote(s, safe="") for s in segments)


def _stem(path: str) -> str:
    return os.path.splitext(path)[0]


def parse_listing(entries: list[dict[str, Any]]) -> list[PrinterRecording]:
    """Videos in the root, newest first; a video "has a thumbnail" when an image with the same stem sits beside it."""
    paths = {e["path"] for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str)}
    thumbs = {_stem(p) for p in paths if p.lower().endswith(THUMB_EXTENSIONS)}
    out: list[tuple[float, PrinterRecording]] = []
    for e in entries:
        path = e.get("path") if isinstance(e, dict) else None
        if not isinstance(path, str) or not path.lower().endswith(VIDEO_EXTENSIONS):
            continue
        try:
            modified = float(e.get("modified") or 0)
        except (TypeError, ValueError):
            modified = 0.0
        size = e.get("size")
        match = _NAME.match(os.path.basename(_stem(path)))
        out.append((modified, PrinterRecording(
            id=path, name=os.path.basename(path), size=int(size) if isinstance(size, (int, float)) else None,
            created_at=_iso(modified) if modified else None, has_thumbnail=_stem(path) in thumbs,
            print_name=match.group("print") if match else None)))
    out.sort(key=lambda t: t[0], reverse=True)
    return [r for _, r in out]


def thumbnail_candidates(recording_id: str) -> list[str]:
    stem = _stem(recording_id)
    return [stem + ext for ext in THUMB_EXTENSIONS]
