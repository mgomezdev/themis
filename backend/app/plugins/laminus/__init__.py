"""The Laminus plugin (BIZ-260): owns the connection config of the slicing service (URL) and its connection test. Bundled.
Slice settings stay Themis-owned (docs/architecture/laminus-contract.md); this plugin is connection/engine config only."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ...auth import require_scope
from ...services.providers.laminus.connection import (PLUGIN_VERSION, LaminusConnection, LaminusSettings, TranslationRule,
                                                      parse_rules)
from ..defaults import defaults_of
from ..host import plugin_host
from ..manifest import HOST_API, PluginManifest, Provide, UiContribution, UiTab

# BIZ-385: the setting-translation rules for the "Setting translations" tab, mounted under /api/v1/plugins/laminus. Saving uses
# the generic `PUT /api/v1/plugins/laminus` (`settings.translation_rules`; null = the shipped defaults).
router = APIRouter(tags=["laminus"])
logger = logging.getLogger(__name__)



class TranslationRulesOut(BaseModel):
    rules: list[TranslationRule]          # what slicing uses now
    defaults: list[TranslationRule]       # the plugin's shipped list (defaults.toml)
    customized: bool                      # a saved list replaces the defaults


@router.get("/translation-rules", summary="Setting translations for settings carried from uploaded 3MFs",
            response_model=TranslationRulesOut, dependencies=[Depends(require_scope("settings:read"))])
async def get_translation_rules() -> dict[str, Any]:
    """A rule list that no longer parses (a shipped file edited by hand, a saved list from an older version) reads as
    empty rather than failing the page; slicing treats it the same way (`format._translation_rules`)."""
    shipped = _parsed(defaults_of("laminus").settings.get("translation_rules"), "shipped")
    saved = plugin_host.settings("laminus").get("translation_rules")
    rules = _parsed(saved, "saved") if saved is not None else shipped
    return {"rules": rules, "defaults": shipped, "customized": saved is not None}


def _parsed(raw: Any, which: str) -> list[TranslationRule]:
    try:
        return list(parse_rules(raw))
    except Exception:
        logger.warning("Ignoring the %s Laminus translation rules: they no longer parse", which)
        return []


MANIFEST = PluginManifest(
    id="laminus",
    name="Laminus",
    version=PLUGIN_VERSION,
    host_api=HOST_API,
    settings_model=LaminusSettings,
    factory=LaminusConnection,
    provides={"gcode.produce": Provide(version=1), "3mf.construct": Provide(version=1)},
    routers=(router,),
    default_enabled=True,
    ui=UiContribution(mode="page", nav_label="Laminus", nav_placement="settings", connection_status=True,
                      tabs=(UiTab("connection", "Connection", "default"),
                            UiTab("translations", "Setting translations", "component", component="laminus-translations"))),
    description="The Laminus slicing service Themis slices and builds projects with: its URL, connection test and the translation of settings carried from uploaded 3MFs (e.g. Bambu Studio) into OrcaSlicer's vocabulary.",
)
