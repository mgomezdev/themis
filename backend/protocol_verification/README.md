# Real-protocol verification (manual)

Themis talks to printers over vendor protocols we implement **from the documentation** (Bambu FTPS, Moonraker,
Elegoo SDCP). The normal test suite (`backend/tests`) proves our code against *virtual printers*
(`tests/virtual_printers/`) that encode what the docs say. This suite checks the other half: **does a real printer
actually behave the way the docs — and therefore our virtual printers — say it does?**

It is **not** part of the quality gates: it is outside `testpaths`, CI never runs it, and every test skips unless
you point it at a printer.

```bash
cd backend
# Bambu (LAN mode, access code from the printer's screen)
THEMIS_VERIFY_BAMBU_HOST=192.168.7.20 THEMIS_VERIFY_BAMBU_ACCESS_CODE=12345678 \
    pytest protocol_verification -m real_protocol -v -s

# Moonraker / Snapmaker U1 (host:port, optional API key)
THEMIS_VERIFY_MOONRAKER_URL=http://192.168.7.30:7125 [THEMIS_VERIFY_MOONRAKER_API_KEY=...] \
    pytest protocol_verification -m real_protocol -v -s

# Discovery: a range containing the printers above (also needs the per-vendor host vars)
THEMIS_VERIFY_DISCOVERY_RANGE=192.168.7.0/24 THEMIS_VERIFY_BAMBU_HOST=... pytest protocol_verification/test_discovery.py -v -s

# Spoolman absolute weight (the TEST spool's weight is overwritten, then restored; needs ALLOW_WRITE for the writes)
THEMIS_VERIFY_SPOOLMAN_URL=http://spoolman:7912 THEMIS_VERIFY_SPOOLMAN_SPOOL_ID=7 [THEMIS_VERIFY_SPOOLMAN_API_KEY=...] \
    [THEMIS_VERIFY_ALLOW_WRITE=1] pytest protocol_verification/test_spoolman_weight.py -m real_protocol -v -s

# Elegoo Centauri (SDCP websocket, port 3030)
THEMIS_VERIFY_ELEGOO_HOST=192.168.7.40 pytest protocol_verification -m real_protocol -v -s
```

Use `-s` to see what each test observed (raw LIST lines, raw SDCP responses) — when a test fails, that output is the
evidence for updating the client **and** the matching virtual printer so the two stay in agreement.

## Safety

* Default is **read-only**: connect, list, read metadata, download a small existing file.
* Anything that writes (upload a sacrificial `themis-verify-<timestamp>.gcode`, then delete it) needs
  `THEMIS_VERIFY_ALLOW_WRITE=1`. These tests only ever delete the file they just created.
* Nothing here starts a print, moves an axis or changes a temperature.
* Run against an idle printer.

## Adding a protocol

When a feature relies on a vendor protocol we can't exercise in CI:

1. Implement it against the **documented** protocol, citing the doc in the code.
2. Add/extend a virtual printer in `backend/tests/virtual_printers/` and gate/action tests that use it.
3. Add a `test_<vendor>_<feature>.py` here that asserts, against a real device, each assumption the virtual
   printer encodes (response shapes, units, ordering, error behaviour). Read-only first; writes opt-in.

## Known gaps (need a printer *and* a sacrificial print — not automated)

* Bambu HMS severity nibble (`code >> 16`: 1 fatal … 4 info), the module table, the wiki URL pattern (`https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/AAAA_BBBB_CCCC_DDDD` — open one to confirm), and the SDCP `ErrorNumber` table (1–5): only provable by provoking real faults.
* Bambu `start_print` payload for a stored file (`param`, `url` for root vs `/cache` files).
* Elegoo delete / start on a listed id, and how SDCP marks directories (`type`).
* Skip objects (BIZ-396): that `EXCLUDE_OBJECT NAME=<name>` on a running print stops that object and the rest continues, and that `excluded_objects` then lists it. Needs a sacrificial multi-object print: skip one object from the Fleet card and watch it.
* Whether Bambu reports `subtask_name` with or without the extension while printing (the delete guard compares stems).

## What is verified today

| Suite | Assumptions checked |
|---|---|
| `test_bambu_files.py` | implicit FTPS on :990 with `bblp` + access code and `PROT P`; `LIST` lines parse as `ls -l`; listed sizes equal `SIZE`; `/cache` presence; download = listed size and is a zip; (write) STOR → listed → DELE round trip |
| `test_moonraker_files.py` | `/server/info` reachable; `/server/files/directory?extended=true` shape (`dirs[].dirname`, `files[].filename/size/modified`, metadata keys & units); client listing agrees with the raw API; download = listed size; (write) upload → listed → delete |
| `test_moonraker_status.py` | live configured tools/nozzle sizes and filament positions satisfy `m >= n`, repeated reads preserve the same session/position IDs; `display_status.progress` is a 0..1 fraction; `print_stats`/`heater_bed`/`extruder`/`toolhead`/`webhooks` carry the keys the client reads; `camera_mjpeg_url` answers `multipart/x-mixed-replace` (the U1's `/webcam/stream` is a 404, `/webcam/stream.mjpg` is the stream); BIZ-435..439: `print_stats.filament_used`/`total_duration`, `gcode_move.speed_factor` + `toolhead.homed_axes`, the `is_u1` fingerprint + `printer.info` identity, a `gcode_macro t<n>` per extruder, filament sensor `filament_detected`/`enabled` bools, webcam `stream_url`/`snapshot_url`, gcodes `disk_usage` |
| `test_discovery.py` | Bambu: MQTT 8883 + FTPS 990 open; unicast SSDP `M-SEARCH` on UDP 1990 answers with `USN`/`DevModel.bambu.com`/`DevName.bambu.com`; multicast NOTIFY parses. Elegoo: unicast `M99999` on UDP 3000 → SDCP JSON (`MainboardID`, `MachineName`, `Name`, `MainboardIP`). Moonraker: `/server/info` signature (200, or 401/403 when a key is required). Whole sweep of `THEMIS_VERIFY_DISCOVERY_RANGE` finds every configured printer |
| `test_bambu_ams.py` | Bambu AMS RFID (`app/plugins/bambu/rfid.py`): a tagged spool reports a non-zero `tray_uuid`/`tag_uid` and a material code (`tray_info_idx`); prints each tray's decoded manufacturer so the `TAG_VENDORS` table can be checked against real spools (set `THEMIS_VERIFY_BAMBU_SERIAL` too; read-only) |
| `test_alarms.py` | Bambu `print.hms` = list of `{attr:int, code:int}` and carries the full current list; entries decode to known modules + severities (set `THEMIS_VERIFY_BAMBU_SERIAL` too). Elegoo `Status.PrintInfo.ErrorNumber` is an int. Moonraker `webhooks.state/state_message` and `print_stats.state/message` exist and the client's alarms match them. Observational on a healthy printer — trigger a harmless fault to exercise decoding |
| `test_elegoo_files.py` | SDCP `GET_FILE_LIST` response shape for `/local/` (entry keys, how directories are marked, name format); client listing agrees; ids round-trip into `start_print`'s `/local/` prefix rule |
| `test_moonraker_recordings.py` | `/server/files/list?root=timelapse` entry shape (`path/size/modified`; 400/404 when moonraker-timelapse is absent); videos have a same-stem `.jpg` preview; a recording streams and honours `Range` with 206 + `Content-Range` |
| `test_elegoo_protocol.py` | SDCP envelope: responses matched to requests with `Ack` 0; status frame shape (`CurrentStatus` list, `PrintInfo.Status` int, `LightStatus.SecondLight`/`RgbLight`); Cmd 386 answers with a `VideoUrl`; (write) pausing an idle printer is refused with a non-zero ack. Error topic, deferred stop, start refusal codes and the `RgbLight` reset are pending BIZ-425 |
| `test_elegoo_recordings.py` | SDCP Cmd 320/321 `HistoryDetailList` carries the fields the client reads (`TaskId`, `TimeLapseVideoStatus`, `TimeLapseVideoUrl`, `BeginTime`/`EndTime`); task ids pass the client's id check; a ready timelapse downloads as video (Range honoured or not — seeking degrades only); a reported thumbnail is an image |
| `test_moonraker_exclude_object.py` | (BIZ-396) `exclude_object` is reported only with `[exclude_object]` configured; it carries `objects[].name` and `excluded_objects`; names are upper-cased single G-code tokens; the client parses the same names |
| `test_spoolman_weight.py` | `GET /spool/{id}` carries `remaining_weight`/`used_weight` and remaining = initial − used; (write; target derived from the spool, original `used_weight` restored and verified — a failed restore fails loudly with the value to put back) `PATCH {remaining_weight: N}` reads back exactly N with `used_weight = initial − N` (not recomputed later); sending it twice is a no-op; sending both weights is a 400. Backs the deduction model's absolute set (BIZ-202 D6) |

## Not checkable read-only: multi-filament `ams_mapping` (PR #173, BIZ-235)

The Bambu plugin translates the neutral `StartPrintOptions.slot_plan` and `loaded_filaments` into the wire-level `ams_mapping`, sent as a list indexed by **model filament** (entry N-1 = the global tray id for filament N,
`-1` for a project filament the plate does not use). `test_bambu_ams.py` checks the tray ids read-only; whether firmware honours the
list (order, `-1` for unused) can only be seen by starting a print, which this suite never does. Verify by hand: queue a 2-colour
plate with the colours in different trays than the 3MF's defaults (and one with filaments 1 and 3 of a 3-filament project), and
confirm each colour prints from the mapped tray. Record the result here.

## Local develop validation

Use [the physical-printer checklist](../../docs/printer-validation.md) after building `develop`. It separates the existing owner-confirmed U1 discovery/connection from the new topology and print operations awaiting hardware verification. Record the build SHA and results; virtual-printer and mock-app checks do not establish real-firmware behavior.
