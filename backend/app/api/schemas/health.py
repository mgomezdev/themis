"""Response of `GET /api/v1/health` (type-safety R9)."""
from __future__ import annotations

from .common import ApiModel


class HealthOut(ApiModel):
    status: str
    version: str
    git_sha: str
