"""Printer identity (BIZ-251/262): which plugin serves a printer and which manufacturer/model it is, validated against the
plugin manifests. Core resolves legacy printer-type aliases from plugin declarations."""
from __future__ import annotations

from dataclasses import asdict
from collections.abc import Mapping, Iterator
from collections.abc import Iterable
from typing import Any, cast

from ..plugins import get_plugin, registered_plugins
from ..plugins.host import plugin_host
from ..plugins.manifest import PrinterModel, PluginManifest

class _LegacyIdentities(Mapping[str, tuple[str, str, str]]):
    """Compatibility aliases belong to their declaring plugins, including late registrations."""
    def _entries(self) -> dict[str, tuple[str, str, str]]:
        return {key: (manifest.id, *identity) for manifest in registered_plugins()
                for key, identity in manifest.legacy_printer_types.items()}

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries())

    def __len__(self) -> int:
        return len(self._entries())

    def __getitem__(self, key: str) -> tuple[str, str, str]:
        return self._entries()[key]


LEGACY_IDENTITY = _LegacyIdentities()


class IdentityError(ValueError):
    """The requested plugin/manufacturer/model is not one the registered plugins declare."""


def resolve_legacy(printer_type: str) -> tuple[str, str, str]:
    if printer_type not in LEGACY_IDENTITY:
        raise IdentityError(f"Unknown printer_type: {printer_type!r}")
    return LEGACY_IDENTITY[printer_type]


def declared_model(plugin_id: str, manufacturer_id: str, model_id: str) -> tuple[PluginManifest, PrinterModel]:
    manifest = get_plugin(plugin_id)
    if manifest is None:
        raise IdentityError(f"Unknown plugin: {plugin_id!r}")
    for mfr in manifest.manufacturers:
        if mfr.id == manufacturer_id:
            for model in mfr.models:
                if model.id == model_id:
                    return manifest, model
    raise IdentityError(f"{plugin_id!r} does not declare {manufacturer_id}/{model_id}")


def dormant_reason(plugin_id: str | None) -> str | None:
    """Why a printer bound to `plugin_id` cannot be used right now, or None. Rows are never changed by this."""
    if plugin_id is None:
        return None
    if get_plugin(plugin_id) is None:
        return "plugin_removed"
    if not plugin_host.is_enabled(plugin_id):
        return "plugin_disabled"
    return None


def _connection_fields(manifest: PluginManifest, model: PrinterModel | None = None) -> list[dict[str, Any]]:
    """The form for a plugin's printers; a client may tailor it per declared model (`connection_fields_for(model)`)."""
    per_model: Any = getattr(manifest.factory, "connection_fields_for", None)
    factory_fields: Any = per_model if (model is not None and callable(per_model)) else getattr(manifest.factory, "connection_fields", None)
    if not callable(factory_fields):
        return []
    fields = cast("Iterable[Any]", factory_fields(model) if factory_fields is per_model else factory_fields())   # `callable()` narrowed it to `-> object`
    return [asdict(f) for f in fields]


def printer_model_catalog() -> list[dict]:
    """Every model every registered plugin declares, enabled or not (the UI greys out disabled plugins)."""
    out: list[dict] = []
    for manifest in registered_plugins():
        enabled = plugin_host.is_enabled(manifest.id)
        for mfr in manifest.manufacturers:
            for model in mfr.models:
                out.append({
                    "plugin_id": manifest.id,
                    "manufacturer_id": mfr.id,
                    "manufacturer_name": mfr.name,
                    "model_id": model.id,
                    "display_name": model.name,
                    "bed_mm": list(model.bed_mm),
                    "toolheads": model.toolheads,
                    "custom": model.custom,
                    "connection_fields": _connection_fields(manifest, model),
                    "plugin_enabled": enabled,
                })
    return sorted(out, key=lambda e: (e["manufacturer_name"], e["display_name"]))
