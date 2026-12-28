"""A printer model's picture for the Fleet card and beside its name. The plugin owns the files (`PrinterModel.image`, a PNG, and optionally
`PrinterModel.animation`, a GIF; paths inside its package); core resolves it through the plugin registry and serves the bytes. Nothing here names a vendor or stores an image."""
from __future__ import annotations

from pathlib import Path

from ..plugins import get_plugin, plugin_root
from ..plugins.host import plugin_host


def _packaged_file(root: Path, declared: str | None, suffix: str) -> Path | None:
    if not declared:
        return None
    path = (root / declared).resolve()
    if path.suffix.lower() != suffix or not path.is_relative_to(root.resolve()) or not path.is_file():
        return None
    return path


def printer_image_path(plugin_id: str | None, model_id: str | None, *, animated: bool = False) -> Path | None:
    """The PNG the plugin declares for this model, or None: no plugin / disabled / no declaration / file missing / path escapes the
    plugin's package. `animated` prefers the model's GIF and falls back to the PNG when there is no usable one."""
    if not plugin_id or not model_id:
        return None
    manifest = get_plugin(plugin_id)
    root = plugin_root(plugin_id)
    if manifest is None or root is None or not plugin_host.is_enabled(plugin_id):
        return None
    for mfr in manifest.manufacturers:
        for model in mfr.models:
            if model.id == model_id:
                animation = _packaged_file(root, model.animation, ".gif") if animated else None
                return animation or _packaged_file(root, model.image, ".png")
    return None
