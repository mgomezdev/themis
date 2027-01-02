"""Values of a printer's connection settings, as the plugins read them."""
from __future__ import annotations


def as_bool(v: object) -> bool:
    """A stored setting as a bool: the printer form saves every value as a string."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")
