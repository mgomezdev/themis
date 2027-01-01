# Set a Bambu AMS slot's filament from Themis (BIZ-453)

Picking a Spoolman spool for a slot saved it in Themis only. The AMS kept its old type and colour, so the two disagreed and the queue
skipped the slot. Now the pick also sets the slot on the printer.

## Decisions

- **Only a newly bound spool is sent**, and only when the printer's own report differs from it. Clients save the whole slot list, so a typed
  value that is merely old looks the same as an edit; typed values are never sent.
- **The printer stays the authority.** Nothing is stored from the write itself: the topology is re-read and its report is saved.
- **The binding is saved either way.** A failed write comes back per slot (`slot_writes`) and can be sent again from the slot editor, also for a
  slot the printer has no filament for yet.
- **Confirmed, not just sent.** The plugin waits for the reply with its own `sequence_id`; no reply is an error.
- **Generic material codes only.** A brand's code would claim a product Themis can't verify. Carbon and glass filled materials without a
  generic profile are refused, never downgraded to the plain one.
- **Refused while printing or busy**, offline, for an empty slot, and for a spool whose RFID tag the AMS reads. Core holds the
  printer's start lock, also when the request is cancelled, so a slot can't change under a print being started.
- **PLA+ is PLA to an AMS.** The plugin lists the variants the printer can name (`named_subtypes`: CF, GF, silk, ...); a bound spool of any
  other variant doesn't conflict with a plain report. A CF spool on a plain slot still does.
- **Temperatures**: the generic range, widened to hold the spool's own Spoolman temperature. Multi-colour spools show their first colour.
- **Neutral contract**: capability `slot_filament_write`, `set_slot_filament(position_id, SlotFilament)`. Core and frontend name no vendor.

## Known limits

- Firmware with authorization control (P1: 01.08.02.00 and later) refuses the command unless the printer is in LAN-only Developer Mode.
- `ams_filament_setting` is not a documented API.

## Verification

- Unit, API and component tests against a virtual P1S on a real socket (`tests/virtual_printers/fake_bambu_mqtt.py`).
- `backend/protocol_verification/test_bambu_ams.py` with `THEMIS_VERIFY_ALLOW_WRITE=1` changes one slot on a real printer and puts it back. Passed on a P1S with
  firmware 01.07.00.00 on 2027-01-01.
