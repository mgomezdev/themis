"""`_queue_packs` may get no project constructor (all packs fixed or reused): the build path must 503, not crash on None."""
import pytest
from fastapi import HTTPException

from app.api.routes.project_generate import _require_ready, _stored_manifest


async def test_require_ready_without_a_constructor_is_a_503() -> None:
    with pytest.raises(HTTPException) as exc:
        await _require_ready(None)
    assert exc.value.status_code == 503
    assert "no provider" in exc.value.detail


def test_stored_manifest_without_a_constructor_is_none_without_touching_the_store() -> None:
    reads: list[str] = []

    class Untouchable:   # `_stored_manifest` swallows exceptions, so record the read rather than raise
        def materialize(self, key: str) -> None:
            reads.append(key)

    assert _stored_manifest(Untouchable(), "k", None) is None  # type: ignore[arg-type]
    assert reads == []
