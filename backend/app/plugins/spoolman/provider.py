"""`filament_inventory` provider backed by a Spoolman instance. Owns URL, API key, error mapping, the label format and
the `extra.orca_profiles` double-JSON encoding."""
from __future__ import annotations

import asyncio
import json

import httpx

from ..capabilities.filament_inventory import (
    LABEL_SCAN, PROFILE_LINKS_READ, PROFILE_LINKS_WRITE, REMOTE, TAG_LINKS, TRACKS_WEIGHT, WRITE_WEIGHT,
    FilamentInventoryProvider, InvMaterial, InvSpool, InventoryProviderError,
)
from ...services.filament_tuple import split_type
from . import client, labels, tags
from .settings import SpoolmanSettings


# Linking reads and rewrites a spool's whole tag list. One lock for all instances (each request may build its own).
_link_lock = asyncio.Lock()


def _map_error(e: Exception) -> InventoryProviderError:
    if isinstance(e, InventoryProviderError):
        return e
    if isinstance(e, httpx.HTTPStatusError):
        return InventoryProviderError(str(e), code=str(e.response.status_code), status=e.response.status_code)
    return InventoryProviderError(str(e), code=type(e).__name__)


def decode_links(raw_extra: str | None) -> dict[str, list[str]]:
    """`extra.orca_profiles` is a JSON string of a JSON string; anything malformed reads as no links."""
    if not raw_extra:
        return {}
    try:
        data = json.loads(json.loads(raw_extra))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: list(v) for k, v in data.items() if isinstance(v, list)}


def _hex(value: object) -> str | None:
    return f"#{str(value).lstrip('#').upper()}" if value else None


def _color(raw: dict) -> str | None:
    """Spoolman's colour as one text (BIZ-311): `multi_color_hexes` joined by `>` when the direction is longitudinal (a gradient
    along the strand), else by `,` (coaxial, side by side); `color_hex` when it has no multi-colour."""
    hexes = [_hex(h.strip()) for h in str(raw.get("multi_color_hexes") or "").split(",") if h.strip()]
    if len(hexes) > 1:
        return (">" if raw.get("multi_color_direction") == "longitudinal" else ",").join(h for h in hexes if h)
    return _hex(raw.get("color_hex"))


def to_material(raw: dict) -> InvMaterial:
    vendor = raw.get("vendor") or {}
    base, subtype = split_type(raw.get("material"))      # Spoolman has one free-text "material" ("PLA+", "PLA-CF"): split it here
    return InvMaterial(
        ref=str(raw["id"]), name=raw.get("name") or "",
        material=base, subtype=subtype, color_hex=_color(raw),
        vendor=vendor.get("name") if isinstance(vendor, dict) else None,
        density=raw.get("density"), diameter=raw.get("diameter"), nozzle_temp_c=raw.get("settings_extruder_temp"),
        profile_links=decode_links((raw.get("extra") or {}).get("orca_profiles")), raw=raw,
    )


def to_spool(raw: dict) -> InvSpool:
    fil = raw.get("filament") or {}
    material = to_material(fil) if fil.get("id") is not None else None
    ref = str(raw["id"])
    label = " ".join(p for p in (material.vendor if material else None, material.name if material else None) if p)
    return InvSpool(
        ref=ref, material_ref=material.ref if material else None, material=material,
        remaining_g=raw.get("remaining_weight"), location=raw.get("location"),
        initial_g=raw.get("initial_weight") or fil.get("weight"),
        label=label or f"spool {ref}", archived=bool(raw.get("archived")), lot=(str(raw["lot_nr"]).strip() or None) if raw.get("lot_nr") else None,
        raw=raw,
    )


class SpoolmanProvider(FilamentInventoryProvider):
    capabilities = frozenset({TRACKS_WEIGHT, WRITE_WEIGHT, PROFILE_LINKS_READ, PROFILE_LINKS_WRITE, LABEL_SCAN, TAG_LINKS, REMOTE})

    def __init__(self, settings: SpoolmanSettings) -> None:
        if not settings.url:
            raise ValueError("Spoolman URL is not set")
        self._url, self._api_key = settings.url, settings.api_key

    async def test_connection(self) -> dict:
        try:
            return await client.test_connection(self._url, self._api_key)
        except Exception as e:
            raise _map_error(e) from e

    async def list_materials(self) -> list[InvMaterial]:
        try:
            return [to_material(f) for f in await client.fetch_filaments(self._url, self._api_key)]
        except Exception as e:
            raise _map_error(e) from e

    async def list_spools(self) -> list[InvSpool]:
        try:
            return [to_spool(s) for s in await client.fetch_spools(self._url, self._api_key)]
        except Exception as e:
            raise _map_error(e) from e

    async def get_spool(self, spool_ref: str) -> InvSpool | None:
        if not spool_ref.isdigit():
            return None
        try:
            return to_spool(await client.fetch_spool(self._url, self._api_key, int(spool_ref)))
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise _map_error(e) from e
        except Exception as e:
            raise _map_error(e) from e

    async def set_remaining(self, spool_ref: str, remaining_g: float) -> None:
        try:
            await client.patch_spool_remaining(self._url, self._api_key, int(spool_ref), remaining_g)
        except Exception as e:
            raise _map_error(e) from e

    async def set_profile_links(self, material_ref: str, links: dict[str, list[str]]) -> InvMaterial:
        try:
            return to_material(await client.patch_filament(self._url, self._api_key, int(material_ref), links))
        except Exception as e:
            raise _map_error(e) from e

    async def find_spool_by_tag(self, uid: str) -> str | None:
        try:
            spools = await client.fetch_spools(self._url, self._api_key)
        except Exception as e:
            raise _map_error(e) from e
        return next((str(s["id"]) for s in spools if uid in tags.spool_uids(s)), None)

    async def link_tag(self, spool_ref: str, uid: str) -> None:
        if not spool_ref.isdigit():
            raise InventoryProviderError(f"Spool {spool_ref} not found", code="404", status=404)
        try:
            async with _link_lock:
                await self._link_tag(int(spool_ref), uid)
        except Exception as e:
            raise _map_error(e) from e

    async def _link_tag(self, spool_id: int, uid: str) -> None:
        await client.fetch_spool(self._url, self._api_key, spool_id)          # 404 before anything is changed
        await client.ensure_spool_field(self._url, self._api_key, tags.FIELD, tags.FIELD_DEFINITION)
        # Off the others first: if a write fails midway the tag is unknown (scan again), never on two spools.
        for other in await client.fetch_spools(self._url, self._api_key, include_archived=True):
            uids = tags.spool_uids(other)
            if other["id"] != spool_id and uid in uids:
                await self._write_uids(other["id"], [u for u in uids if u != uid])
        # Read last: the printer's firmware writes the same field, and the lock can't cover that.
        uids = tags.spool_uids(await client.fetch_spool(self._url, self._api_key, spool_id))
        if uid not in uids:
            await self._write_uids(spool_id, [*uids, uid])

    async def _write_uids(self, spool_id: int, uids: list[str]) -> None:
        await client.patch_spool_extra(self._url, self._api_key, spool_id, tags.FIELD, tags.encode_uids(uids))

    def parse_label(self, text: str) -> str | None:
        return labels.parse_label(text)

    def parse_material_label(self, text: str) -> str | None:
        return labels.parse_filament_link(text)

    def spool_url(self, ref: str) -> str | None:
        return f"{self._url.rstrip('/')}/spool/show/{ref}"
