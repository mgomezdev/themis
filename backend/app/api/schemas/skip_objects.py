"""Skip objects on an active print (BIZ-396): the plate as the printer sees it now, and the labels a person skips."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .closeout import BedOut, FootprintOut
from .common import ApiModel
from ...ids import JobId


class SkipObjectsBody(BaseModel):
    """The objects to stop printing, by the labels `GET /printers/{id}/print-objects` returned."""
    labels: list[str] = Field(min_length=1, max_length=256)


class PrintObjectOut(ApiModel):
    label: str
    footprint: FootprintOut | None
    # `printing`: can be skipped. `skipped`: already skipped (by Themis or at the printer). `done`: finished.
    # `unknown`: the printer did not report this object; it can't be skipped.
    state: Literal["printing", "skipped", "done", "unknown"]


class PrintObjectsOut(ApiModel):
    """The printer's current print. `job_id` null = no Themis job with an object map is printing here (nothing to skip)."""
    job_id: JobId | None
    bed: BedOut | None            # null: no footprints (the objects are listed without a map)
    objects: list[PrintObjectOut]
