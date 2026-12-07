"""The print snapshot: what a job printed with, saved at print start, and which printed filament was an item's own."""
from sqlalchemy import select

from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from app.services import job_details, print_snapshot
from app.services.filament_tuple import FilamentTuple
from tests.services.test_queue_engine import _seed_completing_job

SILVER = {"slot": 0, "manufacturer": "Polymaker", "type": "PLA", "subtype": "silk", "color": "#C0C0C0"}
BLACK = {"slot": 1, "manufacturer": "Elegoo", "type": "PETG", "subtype": "standard", "color": "#000000"}


async def _start(factory, *, print_profile="0.20mm Standard", slot_plan=None, ask=("PLA", "any"), filename=None):
    engine, printer_id, job_id = await _seed_completing_job(factory)
    async with factory() as s:
        if filename:
            (await s.get(UploadedFile, (await s.get(Job, job_id)).uploaded_file_id)).original_filename = filename
        printer = await s.get(Printer, printer_id)
        printer.loaded_filaments = [dict(SILVER), dict(BLACK)]
        printer.model_uuid = "model-cc1"
        printer.default_process_profile = "0.16mm Optimal"
        (await s.get(Job, job_id)).overrides = {"wall_loops": "3"}
        config = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id,
                                                                 JobPrinterConfig.printer_id == printer_id))).scalar_one()
        config.print_profile, config.ask_type, config.ask_subtype = print_profile, ask[0], ask[1]
        config.slot_plan, config.overrides = slot_plan, {"sparse_infill_density": "20%"}
        config.filament_profile = "Polymaker PLA Silk"
        await s.commit()
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    async with factory() as s:
        got = await job_details.get_details_in(s, job_id, [print_snapshot.FIELD], origin="core")
    return printer_id, got[print_snapshot.FIELD]["value"]


async def test_print_start_saves_the_printer_profile_overrides_and_the_filament_that_fed_it(session_factory):
    printer_id, snap = await _start(session_factory)

    assert snap == {
        "printer_id": printer_id, "printer_name": f"Printer {printer_id}", "model_uuid": "model-cc1",
        "process_profile": "0.20mm Standard", "job_overrides": {"wall_loops": "3"},
        "config_overrides": {"sparse_infill_density": "20%"},
        "filament_map": None, "filament_profile": "Polymaker PLA Silk",
        "filaments": [{"model_filament": None, "slot": 0, "manufacturer": "Polymaker", "type": "PLA", "subtype": "silk",
                       "color": "#C0C0C0"}],
        "item_asks": {},
    }


async def test_printer_default_profile_is_saved_as_the_profile_it_resolved_to(session_factory):
    _, snap = await _start(session_factory, print_profile="")
    assert snap["process_profile"] == "0.16mm Optimal"


async def test_a_presliced_file_records_no_profile_since_none_touched_it(session_factory):
    _, snap = await _start(session_factory, filename="plate.gcode")
    assert snap["process_profile"] == ""


async def test_the_slots_chosen_at_claim_time_win_over_a_fresh_match(session_factory):
    _, snap = await _start(session_factory, ask=(None, None), slot_plan=[{"model_filament": None, "slot": 1}])
    assert [(f["slot"], f["manufacturer"], f["type"]) for f in snap["filaments"]] == [(1, "Elegoo", "PETG")]


async def test_a_snapshot_that_cannot_be_built_never_blocks_the_print_start(session_factory, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bad slot data")
    monkeypatch.setattr(print_snapshot, "build", boom)
    engine, printer_id, job_id = await _seed_completing_job(session_factory)
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).status == "printing"
        got = await job_details.get_details_in(s, job_id, [print_snapshot.FIELD], origin="core")
        assert got[print_snapshot.FIELD]["value"] is None


def _snap(*slots, asks=None):
    return {"filaments": [dict(s) for s in slots], "item_asks": asks or {}}


def _ask(**kw):
    return {"manufacturer": None, "type": None, "subtype": None, "color": None, **kw}


def test_on_a_multi_filament_plate_the_item_gets_the_filament_its_ask_at_print_time_picked():
    snap = _snap(SILVER, BLACK, asks={"7": _ask(type="PETG", subtype="any"), "8": _ask(type="PLA", subtype="silk")})
    assert print_snapshot.item_filament(snap, 7) == FilamentTuple("Elegoo", "PETG", "standard", "#000000")
    assert print_snapshot.item_filament(snap, 8) == FilamentTuple("Polymaker", "PLA", "silk", "#C0C0C0")


def test_a_single_filament_plate_is_that_filament_whatever_the_ask():
    assert print_snapshot.item_filament(_snap(SILVER), 7) == FilamentTuple("Polymaker", "PLA", "silk", "#C0C0C0")
    assert print_snapshot.item_filament(_snap(SILVER, asks={"7": _ask(type="ABS", subtype="any")}), 7) == FilamentTuple(
        "Polymaker", "PLA", "silk", "#C0C0C0")


def test_item_filament_is_none_when_the_print_time_ask_cannot_tell_two_printed_filaments_apart():
    assert print_snapshot.item_filament(_snap(SILVER, BLACK, asks={"7": _ask()}), 7) is None
    assert print_snapshot.item_filament(_snap(SILVER, BLACK), 7) is None          # no ask recorded for it


def test_the_same_filament_in_two_slots_counts_once():
    twin = dict(SILVER, slot=3, manufacturer="POLYMAKER", color="c0c0c0")
    assert print_snapshot.item_filament(_snap(SILVER, twin), 7) is not None


def test_item_filament_is_none_without_a_snapshot():
    assert print_snapshot.item_filament(None, 7) is None
    assert print_snapshot.item_filament(_snap(), 7) is None


def test_a_slot_with_no_subtype_reads_as_standard_so_the_prefilled_ask_stays_valid():
    bare = {"slot": 0, "manufacturer": "Acme", "type": "PLA", "subtype": None, "color": "#FFFFFF"}
    assert print_snapshot.item_filament(_snap(bare), 7) == FilamentTuple("Acme", "PLA", "standard", "#FFFFFF")


def test_model_label_does_not_repeat_the_maker():
    from app.services.reprint import _label
    assert (_label("Elegoo", "Centauri Carbon"), _label("Mock", "Mock Printer"), _label("", "X1")) == (
        "Elegoo Centauri Carbon", "Mock Printer", "X1")
