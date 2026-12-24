# Elegoo Centauri Carbon client — implementation reference

Source: `backend/app/plugins/elegoo_centauri/client.py`
Virtual printer: `backend/tests/virtual_printers/fake_sdcp.py`
Tests: `backend/tests/services/test_elegoo_virtual_printer.py` (behaviour, via the virtual printer),
`backend/tests/services/test_elegoo_centauri.py` (state mapping, capabilities, serializer, discovery, recordings)
Hardware checks: `backend/protocol_verification/test_elegoo_*.py`; the contract suite (`test_elegoo_contract.py`, assumptions
C-01…C-41) runs on your network with `python protocol_verification/run_elegoo.py <ip> [--write --motion --print --slow]`

Everything below is what the code does. Where it rests on the SDCP V3 spec rather than a capture from a real
Centauri, it says **unconfirmed**. BIZ-425 covers the hardware capture that settles those points: run the contract suite
with `--keep-capture` and attach its `captures/` files.

---

## Protocol

SDCP V3 over WebSocket at `ws://<ip>:3030/websocket`. The port is a per-printer connection field (default 3030).
File upload uses HTTP on the same port. The camera serves MJPEG on 3031.

### Outgoing (client → printer)

```json
{"Id": "",
 "Data": {"Cmd": 128, "Data": {...}, "RequestID": "<uuid hex>", "MainboardID": "<id>", "TimeStamp": 1716220800, "From": 1}}
```

`MainboardID` is learned from the attributes push. An empty value is accepted before it is known.

### Incoming (printer → client)

| Topic | Handling |
|---|---|
| `sdcp/status/<id>` | `_parse_status_msg`: temps, fans, light, print info. Builds the new `ElegooState` |
| `sdcp/attributes/<id>` | `_parse_attr_msg`: firmware, machine name, mainboard id. Read from `Attributes` or nested under `Data.Data` |
| `sdcp/response/<id>` | `_parse_response_msg`: matches `RequestID` to a waiter |
| `sdcp/error/<id>` | Also `_parse_response_msg(error=True)`. A waiter for that request gets a failure, so the command raises instead of timing out |

**Response quirks** (hardware-verified):
- The response `RequestID` can carry a trailing `\x01`; it is stripped.
- The ack code sits at `Data.Data.Ack` for print control. The parser also reads `Data.Result`/`Data.Ack`.
- A non-integer ack counts as a failure. An error frame with ack 0 becomes -1.

### Commands

| Cmd | Name | Payload | Used by |
|---|---|---|---|
| 0 | GET_STATUS | `{}` | keepalive, `request_status_update` |
| 1 | GET_ATTR | `{}` | on open |
| 128 | START_PRINT | `{Filename: "/local/<id>", StartLayer: 0, Calibration_switch, PrintPlatformType, Tlp_Switch}` | `start_print` |
| 129 / 130 / 131 | pause / stop / resume | `{}` | `pause_print` / `stop_print` / `resume_print` |
| 258 | GET_FILE_LIST | `{Url: "/local/<dir>/"}` | `list_files` |
| 259 | DELETE_FILE | `{FileList: ["/local/<id>"], FolderList: []}` | `delete_file`, partial-upload cleanup |
| 320 / 321 | history ids / details | `{}` / `{Id: [...]}` (batches of 20) | recordings |
| 386 | video stream | `{Enable: 1\|0}` | camera |
| 401 | jog | `{Axis: "X"\|"Y"\|"Z", Step: <mm>}` | `jog`, `jog_z` |
| 402 | home | `{Axis: "XYZ"\|"X"\|"Y"\|"Z"}` | `home`, `home_axes` |
| 403 | status edit | see below | light, fans, bed |

Cmd 403 payloads:

| Purpose | Payload |
|---|---|
| Chamber light | `{LightStatus: {SecondLight: bool, RgbLight: [r,g,b]}}`. `RgbLight` echoes the accent the printer reported this session (waits up to 2 s for a status frame). The SDCP docs say `SecondLight` alone resets the accent (unconfirmed, BIZ-425); a printer that never reports one gets `SecondLight` alone, as there is no colour to preserve |
| Fans | `{TargetFanSpeed: {...}}` with only the fans that change, or all three if none does |
| Bed | `{TempTargetHotbed: <int>}` (0 = off) |

Nozzle and chamber setpoints (`TempTargetNozzle`, `TempTargetBox`) are not implemented. Their flags stay off (BIZ-425).

---

## Command results

`_command(cmd, data)` is the single path for every control command:

| Outcome | Result |
|---|---|
| not connected, the send failed, or the link dropped while waiting | `False`. Routes answer 503 first when the printer is not connected, so 502 "Printer rejected the command" only in a race |
| ack 0 | `True` |
| non-zero ack, or an `sdcp/error` frame | raises `CommandRejected("The printer refused the <name> command (<reason>)")` |
| no answer within 10 s | raises `CommandRejected("The printer did not answer the <name> command within 10 s")` |

`CommandRejected` (in `abstract_printer_client.py`) is part of the contract:
- Its global FastAPI handler answers 502 with the message as `detail`.
- The queue already records an exception from `start_print` as the job's start-failure reason.

Start-print reasons (`_START_ACK_REASONS`) map codes 1–7 per the SDCP spec, such as "the printer is busy" and
"the file was not found". They are **unconfirmed**. Other codes show as `code N`.

Routes that wrap the result in `_ok_or_502`: pause, resume, stop, light, Z jog, fans, bed, delete. Direct start has its own 502 path.
An invalid file id (`ValueError` from the plugin) is 422 on direct start and delete; on direct start the plate gate is
released, since nothing reached the printer.
A refused stop leaves the job untouched. The stop route checks the result before reconciling.

**Stop during calibration:** while `print_state == "leveling"` the firmware acks Cmd 130 and acts on it once
bed-flatness calibration ends. The client treats that as an accepted stop and logs it. Core cancels the job right away.

---

## State

### `derive_print_state(codes, pi_status, prev)`

`codes` is `Status.CurrentStatus`, `pi_status` is `Status.PrintInfo.Status`, and `prev` is the previous state
(`None` on the first frame of a session).

| `PrintInfo.Status` | `print_state` | Normalized (`ElegooState.state`) |
|---|---|---|
| 0 | standby | IDLE |
| 1 | warming_up | RUNNING |
| 5 / 6 | pausing / paused | RUNNING / PAUSE |
| 8, 14 | cancelled | FAILED |
| 9 | complete | FINISH |
| 13 | printing | RUNNING |
| 20 | leveling | RUNNING |

Rules, in order:
1. A known `PrintInfo.Status` wins. A real finish frame is `CurrentStatus [0]` + `Status 9`.
2. `CurrentStatus` 8 means complete only when `Status` is unusable (older docs; **unconfirmed**).
3. Standby with `CurrentStatus [1]` is a print starting and reads as `printing`.
   An unknown `Status` while a print is under way reads as `printing`. "Under way" means `CurrentStatus [1]` or a
   previous active state. Reading it as idle would let the queue dispatch onto a busy printer.
4. **Cancel latch.** After `cancelled`, a later `standby` stays `cancelled` until the next print starts or the session
   reconnects (also released by `CurrentStatus [1]`). An idle printer after a cancel therefore shows as failed
   (Fleet: error) until the next print, as Moonraker does. The printer drops back to standby within seconds. Without the latch, core's reconcile
   (`_reconcile_printing_jobs`) could not tell a cancel from a completion. This latched FAILED state is how a
   cancel or failure reaches core: the contract has no failure event.

### Fields

| SDCP | `ElegooState` |
|---|---|
| `TempOfNozzle`/`TempTargetNozzle`/`TempOfHotbed`/`TempTargetHotbed`/`TempOfBox`/`TempTargetBox` | `temperatures.{nozzle,nozzle_target,bed,bed_target,chamber,chamber_target}` (1 dp, missing keys omitted) |
| `CurrentFanSpeed.{ModelFan,AuxiliaryFan,BoxFan}` | `fan_model`, `fan_aux`, `fan_box` |
| `LightStatus.SecondLight` / `RgbLight` | `chamber_light` / `rgb_light` (kept when absent; `rgb_reported`) |
| `PrintInfo.{Filename,TaskId,Progress,CurrentLayer,TotalLayer,CurrentTicks,TotalTicks,PrintSpeedPct}` | `filename`, `task_id`, `progress`, `layer_num`, `total_layers`, ticks, `print_speed_pct` |
| `CurrentStatus`, `PrintInfo.ErrorNumber` | `current_status`, `error_number` |

Malformed field values are ignored, never raised. Attributes (`firmware_version`, `machine_name`, `mainboard_id`)
carry over between status frames.

`serialize_elegoo` gives the normalized printer dict. It adds these vendor keys, which the open state models pass
through: `chamber_light`, `firmware_version`, `machine_name`, `task_id` and `error_number`. `remaining_time` is
derived from ticks.

### Events

- `on_state_change`: fires when a status frame changes `ElegooState` (any field, not only the normalized state), and once on disconnect.
- `on_print_complete`: fires once, on a transition into `complete` from another state seen this session. A frame
  that already says complete on connect does not fire it.

Callbacks are dispatched to the event loop given to `connect()` with `run_coroutine_threadsafe`. Without a running
loop they are skipped.

---

## Connection health

`connect(loop)` is idempotent: while its threads are alive it only updates the loop. Otherwise it starts two daemon threads.

- **`_run_ws`**: `WebSocketApp.run_forever()` in a loop. After each session ends it marks the printer disconnected,
  releases pending waiters, then waits `reconnect_delay(attempt)` before trying again. The delay starts at 1 s,
  doubles to a 60 s cap and has ±25 % jitter. `attempt` resets to 0 after a session that received messages.
- **`_run_sdcp_keepalive`**: wakes every 5 s and runs `check_staleness()`. Every 50 s it sends GET_STATUS.

`check_staleness(now)`: if no message arrived for `STALE_TIMEOUT` (125 s), it marks the printer disconnected
(publishing the state change) and force-closes the socket. The reconnect loop then takes over.

`_close_ws` also shuts down the raw socket. `WebSocketApp.close()` from another thread does not always unblock
`run_forever`.

`disconnect()` closes politely, publishes the disconnect once, releases waiters and joins both threads (2 s each).

Core's liveness (dead/offline) handles a printer that stays away. No forced-offline event is needed.

---

## Files

`PrinterFile.id` is a path **relative to `/local/`** (for example `sub/cube.gcode`), so the shared
`_validate_file_id` applies. `_local_path` maps an id back to `/local/<id>`. It also accepts a legacy id that
already starts with `/local/`, and rejects empty ids and ids ending in `/`.

- **List** (Cmd 258) covers one directory.
  - Entries come back as `name`, `type` (0 = folder, **unconfirmed** on a Centauri), `FileSize`, `CreateTime`
    (epoch s) and `EstFilamentLength`.
  - The printer renders names as `/local//x`. `_relative_id` normalizes them.
  - Output: `is_dir` from `type == 0`, `metadata = {"filament_mm": EstFilamentLength}`.
- **Delete** (Cmd 259): `delete_file(id)` returns False for an invalid id and goes through `_command` otherwise.
- **Upload**:
  - Chunked multipart POST to `http://<ip>:<port>/uploadFile/upload`, in 1 MiB chunks sharing one `Uuid`.
  - Each chunk carries `TotalSize`, `Offset`, `Check: 1` and the whole file's `S-File-MD5`.
  - Success is `{"success": true}` or `code "000000"`.
  - On a failure after the printer accepted at least one chunk, the partial file is deleted (best effort).
- **Download**: not supported. There is no documented read command (BIZ-425).
- **Direct start** (`POST /printers/{id}/files/print`) uses the same gate as upload-and-print. A ValueError from the
  id gives 422 and a refusal gives 502.

`start_print` sends the per-printer `connection_fields`:

| Field | Default | Sent as |
|---|---|---|
| `bed_type` | 4 | `PrintPlatformType` |
| `bed_leveling` | true | `Calibration_switch` |
| `timelapse` | false | `Tlp_Switch` |

`StartPrintOptions` is not read: it carries nothing SDCP takes (one plate, one tool, no AMS mapping).

---

## Camera

`start_video_stream()` (contract method, default `None`) sends Cmd 386 `Enable: 1` and waits up to 5 s for the
`VideoUrl` response. If none comes, it probes TCP 3031:
- If the port refuses, it raises `CameraUnavailable`. The camera route answers 503 with the reason.
- Otherwise it falls back to `http://<ip>:3031/video`.

`video_stream_keepalive = True`, so the stream route calls `ping_video_stream()` (Cmd 386 `Enable: 1`) to reset
the printer's 60 s inactivity timer. It calls `stop_video_stream()` (Cmd 386 `Enable: 0`) when the viewer leaves.

---

## Capabilities

Pinned by `test_capability_snapshot`:

| On | Off |
|---|---|
| `camera`, `pause_resume`, `chamber_light`, `bed_levelling`, `timelapse`, `file_upload`, `fan_control`, `temp_control` (bed), `direct_upload`, `file_browser`, `file_delete`, `recordings` | `gcode`, `axis_jog`, `home_axes`, `nozzle_temp`, `chamber_temp`, `file_download`, `file_models`, `file_history`, `recording_delete`, `skip_objects`, `flow_calibration`, `file_timelapse`, `multi_nozzle` |

`jog()` and `home_axes()` implement the documented Cmd 401/402 forms, but nothing routes to them until their flags
are confirmed on hardware. `jog_z(force)` ignores `force`, which has no SDCP counterpart.

`get_loaded_filaments()` keeps the contract default `[]`. Elegoo reports no loaded material, so the filament
position is set by hand in the topology.

`get_alarms()` maps `PrintInfo.ErrorNumber` through `alarms.sdcp_alarms` (spec codes 1–5). `sdcp/error` frames are not turned into
alarms, and severity and help links need real codes (BIZ-425).

---

## Testing

Use the virtual printer, not mocks of internals.

```python
from tests.virtual_printers.fake_sdcp import VirtualSdcp, install

printer = VirtualSdcp()
client = install(monkeypatch, printer)        # wires client._ws + httpx, pushes the initial status/attributes
printer.reject[402] = 1                       # refuse homing with ack 1
with pytest.raises(CommandRejected, match="home"):
    client.home()
```

- **Error injection**: `reject{cmd: ack}`, `error_topic`, `silent` (no response, so a timeout), `fail_upload_at` + `upload_failure`
  (`rejected`, `unreachable`, `garbage`), `muted`.
- **Lifecycle**: `finish_calibration()`, `finish_print()`, `go_idle()`.
- **Real socket**: `with printer.serve() as port:` runs a real `websockets` server on 127.0.0.1. `drop()` and
  `open_connections` cover reconnect and staleness.
- **Verification suite**: `tests/test_verification_suite_against_virtual_printers.py` runs the hardware checks in
  `protocol_verification/test_elegoo_*.py` against this virtual printer, so the two cannot drift.
