"""Setting translation for process settings carried from an uploaded 3MF (BIZ-385).

Bambu Studio and OrcaSlicer share most setting keys and values, but not all of them. Before a 3MF's own process changes are
re-applied onto a printer's Orca preset (`overrides.embedded_process_overrides`), each carried key runs through an ordered
list of rules owned by the Laminus plugin (Settings -> Laminus -> Setting translations; shipped defaults in the plugin's
`defaults.toml`, saved rules win):

  * ``rename``: the key becomes ``to_key`` (the value is kept)
  * ``map``:    a value found in ``values`` is replaced by its mapped value; other values pass through
  * ``clamp``:  a number is raised to ``min`` / lowered to ``max`` (a non-number passes through)
  * ``drop``:   the key never reaches the slicer

The first rule naming a key applies, once (a renamed value is not run through a rule for its new key; two renames onto the
same key: the later one wins; a clamp bound applies to the number whether or not it is written as a percentage); rules run on
the carried 3MF settings only (job and printer overrides already use the
curated Orca vocabulary), so translation happens before the job > 3MF > printer merge. Rules apply to every uploaded 3MF,
not only Bambu-made ones: an Orca-made file never holds the Bambu values they match, so they are no-ops there.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Literal

from pydantic import BaseModel, Field, model_validator

Action = Literal["rename", "map", "clamp", "drop"]


class TranslationRule(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    action: Action
    to_key: str | None = Field(default=None, max_length=128)
    values: dict[str, str] | None = None
    min: float | None = None
    max: float | None = None
    note: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _complete(self) -> "TranslationRule":
        self.key = self.key.strip()
        if not self.key:
            raise ValueError("a rule needs a setting key")
        if self.action == "rename" and not (self.to_key or "").strip():
            raise ValueError(f"rename rule for {self.key!r} needs to_key")
        if self.action == "rename" and (self.to_key or "").strip() == self.key:
            raise ValueError(f"rename rule for {self.key!r} renames it to itself")
        if self.action == "map" and not self.values:
            raise ValueError(f"map rule for {self.key!r} needs values")
        if self.action == "map" and any(not str(v).strip() for v in (self.values or {}).values()):
            raise ValueError(f"map rule for {self.key!r} maps a value to nothing (use drop to remove the setting)")
        if self.action == "clamp" and self.min is None and self.max is None:
            raise ValueError(f"clamp rule for {self.key!r} needs min or max")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"clamp rule for {self.key!r}: min is above max")
        if self.to_key is not None:
            self.to_key = self.to_key.strip() or None
        return self


@dataclass(frozen=True)
class Translation:
    """One change a rule made: what the New Job check shows. `to_key`/`to_value` are None for a drop."""
    key: str
    action: str
    from_value: str
    to_key: str | None
    to_value: str | None


def parse_rules(raw: Iterable[Any] | None) -> tuple[TranslationRule, ...]:
    """Validate a stored/shipped rule list; raises ValueError (pydantic) on a bad rule."""
    return tuple(r if isinstance(r, TranslationRule) else TranslationRule.model_validate(r) for r in (raw or ()))


def _text(value: Any) -> str:
    return ", ".join(str(x) for x in value) if isinstance(value, list) else str(value)


def _number_text(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else repr(float(n))


def _clamp_one(value: Any, lo: float | None, hi: float | None) -> Any:
    try:
        n = float(str(value).strip().rstrip("%"))
    except ValueError:
        return value
    clamped = max(n, lo) if lo is not None else n
    clamped = min(clamped, hi) if hi is not None else clamped
    if clamped == n:
        return value
    out = _number_text(clamped) + ("%" if str(value).strip().endswith("%") else "")
    return out if isinstance(value, str) else (int(clamped) if float(clamped).is_integer() and isinstance(value, int) else clamped)


def _apply_value(rule: TranslationRule, value: Any) -> Any:
    """`value` is a string, a number or a single-value list (per-extruder lists are never carried)."""
    if isinstance(value, list):
        return [_apply_value(rule, v) for v in value]
    if rule.action == "map":
        return (rule.values or {}).get(str(value), value)
    if rule.action == "clamp":
        return _clamp_one(value, rule.min, rule.max)
    return value


def translate(settings: dict, rules: Iterable[TranslationRule]) -> tuple[dict, tuple[Translation, ...]]:
    """Apply `rules` to `settings` (carried 3MF process settings). Returns the translated dict, in the original key order, and
    what changed. A renamed key that collides with a key the file also set keeps the file's own value for that key."""
    by_key: dict[str, TranslationRule] = {}
    for r in rules:
        by_key.setdefault(r.key, r)
    out: dict = {}
    notes: list[Translation] = []
    for key, value in settings.items():
        rule = by_key.get(key)
        if rule is None:
            out.setdefault(key, value)
            continue
        if rule.action == "drop":
            notes.append(Translation(key, "drop", _text(value), None, None))
            continue
        if rule.action == "rename":
            target = rule.to_key or key
            if target in settings:                       # the file set the Orca key itself: that value wins
                notes.append(Translation(key, "drop", _text(value), None, None))
                continue
            out[target] = value
            notes.append(Translation(key, "rename", _text(value), target, _text(value)))
            continue
        new = _apply_value(rule, value)
        out[key] = new
        if _text(new) != _text(value):
            notes.append(Translation(key, rule.action, _text(value), key, _text(new)))
    return out, tuple(notes)
