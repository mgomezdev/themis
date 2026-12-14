from __future__ import annotations
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import SCOPES, require_scope
from ...database import get_session
from ...models import ApiKey
from ...services.api_key_service import generate_key, hash_key
from ..schemas.api_keys import ApiKeyCreatedOut, ApiKeyDeletedOut, ApiKeyOut
from typing import Any

router = APIRouter(prefix="/api/v1/api-keys", tags=["api-keys"])


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _to_dict(row: ApiKey) -> dict:
    return {
        "id": row.id, "name": row.name, "key_prefix": row.key_prefix,
        "scopes": row.scopes or [], "enabled": row.enabled,
        "created_at": row.created_at, "last_used_at": row.last_used_at,
        "revoked_at": row.revoked_at, "expires_at": row.expires_at,
    }


async def _get_or_404(session: AsyncSession, key_id: int) -> ApiKey:
    row = await session.get(ApiKey, key_id)
    if row is None:
        raise HTTPException(404, "API key not found")
    return row


async def _enabled_apikeys_write_count(session: AsyncSession, exclude_id: int | None = None) -> int:
    # Real keys only: login sessions (admin/customer) expire and aren't managed here.
    rows = (await session.execute(select(ApiKey).where(
        ApiKey.enabled == True,  # noqa: E712
        ApiKey.admin_session.is_(False), ApiKey.customer_id.is_(None),
    ))).scalars().all()
    return sum(1 for r in rows if r.id != exclude_id and "apikeys:write" in (r.scopes or []))


class ApiKeyCreate(BaseModel):
    name: str
    scopes: list[str] = []
    expires_at: str | None = None


@router.get("", response_model=list[ApiKeyOut], dependencies=[Depends(require_scope("apikeys:read"))])
async def list_keys(session: AsyncSession = Depends(get_session)) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(ApiKey).where(ApiKey.customer_id.is_(None), ApiKey.admin_session.is_(False)).order_by(ApiKey.created_at.desc())
    )).scalars().all()
    return [_to_dict(r) for r in rows]


@router.get("/scopes", response_model=list[str], dependencies=[Depends(require_scope("apikeys:read"))])
async def get_scopes() -> list[str]:
    return sorted(SCOPES)


@router.post("", response_model=ApiKeyCreatedOut, dependencies=[Depends(require_scope("apikeys:write"))])
async def create_key(body: ApiKeyCreate, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    scopes = body.scopes
    if not scopes:
        raise HTTPException(400, "At least one scope is required")
    unknown = set(scopes) - SCOPES
    if unknown:
        raise HTTPException(422, f"Unknown scope(s): {', '.join(sorted(unknown))}")

    raw, prefix = generate_key()
    row = ApiKey(
        name=body.name, key_prefix=prefix, key_hash=hash_key(raw),
        scopes=scopes, enabled=True, created_at=_now(), expires_at=body.expires_at,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {**_to_dict(row), "key": raw}  # raw key: this response only, ever


@router.post("/{key_id}/revoke", response_model=ApiKeyOut)
async def revoke_key(key_id: int, session: AsyncSession = Depends(get_session), current_key: ApiKey | None = Depends(require_scope("apikeys:write"))) -> dict[str, Any]:
    if current_key and current_key.id == key_id:
        raise HTTPException(400, "Cannot revoke your own API key")
    row = await _get_or_404(session, key_id)
    if "apikeys:write" in (row.scopes or []) and await _enabled_apikeys_write_count(session, exclude_id=key_id) == 0:
        raise HTTPException(400, "Cannot revoke the last key with API-key management access")
    row.enabled = False
    row.revoked_at = _now()
    await session.commit()
    return _to_dict(row)


@router.delete("/{key_id}", response_model=ApiKeyDeletedOut)
async def delete_key(key_id: int, session: AsyncSession = Depends(get_session), current_key: ApiKey | None = Depends(require_scope("apikeys:write"))) -> dict[str, bool]:
    if current_key and current_key.id == key_id:
        raise HTTPException(400, "Cannot delete your own API key")
    row = await _get_or_404(session, key_id)
    if row.enabled and "apikeys:write" in (row.scopes or []) and await _enabled_apikeys_write_count(session, exclude_id=key_id) == 0:
        raise HTTPException(400, "Cannot delete the last key with API-key management access")
    await session.delete(row)
    await session.commit()
    return {"ok": True}
