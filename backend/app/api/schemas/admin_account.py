"""Responses of `/api/v1/admin-account` (type-safety R9). The password hash never leaves the server: `password_set` says whether one exists."""
from __future__ import annotations

from .common import ApiModel


class AdminAccountOut(ApiModel):
    username: str
    password_set: bool
    allow_local_login: bool
    full_access_keys: int
