"""Typed row IDs: `NewType`s over the stored ints so a `JobId` can't be passed where a `PrinterId` is expected.

Types only: at runtime each is the plain `int`/`str`, so JSON, DB values and `openapi.json` are unchanged.
ORM primary/foreign keys are annotated with these (`Mapped[PrinterId]`), so values read from a row arrive typed.
Wrap with `PrinterId(raw)` only where a raw int enters (a path param without a typed annotation, a payload field).
Inventory provider IDs (spools, materials) are provider-owned strings; `SpoolId`/`MaterialId` name those and are
not applied to ORM columns.
"""
from typing import NewType

PrinterId = NewType("PrinterId", int)
JobId = NewType("JobId", int)
ProjectId = NewType("ProjectId", int)
FileId = NewType("FileId", int)
OrderId = NewType("OrderId", int)
CustomerId = NewType("CustomerId", int)
SpoolId = NewType("SpoolId", str)
MaterialId = NewType("MaterialId", str)
