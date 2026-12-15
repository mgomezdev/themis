"""BIZ-436: with no usage report from the plugin, the printer's own measured filament LENGTH (`print_usage`, Klipper's
`print_stats.filament_used`) is routed through the claim-time slot plan and converted with each bound spool's density. It applies to
failed and cancelled prints too; without a density a completed print falls back to the slicer estimate and any other deducts nothing."""
import math

import pytest

from app.models import EventOutbox
from app.plugins.capabilities.filament_inventory import InvMaterial
from app.services import completion_events, filament_usage, job_details
from app.services.abstract_printer_client import PrintUsage
from app.services.printer_manager import printer_manager
from tests.services.test_reported_filament_deduction import accounting, drain, report, start
from sqlalchemy import select

MM = 1000.0
GRAMS = MM * math.pi * (1.75 / 2) ** 2 / 1000.0 * 1.24        # 1 m of 1.75 mm PLA


class Printer:
    def __init__(self, usage: PrintUsage | None, connected: bool = True) -> None:
        self._usage, self.connected = usage, connected

    def print_usage(self) -> PrintUsage | None:
        return self._usage


@pytest.fixture
def measured(monkeypatch):
    def use(usage: PrintUsage | None = PrintUsage(filament_mm=MM, duration_s=600.0), connected: bool = True) -> None:
        monkeypatch.setattr(printer_manager, "get_client", lambda pid: Printer(usage, connected))
    return use


def with_density(fake, density: float | None = 1.24) -> None:
    for s in fake.spools.values():
        s.material = InvMaterial(ref="1", name="PLA", material="PLA", density=density, diameter=1.75)


def written(fake) -> dict[str, float]:
    return {ref: round(200.0 - w, 4) for ref, w in fake.writes}


async def test_a_completed_print_deducts_the_measured_length_split_like_the_estimate(session_factory, measured):
    measured()
    engine, printer_id, job_id, fake, _ = await start(session_factory)
    with_density(fake)
    assert await engine.complete_job(job_id, printer_id, origin="core")
    await drain(session_factory)
    # The slicer split 12 g (filament 1 -> slot 9, spool 33) / 8 g (filament 2 -> slot 0, spool 11): 60 / 40.
    assert written(fake) == {"33": round(GRAMS * 0.6, 4), "11": round(GRAMS * 0.4, 4)}
    (entry,) = (await accounting(session_factory, job_id))["attempts"].values()
    assert entry["source"] == "measured_length" and entry["grams"] == pytest.approx(GRAMS)
    async with session_factory() as session:
        saved = (await job_details.get_details_in(session, job_id, ["measured_usage"], origin="core"))["measured_usage"]["value"]
    assert saved == {"filament_mm": MM, "duration_s": 600.0}


async def test_a_failed_print_deducts_what_the_printer_measured(session_factory, measured):
    measured()
    engine, printer_id, job_id, fake, _ = await start(session_factory)
    with_density(fake)
    assert await engine.fail_started_job(job_id, printer_id, reason="spaghetti", origin="core")
    await drain(session_factory)
    assert sum(written(fake).values()) == pytest.approx(GRAMS, abs=1e-3)
    (entry,) = (await accounting(session_factory, job_id))["attempts"].values()
    assert entry["result"] == "failed" and entry["source"] == "measured_length"


async def test_a_failed_print_without_a_density_deducts_nothing_and_says_why(session_factory, measured):
    measured()
    engine, printer_id, job_id, fake, _ = await start(session_factory)
    with_density(fake, None)
    assert await engine.fail_started_job(job_id, printer_id, reason="spaghetti", origin="core")
    await drain(session_factory)
    assert fake.writes == []
    (entry,) = (await accounting(session_factory, job_id))["attempts"].values()
    assert entry["source"] == "none" and "no density on record" in entry["notes"][0]


async def test_a_completed_print_without_a_density_keeps_the_estimate(session_factory, measured):
    measured()
    engine, printer_id, job_id, fake, _ = await start(session_factory)
    with_density(fake, None)
    assert await engine.complete_job(job_id, printer_id, origin="core")
    await drain(session_factory)
    assert sorted(fake.writes) == [("11", 192.0), ("33", 188.0)]
    (entry,) = (await accounting(session_factory, job_id))["attempts"].values()
    assert entry["source"] == "estimated"


async def test_the_plugins_report_wins_over_the_measured_length(session_factory, measured):
    measured()
    engine, printer_id, job_id, fake, context = await start(session_factory)
    with_density(fake)
    await report(session_factory, job_id, context, [(0, 5.0)])
    assert await engine.complete_job(job_id, printer_id, origin="core")
    await drain(session_factory)
    assert fake.writes == [("11", 195.0)]


async def test_a_disconnected_printer_or_a_manual_completion_carries_no_measurement(session_factory, measured):
    measured(connected=False)
    assert completion_events.measured_usage(1) is None
    measured(PrintUsage(filament_mm=0.0))
    assert completion_events.measured_usage(1) is None
    measured(PrintUsage(filament_mm=float("inf")))
    assert completion_events.measured_usage(1) is None
    measured()
    assert completion_events.measured_usage(None) is None
    engine, printer_id, job_id, fake, _ = await start(session_factory)
    async with session_factory() as session:
        from app.models import Job
        job = await session.get(Job, job_id)
        assert await completion_events.enqueue_job_complete(session, job, printer_id, source="manual")
        await session.commit()
        row = (await session.execute(select(EventOutbox).where(EventOutbox.dedup_key == f"job.complete:{job_id}"))).scalar_one()
    assert row.envelope["payload"]["measured_usage"] is None and row.envelope["payload"]["source"] == "manual"


def test_route_length_splits_by_the_plan_and_converts_with_density():
    loaded = [{"slot": 0}, {"slot": 1}]
    one = {"attempt_id": "a", "loaded_filaments": loaded, "slot_plan": [{"model_filament": 1, "slot": 1}]}
    assert [(s["slot"], mm) for s, mm in filament_usage.route_length(one, 500.0, None).slots] == [(1, 500.0)]
    two = {**one, "slot_plan": [{"model_filament": 1, "slot": 0}, {"model_filament": 2, "slot": 1}]}
    alloc = filament_usage.route_length(two, 1000.0, [{"extruder_index": 0, "grams": 3.0}, {"extruder_index": 1, "grams": 1.0}])
    assert [(s["slot"], mm) for s, mm in alloc.slots] == [(0, 750.0), (1, 250.0)] and alloc.source == "measured_length"
    assert filament_usage.route_length(two, 1000.0, None).source == "none"        # two slots, no split to route by
    assert filament_usage.route_length(one, 0.0, None).slots == []
    assert filament_usage.length_to_grams(1000.0, density=1.24, diameter=None) == pytest.approx(GRAMS)
    assert filament_usage.length_to_grams(1000.0, density=1.24, diameter=2.85) == pytest.approx(1000 * math.pi * 1.425 ** 2 / 1000 * 1.24)
    assert filament_usage.length_to_grams(1000.0, density=None, diameter=1.75) is None
    assert filament_usage.length_to_grams(1000.0, density=0, diameter=1.75) is None


async def test_an_unbound_slot_leaves_the_normal_allocation_and_its_note(session_factory, measured, monkeypatch):
    """A slot with no bound spool can't be converted; that is the ordinary "no spool bound" case, not a missing density."""
    from app.services.inventory import subscribers
    measured()
    engine, printer_id, job_id, fake, _ = await start(session_factory)
    with_density(fake)
    real = subscribers.refs.slot_spool_ref
    monkeypatch.setattr(subscribers.refs, "slot_spool_ref", lambda slot: None if slot.get("slot") == 0 else real(slot))
    assert await engine.fail_started_job(job_id, printer_id, reason="spaghetti", origin="core")
    await drain(session_factory)
    (entry,) = (await accounting(session_factory, job_id))["attempts"].values()
    assert entry["source"] != "measured_length"
    assert not any("density" in n for n in entry.get("notes") or [])
