"""Building blocks shared by the response models."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, JsonValue

# A JSON number as stored/computed: an `int` stays `1`, a `float` stays `1.0`. A plain `float` field would re-render `1` as `1.0`
# (and a plain `int` field would truncate `1.5`), changing the body, so numbers whose Python type varies use this.
Number = int | float

# A JSON object whose keys are not fixed by Themis (a plugin's connection config, a stored settings blob): passed through untouched.
JsonObject = dict[str, JsonValue]


class ApiModel(BaseModel):
    """Base for response models. No `extra="forbid"`: that is a request-side check; for a response the guard is the parity
    recording (`scripts/response_parity.py`), which fails when a key the route returned today is not declared."""
    model_config = ConfigDict(from_attributes=True)


class OpenModel(ApiModel):
    """A response whose producer (a printer plugin) may add keys of its own: declared keys are typed, the rest pass through."""
    model_config = ConfigDict(from_attributes=True, extra="allow")


class DeletedOut(ApiModel):
    """`{"deleted": <id>}`: what a DELETE route that returns a body answers."""
    deleted: int
