"""Extra API clients for tests that need a key with specific scopes (the `client` fixture holds every scope)."""
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models import ApiKey
from app.services.api_key_service import generate_key, hash_key


async def _client_with(session_factory, scopes: list[str]) -> AsyncClient:
    raw, prefix = generate_key()
    async with session_factory() as s:
        s.add(ApiKey(name="probe", key_prefix=prefix, key_hash=hash_key(raw), scopes=scopes, enabled=True,
                     created_at="2026-01-01T00:00:00"))
        await s.commit()
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"X-Api-Key": raw})
