"""Typed row IDs: `NewType`s over the stored ints so a `JobId` can't be passed where a `PrinterId` is expected.

Types only: at runtime each is the plain `int`/`str`, so JSON, DB values and `openapi.json` are unchanged.
ORM primary/foreign keys are annotated with these (`Mapped[PrinterId]`), so values read from a row arrive typed.
Wrap with `PrinterId(raw)` only where a raw int enters (a path param without a typed annotation, a payload field).
Each int-backed ID also emits an OpenAPI hint, `"x-id-kind": "<kind>"` (the JSON type stays `integer`, bodies are
unchanged), which the frontend codegen turns into a branded TS type (`frontend/scripts/gen-api.mjs`). Pydantic resolves
`PrinterId`-annotated fields (models, params) through the `__get_pydantic_core_schema__` hook set by `_tag_int_id`.
Inventory provider IDs (spools, materials) are provider-owned strings; `SpoolId`/`MaterialId` name those and are
not applied to ORM columns.
"""
from typing import Any, NewType

from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema

PrinterId = NewType("PrinterId", int)
JobId = NewType("JobId", int)
ProjectId = NewType("ProjectId", int)
FileId = NewType("FileId", int)
OrderId = NewType("OrderId", int)
CustomerId = NewType("CustomerId", int)
GroupId = NewType("GroupId", int)
ProjectItemId = NewType("ProjectItemId", int)
SlicedVersionId = NewType("SlicedVersionId", int)
PaymentId = NewType("PaymentId", int)
TagId = NewType("TagId", int)
PartId = NewType("PartId", int)


def _tag_int_id(new_type: object, kind: str) -> None:
    """Make `new_type`'s pydantic schema carry `x-id-kind: <kind>` (validation and serialisation stay plain int)."""

    def core_schema_hook(_source: object, handler: GetCoreSchemaHandler) -> CoreSchema:
        schema = handler(int)
        metadata: dict[str, Any] = schema.setdefault("metadata", {})
        metadata["pydantic_js_updates"] = {"x-id-kind": kind}
        return schema

    setattr(new_type, "__get_pydantic_core_schema__", core_schema_hook)


for _new_type, _kind in (
    (PrinterId, "printer"),
    (JobId, "job"),
    (ProjectId, "project"),
    (FileId, "file"),
    (OrderId, "order"),
    (CustomerId, "customer"),
    (GroupId, "group"),
    (ProjectItemId, "project-item"),
    (SlicedVersionId, "sliced-version"),
    (PaymentId, "payment"),
    (TagId, "tag"),
    (PartId, "part"),
):
    _tag_int_id(_new_type, _kind)

SpoolId = NewType("SpoolId", str)
MaterialId = NewType("MaterialId", str)
