"""Run the Elegoo Centauri Carbon SDCP contract suite against a printer on your network.

    cd backend                                  (Windows: .venv\Scripts\python instead of python)
    python protocol_verification/run_elegoo.py 192.168.1.50                 # read-only
    python protocol_verification/run_elegoo.py 192.168.1.50 --write         # + refusals, light/fan, upload/delete
    python protocol_verification/run_elegoo.py 192.168.1.50 --write --motion --print --slow    # everything

Tiers add up: --motion homes, jogs and warms the bed (printer idle, bed clear); --print (implies --write) uploads and
starts, pauses and stops a dwell-only print that never heats or moves (printer idle, plate clear) — with --motion too it
also starts one with bed levelling, which heats and probes the bed; --slow adds a few multi-minute observations.
Before --write/--motion/--print, disable this printer (or turn its queue off) in any running Themis, so it doesn't send
a job between checks.
A run that fails keeps protocol_verification/captures/elegoo-<time>.jsonl (every frame) and -findings.json (what each check
observed) and prints their paths: attach both when reporting it. A run that passes removes them; --keep-capture keeps them
anyway. Extra arguments go to pytest (e.g. -k c31).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ["test_elegoo_contract.py", "test_elegoo_files.py", "test_elegoo_recordings.py"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", help="the printer's IP address")
    ap.add_argument("--port", type=int, default=3030, help="SDCP WebSocket/HTTP port (default 3030)")
    ap.add_argument("--write", action="store_true", help="send commands that change state, upload/delete test files")
    ap.add_argument("--motion", action="store_true", help="home, jog, set the bed to 40 °C and back (bed clear)")
    ap.add_argument("--print", dest="do_print", action="store_true",
                    help="start/pause/stop a sacrificial dwell-only print (plate clear)")
    ap.add_argument("--slow", action="store_true", help="multi-minute observations (idle link, camera timeout)")
    ap.add_argument("--print-file", help="print this file already on the printer (relative to /local/) instead of the "
                                         "dwell-only one. A REAL print: it heats, moves and runs to completion")
    ap.add_argument("--print-timeout", type=int, default=900, help="seconds to wait for a print to finish (default 900)")
    ap.add_argument("--contract-only", action="store_true", help="only the contract suite, not the file/recording checks")
    ap.add_argument("--keep-capture", action="store_true", help="keep the recorded frames and findings of a run that passes too")
    args, extra = ap.parse_known_args(argv)

    env = dict(os.environ, THEMIS_VERIFY_ELEGOO_HOST=args.host, THEMIS_VERIFY_ELEGOO_PORT=str(args.port),
               THEMIS_VERIFY_ELEGOO_PRINT_TIMEOUT=str(args.print_timeout))
    env["PYTHONUTF8"] = "1"                     # printer names/values print fine on a Windows console or a redirected log
    for flag, var in ((args.write or args.do_print, "THEMIS_VERIFY_ALLOW_WRITE"), (args.motion, "THEMIS_VERIFY_ALLOW_MOTION"),
                      (args.do_print, "THEMIS_VERIFY_ALLOW_PRINT"), (args.slow, "THEMIS_VERIFY_SLOW")):
        env[var] = "1" if flag else "0"
    if args.print_file:
        env["THEMIS_VERIFY_ELEGOO_PRINT_FILE"] = args.print_file
    if args.keep_capture:
        env["THEMIS_VERIFY_CAPTURE"] = "1"
    if args.write or args.motion or args.do_print:
        print("NOTE: disable this printer (or its queue) in any running Themis first, so no job starts between checks.")
    if args.motion or args.do_print:
        print("WARNING: motion/print tiers move the printer. Make sure it is idle and the bed/plate is clear.")
    if args.print_file:
        print(f"WARNING: --print-file runs {args.print_file} as a real print (heat, motion, to completion).")

    files = FILES[:1] if args.contract_only else FILES
    cmd = [sys.executable, "-m", "pytest", *(str(HERE / f) for f in files), "-v", "-s", "-rA", "-p", "no:cacheprovider",
           "-p", "no:randomly", "-o", "addopts=", *extra]
    return subprocess.call(cmd, cwd=HERE.parent, env=env)


if __name__ == "__main__":
    sys.exit(main())
