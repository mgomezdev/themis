# Elegoo Centauri Carbon backlog (BIZ-328: BIZ-424, 426–432)

Goal: work the Linear project "Themis: Elegoo Centauri Carbon" to completion where the hardware is not needed.
Where an issue conflicts with the Themis printer contract (`AbstractPrinterClient`), the contract wins.

## Decisions

| Issue | Decision |
|---|---|
| BIZ-424 | `VirtualSdcp` models SDCP V3 (status, attributes, responses, error topic, chunked upload, history, files) with error injection and a real `websockets` server mode. Elegoo behaviour tests use it rather than mocking internals. `test_verification_suite_against_virtual_printers` runs the Elegoo file checks against it |
| BIZ-425 | Out of scope: needs the real printer |
| BIZ-426 | Contract has no failure/cancel event. Instead of adding one, the client latches `cancelled` over the following standby, so core's polling reconcile records FAILED. `on_print_complete` fires once per transition into complete, never on connecting to a finished printer |
| BIZ-427 | New `CommandRejected(Exception)` in the contract, with a global 502 handler. `_command` raises it on a non-zero ack, an `sdcp/error` frame or a timeout. Control routes treat `False` as 502. Light and fan routes require their capability (409) |
| BIZ-428 | Exponential reconnect (1–60 s, ±25 % jitter). `check_staleness` / `STALE_TIMEOUT` = 2.5× keepalive. Idempotent `connect`, joining `disconnect`, raw-socket shutdown. Forced-offline event is moot: core liveness covers it |
| BIZ-429 | `derive_print_state` (pure). Capability flags equal what the client does (`timelapse` on; `file_models`/`file_history` off). Serializer vendor keys pass through the open state models |
| BIZ-430 | File ids relative to `/local/`, because `_validate_file_id` refuses absolute paths. A legacy `/local/` prefix is still accepted. The upload deletes its partial file on failure. `StartPrintOptions` is moot: SDCP takes nothing it carries |
| BIZ-431 | Camera activation moves into the contract (`start/ping/stop_video_stream`, `video_stream_keepalive`). An unanswered Cmd 386 plus a refused port 3031 raises `CameraUnavailable` (503). Console commands go through `_command`. The RGB accent is preserved; only changed fans are sent. Jog `force` is moot. The placeholder `get_loaded_filaments` is removed. X/Y jog, single-axis home, nozzle/chamber setpoints, alarms and download stay flagged off pending BIZ-425 |
| BIZ-432 | `docs/elegoo-centauri-client.md` rewritten from the code. `docs/agent/printers.md` and `docs/printer-interface.md` updated to match |

## Checks

`ruff check .`, `pyright`, `pytest -ra -n auto --cov` (backend). `python scripts/export_openapi.py` + `npm run gen:api`,
`tsc -b`, `vitest run src/api` (frontend).
