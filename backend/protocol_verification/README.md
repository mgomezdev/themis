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

# Elegoo Centauri (SDCP websocket, port 3030) — see "Elegoo SDCP contract suite" below
python protocol_verification/run_elegoo.py 192.168.7.40 [--write] [--motion] [--print] [--slow]

# Snapmaker U1 (Moonraker, port 7125) — see "Snapmaker U1 contract suite" below
python protocol_verification/run_u1.py 192.168.7.30 [--api-key KEY] [--write] [--motion] [--print] [--slow]

# Bambu (MQTT; LAN or Bambu's cloud) — see "Bambu MQTT contract suite" below
python protocol_verification/run_bambu.py lan 192.168.7.20 --serial 01P00A... --access-code 12345678 [--write] [--motion] [--print] [--slow]
python protocol_verification/run_bambu.py cloud --serial 01P00A... --login you@example.com [--write] [--motion] [--print --motion --print-file F]
```

Use `-s` to see what each test observed (raw LIST lines, raw SDCP responses) — when a test fails, that output is the
evidence for updating the client **and** the matching virtual printer so the two stay in agreement.

## Safety

* Default is **read-only**: connect, list, read metadata, download a small existing file.
* Anything that writes (upload a sacrificial `themis-verify-<timestamp>.gcode`, then delete it) needs
  `THEMIS_VERIFY_ALLOW_WRITE=1`. These tests only ever delete the file they just created.
* Nothing here starts a print, moves an axis or changes a temperature — **except** the Elegoo and U1 contract suites'
  opt-in `THEMIS_VERIFY_ALLOW_MOTION=1` / `THEMIS_VERIFY_ALLOW_PRINT=1` tiers (below), which need a clear bed.
* Run against an idle printer.

## Adding a protocol

When a feature relies on a vendor protocol we can't exercise in CI:

1. Implement it against the **documented** protocol, citing the doc in the code.
2. Add/extend a virtual printer in `backend/tests/virtual_printers/` and gate/action tests that use it.
3. Add a `test_<vendor>_<feature>.py` here that asserts, against a real device, each assumption the virtual
   printer encodes (response shapes, units, ordering, error behaviour). Read-only first; writes opt-in.

## Known gaps (need a printer *and* a sacrificial print — not automated)

* Bambu HMS severity nibble (`code >> 16`: 1 fatal … 4 info), the module table, the wiki URL pattern (`https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/AAAA_BBBB_CCCC_DDDD` — open one to confirm), and the SDCP `ErrorNumber` table (1–5): only provable by provoking real faults.
* Bambu `start_print` for a `/cache` file (`url`): B-40 covers a root file only.
* Elegoo delete / start on a listed id, and how SDCP marks directories (`type`) — start/delete now covered by the contract suite's print/write tiers.
* Skip objects (BIZ-396): that `EXCLUDE_OBJECT NAME=<name>` on a running print stops that object and the rest continues, and that `excluded_objects` then lists it. Needs a sacrificial multi-object print: skip one object from the Fleet card and watch it.
* Whether Bambu reports `subtask_name` with or without the extension while printing (the delete guard compares stems): B-40 records it (`b40.while_printing`) — read it off a `--print` run and update the guard if needed.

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
| `test_elegoo_contract.py` | the whole SDCP contract behind `ElegooCentauriClient` — see the next section |
| `test_u1_contract.py` | the whole Moonraker contract behind `SnapmakerExtendedClient` — see "Snapmaker U1 contract suite" |
| `test_bambu_contract.py` | the whole MQTT contract behind `BambuMQTTClient`, over the LAN or Bambu's cloud — see "Bambu MQTT contract suite" |
| `test_elegoo_recordings.py` | SDCP Cmd 320/321 `HistoryDetailList` carries the fields the client reads (`TaskId`, `TimeLapseVideoStatus`, `TimeLapseVideoUrl`, `BeginTime`/`EndTime`); task ids pass the client's id check; a ready timelapse downloads as video (Range honoured or not — seeking degrades only); a reported thumbnail is an image |
| `test_moonraker_exclude_object.py` | (BIZ-396) `exclude_object` is reported only with `[exclude_object]` configured; it carries `objects[].name` and `excluded_objects`; names are upper-cased single G-code tokens; the client parses the same names |
| `test_spoolman_weight.py` | `GET /spool/{id}` carries `remaining_weight`/`used_weight` and remaining = initial − used; (write; target derived from the spool, original `used_weight` restored and verified — a failed restore fails loudly with the value to put back) `PATCH {remaining_weight: N}` reads back exactly N with `used_weight = initial − N` (not recomputed later); sending it twice is a no-op; sending both weights is a 400. Backs the deduction model's absolute set (BIZ-202 D6) |

## Elegoo SDCP contract suite

`test_elegoo_contract.py` checks, at the wire level and with its own probe (`sdcp_probe.py`, not the client), every
assumption `ElegooCentauriClient` and `tests/virtual_printers/fake_sdcp.py` make about a Centauri Carbon. CI runs the
same suite, every tier, against the virtual printer over a real WebSocket
(`tests/test_verification_suite_against_virtual_printers.py`), so suite and fake cannot drift apart.

```bash
cd backend
python protocol_verification/run_elegoo.py <printer-ip>                    # read-only
python protocol_verification/run_elegoo.py <printer-ip> --write            # + refusals, light, fan, upload/delete
python protocol_verification/run_elegoo.py <printer-ip> --write --motion --print --slow   # everything
python protocol_verification/run_elegoo.py <printer-ip> --print -k c31     # one check (extra args go to pytest)
# Windows: .venv\Scripts\python protocol_verification\run_elegoo.py <printer-ip> ...
```

Before any write/motion/print run, **disable the printer (or turn its queue off) in any running Themis** — otherwise
Themis may start a job between checks and the suite then homes, stops or deletes on a printer in use.

| Tier | Flag / env | Does | Needs |
|---|---|---|---|
| read-only | — | connect, status, attributes; enables the camera stream (and disables it again only if it was off) | printer on |
| write | `--write` / `THEMIS_VERIFY_ALLOW_WRITE=1` | refused commands, light + fan (restored), uploads and deletes its own `themis-contract-*.gcode` | idle |
| motion | `--motion` / `THEMIS_VERIFY_ALLOW_MOTION=1` | homes, jogs ±, bed to 40 °C then 0, nozzle 50 / chamber 30 then 0 | idle, **bed clear** |
| print | `--print` / `THEMIS_VERIFY_ALLOW_PRINT=1` (+ write) | uploads and starts a dwell-only print (`G4` only: no heat, no moves), pauses, resumes, stops. With `--motion` too: a start with bed levelling (C-32), which heats and probes the bed | idle, **plate clear** |
| slow | `--slow` / `THEMIS_VERIFY_SLOW=1` | 130 s idle link; how long the camera stream lasts | ~5 min |

`--print-file <name>` prints a file already on the printer instead (e.g. if the firmware refuses a file without slicer
metadata — C-30 then fails at the start with the Ack). That is a **real print** (heat, motion, run to completion);
`--print-timeout` (default 900 s) bounds the wait for it.

Restores: light, fans and setpoints are put back after each check. Fans go back to the speed they *reported*, which can
pin a fan that was on automatic control; the setpoint checks skip unless the targets start at 0.

**Output.** Each run writes `backend/protocol_verification/captures/elegoo-<time>.jsonl` (every frame both ways, with
timestamps) and `elegoo-<time>-findings.json` (what each check observed, incl. the observation-only ones). Override the
folder with `THEMIS_VERIFY_CAPTURE_DIR`, turn capture off with `THEMIS_VERIFY_CAPTURE=0`. `captures/` is git-ignored.
A failing check names its assumption (C-xx): fix the client **and** `fake_sdcp.py` together, then re-run.

| ID | Tier | Assumption |
|---|---|---|
| C-01/02 | read | `ws://<ip>:3030/websocket`; Cmd 1 → `sdcp/attributes/<MainboardID>` with `MainboardID`, `FirmwareVersion`, `MachineName` |
| C-03 | read | answer on `sdcp/response/<id>`, `RequestID` echoed (trailing `\x01` ok), `Ack` 0 where the client reads it (`Data.Result`, else `Data.Ack`, else `Data.Data.Ack`; conflicting values are noted), `Cmd` echoed |
| C-04 | read | Cmd 0 → `sdcp/status` frame, `Status` at top level, with every field the client reads (`CurrentStatus` ints, `PrintInfo.*`, temps, 3 fans, `LightStatus`, optional `RgbLight` [r,g,b]) |
| C-05 | read | an idle printer maps to a non-active state |
| C-06 | read | the client, connected alongside, reads the same state/temps/fans/light as the raw frame |
| C-07 | read | a second WebSocket client is served (notes whether answers are broadcast) |
| C-08 | read | Cmd 386 `{Enable:1}` → `VideoUrl` serving `multipart/x-mixed-replace` JPEGs; notes if :3031 listened before |
| C-10 | write | pause / resume / stop on an idle printer → non-zero `Ack` |
| C-11 | write | starting a missing file → `Ack` 2 ("file not found" in `_START_ACK_REASONS`) |
| C-12 | write | deleting a missing file → non-zero `Ack` |
| C-13 | write | an unknown Cmd doesn't drop the link |
| C-14 | write | 1 MiB-chunked upload (`TotalSize`, `Uuid`, `Offset`, `Check`, `S-File-MD5`) → listed at full size → delete acked |
| C-15 | write | a wrong `S-File-MD5` is refused and leaves no file |
| C-16 | write | observation: does an interrupted upload leave a partial file? |
| C-17 | write | Cmd 403 `LightStatus` toggles the light; echoing `RgbLight` keeps the accent |
| C-18 | write | `LightStatus` without `RgbLight` resets the accent to [0,0,0] (why the client always echoes it) |
| C-19 | write | `TargetFanSpeed {BoxFan}` changes only that fan |
| C-20 | motion | Cmd 402 homes `XYZ` and single axes, `Ack` 0 |
| C-21 | motion | Cmd 401 jogs X/Y/Z (`CurrenCoord` checked when reported) |
| C-22 | motion | `TempTargetHotbed` int sets the bed target, status follows |
| C-23 | motion | observation: are nozzle / chamber setpoints accepted (flags stay off until they are)? |
| C-30 | print | the client's start payload is acked; never idle mid-print; `Filename`/`TaskId` set; ends on `PrintInfo.Status` 9; task in Cmd 320 history |
| C-31 | print | start while printing → `Ack` 1 (busy); pause → 6; resume → 13; stop shows a cancelled code (8/14) before standby |
| C-32 | print + motion | with `Calibration_switch 1` the print levels (20); a stop then is acked and applied when levelling ends: cancelled (8/14), never printing |
| C-40 | slow | an idle link stays open > 125 s; notes unsolicited status cadence |
| C-41 | slow | observation: how long the camera stream lasts without another Cmd 386 |

## Snapmaker U1 contract suite

`test_u1_contract.py` checks, at the wire level and with its own probe (`moonraker_probe.py`: JSON-RPC over the WebSocket and
HTTP, not the client's transport), every assumption `SnapmakerExtendedClient` (`app/plugins/_protocols/moonraker/client.py`) and
`tests/virtual_printers/fake_moonraker.py` make about a U1. CI runs the same suite, every tier, against the virtual U1 (WebSocket
over a real socket, HTTP through patched httpx; `tests/test_verification_suite_against_virtual_printers.py`), so suite and fake
cannot drift apart. `run_u1.py` also runs the read-only Moonraker checks above (`test_moonraker_status/files/recordings/
exclude_object.py`); `--contract-only` skips them.

```bash
cd backend
python protocol_verification/run_u1.py <printer-ip>                     # read-only
python protocol_verification/run_u1.py <printer-ip> --api-key KEY       # Moonraker with an API key
python protocol_verification/run_u1.py <printer-ip> --write             # + refused commands, upload/delete
python protocol_verification/run_u1.py <printer-ip> --write --motion --print --slow   # everything
python protocol_verification/run_u1.py <printer-ip> --motion -k u34     # one check (extra args go to pytest)
# Windows: .venv\Scripts\python protocol_verification\run_u1.py <printer-ip> ...
```

Before any write/motion/print run, **disable the printer (or turn its queue off) in any running Themis**, so it cannot start
a job between checks.

| Tier | Flag / env | Does | Needs |
|---|---|---|---|
| read-only | — | JSON-RPC queries, subscription, camera, HTTP reads; one handshake with a wrong key | printer on, Klipper ready |
| write | `--write` / `THEMIS_VERIFY_ALLOW_WRITE=1` | `G90`, an unknown command and an invalid heater, a start of a missing file, uploads and deletes its own `themis-contract-*.gcode` | idle |
| motion | `--motion` / `THEMIS_VERIFY_ALLOW_MOTION=1` | pause/resume/cancel on an idle printer (their macros may park the head), `G28`, jogs X ±10 mm and a refused 10 m jog, bed and nozzles to 40 °C then 0 (skipped unless they start at 0), tool changes T1, T2, T3, T0 | idle, **bed clear** |
| print | `--print` / `THEMIS_VERIFY_ALLOW_PRINT=1` (+ write) | uploads and runs a dwell-only print (`G4 P…` only: no heat, no moves) to completion. With `--motion` too: a 5 min one it pauses, resumes and cancels (U-41; the PAUSE/CANCEL macros may park the head) | idle, **plate clear** |
| slow | `--slow` / `THEMIS_VERIFY_SLOW=1` | 90 s idle link | ~2 min |

Restores: setpoints go back to 0, the tool to T0, the printer to absolute mode, its test files are deleted. Homing (U-30) is
left as is. `--print-timeout` (default 600 s) bounds the wait for the test print.

**Output.** Each run writes `backend/protocol_verification/captures/u1-<time>.jsonl` (every WebSocket message both ways,
timestamped, minus the once-a-second `notify_proc_stat_update`) and `u1-<time>-findings.json` (what each check observed,
including BIZ-434's open questions: fan objects, chamber sensor, tool-change timings). `THEMIS_VERIFY_CAPTURE_DIR` /
`THEMIS_VERIFY_CAPTURE=0` as above. A failing check names its assumption (U-xx): fix the client **and** `fake_moonraker.py`
together, then re-run.

| ID | Tier | Assumption |
|---|---|---|
| U-01 | read | `ws://<ip>:7125/websocket` with `X-Api-Key`; replies are JSON-RPC 2.0 with the request's integer `id` |
| U-02 | read | a wrong key is refused at the handshake with 401/403 (the client's `auth_failed`); skipped when the network is trusted |
| U-03 | read | `server.info`: `klippy_state` "ready", `moonraker_version` |
| U-04 | read | `printer.info`: `state` in startup/ready/shutdown/error, `state_message`, `hostname`, `software_version` |
| U-05 | read | `machine.system_info.product_info` names a Snapmaker U1 (`is_u1`) with serial and firmware |
| U-06 | read | `printer.objects.list` has `extruder`..`extruder3` and `print_task_config`; notes sensors, chamber, fan objects |
| U-07 | read | the subscription returns every object and decodes with the client's models without a dropped field; 4-entry `print_task_config` lists; `gcode_macro t0..t3` |
| U-08 | read | `notify_status_update` = `[diff, eventtime]`, subscribed objects only, changed keys only |
| U-09 | read | `notify_proc_stat_update` about every second (the client's 75 s stale-link timeout relies on traffic) |
| U-10 | read | an unknown method → an error reply with the id and an integer `code`; the link stays up |
| U-11 | read | a second WebSocket session is served alongside |
| U-12 | read | HTTP `/printer/objects/query` agrees with the WebSocket; without the key it is 401/403 |
| U-13 | read | the client's camera URL serves `multipart/x-mixed-replace`, its snapshot URL a JPEG |
| U-14 | read | the client, connected alongside, reads the same identity, trays, temperatures and state, and dropped no field |
| U-20 | write | multipart upload (root gcodes) → listed with its size → client listing/download agree → delete → a second delete fails (code noted) |
| U-21 | motion | pause/resume/cancel on an idle printer leave `print_stats` as it was (replies noted) |
| U-22 | write | a G-code error (an unknown heater) → 400 with Klipper's message; nothing after it runs (the jog's G90 fallback relies on it). An unknown command is not an error in Klipper (`// Unknown command`); its reply is noted |
| U-23 | write | starting a missing file fails and nothing starts |
| U-30 | motion | `G28` → `toolhead.homed_axes` "xyz", `toolhead.position` reported (time noted) |
| U-31 | motion | the client's `G91 / G1 X<d> / G90` moves X by d; a 10 m jog is refused, G90 resent, X unchanged |
| U-32 | motion | `M140 S40` → `heater_bed.target` 40, `M140 S0` → 0 |
| U-33 | motion | `SET_HEATER_TEMPERATURE HEATER=extruderN` sets that tool only, all four when no tool is named |
| U-34 | motion | `T<n>` → `toolhead.extruder` = the n-th extruder (BIZ-434's T2-vs-T3); each change inside the client's 30 s POST timeout |
| U-40 | print | the client's start runs the file: printing (filename set) → complete, durations counted; client follows; no usage reported for a file that extruded nothing |
| U-41 | print + motion | a second start while printing is refused; pause → paused, resume → printing, cancel → cancelled, client follows |
| U-50 | slow | an idle link stays open past the 75 s stale timeout, no traffic gap that long, client never reconnects |

## Bambu MQTT contract suite

`test_bambu_contract.py` checks, at the wire level and with its own probe (`bambu_probe.py`: paho-mqtt with its own connection,
not the client's), every assumption `BambuMQTTClient` (`app/plugins/bambu/client.py`) and `tests/virtual_printers/fake_bambu_mqtt.py`
make about a Bambu printer's MQTT. The commands it sends are the client's own payloads (captured from the client, not copied), and
the client's reading of the printer is checked by feeding it every report the probe received. It runs over either transport:

| Transport | Broker | Credentials | Notes |
|---|---|---|---|
| `lan` | the printer, `<ip>:8883`, self-signed TLS | `bblp` + the access code on the printer's screen | what Themis uses today; LAN runs also run `test_bambu_files.py` (FTPS), `test_bambu_ams.py`, `test_alarms.py` |
| `cloud` | `us.mqtt.bambulab.com:8883` (`cn.` in China), TLS verified | `u_<user id>` + a Bambu account token (`--login` fetches both; nothing is stored) | Themis has no cloud transport yet: this run says whether one would see the same reports. No file transfer, so `--print` needs `--print-file`. Endpoints from community docs (`bambu_cloud.py`), confirmed by B-01/B-10 |

Run the same printer both ways and diff the two `-findings.json` files (`b03.print_keys`, `b03.values`, `b07.sections`, the
echoes): that answers whether cloud MQTT carries the LAN payloads. Old firmware allows LAN control while cloud-bound; on newer
firmware with authorization control, LAN commands may need Developer Mode — a LAN `--write` run shows it (B-20's light does not
follow, while B-01..B-08 pass). B-08 records the firmware versions for that question.

CI runs the same suite, every tier, both transports, against the virtual printer (a minimal MQTT broker on a real socket, the fake
FTPS for uploads, the cloud's device list through patched httpx; `tests/test_verification_suite_against_virtual_printers.py`), so
suite and fake cannot drift apart.

```bash
cd backend
python protocol_verification/run_bambu.py lan <printer-ip> --serial <SN> --access-code <code>                    # read-only
python protocol_verification/run_bambu.py lan <printer-ip> --serial <SN> --access-code <code> --write --motion --print --slow
python protocol_verification/run_bambu.py cloud --serial <SN> --login <email>                                     # read-only
python protocol_verification/run_bambu.py cloud --serial <SN> --token <token> [--uid <uid>] --write
python protocol_verification/run_bambu.py cloud --serial <SN> --login <email> --print --motion --print-file <file-on-printer>
python protocol_verification/run_bambu.py lan ... --print -k b41     # one check (extra args go to pytest)
# Windows: .venv\Scripts\python protocol_verification\run_bambu.py ...
```

Before any write/motion/print run, **disable the printer (or turn its queue off) in any running Themis**, and close Bambu
Studio/Handy if the LAN connection is refused (B-09 records whether a second session is allowed).

| Tier | Flag / env | Does | Needs |
|---|---|---|---|
| read-only | — | connect, `pushall`, `get_version`, one second session; LAN: one connect with a wrong password; cloud: the account's device list | printer on |
| write | `--write` / `THEMIS_VERIFY_ALLOW_WRITE=1` | chamber light toggled and restored, pause/resume/stop on an idle printer, `M400`, an unknown command | idle |
| motion | `--motion` / `THEMIS_VERIFY_ALLOW_MOTION=1` | bed to 40 °C then 0 (skipped unless it starts at 0), part fan full then off; lets the print tier send the client's start payload unchanged (vibration calibration on: axes move) | idle, **bed clear** |
| print | `--print` / `THEMIS_VERIFY_ALLOW_PRINT=1` (+ write) | LAN: uploads a dwell-only `themis-contract-*.gcode.3mf` (`G4` only, meant to neither heat nor move; the firmware may add its own start routine, which the run shows), starts it with the client's payload (bed levelling, flow calibration, timelapse, AMS off; vibration calibration off unless `--motion`), runs it to the end. With `--motion` too: a 5 min one paused, resumed, stopped (pause/stop may park the head). Deletes what it uploaded; a print a failed check leaves running is stopped first. Cloud, or `--print-file`: B-40 only, with a file already on the printer — a **real print**, so it also needs `--motion` | idle, **plate clear** |
| slow | `--slow` / `THEMIS_VERIFY_SLOW=1` | 130 s idle link | ~3 min |

If the firmware refuses the minimal archive (no slicer metadata), B-40 fails at the start with `print_error`/HMS noted: re-run with
`--print-file` naming a sliced file on the printer. `--print-timeout` (default 900 s) bounds the wait.

**Output.** Each run writes `backend/protocol_verification/captures/bambu-<transport>-<time>.jsonl` (every MQTT message both ways,
timestamped; the credentials travel in the MQTT CONNECT, which is not captured, and the device list's access code is redacted) and
`bambu-<transport>-<time>-findings.json`. `THEMIS_VERIFY_CAPTURE_DIR` / `THEMIS_VERIFY_CAPTURE=0` as above. A failing check names
its assumption (B-xx): fix the client **and** `fake_bambu_mqtt.py` together, then re-run.

| ID | Tier | Assumption |
|---|---|---|
| B-01 | read | CONNACK 0 for the transport's credentials; `device/<serial>/report` subscription granted |
| B-02 | read (LAN) | a wrong password is refused (CONNACK 4/5 or closed), never accepted. Not sent to the cloud broker (unknown lockout behaviour) |
| B-03 | read | `pushall` → `print.push_status` with every field the client reads, decoding with `BambuReport` without a dropped field; key set noted for LAN/cloud diffing |
| B-04 | read | `gcode_state` is one the client maps; an idle printer reads idle to the client |
| B-05 | read | AMS unit/tray ids are integers, a loaded tray has `tray_type` and 8-hex RGBA `tray_color`; the client parses one filament per loaded tray |
| B-06 | read | after `pushall` the printer sends deltas (changed keys only; counts and keys noted); the client, fed every report, agrees with a fresh full report (state, temps, progress, fan, HMS, trays slot by slot) |
| B-07 | read | every report is a single-section JSON object; sections, commands and idle cadence noted |
| B-08 | read | `info.get_version` → `module[]` with `name`/`sw_ver` (firmware noted) |
| B-09 | read | observation: a second session alongside — accepted? does the first survive? The first must still get reports |
| B-10 | read (cloud) | the account's bound devices include the serial, online (record noted, access code redacted) |
| B-20 | write | the client's `ledctrl` switches `chamber_light`; `lights_report` follows; restored |
| B-21 | write | the client's pause/resume/stop on an idle printer change nothing, link stays (echoes noted) |
| B-22 | write | the client's `gcode_line` (`M400`) is accepted, link stays (echo noted) |
| B-23 | write | an unknown command does not drop the link |
| B-30 | motion | `gcode_line` `M140 S40` → `bed_target_temper` 40; `M140 S0` → 0 |
| B-31 | motion | `cooling_fan_speed` is a 0–15 gear (the client scales by /15): `M106 P1 S255` → 15, `S0` → 0 |
| B-40 | print | the client's `project_file` start (`url: ftp://<name>`, plate 1) runs; never idle mid-print; client reads printing; ends FINISH. `subtask_name` vs file name noted (known gap above); cloud: whether an `ftp://` start is accepted at all |
| B-41 | print + motion | pause → PAUSE (client: printing), resume → RUNNING, stop → FAILED/IDLE, never FINISH; a second start while printing noted. Dwell archive only (never a real `--print-file`) |
| B-50 | slow | an idle link stays open > 2 keepalive periods; longest report silence noted |

## Not checkable read-only: multi-filament `ams_mapping` (PR #173, BIZ-235)

The Bambu plugin translates the neutral `StartPrintOptions.slot_plan` and `loaded_filaments` into the wire-level `ams_mapping`, sent as a list indexed by **model filament** (entry N-1 = the global tray id for filament N,
`-1` for a project filament the plate does not use). `test_bambu_ams.py` checks the tray ids read-only; whether firmware honours the
list (order, `-1` for unused) can only be seen by starting a multi-colour print, which the contract suite's print tier does not (it starts with AMS off). Verify by hand: queue a 2-colour
plate with the colours in different trays than the 3MF's defaults (and one with filaments 1 and 3 of a 3-filament project), and
confirm each colour prints from the mapped tray. Record the result here.

## Local develop validation

Use [the physical-printer checklist](../../docs/printer-validation.md) after building `develop`. It separates the existing owner-confirmed U1 discovery/connection from the new topology and print operations awaiting hardware verification. Record the build SHA and results; virtual-printer and mock-app checks do not establish real-firmware behavior.
