from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Literal


from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ...services import printer_ownership
from ..schemas.settings import ConversionChoiceOut, PrintConversionOut
from ..schemas.literals import Severity
from ...auth import require_scope
from ...database import get_session
from ...models import AvailabilitySchedule, BrandConversionPreference, CostConfig, PrintConversionDefault, Printer, PrinterModelRecord, PrinterModelSlicerProfile, QueueConfig, WebhookDestination
from ...services import printer_setup, schedules, slicer_profiles, webhook_service
from ...services import printer_model_registry as model_registry
from ...services import catalog_service
from ...services.inventory import refs as inventory_refs
from ...services.printer_client_factory import client_class
from ...services.printer_identity import IdentityError, LEGACY_IDENTITY, resolve_legacy
from ...services.printer_manager import printer_manager
from ...services.scheduling import parse_hhmm
from ...services.queue_engine import queue_engine
from ...plugins import get_plugin
from ...services.print_artifacts import MODEL_INPUTS, PRINT_OUTPUTS
from ...services.providers.contract import ArtifactKind, InputKind
from ...services.providers.slicing import enabled_provider_ids, gcode_producer_for
from ...ids import PrinterId

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

_BACKUP_VERSION = 1


class ConversionProviderChoice(BaseModel):
    provider_plugin_id: str | None


@router.get("/print-conversion", summary="List print conversion defaults and available services",
            response_model=PrintConversionOut, dependencies=[Depends(require_scope("settings:read"))])
async def get_print_conversion(session: AsyncSession = Depends(get_session)) -> dict:
    defaults = {(r.input_kind, r.output_kind): r.provider_plugin_id
                for r in (await session.execute(select(PrintConversionDefault))).scalars()}
    brands = {}
    for model in (await session.execute(select(PrinterModelRecord).order_by(
            PrinterModelRecord.manufacturer_name, PrinterModelRecord.manufacturer_id))).scalars():
        brands.setdefault(model.manufacturer_id, model.manufacturer_name)
    preferences = {r.manufacturer_id: r.provider_plugin_id
                   for r in (await session.execute(select(BrandConversionPreference))).scalars()}
    providers = []
    for plugin_id in enabled_provider_ids():
        plugin = get_plugin(plugin_id)
        if plugin is None:
            continue
        producer = gcode_producer_for(plugin_id)
        providers.append({"id": plugin_id, "name": plugin.name, "inputs": sorted(producer.accepted_inputs) if producer else [],
                          "outputs": sorted(producer.output_kinds) if producer else []})
    return {
        "providers": providers,
        "routes": [{"input_kind": source, "output_kind": output, "provider_plugin_id": defaults.get((source, output))}
                   for source in MODEL_INPUTS for output in PRINT_OUTPUTS],
        "brands": [{"id": brand_id, "name": name, "provider_plugin_id": preferences.get(brand_id)}
                   for brand_id, name in brands.items()],
    }


@router.put("/print-conversion/routes/{input_kind}/{output_kind}", summary="Set the default service for a print format pair",
            response_model=ConversionChoiceOut, dependencies=[Depends(require_scope("settings:write"))])
async def set_conversion_default(input_kind: InputKind, output_kind: ArtifactKind, body: ConversionProviderChoice,
                                 session: AsyncSession = Depends(get_session)) -> dict:
    if input_kind not in MODEL_INPUTS or output_kind not in PRINT_OUTPUTS:
        raise HTTPException(422, "Choose a model input and a printable output format")
    plugin_id = body.provider_plugin_id
    if plugin_id is not None:
        producer = gcode_producer_for(plugin_id)
        if producer is None or input_kind not in producer.accepted_inputs or output_kind not in producer.output_kinds:
            raise HTTPException(422, "Choose an enabled service that supports both formats")
        await session.merge(PrintConversionDefault(input_kind=input_kind, output_kind=output_kind, provider_plugin_id=plugin_id))
    else:
        row = await session.get(PrintConversionDefault, (input_kind, output_kind))
        if row is not None:
            await session.delete(row)
    await session.commit()
    return {"provider_plugin_id": plugin_id}


@router.put("/print-conversion/brands/{manufacturer_id}", summary="Set the preferred print conversion service for a printer brand",
            response_model=ConversionChoiceOut, dependencies=[Depends(require_scope("settings:write"))])
async def set_brand_converter(manufacturer_id: str, body: ConversionProviderChoice,
                              session: AsyncSession = Depends(get_session)) -> dict:
    known = await session.scalar(select(PrinterModelRecord.id).where(
        PrinterModelRecord.manufacturer_id == manufacturer_id).limit(1))
    if known is None:
        raise HTTPException(404, "Unknown printer brand")
    plugin_id = body.provider_plugin_id
    if plugin_id is not None:
        if plugin_id not in enabled_provider_ids():
            raise HTTPException(422, "Choose an enabled print conversion service")
        await session.merge(BrandConversionPreference(manufacturer_id=manufacturer_id, provider_plugin_id=plugin_id))
    else:
        row = await session.get(BrandConversionPreference, manufacturer_id)
        if row is not None:
            await session.delete(row)
    await session.commit()
    return {"provider_plugin_id": plugin_id}


MAX_DEAD_AFTER_MINUTES = 1440


class QueueConfigOut(BaseModel):
    check_interval_minutes: int
    # Minutes a printer may be offline before it counts as dead (its running job fails and is requeued at the top). 0 = never.
    printer_dead_after_minutes: int
    # A part is held for a person after failing on this many different printers (BIZ-364).
    part_retry_limit: int
    # A printer is waived for a part after failing it this many times (BIZ-365).
    waive_after: int
    # Fleet-wide waiver thresholds (0 = off): a printer waived for this many parts is flagged / pulled out of the queue. A
    # printer's own threshold, when set, wins.
    waiver_flag_at: int
    waiver_stop_at: int
    # How a new print group packs: "pool" (each printer packs its own next plate) or "fixed" (once, at generate).
    default_group_strategy: Literal["pool", "fixed"]
    # A plate cleared without results: a completed print counts as all good / is left awaiting results; a failed print counts as
    # all failed (printed again) / is left awaiting results.
    plate_clear_complete: Literal["assume_good", "ask"]
    plate_clear_failed: Literal["assume_failed", "ask"]
    # Switch a printer's queue off after this many failed prints in a row (0 = never).
    pause_after_failed_prints: int
    # BIZ-414 printer holds: alarm severity that holds a printer (None = never), a halted print (runout ...) holds it,
    # offline this many minutes holds it (0 = never), a print Themis didn't send holds it.
    hold_alarm_severity: Severity | None = None
    hold_on_print_halt: bool = False
    hold_offline_minutes: int = 0
    hold_on_external_use: bool = True
    # BIZ-412 staggered starts: at most this many printers / watts heating at once per circuit (0 = no limit); a printer
    # leaves the heat-up phase at bed target, first progress, or after heating_timeout_minutes.
    max_heating_printers: int = 0
    max_heating_watts: int = 0
    heating_timeout_minutes: int = 15
    operator_name: str | None
    snapshot_interval_seconds: int
    estimates_enabled: bool
    # Slicing cache (BIZ-191): reslice a cached version whose presets/slicer changed (True) or still print it (False).
    slice_cache_use_latest_settings: bool
    # IANA zone for availability schedules and priority timeblocks (BIZ-403).
    timezone: str


class QueueConfigIn(BaseModel):
    check_interval_minutes: int | None = None
    printer_dead_after_minutes: int | None = Field(default=None, ge=0, le=MAX_DEAD_AFTER_MINUTES)
    part_retry_limit: int | None = Field(default=None, ge=1, le=20)
    waive_after: int | None = Field(default=None, ge=1, le=20)
    waiver_flag_at: int | None = Field(default=None, ge=0, le=1000)
    waiver_stop_at: int | None = Field(default=None, ge=0, le=1000)
    default_group_strategy: Literal["pool", "fixed"] | None = None
    plate_clear_complete: Literal["assume_good", "ask"] | None = None
    plate_clear_failed: Literal["assume_failed", "ask"] | None = None
    pause_after_failed_prints: int | None = Field(default=None, ge=0, le=20)
    # "off" switches alarm holds off (null means "leave unchanged", like every other field here)
    hold_alarm_severity: Severity | Literal["off"] | None = None
    hold_on_print_halt: bool | None = None
    hold_offline_minutes: int | None = Field(default=None, ge=0, le=7 * 24 * 60)
    hold_on_external_use: bool | None = None
    max_heating_printers: int | None = Field(default=None, ge=0, le=1000)
    max_heating_watts: int | None = Field(default=None, ge=0, le=1_000_000)
    heating_timeout_minutes: int | None = Field(default=None, ge=1, le=240)
    operator_name: str | None = None
    snapshot_interval_seconds: int | None = None
    estimates_enabled: bool | None = None
    slice_cache_use_latest_settings: bool | None = None
    timezone: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, v: str | None) -> str | None:
        if v is not None and not schedules.valid_zone(v):
            raise ValueError(f"Unknown timezone {v!r}; use an IANA name such as Europe/Berlin")
        return v


class CostConfigModel(BaseModel):
    """Shop-wide hourly rates used for every project's expenses (applied live — see services/job_costs.py)."""
    machine_rate_per_hour: float = Field(default=0.0, ge=0, le=100_000)
    labour_rate_per_hour: float = Field(default=0.0, ge=0, le=100_000)


@router.get("/costs", response_model=CostConfigModel, summary="Get the shop cost model",
            dependencies=[Depends(require_scope("settings:read"))])
async def get_cost_config(session: AsyncSession = Depends(get_session)) -> CostConfigModel:
    row = await session.get(CostConfig, 1)
    return CostConfigModel(machine_rate_per_hour=row.machine_rate_per_hour if row else 0.0,
                           labour_rate_per_hour=row.labour_rate_per_hour if row else 0.0)


@router.put("/costs", response_model=CostConfigModel, summary="Set the shop cost model",
            dependencies=[Depends(require_scope("settings:write"))])
async def put_cost_config(body: CostConfigModel, session: AsyncSession = Depends(get_session)) -> CostConfigModel:
    """Re-prices every project's machine and labour expenses immediately — past jobs included."""
    row = await session.get(CostConfig, 1)
    if row is None:
        row = CostConfig(id=1)
        session.add(row)
    row.machine_rate_per_hour = body.machine_rate_per_hour
    row.labour_rate_per_hour = body.labour_rate_per_hour
    await session.commit()
    return body


async def _get_or_create_queue(session: AsyncSession) -> QueueConfig:
    row = await session.get(QueueConfig, 1)
    if row is None:
        row = QueueConfig(id=1, check_interval_minutes=5, printer_dead_after_minutes=30, part_retry_limit=2, waive_after=2,
                          waiver_flag_at=0, waiver_stop_at=0, default_group_strategy="pool", plate_clear_complete="assume_good",
                          plate_clear_failed="assume_failed", pause_after_failed_prints=3,
                          snapshot_interval_seconds=2, estimates_enabled=False,
                          slice_cache_use_latest_settings=True)
        session.add(row)
        await session.flush()
    return row


@router.get("/queue", response_model=QueueConfigOut, summary="Get queue config",
           dependencies=[Depends(require_scope("settings:read"))])
async def get_queue_config(session: AsyncSession = Depends(get_session)) -> QueueConfig:
    """Queue engine settings: poll interval, operator name, snapshot interval, background estimates, and the slicing
    cache's stale-version policy."""
    return await _get_or_create_queue(session)


@router.put("/queue", response_model=QueueConfigOut, summary="Update queue config",
           dependencies=[Depends(require_scope("settings:write"))])
async def update_queue_config(
    body: QueueConfigIn,
    session: AsyncSession = Depends(get_session),
) -> QueueConfig:
    """Update one or more queue engine settings. Omitted fields are left unchanged."""
    row = await _get_or_create_queue(session)
    if body.check_interval_minutes is not None:
        row.check_interval_minutes = max(1, body.check_interval_minutes)
    if body.printer_dead_after_minutes is not None:
        row.printer_dead_after_minutes = body.printer_dead_after_minutes
    if body.part_retry_limit is not None:
        row.part_retry_limit = body.part_retry_limit
    if body.waive_after is not None:
        row.waive_after = body.waive_after
    if body.waiver_flag_at is not None:
        row.waiver_flag_at = body.waiver_flag_at
    if body.waiver_stop_at is not None:
        row.waiver_stop_at = body.waiver_stop_at
    if body.default_group_strategy is not None:
        row.default_group_strategy = body.default_group_strategy
    if body.plate_clear_complete is not None:
        row.plate_clear_complete = body.plate_clear_complete
    if body.plate_clear_failed is not None:
        row.plate_clear_failed = body.plate_clear_failed
    if body.pause_after_failed_prints is not None:
        row.pause_after_failed_prints = body.pause_after_failed_prints
    if body.hold_alarm_severity is not None:
        row.hold_alarm_severity = None if body.hold_alarm_severity == "off" else body.hold_alarm_severity
    if body.hold_on_print_halt is not None:
        row.hold_on_print_halt = body.hold_on_print_halt
    if body.hold_offline_minutes is not None:
        row.hold_offline_minutes = body.hold_offline_minutes
    if body.hold_on_external_use is not None:
        row.hold_on_external_use = body.hold_on_external_use
    power_changed = False
    for field in ("max_heating_printers", "max_heating_watts", "heating_timeout_minutes"):
        value = getattr(body, field)
        if value is not None and value != getattr(row, field):
            setattr(row, field, value)
            power_changed = True
    if body.operator_name is not None:
        row.operator_name = body.operator_name or None
    if body.snapshot_interval_seconds is not None:
        row.snapshot_interval_seconds = max(1, body.snapshot_interval_seconds)
    if body.estimates_enabled is not None:
        row.estimates_enabled = body.estimates_enabled
        if not body.estimates_enabled:
            from sqlalchemy import text as _text
            await session.execute(
                _text("UPDATE jobs SET estimate_status=NULL WHERE estimate_status='pending'")
            )
    if body.slice_cache_use_latest_settings is not None:
        row.slice_cache_use_latest_settings = body.slice_cache_use_latest_settings
    zone_changed = body.timezone is not None and body.timezone != row.timezone
    if body.timezone is not None and zone_changed:
        row.timezone = body.timezone
        # Schedule times now mean another instant: only events after this change fire (none is "caught up" retroactively).
        await session.execute(update(Printer).where(Printer.schedule_id.is_not(None))
                              .values(schedule_last_event_at=schedules.utcnow().isoformat()))
    await session.commit()
    await session.refresh(row)
    if zone_changed or power_changed:
        queue_engine.wake()                                  # a raised power budget lets waiting starts go now
    return row


# ---------------------------------------------------------------------------
# Webhook config
# ---------------------------------------------------------------------------

class WebhookConfigOut(BaseModel):
    url: str | None
    has_secret: bool
    events: list[str]


class WebhookConfigIn(BaseModel):
    url: str | None = None
    secret: str | None = None
    events: list[str] | None = None


def _webhook_out(row: WebhookDestination | None) -> WebhookConfigOut:
    return WebhookConfigOut(url=webhook_service.mask_url(row.url) if row else None, has_secret=bool(row and row.secret is not None),
                            events=list(row.events or []) if row else [])


@router.get("/webhook", response_model=WebhookConfigOut, summary="Get webhook config",
           dependencies=[Depends(require_scope("settings:read"))])
async def get_webhook_config(session: AsyncSession = Depends(get_session)) -> WebhookConfigOut:
    """The `default` outbound webhook (see `/api/v1/webhooks` for any number of destinations): endpoint URL, whether an HMAC secret is
    set, and subscribed event types. The secret itself never round-trips - omit `secret` on PUT to leave it unchanged."""
    return _webhook_out(await webhook_service.default_destination(session))


@router.put("/webhook", response_model=WebhookConfigOut, summary="Update webhook config",
           dependencies=[Depends(require_scope("settings:write"))])
async def update_webhook_config(
    body: WebhookConfigIn,
    session: AsyncSession = Depends(get_session),
) -> WebhookConfigOut:
    """Update webhook settings. Omitted fields (including `secret`) are left unchanged; an
    empty string for `secret` clears it."""
    row = await webhook_service.default_destination(session, create=True)
    try:
        webhook_service.check_url_write(row.url, body.url)
    except webhook_service.MaskedUrlError as e:
        raise HTTPException(422, str(e)) from None
    if body.url is not None and not webhook_service.url_unchanged(row.url, body.url):   # the masked URL echoed back keeps the stored one
        row.url = body.url or None
    if body.secret is not None:
        row.secret = body.secret or None
    if body.events is not None:
        row.events = body.events
    row.updated_at = webhook_service.now_iso()
    await session.commit()
    await session.refresh(row)
    return _webhook_out(row)


# ---------------------------------------------------------------------------
# Notification config (ntfy / Discord / email)

# ---------------------------------------------------------------------------
# Fleet backup / restore
# ---------------------------------------------------------------------------

def _redact_connection_config(printer_type: str, cfg: dict) -> dict:
    """Blank out credential fields (access codes, API keys, passwords) before a
    connection_config is written to a downloadable file. Which fields are secret is
    driven by each printer client's own `connection_fields()` declaration
    (`field_type == "password"`), not a hardcoded key list, so a new vendor client is
    covered automatically as long as it marks its own secret fields correctly."""
    cls = client_class(printer_type)
    if cls is None:
        return dict(cfg)
    secret_names = {f.name for f in cls.connection_fields() if f.field_type == "password"}
    return {k: ("" if k in secret_names else v) for k, v in cfg.items()}


@router.get(
    "/fleet-backup",
    summary="Download fleet backup",
    responses={},
    dependencies=[Depends(require_scope("settings:read"))],
)
async def fleet_backup(
    include_credentials: bool = False,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Export all printer configs as a downloadable JSON file.

    By default, credential fields in each printer's `connection_config` (access codes,
    API keys — whatever that printer's client marks as `field_type: "password"`) are
    blanked out. The file is a plaintext download that ends up in ~/Downloads and
    whatever syncs it; printer LAN credentials shouldn't ride along by default. Pass
    `include_credentials=true` to export them anyway (e.g. for a personal encrypted
    backup you control end to end).

    The response has `Content-Disposition: attachment; filename=themis-fleet-backup.json`
    so browsers will prompt to save it. Import with `POST /settings/fleet-import`."""
    result = await session.execute(select(Printer))
    printers = result.scalars().all()
    # The model -> slicer machine profile mappings (BIZ-294) are what a restored fleet slices with: keyed by the model's
    # plugin/manufacturer/model identity, since the registry UUID is local to this install.
    models = {m.id: m for m in (await session.execute(select(PrinterModelRecord))).scalars()}
    mappings = [
        {"plugin_id": models[r.model_uuid].plugin_id, "manufacturer_id": models[r.model_uuid].manufacturer_id,
         "model_id": models[r.model_uuid].model_id, "provider_plugin_id": r.provider_plugin_id,
         "nozzle_diameter_mm": r.nozzle_diameter_mm, "flow": r.flow, "machine_profile": r.machine_profile,
         "is_default": r.is_default}
        for r in await slicer_profiles.mapping_rows(session) if r.model_uuid in models]

    sched_rows = (await session.execute(select(AvailabilitySchedule).order_by(AvailabilitySchedule.id))).scalars().all()
    sched_names = {s.id: s.name for s in sched_rows}

    data = {
        "themis_backup_version": _BACKUP_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "credentials_redacted": not include_credentials,
        "printers": [
            {
                "name": p.name,
                "printer_type": p.printer_type,
                "plugin_id": p.plugin_id,
                "manufacturer_id": p.manufacturer_id,
                "model_id": p.model_id,
                "connection_config": (
                    (p.connection_config or {}) if include_credentials
                    else _redact_connection_config(p.printer_type, p.connection_config or {})
                ),
                "orca_printer_profiles": p.orca_printer_profiles or [],
                "machine_profile_override": p.machine_profile_override,
                "preferred_slicer_plugin_id": p.preferred_slicer_plugin_id,
                "nozzle_variant": p.nozzle_variant,
                "topology_config": p.topology_config,
                "loaded_filaments": p.loaded_filaments or [],
                "build_plate_type": p.build_plate_type,
                "enabled": p.enabled,
                "queue_on": p.queue_on,
                "queue_paused_reason": p.queue_paused_reason,
                # BIZ-403: the schedule by name (ids are local to this install); restored with its window by fleet-import
                "schedule": sched_names.get(p.schedule_id) if p.schedule_id is not None else None,
                "schedule_paused": p.schedule_paused,
            }
            for p in printers
        ],
        "schedules": [{"name": s.name, "start_time": s.start_time, "end_time": s.end_time} for s in sched_rows],
        "slicer_profiles": mappings,
        "model_slicer_defaults": [
            {"plugin_id": m.plugin_id, "manufacturer_id": m.manufacturer_id, "model_id": m.model_id,
             "default_slicer_plugin_id": m.default_slicer_plugin_id}
            for m in models.values() if m.default_slicer_plugin_id is not None
        ],
    }

    payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="themis-fleet-backup.json"'},
    )


class FleetImportReport(BaseModel):
    imported: int
    skipped: int
    warnings: list[str]


@router.post(
    "/fleet-import",
    response_model=FleetImportReport,
    summary="Import fleet backup",
    responses={
        400: {"description": "Invalid or unsupported backup file"},
    },
    dependencies=[Depends(require_scope("settings:write"))],
)
async def fleet_import(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> FleetImportReport:
    """Import printer configs from a backup file. Profile resolution failures are non-fatal.

    Backups exported without `include_credentials=true` (the default) have blank
    credential fields — imported printers will need those re-entered before they can
    connect; the report's `warnings` flags which ones.

    Returns a report with counts of imported and skipped printers plus any warnings
    about unrecognised OrcaSlicer profile names."""
    raw = await file.read()
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise HTTPException(400, f"Invalid JSON: {exc}")

    if not isinstance(data, dict) or "printers" not in data:
        raise HTTPException(400, "Not a valid Themis fleet backup file")

    version = data.get("themis_backup_version", 0)
    if version < 1:
        raise HTTPException(400, f"Unsupported backup version: {version}")

    # Fetch catalog once for profile-name validation (best-effort)
    cat = None
    try:
        cat = await catalog_service.get_cached_catalog()
    except Exception:
        pass

    machine_names: set[str] = set()
    filament_names: set[str] = set()
    if cat is not None:
        from ...services.catalog_utils import catalog_name_sets
        machine_names, _, filament_names, _ = catalog_name_sets(cat)

    warnings: list[str] = []
    imported = 0
    new_ids: list[PrinterId] = []
    skipped = 0

    await model_registry.sync_registry(session)
    for m in data.get("slicer_profiles") or []:
        try:
            provider = m["provider_plugin_id"]
            uuid_ = await model_registry.model_uuid_for(session, m["plugin_id"], m["manufacturer_id"], m["model_id"])
            variant = slicer_profiles.NozzleVariant(float(m["nozzle_diameter_mm"]), m.get("flow") or "standard")
            if uuid_ is None or variant.flow not in slicer_profiles.FLOWS or not m.get("machine_profile") or variant.diameter_mm <= 0:
                raise ValueError("unknown model or malformed row")
        except (KeyError, TypeError, ValueError):
            warnings.append(f"slicer profile mapping skipped — {m!r}")
            continue
        rows = await slicer_profiles.mapping_rows(session, uuid_)
        mine = [r for r in rows if r.provider_plugin_id == provider]
        if any(slicer_profiles.variant_of(r) == variant for r in mine):
            continue                                  # an existing mapping on this install wins
        # the file's default wins only when this install has none; a model/provider is never left without a default, so the first
        # imported row is promoted when the file marks none
        session.add(PrinterModelSlicerProfile(
            model_uuid=uuid_, provider_plugin_id=provider, nozzle_diameter_mm=variant.diameter_mm,
            flow=variant.flow, machine_profile=m["machine_profile"],
            is_default=not mine or (bool(m.get("is_default")) and not any(r.is_default for r in mine))))
        await session.flush()

    for item in data.get("model_slicer_defaults") or []:
        try:
            provider_id = item["default_slicer_plugin_id"]
            if not isinstance(provider_id, str) or not provider_id or len(provider_id) > 64:
                raise ValueError("invalid slicer plugin id")
            uuid_ = await model_registry.model_uuid_for(session, item["plugin_id"], item["manufacturer_id"], item["model_id"])
            model = await model_registry.get_model(session, uuid_) if uuid_ else None
            if model is None or not any(r.provider_plugin_id == provider_id and r.is_default
                                       for r in await slicer_profiles.mapping_rows(session, uuid_)):
                raise ValueError("unknown model or missing default mapping")
        except (KeyError, TypeError, ValueError):
            warnings.append("Model slicer default skipped because its model or mapping is missing or invalid")
            continue
        if model.default_slicer_plugin_id is None:
            model.default_slicer_plugin_id = provider_id

    # Availability schedules (BIZ-403), matched by name: an existing schedule of that name on this install wins (its window is
    # kept); a missing one is created from the file.
    by_name: dict[str, AvailabilitySchedule] = {}
    for s in (await session.execute(select(AvailabilitySchedule).order_by(AvailabilitySchedule.id))).scalars():
        if s.name in by_name:
            warnings.append(f"Schedule '{s.name}' exists more than once here — imported printers use the oldest")
        else:
            by_name[s.name] = s
    seen_in_file: set[str] = set()
    for item in data.get("schedules") or []:
        try:
            name, start, end = item["name"], item["start_time"], item["end_time"]
            name = name.strip() if isinstance(name, str) else name
            if not isinstance(name, str) or not 0 < len(name) <= 80 or start == end:
                raise ValueError("invalid schedule")
            parse_hhmm(start)
            parse_hhmm(end)
        except (KeyError, TypeError, ValueError):
            warnings.append("Schedule skipped because it is invalid")
            continue
        if name in seen_in_file:
            warnings.append(f"Schedule '{name}' appears more than once in the backup — only the first was used")
            continue
        seen_in_file.add(name)
        if name not in by_name:
            row = AvailabilitySchedule(name=name, start_time=start, end_time=end, created_at=schedules.utcnow().isoformat())
            session.add(row)
            await session.flush()
            by_name[name] = row

    for pr in data.get("printers", []):
        pname = pr.get("name") or "Unnamed Printer"
        ptype = pr.get("printer_type", "")

        has_identity = bool(pr.get("plugin_id") and pr.get("manufacturer_id") and pr.get("model_id"))
        # An old backup carries only the legacy `printer_type`; one with no legacy mapping must not be adopted by whichever plugin
        # happens to share that key now (that would silently pick a connection provider): it is skipped, never guessed.
        if client_class(ptype) is None or (not has_identity and ptype not in LEGACY_IDENTITY):
            warnings.append(f"'{pname}': skipped — unknown printer type '{ptype}'")
            skipped += 1
            continue

        orca_profiles: list[str] = pr.get("orca_printer_profiles") or []
        # `current_orca_printer_profile` is the pre-BIZ-294 name of the override
        current_profile: str | None = pr.get("machine_profile_override") or pr.get("current_orca_printer_profile")
        loaded: list[dict] = pr.get("loaded_filaments") or []
        conn_cfg: dict = pr.get("connection_config") or {}

        client_cls = client_class(ptype)
        secret_names = {f.name for f in client_cls.connection_fields() if f.field_type == "password"} if client_cls else set()
        blank_secrets = sorted(n for n in secret_names if not conn_cfg.get(n))
        if blank_secrets:
            warnings.append(
                f"'{pname}': credentials not included in this backup "
                f"({', '.join(blank_secrets)}) — re-enter before connecting"
            )

        if cat:
            for prof in orca_profiles:
                if prof not in machine_names:
                    warnings.append(f"'{pname}': Orca machine profile '{prof}' not found in catalog")
            if current_profile and current_profile not in machine_names:
                warnings.append(f"'{pname}': active Orca profile '{current_profile}' not found in catalog")
            for slot in loaded:
                fp = slot.get("filament_profile")
                if fp and fp not in filament_names:
                    warnings.append(
                        f"'{pname}' slot {slot.get('slot', '?')}: filament profile '{fp}' not found in catalog"
                    )

        if pr.get("plugin_id") and pr.get("manufacturer_id") and pr.get("model_id"):
            # a backup's own identity is kept as written: if its plugin is not installed here the printer is imported dormant
            # (plugin_removed) rather than lost or guessed
            identity: tuple[str | None, str | None, str | None] = (pr["plugin_id"], pr["manufacturer_id"], pr["model_id"])
        else:                                   # an older backup only has the legacy printer_type
            try:
                identity = resolve_legacy(ptype)
            except IdentityError:               # a type with no legacy mapping (only a hand-edited file): no identity to invent
                identity = (None, None, None)
        id_plugin, id_manufacturer, id_model = identity
        model_uuid = (await model_registry.model_uuid_for(session, id_plugin, id_manufacturer, id_model)
                      if id_plugin and id_manufacturer and id_model else None)
        preferred_slicer = pr.get("preferred_slicer_plugin_id")
        if preferred_slicer is not None and (not isinstance(preferred_slicer, str) or not 0 < len(preferred_slicer) <= 64):
            warnings.append(f"'{pname}': invalid preferred slicer ignored")
            preferred_slicer = None
        nozzle = slicer_profiles.NozzleVariant.parse(pr.get("nozzle_variant"))
        printer = Printer(
            name=pname,
            printer_type=ptype,
            model_uuid=model_uuid,
            plugin_id=identity[0],
            manufacturer_id=identity[1],
            model_id=identity[2],
            connection_config=printer_setup.strip_blank(conn_cfg),   # a redacted secret is absent, never ""
            orca_printer_profiles=orca_profiles,
            machine_profile_override=current_profile,
            preferred_slicer_plugin_id=preferred_slicer,
            nozzle_variant=nozzle.as_dict() if nozzle else None,
            topology_config=pr.get("topology_config") or {},
            loaded_filaments=inventory_refs.normalize_slots(loaded),
            build_plate_type=pr.get("build_plate_type"),
            enabled=pr.get("enabled", True),
            queue_on=pr.get("queue_on", True),
            queue_paused_reason=pr.get("queue_paused_reason") if not pr.get("queue_on", True) else None,
            configured=False,                   # BIZ-369: re-tested here, never trusted from the backup
        )
        sched_name = pr.get("schedule").strip() if isinstance(pr.get("schedule"), str) else None
        schedule = by_name.get(sched_name) if isinstance(sched_name, str) else None
        if sched_name and schedule is None:
            warnings.append(f"'{pname}': schedule '{sched_name}' not in this backup — printer left unscheduled")
        if schedule is not None:                 # only events from now on fire; the queue state is kept as backed up
            printer.schedule_id, printer.schedule_paused = schedule.id, bool(pr.get("schedule_paused"))
            printer.schedule_last_event_at = schedules.utcnow().isoformat()
        elif (printer.queue_paused_reason or "").startswith(schedules.OFF_SCHEDULE_PREFIX):
            printer.queue_paused_reason = None   # no schedule to name: the queue stays off, without a stale reason
        other = await printer_ownership.conflict(session, printer.connection_config)
        if other is not None:
            warnings.append(f"'{pname}': skipped — {printer_ownership.reason(other)}")
            skipped += 1
            continue
        try:
            async with session.begin_nested():
                session.add(printer)
                await session.flush()
        except IntegrityError as exc:
            if printer_ownership.ERROR not in str(exc.orig):
                raise
            warnings.append(f"'{pname}': skipped — printer already owned by another binding")
            skipped += 1
            continue
        printer_manager.set_printer_plugin(printer.id, printer.plugin_id)
        printer_manager.set_configured(printer.id, False)
        new_ids.append(printer.id)

        imported += 1

    await session.commit()
    factory = async_sessionmaker(session.bind, class_=AsyncSession, expire_on_commit=False)
    for printer_id in new_ids:
        printer_setup.schedule(printer_id, factory)

    return FleetImportReport(imported=imported, skipped=skipped, warnings=warnings)
