"""Responses of the part library (`/api/v1/parts`), built by `routes/parts.py` from `services/part_library.py`."""
from __future__ import annotations

from pydantic import Field

from .common import ApiModel, Number
from .literals import ItemKind, LibraryFileKind, PartKind, PartTargetKind
from ...ids import FileId, PartId


class PartRefOut(ApiModel):
    id: PartId
    name: str
    kind: PartKind


class PartTargetOut(ApiModel):
    target_kind: PartTargetKind = Field(description="file (the whole file) | 3mf_plate | 3mf_object")
    target_ref: str | None = Field(description="Plate number or object id; null for the whole file")
    target_label: str | None = Field(description="The target as shown: 'Plate 2' or the object's name; null for the whole file")


class PartFileOut(ApiModel):
    file_id: FileId
    filename: str
    folder: str
    kind: LibraryFileKind
    missing: bool = Field(description="The file is gone from disk; it can't be chosen until it is back")
    is_default: bool = Field(description="Used without asking when the part goes into a project")
    thumbnail_url: str | None
    targets: list[PartTargetOut] = Field(description="What of the file is the part; several objects can together be it")


class PartComponentOut(PartRefOut):
    quantity: int


class PartOut(ApiModel):
    id: PartId
    name: str
    kind: PartKind
    part_number: str | None
    supplier: str | None
    url: str | None
    unit_cost: Number | None
    notes: str | None
    default_file_id: FileId | None
    files: list[PartFileOut] = Field(description="Printed parts only. Empty is normal: a part needs no file")
    components: list[PartComponentOut] = Field(description="Assemblies only: the parts directly in it")
    used_in: list[PartRefOut] = Field(description="The assemblies directly made with this part")
    created_at: str
    updated_at: str


class PartSourceOut(ApiModel):
    kind: ItemKind
    source_ref: str | None
    label: str | None


class PartFileChoiceOut(ApiModel):
    file_id: FileId
    filename: str
    folder: str
    kind: LibraryFileKind
    is_default: bool
    usable: bool = Field(description="False for a file that is missing or damaged")
    items: list[PartSourceOut] = Field(description="The project items that print the part from this file")


class PartLineOut(ApiModel):
    part_id: PartId
    name: str
    kind: PartKind
    quantity: int = Field(description="How many go into one of the chosen part, over every nested assembly")
    unit_cost: Number | None
    file_id: FileId | None = Field(description="The file to use without asking: the default, else the only usable one. Null: choose "
                                               "one of `files`, or there is none yet")
    files: list[PartFileChoiceOut]


class PartContentsOut(ApiModel):
    part_id: PartId
    name: str
    kind: PartKind
    lines: list[PartLineOut] = Field(description="Every printed and purchased part in it, each once; an assembly itself is never a line")
