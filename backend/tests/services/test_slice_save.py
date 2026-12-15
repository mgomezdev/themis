"""Saving every production slice to the job history store as a cached version (BIZ-192, BIZ-441)."""
from tests.fake_topology import declared_topology
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.services.artifact_store import ArtifactStoreError
from sqlalchemy import select

from app.models import GcodeFile, Job, JobPrinterConfig, Printer, SlicedVersion, UploadedFile
from app.services import slice_cache
from app.services.queue_engine import QueueEngine
from app.services.slice_saver import inputs_from_dict
from app.services.slicer_service import SliceRequest
from tests.services.test_queue_engine import _install_fake_put, _make_mock_printer_manager
from tests.waiting import settle_background_tasks, wait_until

MACHINE = "Test Machine Preset"
GCODE = b"; filament used [g] = 12.5\n; estimated printing time (normal mode) = 1h 2m 3s\nG28\n"
FINGERPRINT = slice_cache.SlicerFingerprint("presethash", "2.3.1")


def _hist(tmp_path, source_id: int = 1) -> Path:
    """Where the saved slices of library file `source_id` live: the job history store, never the library (BIZ-441)."""
    return tmp_path / "job-history" / "slices" / str(source_id)


def _library_gcode(library: Path) -> list[Path]:
    return [p for p in library.rglob("*") if p.is_file() and ".gcode" in p.name]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def env(tmp_path, monkeypatch):
    library = tmp_path / "library"
    (library / "Prints").mkdir(parents=True)
    (library / "Prints" / "Benchy.3mf").write_bytes(b"model-bytes")
    monkeypatch.setenv("THEMIS_LIBRARY_DIR", str(library))
    monkeypatch.setenv("THEMIS_DATA_DIR", str(tmp_path / "data"))
    with patch("app.services.slice_cache.current_fingerprint", return_value=FINGERPRINT):
        yield library


async def _seed(factory, *, save=True, name=None, content_hash="srchash", printer_type="elegoo_centauri",
                filament_type="PETG") -> int:    # the ask's base type (subtype any)
    async with factory() as s:
        if await s.get(Printer, 1) is None:
            s.add(Printer(topology=declared_topology([{"slot": 0, "type": "PETG", "color": "#000000",
                                             "filament_profile": "Generic PETG"}]), configured=True, id=1, name="P1", printer_type=printer_type, connection_config={},
                          machine_profile_override=MACHINE,
                          loaded_filaments=[{"slot": 0, "type": "PETG", "color": "#000000",
                                             "filament_profile": "Generic PETG"}]))
            await s.flush()
        f = (await s.execute(select(UploadedFile).where(UploadedFile.relative_path == "Prints/Benchy.3mf"))).scalar()
        if f is None:
            st = (Path(os.environ["THEMIS_LIBRARY_DIR"]) / "Prints" / "Benchy.3mf").stat()
            f = UploadedFile(original_filename="Benchy.3mf", relative_path="Prints/Benchy.3mf", folder="/Prints",
                             content_hash=content_hash, plates=[{"plate_number": 1}], uploaded_at=_now(),
                             size_bytes=st.st_size, mtime=st.st_mtime)   # indexed as it is on disk
            s.add(f)
            await s.flush()
        j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="queued", eligibility_confirmed=True, created_at=_now(),
                updated_at=_now(), save_slice=save, save_slice_name=name)
        s.add(j)
        await s.flush()
        s.add(JobPrinterConfig(job_id=j.id, printer_id=1, print_profile="0.20mm Standard",
                               ask_type=filament_type, ask_subtype="any", ask_color="#000000"))
        await s.commit()
        return j.id


def _engine(factory, tmp_path, *, archive=False):
    mgr = _make_mock_printer_manager([1])
    slicer = MagicMock()
    slicer._data_dir = tmp_path / "data"

    def fake_slice(req: SliceRequest, *_):
        out = tmp_path / "data" / "gcode" / str(req.job_id)
        out.mkdir(parents=True, exist_ok=True)
        path = out / (f"{req.artifact_basename}.gcode.3mf" if req.output_kind.value == "gcode_3mf" else f"out_j{req.job_id}.gcode")
        if archive:
            import zipfile
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("Metadata/plate_1.gcode", GCODE)
        else:
            path.write_bytes(GCODE)
        return str(path)

    slicer.slice.side_effect = fake_slice
    qe = QueueEngine(factory, mgr, slicer)
    _install_fake_put(qe)
    return qe, mgr


async def _run_to_printing(qe, factory, job_id):
    await qe._process_queue()

    async def _printing():
        async with factory() as s:
            return (await s.get(Job, job_id)).status == "printing"
    await wait_until(_printing, what="job to start printing")
    await settle_background_tasks()


async def _versions(factory):
    async with factory() as s:
        return (await s.execute(select(SlicedVersion).order_by(SlicedVersion.id))).scalars().all()


@pytest.mark.asyncio
async def test_a_sliced_job_saves_its_slice_to_the_job_history(session_factory, tmp_path, env, caplog):
    caplog.set_level(logging.INFO, logger="app.services.slice_cache")
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    saved = _hist(tmp_path) / "Benchy - PETG - 0.20mm Standard - Test Machine Preset.gcode"
    assert saved.read_bytes() == GCODE
    assert _library_gcode(env) == []                       # nothing written into the library
    (version,) = await _versions(session_factory)
    async with session_factory() as s:
        f = await s.get(UploadedFile, version.file_id)
        job = await s.get(Job, job_id)
        gcode = (await s.execute(select(GcodeFile).where(GcodeFile.job_id == job_id))).scalar_one()
    assert (f.relative_path, f.missing, f.damaged) == ("job-history:/slices/1/" + saved.name, False, False)
    import hashlib
    assert f.content_hash == hashlib.sha256(GCODE).hexdigest()      # its hash, recorded at save
    assert f.content_hash and f.plates and f.plates[0]["estimated_time"] == 3723
    expected_inputs = slice_cache.CacheKeyInputs(nozzle_sizes_mm=(.4,),
        source_content_hash="srchash", plate_number=1, machine_preset=MACHINE, process_preset="0.20mm Standard",
        filament_presets=("Generic PETG",), extra_config={}, tool_index=None, filament_map=None, artifact_kind="gcode", provider="laminus")
    assert version.nozzle_sizes_mm == [.4]
    assert gcode.slice_inputs == expected_inputs.as_dict()
    assert version.cache_key == slice_cache.cache_key(expected_inputs)
    assert (version.source_content_hash, version.machine_preset, version.process_preset, version.filament_presets,
            version.artifact_kind, version.preset_content_hash, version.slicer_version, version.filament_type,
            version.estimated_seconds, version.filament_grams, version.created_from_job_id) == (
        "srchash", MACHINE, "0.20mm Standard", ["Generic PETG"], "gcode", "presethash", "2.3.1", "PETG",
        3723, 12.5, job_id)
    assert job.slice_cache_info["save"]["outcome"] == "saved"
    assert job.slice_cache_info["save"]["sliced_version_id"] == version.id
    assert version.slicer_pinned is False
    lines = [r.getMessage() for r in caplog.records if "event=saved" in r.getMessage()]
    assert len(lines) == 1 and f"cache_key={version.cache_key}" in lines[0] and f"cached_file_hash={f.content_hash}" in lines[0]


@pytest.mark.asyncio
async def test_a_job_whose_save_flag_is_off_is_saved_all_the_same(session_factory, tmp_path, env):
    """BIZ-441: saving is no longer optional; a job made before (save_slice False) still keeps its slice."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, save=False)

    await _run_to_printing(qe, session_factory, job_id)

    (version,) = await _versions(session_factory)
    assert version.created_from_job_id == job_id
    assert sorted(p.name for p in (env / "Prints").iterdir()) == ["Benchy.3mf"]
    async with session_factory() as s:
        gcode = (await s.execute(select(GcodeFile).where(GcodeFile.job_id == job_id))).scalar_one()
        assert gcode.slice_inputs["source_content_hash"] == "srchash"
        # BIZ-423: every slice records what sliced it, for the print record.
        assert gcode.slicer is not None and gcode.slicer["provider"] == "laminus"
        assert (await s.get(Job, job_id)).slice_cache_info["save"]["outcome"] == "saved"


@pytest.mark.asyncio
async def test_the_print_record_links_the_saved_slice(session_factory, tmp_path, env):
    """The save completes before the send, so the record captured at send time points at the saved gcode (BIZ-441)."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)

    await _run_to_printing(qe, session_factory, job_id)

    (version,) = await _versions(session_factory)
    async with session_factory() as s:
        record = (await s.get(Job, job_id)).print_record
    assert record["slicing"]["saved_slice_id"] == version.id


@pytest.mark.asyncio
async def test_the_display_name_is_the_filename_made_safe(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, name='  Benchy: "PETG" / v2  ')

    await _run_to_printing(qe, session_factory, job_id)

    assert (_hist(tmp_path) / "Benchy PETG v2.gcode").read_bytes() == GCODE


@pytest.mark.asyncio
async def test_a_second_identical_slice_is_not_saved_twice(session_factory, tmp_path, env):
    qe, mgr = _engine(session_factory, tmp_path)
    first = await _seed(session_factory)
    await _run_to_printing(qe, session_factory, first)
    async with session_factory() as s:   # the printer finishes and is cleared for the next job
        (await s.get(Job, first)).status = "complete"
        (await s.get(Printer, 1)).awaiting_plate_clear = False
        await s.commit()
    second = await _seed(session_factory)

    await _run_to_printing(qe, session_factory, second)

    (version,) = await _versions(session_factory)
    async with session_factory() as s:
        info = (await s.get(Job, second)).slice_cache_info
    assert info["save"]["outcome"] == "duplicate" and info["save"]["sliced_version_id"] == version.id
    assert len([p for p in _hist(tmp_path).iterdir() if p.suffix == ".gcode"]) == 1


@pytest.mark.asyncio
async def test_a_failed_save_never_stops_the_print(session_factory, tmp_path, env, caplog):
    caplog.set_level(logging.WARNING, logger="app.services.slice_cache")
    qe, mgr = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)

    with patch("app.services.artifact_store.LocalDiskArtifactStore.put_file", side_effect=ArtifactStoreError("disk full")):
        await _run_to_printing(qe, session_factory, job_id)

    mgr.get_client.return_value.start_print.assert_called_once()
    assert await _versions(session_factory) == []
    async with session_factory() as s:
        info = (await s.get(Job, job_id)).slice_cache_info
        files = (await s.execute(select(UploadedFile))).scalars().all()
    assert info["save"]["outcome"] == "failed" and "disk full" in info["save"]["error"]
    assert [f.relative_path for f in files] == ["Prints/Benchy.3mf"]
    assert any("event=save_failed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_finishing_the_print_keeps_the_saved_copy(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)
    await _run_to_printing(qe, session_factory, job_id)
    async with session_factory() as s:
        staged = (await s.execute(select(GcodeFile).where(GcodeFile.job_id == job_id))).scalar_one().path
        (await s.get(Job, job_id)).assigned_printer_id = 1
        await s.commit()

    await qe.handle_print_complete(1)
    await settle_background_tasks()

    assert not os.path.exists(staged)
    (version,) = await _versions(session_factory)
    async with session_factory() as s:
        rel = (await s.get(UploadedFile, version.file_id)).relative_path
    assert (tmp_path / "job-history" / rel.removeprefix("job-history:/")).read_bytes() == GCODE


@pytest.mark.asyncio
async def test_a_bambu_slice_is_saved_as_a_sliced_archive(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path, archive=True)
    job_id = await _seed(session_factory, printer_type="bambu")

    await _run_to_printing(qe, session_factory, job_id)

    (version,) = await _versions(session_factory)
    async with session_factory() as s:
        f = await s.get(UploadedFile, version.file_id)
    assert version.artifact_kind == "gcode_3mf"
    assert f.original_filename.endswith(".gcode.3mf")
    assert (version.estimated_seconds, version.filament_grams) == (3723, 12.5)


@pytest.mark.asyncio
async def test_a_source_without_a_content_hash_is_not_saved(session_factory, tmp_path, env):
    qe, mgr = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, content_hash="")
    (env / "Prints" / "Benchy.3mf").unlink()   # nothing on disk to hash either

    await _run_to_printing(qe, session_factory, job_id)

    assert await _versions(session_factory) == []
    async with session_factory() as s:
        info = (await s.get(Job, job_id)).slice_cache_info
    assert info["save"]["outcome"] == "failed" and "content hash" in info["save"]["error"]
    mgr.get_client.return_value.start_print.assert_called_once()


@pytest.mark.asyncio
async def test_a_save_that_fails_midway_leaves_no_half_registered_file(session_factory, tmp_path, env):
    """The copy landed and the file row was flushed when it failed: both are undone, not committed with the outcome."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)

    with patch("app.services.slice_saver.LibraryScanner.parse_plates", side_effect=RuntimeError("bad zip")):
        await _run_to_printing(qe, session_factory, job_id)

    async with session_factory() as s:
        files = (await s.execute(select(UploadedFile))).scalars().all()
        info = (await s.get(Job, job_id)).slice_cache_info
    assert [f.relative_path for f in files] == ["Prints/Benchy.3mf"]
    assert sorted(p.name for p in (env / "Prints").iterdir()) == ["Benchy.3mf"]
    assert info["save"]["outcome"] == "failed"


# ---- review follow-ups -------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_slice_parked_for_later_is_saved_too(session_factory, tmp_path, env):
    """Slice-ahead / printer not ready: the job parks as `sliced`, and its slice is saved all the same."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)

    await qe._run_slice_and_print(job_id, 1, 1, slice_only=True)
    await settle_background_tasks()

    assert (await _versions(session_factory))[0].created_from_job_id == job_id
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).status == "sliced"


@pytest.mark.asyncio
async def test_a_name_collision_never_overwrites_an_existing_file(session_factory, tmp_path, env):
    taken = _hist(tmp_path) / "Keep me.gcode"
    taken.parent.mkdir(parents=True, exist_ok=True)
    taken.write_bytes(b"an earlier saved slice")
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory, name="Keep me")

    await _run_to_printing(qe, session_factory, job_id)

    assert taken.read_bytes() == b"an earlier saved slice"         # written once: never replaced
    assert (_hist(tmp_path) / "Keep me (2).gcode").read_bytes() == GCODE


@pytest.mark.asyncio
async def test_the_key_uses_the_resolved_filament_map_and_the_merged_config(session_factory, tmp_path, env):
    """What the engine records is exactly what the slicer got: catalog filament entries resolved to slot indices,
    the printer's bed type merged with the job's overrides."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)
    async with session_factory() as s:
        p = await s.get(Printer, 1)
        p.build_plate_type = "Textured PEI Plate"
        p.loaded_filaments = [{"slot": 0, "type": "PLA", "color": "#ffffff", "filament_profile": "Generic PLA"},
                              {"slot": 1, "type": "PETG", "color": "#000000", "filament_profile": "Generic PETG"}]
        (await s.get(Job, job_id)).overrides = {"sparse_infill_density": "25%"}
        cfg = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id))).scalar_one()
        cfg.filament_map = [{"model_filament": 1, "filament_type": "PETG", "filament_subtype": "any", "filament_color": "#000000"}]
        await s.commit()

    await _run_to_printing(qe, session_factory, job_id)

    (version,) = await _versions(session_factory)
    assert version.filament_map == [{"model_filament": 1, "tool_index": 1}]      # only the routing: the ask must not split the cache
    assert version.extra_config == {"curr_bed_type": "Textured PEI Plate", "sparse_infill_density": "25%"}
    req = qe._slicer.slice.call_args.args[0]
    assert version.cache_key == slice_cache.cache_key(
        slice_cache.key_inputs(req, "srchash", None, version.filament_map))


@pytest.mark.asyncio
async def test_a_version_whose_file_went_missing_is_not_a_duplicate(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    first = await _seed(session_factory)
    await _run_to_printing(qe, session_factory, first)
    async with session_factory() as s:
        (old,) = (await s.execute(select(SlicedVersion))).scalars().all()
        (await s.get(UploadedFile, old.file_id)).missing = True
        (await s.get(Job, first)).status = "complete"
        (await s.get(Printer, 1)).awaiting_plate_clear = False
        await s.commit()
    second = await _seed(session_factory)

    await _run_to_printing(qe, session_factory, second)

    assert len(await _versions(session_factory)) == 2


@pytest.mark.asyncio
async def test_the_copy_is_taken_before_the_slow_steps(session_factory, tmp_path, env):
    """The job's artifact can be deleted (failed upload, cancel) while the sidecar is asked for its fingerprint:
    the library copy must already exist by then."""
    from app.services import slice_saver
    job_id = await _seed(session_factory)
    artifact = tmp_path / "a.gcode"
    artifact.write_bytes(GCODE)

    def fingerprint_while_the_artifact_vanishes(*_a, **_k):
        artifact.unlink()
        return FINGERPRINT

    with patch("app.services.slice_cache.current_fingerprint", side_effect=fingerprint_while_the_artifact_vanishes):
        async with session_factory() as s:
            version = await slice_saver.save_slice_version(
                s, job_id=job_id, printer_id=1, artifact_path=str(artifact),
                inputs=slice_cache.CacheKeyInputs(nozzle_sizes_mm=(.4,), source_content_hash="srchash", plate_number=1,
                                                  machine_preset=MACHINE, process_preset="p", filament_presets=("f",),
                                                  extra_config={}, tool_index=None, filament_map=None,
                                                  artifact_kind="gcode", provider="laminus"))
    assert version is not None


@pytest.mark.asyncio
async def test_a_presliced_job_never_saves_even_if_flagged(session_factory, tmp_path, env):
    """Defensive: the API refuses the flag for a pre-sliced file, but a flagged row must still save nothing."""
    from tests.services.test_queue_gcode_jobs import _seed as seed_gcode
    qe, _ = _engine(session_factory, tmp_path)
    job_id, _ = await seed_gcode(session_factory, env)
    async with session_factory() as s:
        (await s.get(Job, job_id)).save_slice = True
        await s.commit()

    await _run_to_printing(qe, session_factory, job_id)

    assert await _versions(session_factory) == []
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).slice_cache_info is None   # not even attempted


@pytest.mark.parametrize("raw,expected", [
    ("CON", "_CON"), ("nul.backup", "_nul.backup"), ("a/../b", "a .. b"), ("  ..hidden. ", "hidden"), ("", "sliced"),
])
def test_safe_display_name(raw, expected):
    from app.services.slice_saver import safe_display_name
    assert safe_display_name(raw) == expected


def test_safe_display_name_limits_bytes_not_characters():
    from app.services.slice_saver import safe_display_name
    out = safe_display_name("é" * 200)
    assert len(out.encode()) <= 180 and set(out) == {"é"}


@pytest.mark.asyncio
async def test_a_saved_slice_is_eligible_for_its_target_model_and_only_its_declared_equivalents(session_factory, tmp_path, env):
    """BIZ-263: the slice's file records the model it was sliced for + registry-declared equivalents (never inferred)."""
    from app import plugins
    from app.models import FileMachineEligibility
    from app.plugins.manifest import Manufacturer, PrinterModel
    from app.services import printer_model_registry as registry
    from tests.plugins.dummy_plugin import make_manifest
    saved = dict(plugins._REGISTRY)
    plugins.register_plugin(make_manifest("fake_printers", default_enabled=True, manufacturers=(
        Manufacturer("acme", "Acme", (PrinterModel("x1", "X1", equivalents=("x1_pro",)), PrinterModel("x1_pro", "X1 Pro"),
                                      PrinterModel("x2", "X2"))),)))
    try:
        async with session_factory() as s:
            await registry.sync_registry(s)
            models = {m["model_id"]: m["id"] for m in await registry.list_models(s, plugin_id="fake_printers")}
            s.add(Printer(topology=declared_topology([{"slot": 0, "type": "PETG", "color": "#000000", "filament_profile": "Generic PETG"}]), configured=True, id=1, name="P1", printer_type="elegoo_centauri", connection_config={}, model_uuid=models["x1"],
                          machine_profile_override=MACHINE,
                          loaded_filaments=[{"slot": 0, "type": "PETG", "color": "#000000", "filament_profile": "Generic PETG"}]))
            await s.commit()
        qe, _ = _engine(session_factory, tmp_path)
        job_id = await _seed(session_factory)

        await _run_to_printing(qe, session_factory, job_id)

        (version,) = await _versions(session_factory)
        async with session_factory() as s:
            f = await s.get(UploadedFile, version.file_id)
            rows = (await s.execute(select(FileMachineEligibility).where(FileMachineEligibility.file_id == f.id))).scalars().all()
        assert f.eligibility_known is True
        assert {(r.model_uuid, r.source) for r in rows} == {(models["x1"], "target"), (models["x1_pro"], "equivalent")}
    finally:
        plugins._REGISTRY.clear()
        plugins._REGISTRY.update(saved)


@pytest.mark.asyncio
async def test_a_saved_slice_from_a_printer_with_no_registered_model_stays_unknown(session_factory, tmp_path, env):
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)               # the seeded printer has no model_uuid

    await _run_to_printing(qe, session_factory, job_id)

    (version,) = await _versions(session_factory)
    async with session_factory() as s:
        assert (await s.get(UploadedFile, version.file_id)).eligibility_known is False


@pytest.mark.asyncio
async def test_a_pinned_printers_slice_is_saved_as_pinned_with_its_release(session_factory, tmp_path, env):
    """BIZ-416: the version records the pinned release, not the provider's default, and is flagged pinned so a later
    default upgrade never makes it stale; its cache key is the pinned one."""
    qe, _ = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)
    async with session_factory() as s:
        (await s.get(Printer, 1)).pinned_slicer_version = "2.2.0"
        await s.commit()

    with patch("app.services.slice_cache.current_fingerprint",
               side_effect=lambda *a: slice_cache.SlicerFingerprint("presethash", a[4] or "2.3.1")):
        await _run_to_printing(qe, session_factory, job_id)

    (version,) = await _versions(session_factory)
    assert (version.slicer_version, version.slicer_pinned) == ("2.2.0", True)
    async with session_factory() as s:
        gcode = (await s.execute(select(GcodeFile).where(GcodeFile.job_id == job_id))).scalar_one()
    assert gcode.slice_inputs["slicer_version_pin"] == "2.2.0"
    assert version.cache_key == slice_cache.cache_key(inputs_from_dict(gcode.slice_inputs))


@pytest.mark.asyncio
async def test_a_slow_save_does_not_hold_up_the_print_and_still_finishes(session_factory, tmp_path, env):
    import asyncio
    qe, mgr = _engine(session_factory, tmp_path)
    qe.SAVE_SEND_BOUND_SECONDS = 0.05
    job_id = await _seed(session_factory)
    release, real = asyncio.Event(), __import__("app.services.slice_saver", fromlist=["x"]).save_slice_version

    async def slow(session, **kw):
        await release.wait()            # e.g. a slow sidecar answering the fingerprint, or saves queued on the lock
        return await real(session, **kw)

    with patch("app.services.slice_saver.save_slice_version", side_effect=slow):
        await qe._process_queue()

        async def _printing():
            async with session_factory() as s:
                return (await s.get(Job, job_id)).status == "printing"
        await wait_until(_printing, what="job to start printing while its save is still running")
        mgr.get_client.return_value.start_print.assert_called_once()
        assert await _versions(session_factory) == []
        release.set()
        await settle_background_tasks()
    assert len(await _versions(session_factory)) == 1       # the save carried on in the background
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).slice_cache_info["save"]["outcome"] == "saved"


@pytest.mark.asyncio
async def test_a_save_that_cannot_even_start_still_warns_on_the_job(session_factory, tmp_path, env):
    qe, mgr = _engine(session_factory, tmp_path)
    job_id = await _seed(session_factory)
    with patch("app.services.slice_saver.save_slice_version", side_effect=RuntimeError("db gone")):
        await _run_to_printing(qe, session_factory, job_id)
    mgr.get_client.return_value.start_print.assert_called_once()
    async with session_factory() as s:
        save = (await s.get(Job, job_id)).slice_cache_info["save"]
    assert save["outcome"] == "failed" and "db gone" in save["error"]
