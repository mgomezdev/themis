"""Closed sets of stored string values, as `StrEnum`s.

A member *is* its stored string (`JobStatus.QUEUED == "queued"`, serialises as `"queued"`), so database values and JSON bodies are
unchanged; the enum only gives the type checker something to hold literal comparisons and assignments to. ORM columns stay plain
`String` columns (annotated with the enum, never SQLAlchemy `Enum`, so no CHECK constraint and no migration): rows read back as `str`.
Never rename or re-value a member without a migration; `tests/test_enums.py` pins every value.
"""
from enum import StrEnum


class JobStatus(StrEnum):
    """`jobs.status`."""
    QUEUED = "queued"
    BLOCKED = "blocked"
    SLICING = "slicing"
    SLICED = "sliced"
    UPLOADING = "uploading"
    PRINTING = "printing"
    PAUSED = "paused"
    COMPLETE = "complete"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EstimateStatus(StrEnum):
    """`jobs.estimate_status` (NULL = no estimate requested)."""
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class PrinterState(StrEnum):
    """The normalized live printer `state` every plugin's `serialize_state` reports (docs/printer-interface.md)."""
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    PAUSE = "PAUSE"
    FINISH = "FINISH"
    FAILED = "FAILED"
    UNKNOWN = "unknown"
