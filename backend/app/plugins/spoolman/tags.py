"""NFC tag links in Spoolman's `card_uids` spool field, in the format the Snapmaker U1 extended firmware (SpoolLink) reads and
writes: a JSON-encoded string of comma-separated upper-case hex UIDs. A tag linked here is known to the printer and vice versa.
https://snapmakeru1-extended-firmware.pages.dev/design/spoolman"""
from __future__ import annotations

import json
from typing import Any

FIELD = "card_uids"
# Exactly the definition SpoolLink creates when the field is missing.
FIELD_DEFINITION = {"name": "Card UIDs", "field_type": "text", "order": 1, "default_value": '""'}


def decode_uids(raw_extra: object) -> list[str]:
    """The UIDs in an `extra.card_uids` value; one written without the JSON quotes is read too, as SpoolLink does."""
    text = str(raw_extra or "")
    try:
        decoded = json.loads(text)
        text = decoded if isinstance(decoded, str) else text
    except ValueError:
        pass
    return [u.strip().upper() for u in text.split(",") if u.strip()]


def encode_uids(uids: list[str]) -> str:
    return json.dumps(",".join(uids))


def spool_uids(raw_spool: dict[str, Any]) -> list[str]:
    return decode_uids((raw_spool.get("extra") or {}).get(FIELD))
