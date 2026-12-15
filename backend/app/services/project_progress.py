"""Item-based project progress (BIZ-423 §2): how many of the project's items are done, counting every copy.

An item with quantity 5 counts as 5. An item counts as done only once a finished print recorded it (`quantity_completed`); copies still
printing don't count. Failed and held copies are reported next to it so a stalled project reads as stalled."""
from __future__ import annotations

from typing import Any, Iterable


def item_progress(items: Iterable[Any]) -> dict:
    """`items`: `ProjectItem` rows, or their dicts, with `quantity`, `quantity_completed`, `quantity_failed`, `quantity_held`."""
    total = complete = failed = held = 0
    for it in items:
        def get(key: str, it: Any = it) -> int:
            return max(int((it.get(key) if isinstance(it, dict) else getattr(it, key, 0)) or 0), 0)
        qty = get("quantity")
        total += qty
        complete += min(get("quantity_completed"), qty)   # extra completions never push past 100 %
        failed += get("quantity_failed")
        held += get("quantity_held")
    return {
        "items_total": total,
        "items_complete": complete,
        "items_failed": failed,
        "items_held": held,
        # Whole percent, rounded down so 99.6 % never reads as done; None when the project has no items yet.
        "items_percent": (complete * 100) // total if total else None,
    }
