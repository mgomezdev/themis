"""Webhook destination URLs are masked on every read; the stored URL is untouched and only replaced by a different URL (BIZ-410)."""
import pytest
from sqlalchemy import select

from app.models import WebhookDestination
from app.services.webhook_service import mask_url, url_unchanged

TOKEN = "xoxbXYZabcdefghijklmnopqrstuvwxyz"   # a long, digit-free path secret

RAW = "https://user:pw@hooks.example.test:8443/a/b?token=SECRET&x=1&flag#frag"
MASKED = "https://***@hooks.example.test:8443/a/b?token=***&x=***&***"


@pytest.mark.parametrize("raw,masked", [
    (RAW, MASKED),
    ("https://h.test/p", "https://h.test/p"),
    ("http://h.test/p?k=v", "http://h.test/p?k=***"),
    (None, None),
    ("", ""),
    ("https://h.test/p?a&b", "https://h.test/p?***&***"),
    ("http://[::1]:8080/hook?k=v", "http://[::1]:8080/hook?k=***"),
    ("http://u:p@[2001:db8::1]:8080/hook", "http://***@[2001:db8::1]:8080/hook"),
    ("https://h.test/p#only-fragment", "https://h.test/p"),
    ("https://h.test#frag", "https://h.test"),
    ("https://hooks.slack.com/services/T0/B0/" + TOKEN, "https://hooks.slack.com/services/***/***/***"),
    ("https://n8n.test/webhook/3f2b8c1e-aaaa-bbbb-cccc-0123456789ab", "https://n8n.test/webhook/***"),
    ("https://discord.com/api/webhooks/123/" + TOKEN, "https://discord.com/api/webhooks/***/***"),
    ("https://h.test/api/webhooks/readable", "https://h.test/api/webhooks/readable"),   # readable segments stay
    ("https://h.test/s3cret1/hook", "https://h.test/s3cret1/hook"),                      # the first segment is always kept
    ("https://h.test/a/b;sid=xyz;flag/c", "https://h.test/a/b;sid=***;***/c"),
    ("https://h.test/a/id9;k=v", "https://h.test/a/***;k=***"),
    ("https://h.test/a/", "https://h.test/a/"),
])
def test_mask_url(raw, masked):
    assert mask_url(raw) == masked


async def _stored(session_factory, destination_id: int) -> str | None:
    async with session_factory() as s:
        return (await s.execute(select(WebhookDestination.url).where(WebhookDestination.id == destination_id))).scalar_one()


async def test_destinations_reads_are_masked_but_stored_url_is_not(client, session_factory):
    d = (await client.post("/api/v1/webhooks", json={"name": "a", "url": RAW})).json()
    assert d["url"] == MASKED
    assert (await client.get(f"/api/v1/webhooks/{d['id']}")).json()["url"] == MASKED
    listed = await client.get("/api/v1/webhooks")
    assert listed.json()[0]["url"] == MASKED and "SECRET" not in listed.text and "pw" not in listed.text
    assert await _stored(session_factory, d["id"]) == RAW


async def test_patch_with_masked_or_omitted_url_keeps_stored_and_a_new_url_replaces_it(client, session_factory):
    d = (await client.post("/api/v1/webhooks", json={"name": "a", "url": RAW})).json()
    kept = await client.patch(f"/api/v1/webhooks/{d['id']}", json={"url": MASKED, "enabled": False})
    assert kept.json()["url"] == MASKED and await _stored(session_factory, d["id"]) == RAW
    await client.patch(f"/api/v1/webhooks/{d['id']}", json={"enabled": True})
    assert await _stored(session_factory, d["id"]) == RAW
    new = "https://other.example.test/h?token=NEW"
    replaced = await client.patch(f"/api/v1/webhooks/{d['id']}", json={"url": new})
    assert replaced.json()["url"] == "https://other.example.test/h?token=***" and await _stored(session_factory, d["id"]) == new


async def test_legacy_settings_webhook_masks_and_keeps_on_echo(client, session_factory):
    put = await client.put("/api/v1/settings/webhook", json={"url": RAW})
    assert put.json()["url"] == MASKED
    assert (await client.get("/api/v1/settings/webhook")).json()["url"] == MASKED
    assert "SECRET" not in (await client.get("/api/v1/settings/webhook")).text
    again = await client.put("/api/v1/settings/webhook", json={"url": MASKED, "events": ["job.complete"]})
    assert again.json()["url"] == MASKED
    async with session_factory() as s:
        urls = [u for u in (await s.execute(select(WebhookDestination.url))).scalars()]
    assert urls == [RAW]
    new = "https://x.example.test/y"
    await client.put("/api/v1/settings/webhook", json={"url": new})
    async with session_factory() as s:
        assert [u for u in (await s.execute(select(WebhookDestination.url))).scalars()] == [new]


def test_url_unchanged_with_nothing_stored():
    assert url_unchanged(None, None) is True      # nothing stored, nothing sent: no change
    assert url_unchanged(None, "") is False       # an explicit clear is a write
    assert url_unchanged(None, "https://h.test/x") is False
    assert url_unchanged(RAW, MASKED) is True and url_unchanged(RAW, RAW) is False


async def test_a_literal_mask_that_is_not_the_echo_is_rejected_on_every_write_path(client, session_factory):
    assert (await client.post("/api/v1/webhooks", json={"name": "bad", "url": "https://h.test/x?token=***"})).status_code == 422
    assert (await client.get("/api/v1/webhooks")).json() == []

    d = (await client.post("/api/v1/webhooks", json={"name": "a", "url": RAW})).json()
    edited_host = "https://evil.example.test:8443/a/b?token=***&x=***&***"          # host edited, secret placeholders kept
    resp = await client.patch(f"/api/v1/webhooks/{d['id']}", json={"url": edited_host})
    assert resp.status_code == 422 and "re-enter the full URL" in resp.text
    assert await _stored(session_factory, d["id"]) == RAW

    put = await client.put("/api/v1/settings/webhook", json={"url": RAW})
    assert put.status_code == 200
    bad = await client.put("/api/v1/settings/webhook", json={"url": "https://evil.example.test/a?token=***"})
    assert bad.status_code == 422 and "re-enter the full URL" in bad.text
    async with session_factory() as s:
        assert RAW in [u for u in (await s.execute(select(WebhookDestination.url))).scalars()]


async def test_clearing_with_an_empty_string_clears_the_url(client, session_factory):
    d = (await client.post("/api/v1/webhooks", json={"name": "a", "url": RAW})).json()
    assert (await client.patch(f"/api/v1/webhooks/{d['id']}", json={"url": ""})).json()["url"] is None
    assert await _stored(session_factory, d["id"]) is None
    await client.put("/api/v1/settings/webhook", json={"url": RAW})
    assert (await client.put("/api/v1/settings/webhook", json={"url": ""})).json()["url"] is None
