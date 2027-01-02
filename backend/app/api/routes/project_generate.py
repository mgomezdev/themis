"""Generate: pack a project's items into plates through the construction provider, store the packs in the library and queue a job per plate; plus the held-job actions.

Part of the `projects` routes: registered on the same `router` and imported at the bottom of projects.py.
What tests replace on that module (get_library_store, get_project_constructor, queue_engine, refresh_content_hash, secrets) is read as `_projects.<name>` at call time, so one patch
point covers every projects route.
"""
from __future__ import annotations

import asyncio
import contextlib
import re
import hashlib
import io
import json
import tempfile
import uuid as _uuid
from pathlib import Path
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, Literal, Optional
from fastapi import Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from ._filament_ask import row_tuple, tuple_columns
from ...services.filament_tuple import FilamentTuple
from ...auth import require_scope
from ..schemas.projects import FailureOut, GenerateOut, HeldResolvedOut, ProjectOut, ReprintPreviewOut, ReviewOut
from ... import config
from ...database import get_session
from ...models import Job, JobModelTarget, JobPrinterConfig, Printer, Project, ProjectGroup, ProjectItem, QueueConfig, SlicedVersion, UploadedFile
from ...services import idempotency, job_history, model_targets, pack_staging, print_results, project_events, project_groups, slice_cache, bed_requirement
from ...services.three_mf_parser import plate_numbers
from ...services.artifact_store import ArtifactError, ArtifactStore
from ...services.library_store import get_filecache_store, is_history_key
from ...services.library_scanner import (
    ACTIVE_JOB_STATUSES, LibraryScanner, fresh_content_hash,
)
from ...services.providers.contract import (
    Action, CancelToken, ConstructInput, ConstructRequest, ErrorCode, ProjectConstructor, ProviderError, Reason, TargetPrinter,
    resolve_construct,
)

from . import projects as _projects
from .projects import (  # noqa: I001
    GenerateRequest,
    _get_project_or_404,
    _job_count,
    _now_iso,
    _remember,
    _slugify,
    _remaining_items,
    logger,
    router,
)
from ...enums import EstimateStatus, JobStatus
from ...ids import ProjectId, ProjectItemId
from ...services.project_groups import ResolvedTargets
from ...services.providers.contract import PlateManifest


# ---------------------------------------------------------------------------
# Generate — packs STLs one 3MF per filament group via Orca, saves to library,
# and queues one job per plate.
# ---------------------------------------------------------------------------


async def _max_queue_position(session: AsyncSession) -> float:
    """The last place in the queue: jobs and pools (BIZ-362: a pool is a queue entry too), so nothing ties with a pool."""
    jobs = (await session.execute(select(func.max(Job.queue_position)))).scalar_one_or_none() or 0.0
    pools = (await session.execute(select(func.max(ProjectGroup.queue_position)))).scalar_one_or_none() or 0.0
    return max(jobs, pools)


def _parse_plate_nums(path: Path) -> list[int]:
    try:
        import zipfile
        with zipfile.ZipFile(path) as zf:
            return plate_numbers(zf)
    except Exception:
        return []


PACK_FOLDER = pack_staging.PACK_FOLDER


async def _stored(store: ArtifactStore, key: str) -> bool:
    """Whether the library holds `key`; a key the store refuses (e.g. a legacy row with an empty `relative_path`) is absent."""
    try:
        return await asyncio.to_thread(store.exists, key)
    except ArtifactError:
        return False


def _round_robin_quantities(group_items: Iterable[ProjectItem], num_plates: int) -> list[dict[str, int]]:
    """The pre-manifest guess: each item's quantity spread evenly over the plates, the remainder on the first ones."""
    return [{str(item.id): item.quantity // num_plates + (1 if i < item.quantity % num_plates else 0) for item in group_items}
            for i in range(num_plates)]


def _plate_item_quantities(manifest: PlateManifest | None, wanted: list[tuple[str, int, str]], group_items: Iterable[ProjectItem], plate_nums: list[int]) -> list[dict[str, int]] | None:
    """Per plate (in `plate_nums` order), how many of each project item it holds, from the constructor's `PlateManifest`
    (BIZ-359). `wanted[i]` is pack input i = (key, total qty, file id); items sharing a file are filled in item order. None when
    there is no manifest or it disagrees with the request (plates, input indexes or per-input totals): never half-trusted."""
    if manifest is None or set(manifest.plates) != set(plate_nums):
        return None
    totals = [0] * len(wanted)
    for counts in manifest.plates.values():
        for idx, n in counts.items():
            if not 0 <= idx < len(wanted):
                return None
            totals[idx] += n
    # A bundle (a 3MF plate) is several parts per copy (BIZ-356): count copies, from the manifest's requested instances.
    requested = getattr(manifest, "requested", None) or {}
    per_copy = [max(1, requested.get(i, w[1]) // w[1]) for i, w in enumerate(wanted)]
    if totals != [w[1] * per_copy[i] for i, w in enumerate(wanted)]:
        return None
    by_file: dict[str, list] = {}
    for item in group_items:
        by_file.setdefault(str(item.file_id), []).append(item)
    left = {item.id: item.quantity for item in group_items}
    by_ref = {f"item-{item.id}": [item] for item in group_items}
    seen = [0] * len(wanted)          # instances of each input on the plates so far: copies are credited cumulatively, so a
    out: list[dict[str, int]] = []    # split bundle spread over plates still sums to its quantity
    for plate in plate_nums:
        q = {str(item.id): 0 for item in group_items}
        for idx, n in sorted(manifest.plates[plate].items()):
            before = seen[idx]
            seen[idx] += n
            n = seen[idx] // per_copy[idx] - before // per_copy[idx]
            ref = wanted[idx][2]
            for item in by_ref.get(ref) or by_file.get(ref, []):
                take = min(n, left[item.id])
                q[str(item.id)] += take
                left[item.id] -= take
                n -= take
        out.append(q)
    return out


def _stored_manifest(store: ArtifactStore, key: str, constructor: ProjectConstructor | None) -> PlateManifest | None:
    """The constructor's manifest for a stored pack (the reader needs a path, so the artifact is materialized); None without one."""
    if constructor is None:
        return None
    try:
        with store.materialize(key) as local:
            return constructor.plate_manifest(Path(local))
    except Exception:            # a third-party provider that breaks the "never raises" rule must not fail a committed pack
        logger.warning("plate manifest read failed for %s; using round-robin plate counts", key, exc_info=True)
        return None


def _stored_plate_nums(store: ArtifactStore, key: str) -> list[int]:
    """Plate numbers of a stored pack: the zip reader needs a path, so the artifact is materialized."""
    with store.materialize(key) as local:
        return _parse_plate_nums(local)


def _pack_thumbnails(session: AsyncSession, store: ArtifactStore, key: str, file_id: int) -> dict[int, str]:
    """Publish a pack's per-plate renders to the filecache -> {plate number: thumbnail key}. A plate without one is left
    out, and a failure only costs the previews. Blocking: call from a worker thread."""
    scanner = LibraryScanner(session, config.get_library_dir(), config.get_filecache_dir(),
                             library_store=store, filecache_store=get_filecache_store())
    try:
        return {p["plate_number"]: p["thumbnail_path"] for p in scanner.parse_plates(key, file_id) if p["thumbnail_path"]}
    except Exception:
        logger.warning("could not extract the plate previews of pack %s", key, exc_info=True)
        return {}


# One pack input: (key, quantity, ref), plus a per-input selection (`object_id` / `plate` / `rule`) for a 3MF item.
_Wanted = tuple[str, int, str] | tuple[str, int, str, dict[str, Any]]


def _construct_stored_models(store: ArtifactStore, constructor: ProjectConstructor, wanted: list[_Wanted],
                             target: TargetPrinter, cancel: CancelToken | None = None) -> bytes:
    """Build one project from the stored STLs `wanted` = (key, quantity, ref), each passed once. The constructor takes paths,
    so each artifact is materialized for the duration of the call. Blocking: call from a worker thread."""
    with contextlib.ExitStack() as stack:
        inputs = tuple(ConstructInput(stack.enter_context(store.materialize(w[0])), w[1], w[2],
                                      **({k: v for k, v in w[3].items() if v is not None} if len(w) > 3 else {}))
                       for w in wanted)
        out_dir = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        return constructor.construct(ConstructRequest(inputs, target), out_dir, cancel=cancel).path.read_bytes()


async def _require_ready(constructor: ProjectConstructor | None) -> ProjectConstructor:
    """The readiness half of `resolve_construct`: probed only when a group actually has to be built (a reused pack needs no
    provider), at most once per request. Returns the constructor, narrowed (a caller with no provider gets a 503)."""
    if constructor is None:
        raise HTTPException(503, "The project builder is unavailable: no provider is configured")
    status = await asyncio.to_thread(constructor.status)
    if resolve_construct(constructor, status).action is Action.BLOCKED:
        raise HTTPException(503, f"The project builder is unavailable: {status.detail or status.state.value}")
    return constructor


async def _construct_in_thread(store: ArtifactStore, constructor: ProjectConstructor, wanted: list[_Wanted],
                               target: TargetPrinter) -> bytes:
    """`_construct_stored_models` in a worker thread. If the request is cancelled meanwhile, the thread runs on, so the
    provider is told to stop (and discard its result) through the cancel token."""
    cancel = CancelToken()
    try:
        return await asyncio.to_thread(_construct_stored_models, store, constructor, wanted, target, cancel)
    except asyncio.CancelledError:
        cancel.cancel()
        raise


def _construct_http_error(err: ProviderError) -> HTTPException:
    if err.code in (ErrorCode.NOT_READY, ErrorCode.UNREACHABLE):
        return HTTPException(503, f"The project builder is unavailable: {err}")
    if err.code is ErrorCode.TIMEOUT:
        return HTTPException(504, "Generation timed out — try fewer parts or reduce quantities")
    if err.code in (ErrorCode.UNSUPPORTED_INPUT, ErrorCode.UNSUPPORTED_TARGET):
        return HTTPException(422, f"The project builder cannot build this project: {err}")
    return HTTPException(502, f"Project builder error during generation: {err}")


async def _reusable_pack(session: AsyncSession, recipe_hash: str) -> UploadedFile | None:
    """The newest earlier pack made from the same recipe whose file is still there with the bytes it was saved with, or None.
    Packs live in the job history store (BIZ-441); one that no longer matches its hash is skipped (never reused)."""
    rows = (await session.execute(
        select(UploadedFile).where(UploadedFile.pack_recipe_hash == recipe_hash, UploadedFile.missing.is_(False),
                                   UploadedFile.damaged.is_(False))
        .order_by(UploadedFile.id.desc())
    )).scalars().all()
    for f in rows:
        if not f.content_hash:
            continue
        store = _projects.get_library_store()
        if is_history_key(f.relative_path):
            if not await asyncio.to_thread(store.exists, f.relative_path):
                continue
            if await job_history.check(session, f, store):   # full re-hash: a history file is checked on every reuse
                return f
            await session.commit()                          # the damaged flag
            continue
        fresh = await asyncio.to_thread(
            fresh_content_hash, store, f.relative_path, f.content_hash, f.size_bytes, f.mtime)
        if fresh is not None and fresh[0] == f.content_hash:   # present and not edited since it was packed
            return f
    return None


def _filament_label(ask: FilamentTuple) -> str:
    """Short string for use in generated 3MF filenames."""
    parts = [p.lower() for p in (ask.manufacturer, ask.type) if p]
    if ask.subtype and ask.subtype.casefold() not in ("any", "standard"):
        parts.append(ask.subtype.lower())
    if ask.color:                       # a multi-color / gradient / name has `,` `>` spaces: keep filenames portable (BIZ-311)
        color = re.sub(r"[^0-9A-Za-z]+", "-", ask.color).strip("-")
        if color:
            parts.append(color)
    return "-".join(parts) if parts else "any"


@router.post(
    "/{project_id}/generate",
    summary="Pack STLs and queue jobs",
    response_model=GenerateOut,
    response_model_exclude_unset=True,      # a group entry carries only the keys that apply to it
    responses={
        404: {"description": "Project not found or a referenced file is missing"},
        422: {"description": "Project has no items or contains non-STL files"},
        502: {"description": "The project builder failed during generation"},
        503: {"description": "The project builder is not ready"},
        504: {"description": "Generation timed out"},
        409: {"description": "Project is a draft, or another request with this Idempotency-Key is still running"},
    },
    dependencies=[Depends(require_scope("projects:write"))],
)
async def generate_project(
    project_id: ProjectId,
    body: GenerateRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key", description="Repeat-safe generation: a retry returns the first result"),
) -> dict:
    """Pack project STL items into 3MF files (one per filament group), save them to the library,
    and queue one job per plate. Returns created job and file IDs plus the bed dimensions used
    for packing.
    Send an `Idempotency-Key` header to make the call safe to retry: a repeat with the same key and body returns the first result
    (`Idempotent-Replay: true`) and creates no further files or jobs."""
    factory = async_sessionmaker(session.bind, expire_on_commit=False)
    scope = f"POST /api/v1/projects/{project_id}/generate"
    jobs_before = await _job_count(factory, project_id) if idempotency_key else 0
    owner = idempotency.new_owner()
    if idempotency_key:
        async def committed_since(baseline: dict) -> str | None:
            # A stale claim whose first attempt already committed jobs must not generate them again (GH #225).
            created = await _job_count(factory, project_id) - baseline.get("jobs_before", jobs_before)
            return (f"An earlier request with this Idempotency-Key created {created} job(s) for project {project_id}: check the "
                    "project's jobs, then retry with a new Idempotency-Key") if created > 0 else None

        replay = await idempotency.claim(factory, scope, idempotency_key, idempotency.request_hash(project_id, body.model_dump()),
                                         baseline={"jobs_before": jobs_before}, committed_since=committed_since,
                                         owner=owner)
        if replay is not None:
            response.status_code, response.headers["Idempotent-Replay"] = replay.status_code, "true"
            return replay.response
    record_pack: Callable[[AsyncSession, dict], Awaitable[None]] | None = None
    packs_done = {"n": 0}
    if idempotency_key:

        async def _record_pack(sess: AsyncSession, _packed: dict) -> None:
            # GH #258: each pack's jobs commit with a note on the key, so a stale takeover re-checks progress made after
            # it read the claim, and a request whose claim was taken over (409 here) rolls this pack back.
            await idempotency.note_progress(sess, scope, idempotency_key, owner,
                                            {"jobs_before": jobs_before, "packs_committed": packs_done["n"] + 1})
            packs_done["n"] += 1

        record_pack = _record_pack

    try:
        result = await _generate_project(project_id, body, session, on_pack_jobs=record_pack)
    except BaseException:
        if idempotency_key:
            await session.rollback()   # release the request's own write transaction (a refused pack) before the key's own
            # This request's own committed packs, not the project's job count: after a takeover that count includes the
            # retry's jobs, and a request that committed nothing must not mark the retry's key partial.
            created = await _job_count(factory, project_id) - jobs_before if packs_done["n"] else 0
            if created > 0:       # some groups were committed: a retry under this key would generate them again
                await idempotency.partial(factory, scope, idempotency_key, f"This request created {created} job(s) for project {project_id} "
                                          "before it failed: check the project's jobs, then retry with a new Idempotency-Key")
            else:
                await idempotency.release(factory, scope, idempotency_key, owner=owner)
        raise
    if idempotency_key:
        await _remember(factory, scope, idempotency_key, 200, result)
    return result


class HeldAction(BaseModel):
    action: Literal["reprint", "drop"]


@router.get("/{project_id}/review", summary="Project Builder review checks (BIZ-363)", response_model=ReviewOut,
            description="What would stop the project queueing well, each naming the Builder tab that fixes it (`details`, `items`, "
                        "`groups`): `error` blocks queueing, `note` informs, `ok` confirms. `open` counts the errors. Checks: draft "
                        "stage, groups without eligible printers, \"Printer default\" on a printer with no default process profile, "
                        "parts that fit no eligible bed (X/Y either way round, and Z when known), loaded colours, gcode eligibility.",
            dependencies=[Depends(require_scope("projects:read"))])
async def project_review(project_id: ProjectId, session: AsyncSession = Depends(get_session)) -> dict:
    from ...services import project_review as pr
    proj = await _get_project_or_404(project_id, session)
    return pr.as_response(await pr.review(session, proj, _projects.get_project_constructor()))


@router.get("/{project_id}/failures", summary="The project's failure log (BIZ-364)", response_model=list[FailureOut],
            description="Every reported failure, oldest first: part, job, printer, when, and what happened to the failed parts "
                        "(`requeued`, `held`, `reprinted`, `dropped`, `moved` — `moved_to_project_id` names the project that took them).",
            dependencies=[Depends(require_scope("projects:read"))])
async def project_failures(project_id: ProjectId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    await _get_project_or_404(project_id, session)
    return await print_results.failure_log(session, project_id)


@router.post("/{project_id}/items/{item_id}/held", summary="Reprint or drop an item's held parts (BIZ-364)", response_model=HeldResolvedOut,
             responses={409: {"description": "Nothing of this item is held"}},
             dependencies=[Depends(require_scope("projects:write"))])
async def resolve_held_parts(project_id: ProjectId, item_id: ProjectItemId, body: HeldAction, session: AsyncSession = Depends(get_session)) -> dict:
    await _get_project_or_404(project_id, session)
    out = await print_results.resolve_held(session, project_id, item_id, body.action)
    await session.commit()
    return out


class HeldPick(BaseModel):
    project_id: ProjectId
    item_id: ProjectItemId


class FromHeldRequest(BaseModel):
    items: list[HeldPick] = Field(min_length=1, max_length=500)
    name: str | None = Field(default=None, max_length=255)


@router.post("/from-held", status_code=201, summary="Create a project from held parts (BIZ-353)", response_model=ProjectOut,
             description="Turns the held parts of the picked items (one project or several) into a new `planning` project: each "
                         "item with its held quantity, its print group's settings copied, customer/order kept when every source "
                         "shares them. On the source the held parts are released as `moved` (the failure log's "
                         "`moved_to_project_id` names the new project).",
             responses={404: {"description": "Unknown project or item"}, 409: {"description": "An item has nothing held"}},
             dependencies=[Depends(require_scope("projects:write"))])
async def create_project_from_held(body: FromHeldRequest, session: AsyncSession = Depends(get_session)) -> dict:
    from ...services import held_projects
    proj = await held_projects.create_from_held(session, [(p.project_id, p.item_id) for p in body.items], body.name)
    await session.commit()
    await session.refresh(proj)
    await project_events.publish("project.created", proj)
    return await _projects._project_dict(proj, session)


class ReprintPick(BaseModel):
    item_id: ProjectItemId
    quantity: int = Field(ge=1, le=100000)


class ReprintRequest(BaseModel):
    items: list[ReprintPick] = Field(min_length=1, max_length=500)
    name: str | None = Field(default=None, max_length=255)


@router.get("/{project_id}/reprint", summary="Preview a reprint of a project", response_model=ReprintPreviewOut,
            description="For each item: the file, quantity, and the filament, printer model and process profile a reprint would "
                        "carry, taken from the snapshot saved when it last printed (`source: snapshot`); the item's own ask when "
                        "a snapshot exists but does not single out its filament (`source: no_match`) or there is none "
                        "(`source: item`). `settings_as_printed`: the item's group gets back the printer model, profile, overrides and "
                        "colour map it printed with (every item of the group has a snapshot and they agree); false = the group's own "
                        "current settings are copied. Reads only.",
            responses={404: {"description": "Unknown project"}},
            dependencies=[Depends(require_scope("projects:read"))])
async def preview_reprint(project_id: ProjectId, session: AsyncSession = Depends(get_session)) -> dict:
    from ...services import reprint
    project = await _get_project_or_404(project_id, session)
    plans = await reprint.plan(session, project)
    labels = await reprint.model_labels(session, {p.model_uuid for p in plans if p.model_uuid})
    as_printed = reprint.printed_groups(plans)
    return {"project_id": project_id, "items": [{
        "item_id": p.item.id, "file_id": p.item.file_id, "file_name": p.file_name, "quantity": p.item.quantity,
        "group_id": p.group.id if p.group else None, "group_name": p.group.name if p.group else None,
        "filament": {"manufacturer": p.ask.manufacturer, "type": p.ask.type, "subtype": p.ask.subtype, "color": p.ask.color},
        "source": p.source, "job_id": p.job_id, "printer_name": p.printer_name, "model_uuid": p.model_uuid,
        "model_label": labels.get(p.model_uuid) if p.model_uuid else None, "process_profile": p.process_profile,
        "settings_as_printed": (p.group.id if p.group else None) in as_printed,
    } for p in plans]}


@router.post("/{project_id}/reprint", status_code=201, summary="Reprint a project", response_model=ProjectOut,
             description="Creates a new `planning` project with the picked items and quantities, their print groups copied, and "
                         "each item's filament and printer prefilled from what it printed with (see the preview). The source "
                         "project is not changed. Edit anything in the Builder, then queue it as usual.",
             responses={404: {"description": "Unknown project or item"}},
             dependencies=[Depends(require_scope("projects:write"))])
async def create_reprint(project_id: ProjectId, body: ReprintRequest, session: AsyncSession = Depends(get_session)) -> dict:
    from ...services import reprint
    proj = await reprint.create(session, project_id, [(p.item_id, p.quantity) for p in body.items], body.name)
    await session.commit()
    await session.refresh(proj)
    await project_events.publish("project.created", proj)
    return await _projects._project_dict(proj, session)


async def _gcode_targets(session: AsyncSession, f: UploadedFile, resolved: ResolvedTargets) -> ResolvedTargets:
    """A gcode item's eligibility within its group: only printers that take the file as is (format + machine eligibility,
    BIZ-188/263), as job creation enforces; model targets are re-checked per printer when they materialize. 422 (409 when only
    unknown eligibility stands in the way) when no printer of the group could print it."""
    from ...services import gcode_eligibility
    keep, unknown = [], False
    for p, profile in resolved.printers:
        if not model_targets.accepts_file(p.printer_type, f.original_filename):
            continue
        outcome = await gcode_eligibility.evaluate(session, f, p)
        if outcome.allowed:
            keep.append((p, profile))
        else:
            unknown = unknown or outcome.code == "unknown_eligibility"
    models = []
    for uuid, profile in resolved.models:
        printers = await model_targets.printers_of_target(session, uuid)
        if not printers or any(model_targets.accepts_file(p.printer_type, f.original_filename) for p in printers):
            models.append((uuid, profile))
    if (resolved.printers or resolved.models) and not keep and not models:
        raise HTTPException(409 if unknown else 422,
                            f"No printer of this group can print {f.original_filename} as sliced"
                            + (": set the printer models it is for (its eligibility is unknown)" if unknown else ""))
    return project_groups.ResolvedTargets(keep, models, resolved.covered)


async def _plan_group_packs(session: AsyncSession, pgroup: ProjectGroup, pg_items: list, targets: list[tuple[str, str]],
                            library: ArtifactStore) -> tuple[list[dict], dict, list[Printer]]:
    """The packs one print group needs for `pg_items` (one per filament ask), its response entry, and the explicit printers its
    targets resolve to. `pg_items` are project items, or stand-ins carrying a smaller `quantity` (a requeue of failed parts)."""
    packs: list[dict] = []
    envelope = (float(pgroup.envelope_x), float(pgroup.envelope_y)) if pgroup.envelope_x and pgroup.envelope_y else None
    target_intents = await project_groups.targets_of(session,pgroup.id)
    resolved = await project_groups.resolve(session, targets, envelope)
    pack_bed_x, pack_bed_y = envelope or project_groups.auto_envelope(resolved.covered)
    bed_models = {p.model_uuid for p in resolved.covered}
    target = TargetPrinter((pack_bed_x, pack_bed_y, 250.0), next(iter(bed_models)) if len(bed_models) == 1 else None)
    out = {"id": pgroup.id, "pack_bed_x": pack_bed_x, "pack_bed_y": pack_bed_y}
    if not resolved.printers and not resolved.models:
        # Its jobs will sit unclaimed (the unmatched sweep blocks them); say so instead of a silent 200.
        out["warning"] = (f"{pgroup.name}: no printer can take these jobs" + (
            " (the envelope leaves out every selected printer)" if targets else " (choose eligible printers)"))
    
    # Group items by filament requirement (the ask tuple)
    by_ask: dict[FilamentTuple, list[ProjectItem]] = {}
    for item in pg_items:
        by_ask.setdefault(row_tuple(item), []).append(item)
    # Resolve model keys per ask (+ what each pack is made from, for pack reuse). BIZ-356: Locked plates and gcode are fixed
    # jobs; a plain split STL merges with other copies of its file; every other item is its own input (object / plate + rule).
    for ask, ask_items in by_ask.items():
        wanted: dict[str, _Wanted] = {}
        recipe: list[tuple] = []
        packed: list = []
        for item in ask_items:
            f = await session.get(UploadedFile, item.file_id)
            if f is None:
                raise HTTPException(422, f"File {item.file_id} not found in library")
            kind, rule = getattr(item, "kind", None) or "stl", getattr(item, "pack_rule", None) or "split"
            if kind == "gcode" and (pgroup.overrides or any(t.overrides for t in target_intents)):
                raise HTTPException(422, "Process overrides cannot apply to pre-sliced G-code; move it to a group without overrides")
            if f.missing or not await _stored(library, f.relative_path):
                raise HTTPException(422, f"{f.original_filename!r} is missing from disk")
            await _projects.refresh_content_hash(f, library)
            if kind in ("3mf_object", "3mf_plate") and getattr(item, "source_hash", None) and f.content_hash != item.source_hash:
                raise HTTPException(422, f"{f.original_filename!r} changed since its {kind.split('_')[1]} was picked: pick it again")
            if kind == "gcode" or (kind == "3mf_plate" and rule == "locked"):
                own = await _gcode_targets(session, f, resolved) if kind == "gcode" else resolved
                packs.append({"group_id": pgroup.id, "overrides": pgroup.overrides, "ask": ask, "items": [item], "wanted": [], "recipe": [], "target": target,
                              "resolved": own, "pack_mode": {},
                              "fixed": {"file": f, "plate": int(item.source_ref or 1), "copies": item.quantity}})
                continue
            if kind == "stl" and not f.original_filename.lower().endswith(".stl"):
                raise HTTPException(400, f"File {f.original_filename!r} is not an STL — pick a plate or an object of it")
            content = f.content_hash or f"file:{f.id}:{f.size_bytes}:{f.mtime}"
            packed.append(item)
            if kind == "stl" and rule == "split":
                prior = wanted[f.relative_path][1] if f.relative_path in wanted else 0
                wanted[f.relative_path] = (f.relative_path, prior + item.quantity, str(f.id))
                recipe.append((content, item.quantity))
            else:
                select = {"object_id": item.source_ref if kind == "3mf_object" else None,
                          "plate": int(item.source_ref or 1) if kind == "3mf_plate" else None, "rule": rule}
                wanted[f"item-{item.id}"] = (f.relative_path, item.quantity, f"item-{item.id}", select)
                recipe.append((content, item.quantity, kind, item.source_ref, rule))
        if packed:
            packs.append({"group_id": pgroup.id, "overrides": pgroup.overrides, "ask": ask, "items": packed, "wanted": list(wanted.values()),
                          "recipe": recipe, "target": target, "resolved": resolved,
                          "pack_mode": {"mode": "geometry", "bed": [pack_bed_x, pack_bed_y]}})
    return packs, out, [p for p, _ in resolved.printers]


async def _move_pack_best_effort(session: AsyncSession, pack_store: ArtifactStore, new_file: UploadedFile, tmp_key: str, final_key: str,
                                 folder: str, project_id: ProjectId) -> None:
    """Move a committed pack from its staging key to its job-ID folder (GH #261). The jobs are already committed and the file
    is valid where it is, so a failure is logged, never raised: the pack's remaining steps still run. The row is updated in
    its own short session, so the caller's session is never rolled back (that would expire everything it still uses); if
    that update fails after the move, the file is moved back so the row and the disk always agree."""
    try:
        moved = await asyncio.to_thread(pack_store.move, tmp_key, final_key)
    except Exception:
        logger.exception("project %s: moving pack %s to %s failed; it stays at %s", project_id, new_file.id, final_key, tmp_key)
        return
    try:
        async with async_sessionmaker(session.bind, expire_on_commit=False)() as side:
            await side.execute(update(UploadedFile).where(UploadedFile.id == new_file.id)
                               .values(relative_path=moved.key, mtime=moved.mtime, folder=folder))
            await side.commit()
    except Exception:
        logger.exception("project %s: recording the move of pack %s failed; moving it back to %s", project_id, new_file.id, tmp_key)
        try:
            await asyncio.to_thread(pack_store.move, moved.key, tmp_key)
        except Exception:
            logger.exception("project %s: pack %s is at %s but recorded at %s; a library scan re-links it", project_id,
                             new_file.id, moved.key, tmp_key)
        return
    for attr, value in (("relative_path", moved.key), ("mtime", moved.mtime), ("folder", folder)):
        set_committed_value(new_file, attr, value)


async def _queue_packs(session: AsyncSession, proj: Project, packs: list[dict], constructor: ProjectConstructor | None, *, allow_cached: bool,
                      save_slice: bool, artifact_cleanup: list[str] | None = None,
                      on_pack_jobs: print_results.PackJobsHook | None = None) -> tuple[list[dict], list[dict]]:
    """Build (or reuse) each planned pack, store it, and queue one job per plate with the pack's printer configs and model
    targets, in `packs` order. Returns (jobs, files) for the response. `on_pack_jobs(session, {project_item_id: quantity})`,
    if given, runs inside the transaction that commits each pack's jobs (GH #227: a repack records its progress atomically).
    A pack staged but whose jobs never commit is discarded (GH #269) unless something references it."""
    staged: list = []          # [tmp_key, file_id or None] of the pack staged but whose jobs are not committed yet
    try:
        return await _queue_packs_unguarded(session, proj, packs, constructor, allow_cached=allow_cached,
                                            save_slice=save_slice, artifact_cleanup=artifact_cleanup,
                                            on_pack_jobs=on_pack_jobs, staged=staged)
    except BaseException:
        # Not shielded: a cancellation that lands in this cleanup skips it, and the startup sweep removes the pack instead.
        # The slicer-send path is one atomic transaction: its row rolls back and `artifact_cleanup` removes the file.
        if staged and not session.info.get("slicer_transaction"):
            try:
                await session.rollback()        # release this session's write lock before the side session deletes
                await pack_staging.discard_if_unreferenced(async_sessionmaker(session.bind, expire_on_commit=False),
                                                           _projects.get_library_store(prune_empty=True), *staged)
            except Exception:
                logger.exception("project %s: could not discard staged pack %s; a startup sweep removes it", proj.id,
                                 staged[0])
        raise


async def _queue_packs_unguarded(session: AsyncSession, proj: Project, packs: list[dict], constructor: ProjectConstructor | None, *, allow_cached: bool,
                                 save_slice: bool, artifact_cleanup: list[str] | None, on_pack_jobs: print_results.PackJobsHook | None,
                                 staged: list) -> tuple[list[dict], list[dict]]:
    library = _projects.get_library_store()
    ready: ProjectConstructor | None = None     # the constructor once `_require_ready` has passed (at most one probe per request)
    # Pack output is staged under a throwaway folder and moved to its job-ID folder once the IDs are known; this store
    # prunes the emptied staging folder (the library store keeps folders, which are user-visible objects).
    pack_store = _projects.get_library_store(prune_empty=True)

    jobs_out: list[dict] = []
    files_out: list[dict] = []

    for pack in packs:
        ask, stl_wanted, group_items, target = pack["ask"], pack["wanted"], pack["items"], pack["target"]
        fixed = pack.get("fixed")     # BIZ-356: a Locked plate or gcode item prints its own file as is, one job per copy
        recipe_hash: str | None = None                  # set only when this pack is built or reused (not a fixed file)
        out_filename: str | None = None
        tmp_key: str | None = None
        if fixed is not None:
            reused = new_file = fixed["file"]          # never packed, moved or deleted
            plate_nums = [fixed["plate"]] * fixed["copies"]
            now = _now_iso()
        else:
            # Same STLs x quantities, same bed / pack mode => the same pack: reuse it rather than re-pack, so the cached
            # slices keyed on that file still apply (BIZ-193).
            recipe_hash = slice_cache.sha256_of({"items": pack["recipe"], "pack": pack["pack_mode"]})
            reused = await _reusable_pack(session, recipe_hash) if allow_cached else None
            now = _now_iso()

            if reused is not None:
                new_file = reused
                plate_nums = [p.get("plate_number") for p in (reused.plates or []) if p.get("plate_number") is not None]
                if any(not p.get("thumbnail_path") for p in (reused.plates or [])):     # stored before previews were read
                    thumbs = await asyncio.to_thread(_pack_thumbnails, session, pack_store, reused.relative_path, reused.id)
                    if thumbs:
                        reused.plates = [{**p, "thumbnail_path": thumbs.get(p.get("plate_number"))} for p in reused.plates]
                slice_cache.log_event("pack_reused", project_id=proj.id, recipe_hash=recipe_hash, pack_file_id=reused.id,
                                      pack_content_hash=reused.content_hash)
            else:
                if ready is None:
                    ready = await _require_ready(constructor)
                try:
                    # Geometry-only, whatever presets the project carries: slicing profiles are applied at dispatch time.
                    packed_bytes = await _construct_in_thread(library, ready, stl_wanted, target)
                except ArtifactError as exc:   # an STL vanished or became unreadable between the check and the pack
                    raise HTTPException(422, f"Could not read a model file for generation: {exc}") from exc
                except ProviderError as exc:
                    raise _construct_http_error(exc) from exc

                label = _filament_label(ask)
                out_filename = f"project-{_slugify(proj.name)}-{label}.3mf"
                # Write to a temp subdirectory; renamed to the job-ID subfolder once IDs are known.
                tmp_key = f"{pack_staging.STAGING_PREFIX}{_uuid.uuid4().hex[:10]}/{out_filename}"
                published = await asyncio.to_thread(pack_store.put, tmp_key, io.BytesIO(packed_bytes))
                staged[:] = [tmp_key, None]
                if artifact_cleanup is not None:
                    artifact_cleanup.append(tmp_key)
                # A real content hash: the slicing cache keys versions on it (an empty one is uncacheable), and the
                # library's dedup/move detection relies on it too.
                pack_hash = hashlib.sha256(packed_bytes).hexdigest()

                plate_nums = await asyncio.to_thread(_stored_plate_nums, pack_store, tmp_key)

                new_file = UploadedFile(
                    original_filename=out_filename,
                    plates=[{"plate_number": p, "thumbnail_path": None} for p in plate_nums],
                    uploaded_at=now,
                    relative_path=tmp_key,
                    folder=f"/{PACK_FOLDER}",
                    size_bytes=published.size,
                    content_hash=pack_hash,
                    mtime=published.mtime,
                    missing=False,
                    # Set with its jobs' commit, not here: a staged pack is not offered for reuse (GH #269), so discarding
                    # it when its own pack fails can never pull it from under a concurrent generation.
                    pack_recipe_hash=None,
                )
                session.add(new_file)
                await session.commit()
                await session.refresh(new_file)
                staged[1] = new_file.id
                thumbs = await asyncio.to_thread(_pack_thumbnails, session, pack_store, tmp_key, new_file.id)
                if thumbs:      # committed with the pack's jobs
                    new_file.plates = [{"plate_number": p, "thumbnail_path": thumbs.get(p)} for p in plate_nums]
                slice_cache.log_event("pack_new", project_id=proj.id, recipe_hash=recipe_hash, pack_file_id=new_file.id,
                                      pack_content_hash=pack_hash)

        effective_plates = plate_nums or [1]
        if fixed is not None:
            plate_item_qtys = [{str(group_items[0].id): 1} for _ in effective_plates]
        else:
            # Real per-plate counts from the pack's manifest (BIZ-359); the round-robin guess only for a pack that reports none.
            manifest = await asyncio.to_thread(_stored_manifest, pack_store, new_file.relative_path, constructor)
            plate_item_qtys = _plate_item_quantities(manifest, stl_wanted, group_items, effective_plates)
            if plate_item_qtys is None:
                if manifest is not None:
                    logger.warning("project %s: pack manifest disagrees with the request; using round-robin plate counts", proj.id)
                plate_item_qtys = _round_robin_quantities(group_items, len(effective_plates))

        next_pos = await _max_queue_position(session) + 1.0
        new_jobs: list[Job] = []
        for plate_idx, plate_num in enumerate(effective_plates):
            job = Job(
                uploaded_file_id=new_file.id,
                plate_number=plate_num,
                project_id=proj.id,
                customer_id=proj.customer_id,
                order_id=proj.order_id,
                queue_position=next_pos,
                status=JobStatus.QUEUED,
                created_at=now,
                updated_at=now,
                project_item_quantities=json.dumps(plate_item_qtys[plate_idx]),
                save_slice=save_slice,
                allow_cached_slice=allow_cached,
                overrides=dict(pack["overrides"]) if pack.get("overrides") else None,
                min_bed_mm=bed_requirement.largest(group_items) if fixed is not None else None,
            )
            session.add(job)
            new_jobs.append(job)
            next_pos += 1.0
        # Flush, not commit: the jobs get their IDs, and they commit together with their configs/targets below, so a crash
        # can never leave a job with no printer configs (which nothing would ever dispatch).
        await session.flush()

        # Create printer configs for each of the group's eligible printers × job, each with its target's process profile
        # ("" = the printer's own default, BIZ-358). The machine preset is deliberately NOT set here — queue_engine reads it
        # fresh from the printer at dispatch time.
        resolved = pack["resolved"]
        intent = {t.target_key:t for t in await project_groups.targets_of(session,pack["group_id"])}
        pgroup = await session.get(ProjectGroup,pack["group_id"])
        for j in new_jobs:
            j.printer_preference = pgroup.printer_preference if pgroup is not None else None
            for p, profile in resolved.printers:
                chosen = intent.get(str(p.id))
                session.add(JobPrinterConfig(
                    job_id=j.id,
                    printer_id=p.id,
                    print_profile=profile,
                    overrides=chosen.overrides if chosen else None,
                    filament_profile=chosen.filament_profile if chosen else None,
                    filament_map=chosen.filament_map if chosen else None,
                    **tuple_columns(ask),
                ))
            for model_uuid, profile in resolved.models:
                chosen = intent.get("model:"+model_uuid if model_uuid else "any")
                session.add(JobModelTarget(
                    job_id=j.id,
                    model_uuid=model_uuid,
                    print_profile=profile,
                    overrides=chosen.overrides if chosen else None,
                    filament_profile=chosen.filament_profile if chosen else None,
                    filament_map=chosen.filament_map if chosen else None,
                    **tuple_columns(ask),
                ))
            await session.flush()
            await model_targets.materialize_job(session, j.id)
        if on_pack_jobs is not None:
            packed: dict[int, int] = {}
            for qtys in plate_item_qtys[:len(effective_plates)]:
                for item_id, qty in qtys.items():
                    packed[int(item_id)] = packed.get(int(item_id), 0) + int(qty)
            await on_pack_jobs(session, packed)
        if reused is None and fixed is None:
            new_file.pack_recipe_hash = recipe_hash
        await session.commit()
        staged.clear()                 # its jobs reference it now: never discarded

        if reused is None:
            assert out_filename is not None and tmp_key is not None   # a new pack always staged one
            # Rename temp dir to the job-ID subfolder now that IDs are known.
            job_id_label = str(new_jobs[0].id) if len(new_jobs) == 1 else f"{new_jobs[0].id}-{new_jobs[-1].id}"
            final_key = f"{PACK_FOLDER}/{job_id_label}/{out_filename}"
            if session.info.get("slicer_transaction"):
                # One atomic send: a failure here must fail the whole send (its handler rolls back and cleans up).
                moved = await asyncio.to_thread(pack_store.move, tmp_key, final_key)
                if artifact_cleanup is not None:
                    artifact_cleanup[-1] = moved.key
                new_file.relative_path, new_file.mtime = moved.key, moved.mtime
                new_file.folder = f"/{PACK_FOLDER}/{job_id_label}"
                await session.commit()
            else:
                await _move_pack_best_effort(session, pack_store, new_file, tmp_key, final_key, f"/{PACK_FOLDER}/{job_id_label}",
                                             proj.id)

        if fixed is None:
            cached_plates = (await session.execute(
                select(func.count(func.distinct(SlicedVersion.plate_number)))
                .join(UploadedFile, UploadedFile.id == SlicedVersion.file_id)
                .where(SlicedVersion.source_file_id == new_file.id, UploadedFile.missing.is_(False))
            )).scalar() or 0
            files_out.append({
                "id": new_file.id,
                "original_filename": new_file.original_filename,
                "folder": new_file.folder,
                "plate_count": len(plate_nums),
                # Slicing cache (informational — whether a version is used is decided when a printer claims each job).
                "pack_reused": reused is not None,
                "cached_plates": cached_plates,
            })


        # Trigger estimates for each new job if enabled.
        queue_cfg = await session.get(QueueConfig, 1)
        est_enabled = queue_cfg is not None and queue_cfg.estimates_enabled
        if est_enabled and not session.info.get("slicer_transaction"):
            for j in new_jobs:
                j.estimate_token = (j.estimate_token or 0) + 1
                j.estimate_status = EstimateStatus.PENDING
            await session.commit()
            for j in new_jobs:
                _projects.queue_engine.spawn_estimate(j.id)

        jobs_out.extend({
            "id": j.id,
            "group_id": pack["group_id"],
            "uploaded_file_id": j.uploaded_file_id,
            "plate_number": j.plate_number,
            "queue_position": j.queue_position,
            "status": j.status,
        } for j in new_jobs)

    return jobs_out, files_out


async def _generate_project(project_id: ProjectId, body: GenerateRequest, session: AsyncSession, *, on_pack_jobs: print_results.PackJobsHook | None = None) -> dict:
    proj = await _get_project_or_404(project_id, session)
    if proj.stage == "draft":
        raise HTTPException(409, "Promote the project to planning before creating jobs")

    # 3mf.construct is exclusive: the one active provider or the request is refused (BIZ-296). Its readiness is checked only
    # when a group needs building (`_require_ready`), so reusable packs and input errors don't wait on the provider.
    constructor = _projects.get_project_constructor()
    if resolve_construct(constructor, None).reason is Reason.NO_PROVIDER:
        raise HTTPException(422, "No project builder is configured — set up the plugin that provides 3mf.construct "
                                 "(Settings -> Plugins); it is required for generation")
    item_rows = (
        await session.execute(
            select(ProjectItem)
            .where(ProjectItem.project_id == project_id)
            .order_by(ProjectItem.sort_order, ProjectItem.id)
        )
    ).scalars().all()

    if not item_rows:
        raise HTTPException(422, "Project has no items — add STL files before generating")

    # Print groups (BIZ-360), in queue order. A Default Group with no saved targets takes the request's eligibility (the
    # pre-groups API), so existing callers keep working.
    print_groups = await project_groups.groups_of(session, project_id)
    legacy = [(str(pid), body.process_preset or "") for pid in dict.fromkeys(body.eligible_printer_ids)]
    legacy += ([(project_groups.ANY_KEY, body.process_preset or "")] if body.eligible_any_printer else
               [(project_groups.MODEL_PREFIX + u, body.process_preset or "") for u in dict.fromkeys(body.eligible_model_uuids)])

    library = _projects.get_library_store()
    packs: list[dict] = []          # one per (print group, filament ask), in queue order
    groups_out: list[dict] = []
    all_explicit: dict[int, Printer] = {}
    if body.only_remaining:
        # A pool counts only its own plates, so it could repeat copies printed before the group was pooled.
        from ...services import pools
        if any(g.strategy == "pool" and any(i.group_id == g.id and pools.poolable(i) for i in item_rows) for g in print_groups):
            raise HTTPException(409, "Generate remaining does not work with a pooled print group. "
                                     "Set the group's packing to fixed first")
    for pgroup in print_groups:
        pg_items = [i for i in item_rows if i.group_id == pgroup.id]
        if not pg_items:
            continue                                         # an empty group adds nothing to the queue
        saved = [(t.target_key, t.process_profile) for t in await project_groups.targets_of(session, pgroup.id)]
        targets = saved or (legacy if pgroup.is_default else [])
        pool_parts = None
        if pgroup.strategy == "pool":
            # BIZ-362: Split / Together items wait in the pool for printers to claim; the pool takes its place in the queue.
            from ...services import pools
            if any(pools.poolable(i) for i in pg_items):
                if not saved and targets:
                    # The request's eligibility (the printers picked in the Generate dialog) becomes the pool's targets: a pool
                    # is claimed later, by its saved targets, so without this nothing could ever take it.
                    from ...models import ProjectGroupTarget
                    kept = [(key, profile) for key, profile in targets if not await project_groups.check_target_key(session, key)]
                    for n, (key, profile) in enumerate(kept):
                        session.add(ProjectGroupTarget(group_id=pgroup.id, target_key=key, process_profile=profile, sort_order=n))
                pgroup.queue_position = await _max_queue_position(session) + 1.0
                await session.commit()
            pooled = any(pools.poolable(i) for i in pg_items)
            if pooled:
                pool_parts = sum((await pools.remaining(session, pgroup)).values())
            pg_items = [i for i in pg_items if not pools.poolable(i)]
            if body.only_remaining:
                pg_items = await _remaining_items(session, project_id, pg_items)
                if not pg_items:
                    continue
            if not pg_items:
                warning = await pools.warning(session, pgroup) if pooled else None
                groups_out.append({"id": pgroup.id, "pool": True, "pool_parts": pool_parts,
                                   **({"warning": warning} if warning else {})})
                continue
        if body.only_remaining and pgroup.strategy != "pool":
            pg_items = await _remaining_items(session, project_id, pg_items)
            if not pg_items:
                continue
        group_packs, out, explicit = await _plan_group_packs(session, pgroup, pg_items, targets, library)
        if pool_parts is not None:
            out["pool_parts"] = pool_parts
        packs.extend(group_packs)
        groups_out.append(out)
        all_explicit.update({p.id: p for p in explicit})

    if body.only_remaining and not packs and not groups_out:
        raise HTTPException(409, "Nothing left to generate: every copy is printed, queued, printing, held, dropped or waiting for plate results")

    # Clean up legacy single-result file unless an active job holds it
    if proj.result_file_id is not None:
        active = (
            await session.execute(
                select(Job.id)
                .where(
                    Job.uploaded_file_id == proj.result_file_id,
                    Job.status.in_(ACTIVE_JOB_STATUSES),
                )
                .limit(1)
            )
        ).first()
        old_key: str | None = None
        if active is None:
            old_file = await session.get(UploadedFile, proj.result_file_id)
            # Never delete a file the slicing cache still relies on (a reusable pack, or one with cached slices).
            if old_file and (old_file.pack_recipe_hash or (await session.execute(
                    select(SlicedVersion.id).where(SlicedVersion.source_file_id == old_file.id).limit(1))).first()):
                old_file = None
            if old_file:
                old_key = old_file.relative_path
                await session.delete(old_file)
        proj.result_file_id = None
        await session.commit()
        if old_key is not None:                    # only now: a failed commit must not leave a row without its file
            await asyncio.to_thread(library.delete, old_key, missing_ok=True)

    jobs_out, files_out = await _queue_packs(session, proj, packs, constructor, on_pack_jobs=on_pack_jobs,
                                             allow_cached=body.allow_cached, save_slice=True)
    packed_groups = [g for g in groups_out if not g.get("pool")]

    proj.updated_at = _now_iso()
    await session.commit()
    if jobs_out:
        await project_events.publish("project.generated", proj, job_ids=[j["id"] for j in jobs_out])

    return {
        "project_id": proj.id,
        "jobs": jobs_out,
        "files": files_out,
        "eligible_printer_ids": list(all_explicit),
        # The first group's pack bed (the pre-groups shape); every group's is in `groups`.
        "pack_bed_x": packed_groups[0]["pack_bed_x"] if packed_groups else 256.0,
        "pack_bed_y": packed_groups[0]["pack_bed_y"] if packed_groups else 256.0,
        "groups": groups_out,
    }
