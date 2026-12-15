"""Elegoo SDCP file listing: assumptions behind `ElegooCentauriClient.list_files/delete_file/start_print`."""
import posixpath
import time

import pytest

from app.plugins.elegoo_centauri.client import ElegooCentauriClient, _Cmd


@pytest.fixture(scope="module")
def client(elegoo_cfg):
    c = ElegooCentauriClient(ip_address=elegoo_cfg["host"], port=elegoo_cfg["port"])
    c.connect()
    deadline = time.time() + 15
    while not c.connected and time.time() < deadline:
        time.sleep(0.25)
    if not c.connected:
        pytest.fail("could not connect to the printer's SDCP websocket")
    time.sleep(1.5)                      # let the first status frame deliver the mainboard id
    yield c
    c.disconnect()


def test_get_file_list_response_shape(client):
    ok, resp = client._send_with_response(_Cmd.GET_FILE_LIST, {"Url": "/local/"})
    print("raw GET_FILE_LIST response:", resp)
    assert ok, "printer did not ack GET_FILE_LIST"
    entries = resp.get("FileList")
    assert isinstance(entries, list)
    for e in entries:
        assert "name" in e, f"entry without 'name': {e}"
        assert isinstance(e.get("FileSize"), (int, float)), f"expected a numeric FileSize (the client reads it): {e}"
    kinds = {e.get("type") for e in entries}
    print("distinct entry 'type' values (how are directories marked?):", kinds)


def test_client_listing_agrees_with_the_raw_response(client):
    """The client's ids are the raw names relative to /local/ (the raw names were seen as `/local//Benchy.gcode`)."""
    _ok, resp = client._send_with_response(_Cmd.GET_FILE_LIST, {"Url": "/local/"})
    raw = [e["name"] for e in resp.get("FileList", [])]
    listed = client.list_files("/")
    assert len(listed) == len(raw)
    for f, name in zip(listed, raw):
        print("raw name:", name, "| id:", f.id, "| display name:", f.name, "| is_dir:", f.is_dir)
        assert name.rstrip("/").endswith(f.id), f"id {f.id!r} is not the tail of the printer's name {name!r}"
        assert f.name and "/" not in f.name


def test_listed_ids_map_back_to_the_printers_own_paths(client):
    """start_print / delete_file turn an id back into /local/<id>; that must be the printer's own path for the entry."""
    _ok, resp = client._send_with_response(_Cmd.GET_FILE_LIST, {"Url": "/local/"})
    raw = {posixpath.normpath(e["name"]) for e in resp.get("FileList", [])}
    for f in client.list_files("/"):
        assert not f.id.startswith("/"), f"ids are relative to /local/: {f.id}"
        assert client._local_path(f.id) in raw, f"/local/{f.id} is not a path the printer listed"


def test_directory_entries_are_marked_by_type_0(client):
    """SDCP V3 marks folders with `type` 0 and files with 1; the client maps type 0 to is_dir. Needs a folder in /local/
    (make one on the printer's screen, or skip)."""
    _ok, resp = client._send_with_response(_Cmd.GET_FILE_LIST, {"Url": "/local/"})
    folders = [e for e in resp.get("FileList", []) if not str(e.get("name", "")).lower().endswith((".gcode", ".3mf"))]
    if not folders:
        pytest.skip("no folder in /local/ to check the directory marker against")
    assert {e.get("type") for e in folders} == {0}, f"folder entries: {folders}"


def test_upload_and_delete_round_trip(client, require_write, sacrificial_name):
    """Write check (THEMIS_VERIFY_ALLOW_WRITE=1): a chunked upload lands as /local/<name> and delete_file removes it."""
    from protocol_verification.conftest import SACRIFICIAL_BODY
    assert client.upload_file(SACRIFICIAL_BODY, sacrificial_name)
    assert sacrificial_name in [f.id for f in client.list_files("/")]
    assert client.delete_file(sacrificial_name)
    assert sacrificial_name not in [f.id for f in client.list_files("/")]
