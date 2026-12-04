"""Webhook destination URLs are masked on every read; the stored URL is untouched and only replaced by a different URL (BIZ-410)."""
import pytest
from sqlalchemy import select

from app.models import WebhookDestination
from app.services.webhook_service import mask_url

RAW = "https://user:pw@hooks.example.test:8443/a/b?token=SECRET&x=1&flag#frag"
MASKED = "https://***@hooks.example.test:8443/a/b?token=***&x=***&***"


@pytest.mark.parametrize("raw,masked", [
    (RAW, MASKED),
    ("https://h.test/p", "https://h.test/p"),
    ("http://h.test/p?k=v", "http://h.test/p?k=***"),
    (None, None),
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
