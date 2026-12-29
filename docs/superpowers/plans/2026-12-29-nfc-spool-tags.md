# Pick a spool by NFC tag (BIZ-448)

Builds on the QR work in BIZ-447 (PR #386): every place with a QR button also gets an NFC button.

## Decisions

- **The tag's serial number (UID) identifies the spool**, as in the Snapmaker U1 extended firmware. Nothing is read from or written to
  the tag's memory. Putting a `spool_id` on the tag (OpenSpool) was considered and dropped.
- **Stored in Spoolman's `card_uids` spool custom field**, in the firmware's exact format
  ([docs](https://snapmakeru1-extended-firmware.pages.dev/design/spoolman)): a JSON string of comma-separated upper-case hex UIDs.
  Same definition too (name, type, order, default), so whichever side creates the field, the other accepts it. Spoolman's own
  experimental tags are not used.
- **A tag belongs to one spool; a spool has any number of tags.** Linking removes the tag from the old spool first (also an archived one), then adds it, so a
  failure half way leaves the tag unlinked, never on two spools.
- **Neutral capability `TAG_LINKS`** (`find_spool_by_tag`, `link_tag`); core and frontend know no vendor.
- **Web NFC**: Chrome on Android over https only. Elsewhere the button is not rendered and QR stays the way in.

## Known limits

- Chrome reports only a read error, without the serial number, for tags that are not NDEF-readable (Bambu Lab's and Snapmaker's own
  Mifare Classic tags). The dialog says so. Generic NTAG tags work.

## Verification

- Unit/API/component tests, contract suite, a mocked-API Playwright spec with a fake `NDEFReader`.
- `backend/protocol_verification/test_spoolman_tags.py` against a real Spoolman 0.27.1.
- Still manual: a physical phone and tag, and the printer recognising a tag linked in Themis.
