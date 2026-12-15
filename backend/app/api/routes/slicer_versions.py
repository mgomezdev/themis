"""Slicer engine versions and printer pins (BIZ-416)."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...database import get_session
from ...services import slicer_versions
from ..schemas.slicer_versions import SlicerVersionsOut

router = APIRouter(prefix="/api/v1/slicer", tags=["slicing"])


@router.get("/versions", response_model=SlicerVersionsOut, dependencies=[Depends(require_scope("printers:read"))])
async def get_slicer_versions(session: AsyncSession = Depends(get_session)) -> dict:
    """Each slicing provider's default engine release and installed releases, and every printer pinned to a release —
    `behind` when the pin is older than its provider's default (e.g. after the default was upgraded)."""
    return await slicer_versions.report(session)
