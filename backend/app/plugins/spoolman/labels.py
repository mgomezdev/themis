"""What Spoolman puts on labels and in its address bar: `web+spoolman:s-<id>` (also `s-<id>` or a bare number), a
`/spool/show/<id>` link, and for a filament a `/filament/show/<id>` link."""
from __future__ import annotations

import re

_SPOOL_LINK = re.compile(r"/spool/(?:show|edit)/([0-9]+)(?![\w-])")
_FILAMENT_LINK = re.compile(r"/filament/(?:show|edit)/([0-9]+)(?![\w-])")
_CODES = (
    re.compile(r"web\+spoolman:s-(\d+)", re.IGNORECASE),
    re.compile(r"(?:^|[^\w])s-(\d+)\b", re.IGNORECASE),
    re.compile(r"^(\d+)$"),
)


def _first(patterns: tuple[re.Pattern[str], ...], text: str) -> str | None:
    return next((m.group(1) for p in patterns if (m := p.search(text))), None)


def _path(link: str) -> str:
    """The link without its query and fragment (another page's `?next=/spool/show/3` is not spool 3)."""
    return re.split(r"[?#]", link, maxsplit=1)[0]


def parse_label(text: str) -> str | None:
    t = (text or "").strip()
    # In a link only the path names a spool: a host or a shop page with "s-12" in it is not spool 12.
    is_link = "://" in t or _FILAMENT_LINK.search(t)
    return _first((_SPOOL_LINK,), _path(t)) or (None if is_link else _first(_CODES, t))


def parse_filament_link(text: str) -> str | None:
    return _first((_FILAMENT_LINK,), _path(text or ""))
