"""Spoolman custom-field assumptions behind NFC tag links (BIZ-448): the field definition is accepted as the Snapmaker U1 firmware
writes it, `extra` merges per key, and an undefined field is refused.

The read-only check always runs; the write checks need THEMIS_VERIFY_ALLOW_WRITE=1, change `card_uids` of the TEST spool and put
it back. They never create the field: link a tag once in Themis (or in the printer) first."""
import json

import pytest

TAG = "00DEADBEEF00FF"


def _spool(spoolman) -> dict:
    r = spoolman.http.get(f"/api/v1/spool/{spoolman.spool_id}")
    r.raise_for_status()
    return r.json()


def _patch(spoolman, extra: dict):
    return spoolman.http.patch(f"/api/v1/spool/{spoolman.spool_id}", json={"extra": extra})


def _fields(spoolman) -> dict[str, dict]:
    r = spoolman.http.get("/api/v1/field/spool")
    r.raise_for_status()
    return {f["key"]: f for f in r.json()}


def _need_field(spoolman) -> None:
    if "card_uids" not in _fields(spoolman):
        pytest.skip("this Spoolman has no card_uids spool field yet")


def test_card_uids_is_a_text_field_with_an_empty_default(spoolman):
    _need_field(spoolman)
    field = _fields(spoolman)["card_uids"]
    print(field)
    assert field["field_type"] == "text" and json.loads(field["default_value"]) == ""


def test_patching_card_uids_reads_back_exactly_and_keeps_the_other_custom_fields(spoolman, require_write):
    _need_field(spoolman)
    before = _spool(spoolman)["extra"]
    print("extra before:", before)
    try:
        r = _patch(spoolman, {"card_uids": json.dumps(TAG)})
        print("PATCH ->", r.status_code, r.text[:300])
        assert r.status_code == 200
        assert _spool(spoolman)["extra"] == {**before, "card_uids": json.dumps(TAG)}
    finally:
        _patch(spoolman, {"card_uids": before.get("card_uids", json.dumps(""))})
        now = _spool(spoolman)["extra"]
        if {**now, "card_uids": before.get("card_uids", json.dumps(""))} != now:
            pytest.fail(f"COULD NOT RESTORE spool {spoolman.spool_id}: set card_uids back to {before.get('card_uids')!r} by hand", pytrace=False)


def test_an_undefined_custom_field_is_refused(spoolman, require_write):
    before = _spool(spoolman)["extra"]
    assert _patch(spoolman, {"themis_no_such_field": json.dumps("x")}).status_code == 400
    assert _spool(spoolman)["extra"] == before
