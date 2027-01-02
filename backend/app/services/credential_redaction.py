"""What leaves Themis without a printer's credentials: its `connection_config` in a backup (fleet and full) and in an API answer.

Which fields are secret comes from the printer client's own `connection_fields()` (`field_type == "password"`), so a new
vendor plugin is covered as long as it marks its secret fields. A printer whose plugin can't be found (removed, or an
unknown type) fails closed: every value but a few plainly non-secret address fields is blanked."""
from __future__ import annotations

from typing import Any

from .printer_client_factory import client_class

# Kept for a printer whose plugin is unknown: where the printer is, never how to get in.
_PLAIN_KEYS = frozenset({"ip_address", "host", "hostname", "port", "serial_number", "serial"})


def redact_connection_config(cfg: dict[str, Any], *keys: str | None) -> dict[str, Any]:
    """`cfg` with every credential blanked (""). `keys` are tried in order to find the printer's client (plugin id first,
    then the legacy `printer_type`)."""
    secrets = _credentials_in(cfg, *keys)
    return {k: ("" if k in secrets else v) for k, v in cfg.items()}


def _credentials_in(cfg: dict[str, Any], *keys: str | None) -> set[str]:
    for key in keys:
        cls = client_class(key)
        if cls is not None:
            return {f.name for f in cls.connection_fields() if f.field_type == "password"} & cfg.keys()
    return cfg.keys() - _PLAIN_KEYS


def public_view(cfg: dict[str, Any], *keys: str | None) -> tuple[dict[str, Any], list[str]]:
    """(`cfg` without its credentials, the names of the ones that are saved) for an API answer. They are left out, not blanked:
    a client that sends back what it read then omits them, which keeps them (`keep_saved`), instead of clearing them."""
    secrets = _credentials_in(cfg, *keys)
    return {k: v for k, v in cfg.items() if k not in secrets}, sorted(k for k in secrets if cfg[k] not in (None, ""))


def keep_saved(stored: dict[str, Any], edited: dict[str, Any], *keys: str | None) -> dict[str, Any]:
    """An edited config with the saved credentials it does not mention. One sent as "" stays "": that clears it."""
    return {**{k: stored[k] for k in _credentials_in(stored, *keys)}, **edited}
