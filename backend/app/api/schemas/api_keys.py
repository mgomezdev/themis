"""Responses of `/api/v1/api-keys` (type-safety R9). Only the key's prefix is ever listed; the full key is returned once, by create."""
from __future__ import annotations

from .common import ApiModel


class ApiKeyOut(ApiModel):
    id: int
    name: str
    key_prefix: str
    scopes: list[str]
    enabled: bool
    created_at: str
    last_used_at: str | None
    revoked_at: str | None
    expires_at: str | None


class ApiKeyCreatedOut(ApiKeyOut):
    """The create response: the listing shape plus the plaintext `key`, shown this once."""
    key: str


class ApiKeyDeletedOut(ApiModel):
    ok: bool
