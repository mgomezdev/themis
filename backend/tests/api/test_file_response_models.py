"""The library file and tag response models must pass through every state a file can be in (type-safety R6).

A library file is built from nullable pieces (no cached version, no eligibility for a model file, no thumbnail, no tags); the
plates are stored JSON that an older index may have written without their estimate keys. Each model is round-tripped from the
sparsest dict its route can return."""
from app.api.schemas.files import (
    FileDeletedOut, FileEligibilityOut, FilePlatesOut, FolderNodeOut, LibraryFileOut, ModelFilamentOut, RescanOut,
    SlicedVersionOut, TagWithUsageOut,
)

_FILE = {
    "id": 1, "original_filename": "a.stl", "relative_path": "a.stl", "folder": "/", "size_bytes": 0, "plate_count": 0,
    "uploaded_at": "t", "missing": True, "kind": "stl", "sliced_version_count": 0, "sliced_version": None, "eligibility": None,
    "tags": [], "part_names": [], "thumbnail_url": None, "plate_thumbnails": [],
}


def _round_trip(model, data):
    return model.model_validate(data).model_dump(mode="json", exclude_unset=True, by_alias=True)


def test_file_with_no_version_eligibility_thumbnail_or_tags_round_trips():
    assert _round_trip(LibraryFileOut, _FILE) == _FILE          # the nulls stay null, not dropped


def test_presliced_file_with_a_version_and_eligibility_round_trips():
    full = {**_FILE, "kind": "gcode", "sliced_version_count": 2, "thumbnail_url": "/u", "part_names": ["Hull"], "tags": [{"id": 1, "name": "n", "color": "c", "category": ""}],
            "plate_thumbnails": [{"plate_number": 1, "thumbnail_url": "/u"}],
            "eligibility": {"known": False, "model_uuids": []},
            "sliced_version": {"id": 1, "source_file_id": None, "source_filename": None, "plate_number": 1, "machine_preset": "m",
                               "process_preset": "p", "filament_presets": [], "filament_type": "any", "filament_color": "any"}}
    assert _round_trip(LibraryFileOut, full) == full


def test_plate_without_estimates_stays_without_them():
    legacy = {"filename": "a.3mf", "plates": [{"plate_number": 1}]}
    assert _round_trip(FilePlatesOut, legacy) == legacy
    full = {"filename": "a.3mf", "plates": [{"plate_number": 1, "thumbnail_path": None, "estimated_time": 60, "filament_g": 1.5}]}
    assert _round_trip(FilePlatesOut, full) == full


def test_plate_numbers_keep_their_python_type():
    out = _round_trip(FilePlatesOut, {"filename": "a", "plates": [{"plate_number": 1, "estimated_time": 0, "filament_g": 0}]})
    assert [type(out["plates"][0][k]) for k in ("estimated_time", "filament_g")] == [int, int]


def test_folder_tree_keeps_children_as_a_name_keyed_object():
    tree = {"name": "All files", "path": "", "count": 1, "others": 0,
            "children": {"A": {"name": "A", "path": "/A", "count": 1, "others": 2, "children": {}}}}
    assert _round_trip(FolderNodeOut, tree) == tree


def test_unknown_eligibility_lists_no_models():
    body = {"known": False, "models": []}
    assert _round_trip(FileEligibilityOut, body) == body


def test_sliced_version_with_nothing_known_round_trips():
    v = {"id": 1, "file_id": 2, "name": "n", "kind": "gcode", "plate_number": 1, "machine_preset": "m", "process_preset": "p",
         "filament_presets": [], "filament_type": "any", "filament_color": "any", "bed_type": None, "overrides": {},
         "estimated_seconds": None, "filament_grams": None, "created_at": "t", "provider_plugin_id": None, "source_changed": False,
         "stale": None, "stale_reasons": [], "model_uuids": [], "printable_now": False}
    assert _round_trip(SlicedVersionOut, v) == v


def test_model_filament_without_a_type_and_the_small_bodies_round_trip():
    f = {"index": 1, "color": "#fff", "type": ""}
    assert _round_trip(ModelFilamentOut, f) == f
    tag = {"id": 1, "name": "n", "color": "c", "category": "", "usage_count": 0}
    assert _round_trip(TagWithUsageOut, tag) == tag
    for model, body in ((FileDeletedOut, {"deleted": 1, "deleted_versions": []}),
                        (RescanOut, {"added": 0, "moved": 0, "removed": 0, "missing": 0})):
        assert _round_trip(model, body) == body


async def test_a_file_that_never_got_a_thumbnail_or_plates_is_served(client, session_factory):
    from app.models import UploadedFile
    async with session_factory() as s:
        s.add(UploadedFile(original_filename="x.stl", relative_path="x.stl", folder="/", size_bytes=1, plates=[],
                           uploaded_at="2026-01-01T00:00:00+00:00", missing=True))
        await s.commit()
    listed = (await client.get("/api/v1/files")).json()
    assert listed[0]["thumbnail_url"] is None and listed[0]["eligibility"] is None and listed[0]["sliced_version"] is None
    fid = listed[0]["id"]
    assert (await client.get(f"/api/v1/files/{fid}/plates")).json() == {"filename": "x.stl", "plates": []}
