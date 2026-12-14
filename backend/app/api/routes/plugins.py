"""Plugin management API (BIZ-202 §3.9): list manifests, read/write a plugin's settings (secrets write-only), test a
connection, see capabilities.py for choosing providers. Gated on `settings:read` / `settings:write`."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...closed_values import coerce_closed
from ...database import get_session
from ...models import InstalledPlugin, PluginSchemaVersion
from ...plugins import PluginError, capability_catalog, get_plugin, registered_plugins, ui_report
from ...plugins.ui_schema import SCHEMA_VERSION
from ...plugins.host import plugin_host
from ...plugins.manifest import CONNECTION_STATES, HOST_API, PluginManifest, Requirement
from ..schemas.plugins import PluginDetailOut, PluginsOut, PluginTabSchemaOut, PluginTestOut
from collections.abc import Iterable

router = APIRouter(prefix="/api/v1", tags=["plugins"])


def _ui(m: PluginManifest) -> dict:
    u = m.ui
    return {"mode": u.mode, "nav_label": u.nav_label or m.name, "nav_placement": u.nav_placement, "nav_icon": u.nav_icon,
            # a schema tab whose document failed validation is not offered (it fails closed; see `diagnostics`)
            "tabs": [{"id": t.id, "label": t.label, "renderer": t.renderer, "component": t.component, "requires": t.requires}
                     for t in u.tabs if t.renderer != "schema" or ui_report(m.id).tab_problem(t.id) is None],
            "redirects": [{"from": src, "tab": tab} for src, tab in u.redirects],
            "connection_status": u.connection_status}


def install_info(row: InstalledPlugin | None) -> dict | None:
    """What the installer knows about a non-bundled plugin (None for bundled ones)."""
    if row is None:
        return None
    return {"status": row.status, "version": row.version, "previous_version": row.previous_version, "publisher": row.publisher,
            "source_url": row.source_url, "ref": row.ref, "commit_sha": row.commit_sha, "archive_sha256": row.archive_sha256,
            "installed_at": row.installed_at, "error": row.error, "can_rollback": bool(row.previous_version),
            "can_check_updates": row.source == "github"}


def _provides(m: PluginManifest) -> list[dict]:
    out = []
    for cap, p in sorted(m.provides.items()):
        d = capability_catalog().get(cap)
        mode = d.mode if d else "exclusive"
        if mode in ("routed", "fan_out"):                 # no selection: every enabled provider serves it
            serving = plugin_host.active_for(cap, m.id) is not None
            failed = plugin_host.build_error(m.id) or cap in plugin_host.rejections(m.id)
            state = "serving" if serving else ("error" if failed else "disabled")
            out.append({"capability": cap, "version": p.version, "features": sorted(p.features), "selected": serving, "mode": mode,
                        "status": state, "waiting_on": []})
            continue
        st = plugin_host.status(cap)
        mine = st.plugin_id == m.id and st.state != "dormant"
        out.append({"capability": cap, "version": p.version, "features": sorted(p.features), "selected": mine, "mode": mode,
                    "status": st.state if mine else "not_selected", "waiting_on": list(st.waiting_on) if mine else []})
    return out


def _refs(reqs: Iterable[Requirement]) -> list[dict]:
    return [{"capability": r.capability, "min_version": r.min_version} for r in reqs]


def _can_test_connection(m: PluginManifest) -> bool:
    """Does the plugin's provider have a connection of its own to test? A printer plugin's factory is its client class, whose
    connection is per printer (no plugin-level `test_connection`). A non-class factory can't be inspected: assume it can."""
    return not isinstance(m.factory, type) or callable(getattr(m.factory, "test_connection", None))


def _summary(m: PluginManifest, row: InstalledPlugin | None = None) -> dict:
    provides = _provides(m)
    return {
        "id": m.id, "name": m.name, "version": m.version, "description": m.description,
        "can_test_connection": _can_test_connection(m),
        "docs_url": m.docs_url, "source": row.source if row else "bundled", "loaded": True, "install": install_info(row),
        "provides": provides, "requires": _refs(m.requires), "optional": _refs(m.optional),
        "defines": [d.id for d in m.defines], "ui": _ui(m),
        "diagnostics": [d.as_dict() for d in ui_report(m.id).diagnostics],
        "enabled": plugin_host.is_enabled(m.id),
        "active": any(x["status"] == "serving" for x in provides),
        "error": plugin_host.build_error(m.id) or "; ".join(plugin_host.rejections(m.id).values())
        or plugin_host.state(m.id).get("last_error"),
    }


async def _data_info(m: PluginManifest, session: AsyncSession) -> dict:
    """What the plugin owns in the database and which host API it targets (policy: docs/plugin-lifecycle.md). `tables` are the
    existing tables under its prefix; `applied` are the plugin-owned migrations recorded as run (kept across disable and uninstall)."""
    names = list((await session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))).scalars())
    applied = (await session.execute(select(PluginSchemaVersion.version).where(PluginSchemaVersion.plugin_id == m.id))).scalars()
    return {"host_api": m.host_api, "supported_host_api": [HOST_API], "table_prefix": m.prefix,
            "tables": sorted(n for n in names if n.startswith(m.prefix) and not any(
                o.id != m.id and o.prefix.startswith(m.prefix) and n.startswith(o.prefix) for o in registered_plugins())),
            "migrations": {"shipped": sorted(x.version for x in m.migrations), "applied": sorted(applied)}}


def _detail(m: PluginManifest, data: dict) -> dict:
    from ...services.printer_client_factory import client_class
    from ...services.abstract_printer_client import AbstractPrinterClient
    cls = client_class(m.id)
    stored = plugin_host.settings(m.id)
    # `get_default(call_default_factory=True)`: `f.default` is PydanticUndefined for a `default_factory` field (a notify channel's
    # `events`), which `jsonable_encoder` rendered as null instead of the real default.
    defaults = {k: f.get_default(call_default_factory=True) for k, f in m.settings_model.model_fields.items()
                if k not in m.secret_fields and not f.is_required()}
    return {
        **_summary(m),
        "printer_discovery": bool(cls and cls.discover_host.__func__ is not AbstractPrinterClient.discover_host.__func__),
        # jsonable_encoder: a model default may not be JSON (a Path/enum is its string/value), exactly as FastAPI rendered it before
        # the response was typed
        "settings": jsonable_encoder({**defaults, **{k: v for k, v in stored.items() if k not in m.secret_fields}}),
        "secrets": {f: plugin_host.has_secret(m.id, f) for f in sorted(m.secret_fields)},     # set / not set, never the value
        "settings_schema": m.settings_model.model_json_schema(),
        "settings_schema_version": SCHEMA_VERSION,
        "secret_fields": sorted(m.secret_fields),
        "state": jsonable_encoder(plugin_host.state(m.id)),
        "data": data,
    }


def _get_or_404(plugin_id: str) -> PluginManifest:
    m = get_plugin(plugin_id)
    if m is None:
        raise HTTPException(status_code=404, detail=f"Unknown plugin {plugin_id!r}")
    return m


@router.get("/plugins", summary="List plugins (manifests, UI contributions, capabilities, enabled/active)",
            response_model=PluginsOut, response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("settings:read"))])
async def list_plugins(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    rows = {r.plugin_id: r for r in (await session.execute(select(InstalledPlugin))).scalars()}
    loaded = registered_plugins()
    plugins = [_summary(m, rows.get(m.id)) for m in loaded]
    # Installed packages that are not running: staged for the next restart, or failed to load (shown with their error).
    for r in sorted(rows.values(), key=lambda r: r.plugin_id):
        if get_plugin(r.plugin_id) is None:
            plugins.append({"id": r.plugin_id, "name": r.name or r.plugin_id, "version": r.version, "can_test_connection": False,
                            "description": "", "docs_url": None, "source": r.source, "loaded": False,
                            "install": install_info(r), "provides": [], "requires": [], "optional": [], "defines": [],
                            "diagnostics": [],
                            "ui": {"mode": "section", "nav_label": r.name or r.plugin_id, "nav_placement": "settings",
                                   "nav_icon": None, "tabs": []},
                            "enabled": False, "active": False, "error": r.error})
    pending = [{"plugin_id": r.plugin_id, "name": r.name or r.plugin_id, "version": r.version,
                "change": "uninstall" if r.status == "pending_removal" else ("install" if not r.previous_version else "update")}
               for r in sorted(rows.values(), key=lambda r: r.plugin_id) if r.status in ("pending_restart", "pending_removal")]
    return {"plugins": plugins, "selections": plugin_host.selections(), "pending": pending}


@router.get("/plugins/{plugin_id}", summary="One plugin: settings (secrets as set/unset), schema and state",
            response_model=PluginDetailOut, response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("settings:read"))])
async def get_plugin_detail(plugin_id: str, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    m = _get_or_404(plugin_id)
    return _detail(m, await _data_info(m, session))


@router.get("/plugins/{plugin_id}/ui/{tab_id}", summary="The schema a `schema` tab is rendered from",
            responses={404: {"description": "Unknown plugin, or the tab is not a schema tab"}},
            response_model=PluginTabSchemaOut, response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("settings:read"))])
async def get_tab_schema(plugin_id: str, tab_id: str) -> dict[str, Any]:
    m = _get_or_404(plugin_id)
    if not any(t.id == tab_id and t.renderer == "schema" for t in m.ui.tabs):
        raise HTTPException(status_code=404, detail=f"{plugin_id!r} has no schema tab {tab_id!r}")
    report = ui_report(plugin_id)
    if (problem := report.tab_problem(tab_id)) is not None:
        raise HTTPException(status_code=422, detail=f"{plugin_id}: tab {tab_id!r} is not available: {problem}")
    return jsonable_encoder(report.tabs[tab_id])


class PluginUpdate(BaseModel):
    enabled: bool | None = None
    settings: dict | None = None
    secrets: dict[str, str] | None = None        # write-only; omit a key to keep it, "" to clear it


@router.put("/plugins/{plugin_id}", summary="Update a plugin's settings / enabled flag",
            response_model=PluginDetailOut, response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("settings:write"))])
async def update_plugin(plugin_id: str, body: PluginUpdate, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    m = _get_or_404(plugin_id)
    try:
        await plugin_host.update_config(plugin_id, enabled=body.enabled, settings=body.settings, secrets=body.secrets)
    except PluginError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _detail(m, await _data_info(m, session))


def _connection_state(value: object, default: str) -> str:
    """A plugin names its connection state; one outside the closed set becomes `default` (failure: unavailable, success: healthy), logged."""
    return coerce_closed(value, CONNECTION_STATES, default, what="plugin connection-test state")


class PluginTest(BaseModel):
    settings: dict | None = None
    secrets: dict[str, str] | None = None


@router.post("/plugins/{plugin_id}/test", summary="Test a connection with the saved or the supplied (unsaved) settings",
             response_model=PluginTestOut, response_model_exclude_unset=True,
             dependencies=[Depends(require_scope("settings:write"))])
async def test_plugin(plugin_id: str, body: PluginTest) -> dict[str, Any] | dict[str, Any]:
    if not _can_test_connection(_get_or_404(plugin_id)):
        raise HTTPException(status_code=422, detail=f"{plugin_id} has no connection to test (its printers each have their own)")
    try:
        instance = plugin_host.build_candidate(plugin_id, body.settings, body.secrets)
        info = await instance.test_connection()
    except PluginError as e:
        raise HTTPException(status_code=422, detail=plugin_host.redact(plugin_id, str(e), tuple((body.secrets or {}).values())))
    except Exception as e:
        state = getattr(e, "state", None)             # a plugin may name the failure (e.g. unconfigured / unavailable)
        return {"ok": False, "message": plugin_host.redact(plugin_id, str(e), tuple((body.secrets or {}).values())),
                **({"state": _connection_state(state, "unavailable")} if state else {})}
    out: dict[str, Any] = {"ok": True}
    if isinstance(info, dict):
        out["version"] = jsonable_encoder(info.get("version"))
        if info.get("state"):
            out["state"] = _connection_state(jsonable_encoder(info["state"]), "healthy")
    return out
