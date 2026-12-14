"""Slicer engine version pins (BIZ-416): what each slicing provider has installed and which pinned printers are behind
its default.

A printer's `pinned_slicer_version` is passed with every slice it gets (`SliceRequest.slicer_version`) and keys its cached
slices apart from the default engine's; this module only reports. Blocking provider calls run in a thread."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Printer
from .providers.slicing import effective_provider_id, slicing_provider_for

logger = logging.getLogger(__name__)

_VERSIONS_TIMEOUT_S = 5.0


def version_key(v: str) -> tuple:
    """Dotted numbers compare numerically ("2.10.0" > "2.9.1"); non-numeric parts compare as text after numbers."""
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.\-+]", v.strip()) if p)


def is_behind(pinned: str, default: str | None) -> bool:
    return bool(default) and version_key(pinned) < version_key(default or "")


def _provider_versions(provider_id: str) -> dict[str, Any]:
    provider = slicing_provider_for(provider_id)
    if provider is None:
        return {"provider_id": provider_id, "supported": False, "default": None, "versions": [],
                "error": "the slicing provider is unavailable"}
    if not getattr(provider, "ENGINE_VERSIONS", False):
        return {"provider_id": provider_id, "supported": False, "default": None, "versions": [],
                "error": "this slicing provider can't slice with a pinned version"}
    try:
        got = provider.engine_versions(timeout=_VERSIONS_TIMEOUT_S)
    except Exception as exc:   # unreachable sidecar etc.: report it, don't fail the page
        logger.debug("could not read engine versions of %s: %s", provider_id, exc)
        return {"provider_id": provider_id, "supported": True, "default": None, "versions": [], "error": str(exc)}
    return {"provider_id": provider_id, "supported": True, "default": got.get("default") or None,
            "versions": [str(v) for v in got.get("versions") or []], "error": None}


async def report(session: AsyncSession) -> dict[str, Any]:
    printers = (await session.execute(select(Printer).order_by(Printer.id))).scalars().all()
    by_printer = {p.id: effective_provider_id(p.preferred_slicer_plugin_id) for p in printers}
    ids = sorted({pid for pid in by_printer.values() if pid})
    results = await asyncio.gather(*(asyncio.to_thread(_provider_versions, pid) for pid in ids))
    providers = dict(zip(ids, results))
    pinned = []
    for p in printers:
        if not p.pinned_slicer_version:
            continue
        info = providers.get(by_printer[p.id] or "")
        default = info["default"] if info else None
        known = bool(info and info["versions"])
        pinned.append({
            "printer_id": p.id, "printer_name": p.name, "provider_id": by_printer[p.id],
            "pinned_version": p.pinned_slicer_version, "default_version": default,
            "behind": is_behind(p.pinned_slicer_version, default),
            # None = couldn't tell (provider unreachable); False = the provider doesn't have that release installed.
            "installed": (p.pinned_slicer_version in info["versions"]) if (info and known) else None,
        })
    return {"providers": list(providers.values()), "pinned": pinned}
