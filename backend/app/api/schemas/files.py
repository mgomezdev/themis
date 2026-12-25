"""Responses of the file library and its tags (files.py, tags.py, and printer_files.py's copy-to-library).

The library file dict is built by `files._to_dict` (always every key, with `null` for a file that has no cached version, no
eligibility, no thumbnail), a tag by `tags._to_dict` / `files._tags_for`. `plates` are stored JSON written by the scanner (a row
indexed by an older build may lack a plate's estimate keys), so a plate's keys beyond `plate_number` default to `None` and
`GET /files/{id}/plates` uses `response_model_exclude_unset=True`."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue

from .common import ApiModel, JsonObject, Number
from .literals import EligibilitySource, LibraryFileKind, PartTargetKind, SlicedKind, StaleReason
from ...ids import FileId, PartId, SlicedVersionId, TagId


class TagOut(ApiModel):
    id: TagId
    name: str
    color: str
    category: str


class TagWithUsageOut(TagOut):
    usage_count: int


class FileTagLinkOut(ApiModel):
    file_id: FileId
    tag_id: TagId


class SlicedVersionSummaryOut(ApiModel):
    id: SlicedVersionId
    source_file_id: FileId | None
    source_filename: str | None
    plate_number: int
    machine_preset: str
    process_preset: str
    filament_presets: list[JsonValue] | None
    filament_type: str
    filament_color: str


class FileEligibilitySummaryOut(ApiModel):
    known: bool
    model_uuids: list[str]


class PlateThumbnailOut(ApiModel):
    plate_number: int
    thumbnail_url: str


class LibraryFileOut(ApiModel):
    id: FileId
    original_filename: str
    relative_path: str
    folder: str
    size_bytes: int
    plate_count: int
    uploaded_at: str
    missing: bool
    kind: LibraryFileKind
    sliced_version_count: int
    sliced_version: SlicedVersionSummaryOut | None
    eligibility: FileEligibilitySummaryOut | None
    tags: list[TagOut]
    part_names: list[str] = Field(description="The parts this file makes, as a person named them (GET /files/{id}/parts), each once")
    thumbnail_url: str | None
    plate_thumbnails: list[PlateThumbnailOut]


class FolderNodeOut(ApiModel):
    name: str
    path: str
    count: int
    others: int = Field(description="Files right in it that aren't models, so the library doesn't list them (`/dirs` only)")
    children: dict[str, FolderNodeOut]


class EligibleModelOut(ApiModel):
    model_uuid: str
    source: EligibilitySource
    display_name: str
    manufacturer_name: str


class FileEligibilityOut(ApiModel):
    known: bool
    models: list[EligibleModelOut]


class FolderPathOut(ApiModel):
    path: str


class FolderDeletedOut(ApiModel):
    deleted: str


class FileDeletedOut(ApiModel):
    deleted: int
    deleted_versions: list[int]


class RescanOut(ApiModel):
    added: int
    moved: int = Field(description="Files found at another path by their content")
    missing: int = Field(description="Entries without a file on the disk now, lost in this scan or before (GET /files/lost)")


class FileUsesOut(ApiModel):
    jobs: int
    projects: int
    parts: int
    sliced_versions: int
    linked_files: int


class FileSuggestionOut(ApiModel):
    file_id: FileId
    filename: str
    folder: str
    size_bytes: int
    reason: Literal["same_content", "same_name"]


class LostFileOut(ApiModel):
    file: LibraryFileOut
    used_by: FileUsesOut
    suggestions: list[FileSuggestionOut] = Field(description="Library files it could be: the same content first, then the same name")


class DuplicateFilesOut(ApiModel):
    content_hash: str
    size_bytes: int = Field(description="Of one copy")
    files: list[LibraryFileOut]


class SlicedVersionOut(ApiModel):
    id: SlicedVersionId
    file_id: FileId
    name: str
    kind: SlicedKind                    # the version's stored artifact_kind (`print_artifacts.sliced_kind`), not the file name's extension
    plate_number: int
    machine_preset: str
    process_preset: str
    filament_presets: list[JsonValue] | None
    filament_type: str
    filament_color: str
    bed_type: JsonValue
    overrides: JsonObject
    estimated_seconds: Number | None
    filament_grams: Number | None
    created_at: str
    provider_plugin_id: str | None
    source_changed: bool
    stale: bool | None
    stale_reasons: list[StaleReason]
    model_uuids: list[str]
    printable_now: bool


class PlateOut(ApiModel):
    plate_number: int
    thumbnail_path: str | None = None
    estimated_time: Number | None = None
    filament_g: Number | None = None


class FilePlatesOut(ApiModel):
    filename: str
    plates: list[PlateOut]


class ModelFilamentOut(ApiModel):
    index: int
    color: JsonValue
    type: JsonValue


class ModelObjectOut(ApiModel):
    id: str
    name: str
    instances: int


class EmbeddedSettingOut(ApiModel):
    key: str
    label: str
    value: str
    carried: bool


class FilePartOut(ApiModel):
    part_id: PartId = Field(description="The part in the part library (GET /parts/{id})")
    target_kind: PartTargetKind = Field(description="file (the whole file is one part) | 3mf_plate | 3mf_object")
    target_ref: str | None = Field(description="Plate number or object id; null for the whole file")
    target_label: str | None = Field(description="The target as shown: 'Plate 2' or the object's name; null for the whole file")
    name: str = Field(description="The part's name; the same name on several targets is one part")


class FileLinkOut(ApiModel):
    file_id: int
    filename: str
    removed: bool = Field(description="A person deleted the file; the link stays for its completed jobs")
    target_kind: Literal["file", "3mf_plate", "3mf_object"] = Field(description="file (an STL, or a 3MF linked whole before parts were required) | 3mf_plate | 3mf_object")
    target_ref: str | None = Field(description="Plate number or object id; null for a whole file")
    target_label: str | None = Field(description="The part as shown: 'Plate 2' or the object's name; null for a whole file")
    completed_jobs: int


class FileLinksOut(ApiModel):
    """BIZ-392. A pre-sliced file: the library models it `prints`, and its own `completed_jobs`. A model file: the pre-sliced
    files `printed_by` it, each with its completed jobs, and `completed_jobs` = its own plus theirs."""
    prints: list[FileLinkOut]
    printed_by: list[FileLinkOut]
    completed_jobs: int


class FileLinkSuggestionOut(ApiModel):
    file_id: int
    filename: str
    reason: str      # object: a plate object label starts with the model's name | filename: the file's own name does
    needs_part: bool = Field(description="A 3MF: linking it names the plate or object this file prints")
