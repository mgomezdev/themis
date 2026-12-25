"""Printing a cached version instead of slicing, when a printer claims the job (BIZ-193)."""
from tests.fake_topology import declared_topology
import logging
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.models import GcodeFile, Job, Printer, Project, QueueConfig, SlicedVersion, UploadedFile
from app.services import slice_cache
from app.services.slicer_service import SliceError
from tests.waiting import settle_background_tasks, wait_until
from tests.slice_save_env import FINGERPRINT, GCODE, MACHINE, _engine, _run_to_printing, _seed, env  # noqa: F401 (fixtures)

CACHED = b"; cached\n; filament used [g] = 3.0\n; estimated printing time (normal mode) = 10m 0s\nG28\n"
INPUTS = slice_cache.CacheKeyInputs(
    source_content_hash="srchash", plate_number=1, machine_preset=MACHINE, process_preset="0.20mm Standard",
    filament_presets=("Generic PETG",), extra_config={}, nozzle_sizes_mm=(.4,), tool_index=None, filament_map=None, artifact_kind="gcode", provider="laminus")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _add_version(factory, library: Path, *, inputs=INPUTS, preset_hash="presethash", version="2.3.1",
                       name="Benchy cached.gcode", on_disk=True) -> int:
    if on_disk:
        (library / "Prints" / name).write_bytes(CACHED)
    async with factory() as s:
        source = (await s.execute(select(UploadedFile).where(UploadedFile.relative_path == "Prints/Benchy.3mf"))).scalar()
        if source is None:   # the same row _seed reuses
            st = (library / "Prints" / "Benchy.3mf").stat()
            source = UploadedFile(original_filename="Benchy.3mf", relative_path="Prints/Benchy.3mf", folder="/Prints",
                                  content_hash="srchash", plates=[{"plate_number": 1}], uploaded_at=_now(),
                                  size_bytes=st.st_size, mtime=st.st_mtime)
            s.add(source)
            await s.flush()
        disk = library / "Prints" / name
        st = disk.stat() if on_disk else None
        f = UploadedFile(original_filename=name, relative_path=f"Prints/{name}", folder="/Prints",
                         content_hash="cachedhash", plates=[{"plate_number": 1}], uploaded_at=_now(),
                         size_bytes=st.st_size if st else 0, mtime=st.st_mtime if st else 0.0)
        s.add(f)
        await s.flush()
        v = SlicedVersion(file_id=f.id, source_file_id=source.id, source_content_hash=inputs.source_content_hash,
                          plate_number=1, machine_preset=inputs.machine_preset, process_preset=inputs.process_preset,
                          filament_presets=list(inputs.filament_presets), nozzle_sizes_mm=list(inputs.nozzle_sizes_mm) or None, extra_config=inputs.extra_config,
                          artifact_kind=inputs.artifact_kind, cache_key=slice_cache.cache_key(inputs),
                          preset_content_hash=preset_hash, slicer_version=version, created_at=_now())
        s.add(v)
        await s.commit()
        return v.id


async def _seed_allowing(factory, **kw) -> int:
    job_id = await _seed(factory, save=kw.pop("save", False), **kw)
    async with factory() as s:
        (await s.get(Job, job_id)).allow_cached_slice = True
        await s.commit()
    return job_id


async def _set_policy(factory, use_latest: bool):
    async with factory() as s:
        s.add(QueueConfig(id=1, check_interval_minutes=5, snapshot_interval_seconds=2, estimates_enabled=False,
                          slice_cache_use_latest_settings=use_latest))
        await s.commit()


async def _no_hold(factory, job_id) -> None:
    async with factory() as s:
        (await s.get(Job, job_id)).hold_on_warning = False
        await s.commit()


async def _job(factory, job_id) -> Job:
    async with factory() as s:
        return await s.get(Job, job_id)


def _cache_lines(caplog, event):
    return [r for r in caplog.records if f"slice_cache event={event}" in r.getMessage()]


@pytest.mark.asyncio
async def test_a_matching_version_is_printed_and_slicing_skipped(session_factory, tmp_path, env, caplog):
    caplog.set_level(logging.INFO, logger="app.services.slice_cache")
    version_id = await _add_version(session_factory, env)
    qe, mgr = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_not_called()
    job = await _job(session_factory, job_id)
    assert job.sliced_version_id == version_id
    assert (job.actual_filament_grams, job.actual_seconds) == (3.0, 600)
    info = job.slice_cache_info
    assert (info["decision"], info["sliced_version_id"], info["cached_file_hash"], info["cache_key"],
            info["stale"], info["policy"]) == ("hit", version_id, "cachedhash", slice_cache.cache_key(INPUTS),
                                               False, "use_latest")
    async with session_factory() as s:
        staged = (await s.execute(select(GcodeFile).where(GcodeFile.job_id == job_id))).scalar_one().path
    assert Path(staged).read_bytes() == CACHED and Path(staged) != env / "Prints" / "Benchy cached.gcode"
    assert mgr.get_client.return_value.start_print.call_args.args[0] == f"Benchy_cached_j{job_id}.gcode"
    (line,) = _cache_lines(caplog, "hit_slice_skipped")
    assert line.levelno == logging.INFO
    assert f"cache_key={slice_cache.cache_key(INPUTS)}" in line.getMessage()
    assert "cached_file_hash=cachedhash" in line.getMessage() and f"sliced_version_id={version_id}" in line.getMessage()


@pytest.mark.asyncio
async def test_a_cached_version_is_staged_by_reading_its_library_key_from_the_store(session_factory, tmp_path, env):
    from app.services.artifact_store import LocalDiskArtifactStore
    opened = []

    class Recording(LocalDiskArtifactStore):
        def open(self, key):
            opened.append(key)
            return super().open(key)

    await _add_version(session_factory, env)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    with patch("app.services.queue_engine.get_library_store", lambda: Recording(env, prune_empty=False)):
        await _run_to_printing(qe, session_factory, job_id)

    assert opened == ["Prints/Benchy cached.gcode"]


@pytest.mark.asyncio
async def test_a_job_that_does_not_allow_the_cache_slices(session_factory, tmp_path, env):
    await _add_version(session_factory, env)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, save=False)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    job = await _job(session_factory, job_id)
    assert job.sliced_version_id is None                     # it sliced fresh rather than printing the version...
    # ... and BIZ-441: that identical fresh slice is not saved again; the job links to the copy already saved
    assert job.slice_cache_info["save"]["outcome"] == "duplicate"
    assert job.slice_cache_info["save"]["sliced_version_id"] is not None


@pytest.mark.asyncio
async def test_no_matching_version_slices_and_says_why(session_factory, tmp_path, env, caplog):
    caplog.set_level(logging.INFO, logger="app.services.slice_cache")
    other = slice_cache.CacheKeyInputs(**{**INPUTS.as_dict(), "filament_presets": ("Generic PLA",)})
    await _add_version(session_factory, env, inputs=other)   # a PLA version: not this PETG slice
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    info = (await _job(session_factory, job_id)).slice_cache_info
    assert (info["decision"], info["reason"]) == ("miss", "no_version")
    assert "reason=no_version" in _cache_lines(caplog, "miss")[0].getMessage()


@pytest.mark.asyncio
async def test_a_version_whose_file_is_gone_is_a_miss(session_factory, tmp_path, env):
    await _add_version(session_factory, env, on_disk=False)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    assert (await _job(session_factory, job_id)).slice_cache_info["reason"] == "file_missing"


@pytest.mark.asyncio
async def test_a_stale_version_is_resliced_when_using_the_latest_settings(session_factory, tmp_path, env, caplog):
    caplog.set_level(logging.INFO, logger="app.services.slice_cache")
    await _add_version(session_factory, env, preset_hash="OLD")
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    info = (await _job(session_factory, job_id)).slice_cache_info
    assert (info["decision"], info["reason"], info["stale"], info["stale_reasons"], info["policy"]) == (
        "miss", "stale_resliced", True, ["presets_changed"], "use_latest")
    assert (info["preset_content_hash_stored"], info["preset_content_hash_current"]) == ("OLD", "presethash")


@pytest.mark.asyncio
async def test_a_stale_version_still_prints_when_pinned_and_is_flagged(session_factory, tmp_path, env, caplog):
    caplog.set_level(logging.INFO, logger="app.services.slice_cache")
    await _set_policy(session_factory, use_latest=False)
    version_id = await _add_version(session_factory, env, version="2.2.0")
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_not_called()
    job = await _job(session_factory, job_id)
    assert job.sliced_version_id == version_id
    assert (job.slice_cache_info["stale"], job.slice_cache_info["stale_reasons"], job.slice_cache_info["policy"]) == (
        True, ["slicer_version_changed"], "pin_cached")
    (line,) = _cache_lines(caplog, "hit_slice_skipped")
    assert line.levelno == logging.WARNING and "stale=true" in line.getMessage() and "policy=pin_cached" in line.getMessage()


@pytest.mark.parametrize("use_latest", [True, False])
@pytest.mark.asyncio
async def test_unknown_staleness_still_uses_the_version(session_factory, tmp_path, env, use_latest):
    await _set_policy(session_factory, use_latest=use_latest)
    version_id = await _add_version(session_factory, env, preset_hash="OLD")
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    with patch("app.services.slice_cache.current_fingerprint", return_value=slice_cache.SlicerFingerprint(None, None)):
        await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_not_called()
    job = await _job(session_factory, job_id)
    assert job.sliced_version_id == version_id and job.slice_cache_info["stale"] is None


@pytest.mark.asyncio
async def test_a_hit_is_not_saved_again(session_factory, tmp_path, env):
    await _add_version(session_factory, env)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory, save=True)

    await _run_to_printing(qe, session_factory, job_id)

    async with session_factory() as s:
        assert len((await s.execute(select(SlicedVersion))).scalars().all()) == 1
    assert "save" not in (await _job(session_factory, job_id)).slice_cache_info


@pytest.mark.asyncio
async def test_reslicing_a_stale_version_saves_a_fresh_one_that_wins_next_time(session_factory, tmp_path, env):
    stale_id = await _add_version(session_factory, env, preset_hash="OLD")
    qe, _ = _engine(session_factory, tmp_path)
    first = await _seed_allowing(session_factory, save=True)
    await _run_to_printing(qe, session_factory, first)
    async with session_factory() as s:
        fresh = (await s.execute(select(SlicedVersion).where(SlicedVersion.id != stale_id))).scalar_one()
        (await s.get(Job, first)).status = "complete"
        (await s.get(Printer, 1)).awaiting_plate_clear = False
        await s.commit()
    assert fresh.cache_key == slice_cache.cache_key(INPUTS) and fresh.preset_content_hash == "presethash"

    second = await _seed_allowing(session_factory)
    await _run_to_printing(qe, session_factory, second)

    assert (await _job(session_factory, second)).sliced_version_id == fresh.id
    assert qe._slicer.slice.call_count == 1   # only the first job sliced


@pytest.mark.asyncio
async def test_an_uncacheable_source_slices(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory, content_hash="")
    (env / "Prints" / "Benchy.3mf").unlink()   # nothing on disk to hash either

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    assert (await _job(session_factory, job_id)).slice_cache_info["reason"] == "uncacheable"


@pytest.mark.asyncio
async def test_a_lookup_error_never_costs_the_print(session_factory, tmp_path, env):
    await _add_version(session_factory, env)
    qe, mgr = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    with patch("app.services.slice_cache.staleness", side_effect=RuntimeError("boom")):
        await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    mgr.get_client.return_value.start_print.assert_called_once()
    assert (await _job(session_factory, job_id)).slice_cache_info["reason"] == "lookup_error"


# ---- review follow-ups -------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_model_edited_in_place_since_the_last_rescan_misses(session_factory, tmp_path, env):
    """The index still has the old hash; the engine re-hashes the changed file, so the old version no longer matches."""
    await _add_version(session_factory, env)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)
    (env / "Prints" / "Benchy.3mf").write_bytes(b"re-exported from CAD with different geometry")

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    async with session_factory() as s:
        source = (await s.execute(select(UploadedFile).where(UploadedFile.relative_path == "Prints/Benchy.3mf"))).scalar_one()
    assert source.content_hash not in ("srchash", "")
    assert (await _job(session_factory, job_id)).slice_cache_info["reason"] == "no_version"


@pytest.mark.asyncio
async def test_a_cached_file_edited_in_place_is_not_printed(session_factory, tmp_path, env):
    await _add_version(session_factory, env)
    (env / "Prints" / "Benchy cached.gcode").write_bytes(b"; hand-edited\nG28\n")
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    assert (await _job(session_factory, job_id)).slice_cache_info["reason"] == "file_missing"


@pytest.mark.asyncio
async def test_the_newest_unusable_version_falls_back_to_an_older_good_one(session_factory, tmp_path, env):
    older = await _add_version(session_factory, env, name="older.gcode")
    await _add_version(session_factory, env, name="newer.gcode", on_disk=False)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_not_called()
    assert (await _job(session_factory, job_id)).sliced_version_id == older


@pytest.mark.asyncio
async def test_a_version_of_the_other_artifact_kind_is_a_miss(session_factory, tmp_path, env):
    """A Bambu printer wants a .gcode.3mf: the raw-gcode version of the same slice isn't its cache entry."""
    await _add_version(session_factory, env)   # artifact_kind gcode
    qe, _ = _engine(session_factory, tmp_path, archive=True)
    job_id = await _seed_allowing(session_factory, printer_type="bambu")

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    assert (await _job(session_factory, job_id)).slice_cache_info["reason"] == "no_version"


@pytest.mark.parametrize("allow", [True, False])
@pytest.mark.asyncio
async def test_a_later_miss_clears_an_earlier_hit(session_factory, tmp_path, env, allow):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, save=False)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.allow_cached_slice, job.sliced_version_id = allow, 99   # an earlier dispatch printed version 99
        await s.commit()

    await _run_to_printing(qe, session_factory, job_id)

    assert (await _job(session_factory, job_id)).sliced_version_id is None


@pytest.mark.asyncio
async def test_a_hand_picked_version_blocks_on_a_printer_whose_profile_changed(session_factory, tmp_path, env):
    from app.models import JobPrinterConfig, Printer
    await _add_version(session_factory, env)
    qe, mgr = _engine(session_factory, tmp_path)
    async with session_factory() as s:
        s.add(Printer(topology=declared_topology(), configured=True, id=1, name="P1", printer_type="elegoo_centauri", connection_config={},
                      machine_profile_override="Some Other 0.6 nozzle"))
        cached = (await s.execute(select(UploadedFile).where(UploadedFile.original_filename == "Benchy cached.gcode"))).scalar_one()
        j = Job(uploaded_file_id=cached.id, plate_number=1, queue_position=1.0, status="queued", eligibility_confirmed=True,
                created_at=_now(), updated_at=_now())
        s.add(j)
        await s.flush()
        s.add(JobPrinterConfig(job_id=j.id, printer_id=1, print_profile="", filament_type="any", filament_color="any"))
        await s.commit()
        job_id = j.id

    await qe._process_queue()

    job = await _job(session_factory, job_id)
    assert job.status == "blocked" and "no longer a" in job.block_reason
    mgr.get_client.return_value.start_print.assert_not_called()


async def _move_version_to_history(factory, tmp_path: Path, version_id: int) -> Path:
    """Re-home a version's file in the job history store, with its true sha256 recorded (BIZ-441)."""
    import hashlib
    key = "job-history:/slices/1/Benchy cached.gcode"
    disk = tmp_path / "job-history" / "slices" / "1" / "Benchy cached.gcode"
    disk.parent.mkdir(parents=True, exist_ok=True)
    disk.write_bytes(CACHED)
    async with factory() as s:
        f = await s.get(UploadedFile, (await s.get(SlicedVersion, version_id)).file_id)
        f.relative_path, f.folder = key, "/job-history:/slices/1"
        f.content_hash = hashlib.sha256(CACHED).hexdigest()
        f.size_bytes, f.mtime = disk.stat().st_size, disk.stat().st_mtime
        await s.commit()
        return disk


@pytest.mark.asyncio
async def test_a_history_slice_is_reused_when_its_bytes_match(session_factory, tmp_path, env):
    version_id = await _add_version(session_factory, env)
    await _move_version_to_history(session_factory, tmp_path, version_id)
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_not_called()
    assert (await _job(session_factory, job_id)).sliced_version_id == version_id


@pytest.mark.asyncio
async def test_a_tampered_history_slice_is_refused_flagged_and_resliced(session_factory, tmp_path, env):
    import os
    version_id = await _add_version(session_factory, env)
    disk = await _move_version_to_history(session_factory, tmp_path, version_id)
    st = disk.stat()
    disk.write_bytes(CACHED.replace(b"G28", b"G29"))          # same size, mtime put back: only the hash can tell
    os.utime(disk, (st.st_atime, st.st_mtime))
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed_allowing(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    qe._slicer.slice.assert_called_once()
    job = await _job(session_factory, job_id)
    assert job.slice_cache_info["reason"] == "file_damaged" and job.sliced_version_id is None
    async with session_factory() as s:
        assert (await s.get(UploadedFile, (await s.get(SlicedVersion, version_id)).file_id)).damaged is True


@pytest.mark.asyncio
async def test_a_slicer_warning_stays_on_the_job_and_comes_back_with_the_saved_slice(session_factory, tmp_path, env):
    warning = "Broken mesh (3 bad edges): repaired automatically."
    qe, _ = _engine(session_factory, tmp_path)
    write_gcode = qe._slicer.slice.side_effect

    def warn_and_slice(req, *args):
        req.warnings.append(warning)
        return write_gcode(req, *args)

    qe._slicer.slice.side_effect = warn_and_slice
    first = await _seed_allowing(session_factory, save=True)
    await _no_hold(session_factory, first)
    await _run_to_printing(qe, session_factory, first)
    assert (await _job(session_factory, first)).slice_warnings == [warning]
    async with session_factory() as s:
        (await s.get(Job, first)).status = "complete"
        (await s.get(Printer, 1)).awaiting_plate_clear = False
        await s.commit()

    second = await _seed_allowing(session_factory)
    await _no_hold(session_factory, second)
    await _run_to_printing(qe, session_factory, second)

    assert qe._slicer.slice.call_count == 1   # the second printed the saved slice
    assert (await _job(session_factory, second)).slice_warnings == [warning]


@pytest.mark.asyncio
async def test_a_hand_picked_slice_keeps_its_warnings_when_it_prints(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, save=False)
    (env / "Prints" / "Picked.gcode").write_bytes(CACHED)
    async with session_factory() as s:
        st = (env / "Prints" / "Picked.gcode").stat()
        f = UploadedFile(original_filename="Picked.gcode", relative_path="Prints/Picked.gcode", folder="/Prints",
                         content_hash="picked", plates=[{"plate_number": 1}], uploaded_at=_now(),
                         size_bytes=st.st_size, mtime=st.st_mtime)
        s.add(f)
        await s.flush()
        job = await s.get(Job, job_id)
        job.uploaded_file_id, job.slice_warnings, job.hold_on_warning = f.id, ["repaired"], False
        await s.commit()

    await _run_to_printing(qe, session_factory, job_id)

    assert (await _job(session_factory, job_id)).slice_warnings == ["repaired"]


@pytest.mark.asyncio
async def test_a_failed_reslice_drops_the_earlier_warnings(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    qe._slicer.slice.side_effect = SliceError("boom")
    job_id = await _seed(session_factory, save=False)
    async with session_factory() as s:
        (await s.get(Job, job_id)).slice_warnings = ["about an earlier slice"]
        await s.commit()

    await qe._process_queue()

    async def _blocked():
        return (await _job(session_factory, job_id)).status == "blocked"
    await wait_until(_blocked, what="job to block")
    await settle_background_tasks()
    assert (await _job(session_factory, job_id)).slice_warnings is None


@pytest.mark.asyncio
@pytest.mark.parametrize("job_asks,project_asks,warnings,held", [
    (None, None, ["repaired"], True),      # no project, no choice: on by default
    (None, True, ["repaired"], True),      # the project's setting covers its jobs
    (None, False, ["repaired"], False),
    (True, False, ["repaired"], True),     # the job's own choice wins
    (False, True, ["repaired"], False),
    (None, None, [], False),               # nothing to hold on
])
async def test_a_warned_slice_waits_only_when_asked_to(session_factory, tmp_path, env, job_asks, project_asks, warnings, held):
    qe, mgr = _engine(session_factory, tmp_path)
    write_gcode = qe._slicer.slice.side_effect

    def warn_and_slice(req, *args):
        req.warnings.extend(warnings)
        return write_gcode(req, *args)

    qe._slicer.slice.side_effect = warn_and_slice
    job_id = await _seed(session_factory, save=False)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.hold_on_warning = job_asks
        if project_asks is not None:
            project = Project(name="P", stage="queued", hold_on_warning=project_asks, created_at=_now(), updated_at=_now())
            s.add(project)
            await s.flush()
            job.project_id = project.id
        await s.commit()

    await qe._process_queue()
    expected = "sliced" if held else "printing"

    async def _settled():
        return (await _job(session_factory, job_id)).status == expected
    await wait_until(_settled, what=f"job to be {expected}")
    await settle_background_tasks()
    if held:
        await qe._process_queue()                      # a later pass doesn't pick it up
        await settle_background_tasks()

    job = await _job(session_factory, job_id)
    assert (job.status, job.warning_held) == (expected, held)
    assert mgr.get_client.return_value.start_print.call_count == (0 if held else 1)
    if held:
        async with session_factory() as s:             # what the release route does
            (await s.get(Job, job_id)).warning_held = False
            await s.commit()
        await qe._process_queue()

        async def _printing():
            return (await _job(session_factory, job_id)).status == "printing"
        await wait_until(_printing, what="released job to print")
        await settle_background_tasks()
        assert qe._slicer.slice.call_count == 1        # printed what was sliced, no re-slice


@pytest.mark.asyncio
async def test_a_held_job_does_not_count_as_the_printers_next_job(session_factory, tmp_path, env):
    """Its printer still slices ahead, and still slices while it waits for a heating slot."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, save=False)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.warning_held = "sliced", True
        s.add(GcodeFile(job_id=job_id, printer_id=1, path=str(tmp_path / "held.gcode")))
        await s.commit()

    with patch.object(qe, "_try_claim_for_printer") as claim:
        async with session_factory() as s:
            assert await qe._has_pending_sliced_job(s, 1) is False
            await qe._wait_for_power(s, 1)
    assert claim.await_args.kwargs == {"slice_only": True}

    async with session_factory() as s:                 # released: it is the next job again
        (await s.get(Job, job_id)).warning_held = False
        await s.commit()
    async with session_factory() as s:
        assert await qe._has_pending_sliced_job(s, 1) is True


@pytest.mark.asyncio
async def test_a_job_frame_says_why_a_held_job_waits(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, save=False)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.warning_held = "sliced", True
        await s.commit()
    frames: list = []

    async def record(kind, data):
        frames.append((kind, data))
    qe._broadcast_cb = record

    await qe._broadcast_job(job_id)

    assert dict(frames)["job_update"]["waiting_reason"] == "Held: slicer warning"
