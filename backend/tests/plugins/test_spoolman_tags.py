"""NFC tag links in Spoolman: byte for byte what the Snapmaker U1 extended firmware (SpoolLink) reads and writes.
https://snapmakeru1-extended-firmware.pages.dev/design/spoolman"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.plugins.spoolman import client, tags
from app.plugins.spoolman.provider import SpoolmanProvider
from app.plugins.spoolman.settings import SpoolmanSettings
from tests import spoolman_mock


def _provider() -> SpoolmanProvider:
    return SpoolmanProvider(SpoolmanSettings(url="http://spoolman.test"))


def _spool(n: int) -> dict:
    return spoolman_mock._SPOOLS[n - 1]


def _define(key: str) -> None:
    spoolman_mock._SPOOL_FIELDS.append({"key": key, "name": key, "field_type": "text", "entity_type": "spool"})


@pytest.mark.parametrize("raw, uids", [
    ('"AABBCCDD,11223344"', ["AABBCCDD", "11223344"]), ("AABBCCDD,11223344", ["AABBCCDD", "11223344"]),
    ('"aabbccdd, 11223344 ,"', ["AABBCCDD", "11223344"]), ("11223344", ["11223344"]), ('""', []), ("", []), (None, []),
])
def test_decode(raw, uids):
    assert tags.decode_uids(raw) == uids


async def test_the_field_is_created_as_the_firmware_defines_it_once(spoolman_upstream):
    await _provider().link_tag("1", "AABBCCDD")
    await _provider().link_tag("1", "11223344")
    created = [r for r in spoolman_upstream.requests if r.method == "POST"]
    assert [r.url.path for r in created] == ["/api/v1/field/spool/card_uids"]
    assert json.loads(created[0].content) == {"name": "Card UIDs", "field_type": "text", "order": 1, "default_value": '""'}


async def test_moving_a_tag_keeps_both_spools_other_tags_and_custom_fields(spoolman_upstream):
    _define("card_uids")
    _define("shelf")
    _spool(1)["extra"] = {"card_uids": '"AABBCCDD,11223344"', "shelf": '"A"'}
    _spool(2)["extra"] = {"card_uids": '"55667788"', "shelf": '"B"'}
    await _provider().link_tag("2", "AABBCCDD")
    assert _spool(1)["extra"] == {"card_uids": '"11223344"', "shelf": '"A"'}
    assert _spool(2)["extra"] == {"card_uids": '"55667788,AABBCCDD"', "shelf": '"B"'}
    writes = [(r.url.path, json.loads(r.content)) for r in spoolman_upstream.requests if r.method == "PATCH"]
    assert writes == [("/api/v1/spool/1", {"extra": {"card_uids": '"11223344"'}}),          # off the old spool first
                      ("/api/v1/spool/2", {"extra": {"card_uids": '"55667788,AABBCCDD"'}})]


async def test_a_tag_on_an_archived_spool_is_free_and_moves_off_it(spoolman_upstream):
    _define("card_uids")
    _spool(1).update(archived=True, extra={"card_uids": '"AABBCCDD"'})
    assert await _provider().find_spool_by_tag("AABBCCDD") is None
    await _provider().link_tag("2", "AABBCCDD")
    assert (_spool(1)["extra"], _spool(2)["extra"]) == ({"card_uids": '""'}, {"card_uids": '"AABBCCDD"'})


async def test_linking_a_tag_the_spool_already_has_writes_nothing(spoolman_upstream):
    _define("card_uids")
    _spool(1)["extra"] = {"card_uids": '"AABBCCDD"'}
    await _provider().link_tag("1", "AABBCCDD")
    assert [r for r in spoolman_upstream.requests if r.method != "GET"] == []


async def test_links_made_at_the_same_moment_lose_no_tag_and_put_none_on_two_spools(spoolman_upstream, monkeypatch):
    _define("card_uids")
    for name in ("fetch_spool", "fetch_spools", "patch_spool_extra"):
        def slowly(call):
            async def slow(*args, **kwargs):
                await asyncio.sleep(0.005)                       # every upstream call gives the other link a turn
                return await call(*args, **kwargs)
            return slow
        monkeypatch.setattr(client, name, slowly(getattr(client, name)))
    await asyncio.gather(_provider().link_tag("1", "AABBCCDD"), _provider().link_tag("1", "11223344"))
    assert set(tags.spool_uids(_spool(1))) == {"AABBCCDD", "11223344"}
    await asyncio.gather(_provider().link_tag("1", "55667788"), _provider().link_tag("2", "55667788"))
    assert ["55667788" in tags.spool_uids(_spool(n)) for n in (1, 2)].count(True) == 1
