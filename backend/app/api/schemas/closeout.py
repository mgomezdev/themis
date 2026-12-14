"""Plate closeout on a plate map (BIZ-404): the marks a person sends and the plate the dialog draws."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from .common import ApiModel
from .printers import PlatePart
from ...ids import JobId, ProjectId, ProjectItemId


class ObjectMark(BaseModel):
    """One object that did not succeed. Objects not listed succeeded."""
    label: str = Field(min_length=1, max_length=512)
    state: Literal["failed", "not_printed"]
    project_item_id: Optional[ProjectItemId] = None    # which part it was: required on a project job (unless the whole plate failed)


class OriginOut(ApiModel):
    x: float
    y: float


class BedOut(ApiModel):
    """Printable bed in mm; `origin`: where the slicer's (0,0) sits, in mm from the bed's front-left corner."""
    width: float
    depth: float
    origin: OriginOut


class FootprintOut(ApiModel):
    polygon: list[list[float]]


class PlateObjectOut(ApiModel):
    label: str
    footprint: FootprintOut | None
    # Where the dialog starts: `failed` for an object skipped during the print (BIZ-396), else `ok`.
    state: Literal["ok", "failed", "not_printed"]
    skipped: bool


class PlateResultsOut(ApiModel):
    """The finished job whose plate is to be closed out. `job_id` null = nothing to report: a plain clear."""
    job_id: JobId | None
    project_id: ProjectId | None
    parts: list[PlatePart]
    test_print_waiver_id: int | None
    print_failed: bool
    project_job: bool           # parts to pick (false: a job outside project processing: marks only, no counts)
    bed: BedOut | None          # null: no geometry (the objects, if any, are listed without a map)
    objects: list[PlateObjectOut]
