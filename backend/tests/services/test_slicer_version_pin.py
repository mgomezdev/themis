"""BIZ-416: a printer's pinned slicer version reaches its slices and its cache key, and the report lists pins behind
the provider's default."""
from unittest.mock import MagicMock, patch

import pytest

from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from app.services import slice_cache, slicer_versions
from app.services.providers.contract import ArtifactKind, ProduceRequest
from app.services.queue_engine import QueueEngine, _slice_params
from app.services.slicer_service import SliceRequest, SlicerService
from tests.fake_topology import declared_topology


def _request(printer: Printer) -> SliceRequest:
    loaded = [{"slot": 0, "type": "PLA", "filament_profile": "PLA @A"}]
    printer.topology = declared_topology(loaded)
    printer.loaded_filaments = loaded
    engine = QueueEngine.__new__(QueueEngine)
    engine._mgr = MagicMock()
    engine._mgr.get_client.return_value = None
    params = _slice_params(Job(), JobPrinterConfig(print_profile="Process"), printer,
                           UploadedFile(original_filename="part.3mf"), "Machine")
    req, _ = engine._slice_request(1, 1, 1, params, "laminus")
    return req


def test_a_pinned_printers_slice_request_carries_the_pin_and_its_own_cache_key():
    unpinned = _request(Printer())
    pinned = _request(Printer(pinned_slicer_version="2.2.0"))
    assert unpinned.slicer_version is None
    assert pinned.slicer_version == "2.2.0"
    key = lambda r: slice_cache.cache_key(slice_cache.key_inputs(r, "hash", None, None))  # noqa: E731
    assert key(pinned) != key(unpinned)


def test_the_slicer_service_hands_the_pin_to_the_producer(tmp_path):
    captured: list[ProduceRequest] = []

    class Producer:
        accepted_inputs = {__import__("app.services.providers.contract", fromlist=["InputKind"]).InputKind.MODEL_3MF}
        output_kinds = {ArtifactKind.GCODE}

        def produce(self, request, out_dir, cancel=None):
            captured.append(request)
            raise RuntimeError("stop here")

    src = tmp_path / "m.3mf"
    src.write_bytes(b"PK")
    req = SliceRequest(job_id=1, source_3mf=str(src), plate_number=1, machine_preset="M", process_preset="P",
                       filament_presets=["F"], provider_id="fake", slicer_version="2.2.0")
    pins = MagicMock(ENGINE_VERSIONS=True)
    with patch("app.services.slicer_service.gcode_producer_for", return_value=Producer()), \
         patch("app.services.slicer_service.slicing_provider_for", return_value=pins), pytest.raises(RuntimeError):
        SlicerService(str(tmp_path)).slice(req)
    assert captured[0].pin_engine_version == "2.2.0"


@pytest.mark.parametrize("pinned,default,behind", [
    ("2.2.0", "2.5.1", True), ("2.5.1", "2.5.1", False), ("2.10.0", "2.9.1", False), ("2.9.1", "2.10.0", True),
    ("2.5.1", None, False),
])
def test_is_behind_compares_numerically(pinned, default, behind):
    assert slicer_versions.is_behind(pinned, default) is behind


class _Provider:
    ENGINE_VERSIONS = True

    def __init__(self, versions=None, exc=None):
        self._versions, self._exc = versions, exc

    def engine_versions(self, timeout=None):
        if self._exc:
            raise self._exc
        return self._versions


async def _seed(session_factory, *printers: Printer) -> None:
    async with session_factory() as s:
        s.add_all(printers)
        await s.commit()


def _printer(name: str, pin: str | None) -> Printer:
    return Printer(name=name, printer_type="mock", connection_config={}, pinned_slicer_version=pin)


async def test_report_lists_pinned_printers_behind_the_default(session_factory):
    await _seed(session_factory, _printer("Old", "2.2.0"), _printer("Current", "2.5.1"), _printer("Free", None),
                _printer("Gone", "1.0.0"))
    provider = _Provider({"default": "2.5.1", "versions": ["2.5.1", "2.2.0"]})
    with patch("app.services.slicer_versions.effective_provider_id", return_value="laminus"), \
         patch("app.services.slicer_versions.slicing_provider_for", return_value=provider):
        async with session_factory() as s:
            out = await slicer_versions.report(s)
    assert out["providers"] == [{"provider_id": "laminus", "supported": True, "default": "2.5.1",
                                 "versions": ["2.5.1", "2.2.0"], "error": None}]
    rows = {r["printer_name"]: r for r in out["pinned"]}
    assert set(rows) == {"Old", "Current", "Gone"}                          # unpinned printers aren't listed
    assert (rows["Old"]["behind"], rows["Old"]["installed"]) == (True, True)
    assert (rows["Current"]["behind"], rows["Current"]["installed"]) == (False, True)
    assert (rows["Gone"]["behind"], rows["Gone"]["installed"]) == (True, False)


async def test_report_survives_an_unreachable_provider(session_factory):
    await _seed(session_factory, _printer("Old", "2.2.0"))
    with patch("app.services.slicer_versions.effective_provider_id", return_value="laminus"), \
         patch("app.services.slicer_versions.slicing_provider_for", return_value=_Provider(exc=RuntimeError("down"))):
        async with session_factory() as s:
            out = await slicer_versions.report(s)
    assert out["providers"][0]["error"] == "down"
    assert out["pinned"][0]["installed"] is None and out["pinned"][0]["behind"] is False


def test_a_pin_the_provider_cannot_honour_is_refused_not_ignored(tmp_path):
    from app.services.slicer_service import SliceError

    class NoPins:
        ENGINE_VERSIONS = False

    src = tmp_path / "m.3mf"
    src.write_bytes(b"PK")
    req = SliceRequest(job_id=1, source_3mf=str(src), plate_number=1, machine_preset="M", process_preset="P",
                       filament_presets=["F"], provider_id="fake", slicer_version="2.2.0")
    producer = MagicMock()
    with patch("app.services.slicer_service.gcode_producer_for", return_value=producer), \
         patch("app.services.slicer_service.slicing_provider_for", return_value=NoPins()), \
         pytest.raises(SliceError, match="pinned to slicer version 2.2.0"):
        SlicerService(str(tmp_path)).slice(req)
    producer.produce.assert_not_called()
