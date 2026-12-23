"""Run the Snapmaker U1 Moonraker contract suite against a printer on your network.

    cd backend                                  (Windows: .venv\\Scripts\\python instead of python)
    python protocol_verification/run_u1.py 192.168.1.60                    # read-only
    python protocol_verification/run_u1.py 192.168.1.60 --api-key KEY      # a Moonraker that needs a key
    python protocol_verification/run_u1.py 192.168.1.60 --write            # + refused commands, upload/delete
    python protocol_verification/run_u1.py 192.168.1.60 --write --motion --print --slow    # everything

Tiers add up: --motion homes, jogs X, sets the bed and nozzles to 40 °C and back, and changes tools T1..T3 then T0 (printer
idle, bed clear); --print (implies --write) uploads and runs a dwell-only print that never heats or moves (plate clear) — with
--motion too it also pauses, resumes and cancels one (the U1's PAUSE/CANCEL macros may park the toolhead); --slow adds a
90 s idle-link observation.
Before --write/--motion/--print, disable this printer (or turn its queue off) in any running Themis, so it doesn't send a
job between checks.
A run that fails keeps protocol_verification/captures/u1-<time>.jsonl (every WebSocket message) and -findings.json (what each
check observed) and prints their paths: attach both when reporting it. A run that passes removes them; --keep-capture keeps
them anyway. Extra arguments go to pytest (e.g. -k u34).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ["test_u1_contract.py", "test_moonraker_status.py", "test_moonraker_files.py", "test_moonraker_recordings.py",
         "test_moonraker_exclude_object.py"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", help="the printer's IP address (or a full http://host:port URL)")
    ap.add_argument("--port", type=int, default=7125, help="Moonraker port (default 7125)")
    ap.add_argument("--api-key", help="Moonraker API key, if it requires one (Settings > Authorization in Fluidd/Mainsail)")
    ap.add_argument("--write", action="store_true", help="refused commands, harmless G-code, upload/delete test files")
    ap.add_argument("--motion", action="store_true", help="home, jog, heaters to 40 °C and back, tool changes (bed clear)")
    ap.add_argument("--print", dest="do_print", action="store_true",
                    help="run (and with --motion pause/resume/cancel) a sacrificial dwell-only print (plate clear)")
    ap.add_argument("--slow", action="store_true", help="a 90 s idle-link observation")
    ap.add_argument("--print-timeout", type=int, default=600, help="seconds to wait for the test print to finish (default 600)")
    ap.add_argument("--contract-only", action="store_true", help="only the contract suite, not the other Moonraker checks")
    ap.add_argument("--keep-capture", action="store_true", help="keep the recorded messages and findings of a run that passes too")
    args, extra = ap.parse_known_args(argv)

    url = args.host if args.host.startswith("http") else f"http://{args.host}:{args.port}"
    env = dict(os.environ, THEMIS_VERIFY_MOONRAKER_URL=url, THEMIS_VERIFY_U1_PRINT_TIMEOUT=str(args.print_timeout))
    env["PYTHONUTF8"] = "1"                     # printer names/values print fine on a Windows console or a redirected log
    if args.api_key:
        env["THEMIS_VERIFY_MOONRAKER_API_KEY"] = args.api_key
    for flag, var in ((args.write or args.do_print, "THEMIS_VERIFY_ALLOW_WRITE"), (args.motion, "THEMIS_VERIFY_ALLOW_MOTION"),
                      (args.do_print, "THEMIS_VERIFY_ALLOW_PRINT"), (args.slow, "THEMIS_VERIFY_SLOW")):
        env[var] = "1" if flag else "0"
    if args.keep_capture:
        env["THEMIS_VERIFY_CAPTURE"] = "1"
    if args.write or args.motion or args.do_print:
        print("NOTE: disable this printer (or its queue) in any running Themis first, so no job starts between checks.")
    if args.motion or args.do_print:
        print("WARNING: motion/print tiers move the printer. Make sure it is idle and the bed/plate is clear.")

    files = FILES[:1] if args.contract_only else FILES
    cmd = [sys.executable, "-m", "pytest", *(str(HERE / f) for f in files), "-v", "-s", "-rA", "-p", "no:cacheprovider",
           "-p", "no:randomly", "-o", "addopts=", *extra]
    return subprocess.call(cmd, cwd=HERE.parent, env=env)


if __name__ == "__main__":
    sys.exit(main())
