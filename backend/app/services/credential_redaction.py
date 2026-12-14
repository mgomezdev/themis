"""What a backup leaves out of a printer's `connection_config`: its credentials, never in plain text (fleet and full backup).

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
    for key in keys:
        cls = client_class(key)
        if cls is not None:
            secrets = {f.name for f in cls.connection_fields() if f.field_type == "password"}
            return {k: ("" if k in secrets else v) for k, v in cfg.items()}
    return {k: (v if k in _PLAIN_KEYS else "") for k, v in cfg.items()}
