"""Run the Bambu MQTT contract suite against a printer, over the LAN or over Bambu's cloud.

    cd backend                                  (Windows: .venv\\Scripts\\python instead of python)
    # LAN: the printer's own broker (what Themis uses). Serial + access code are on the printer's screen.
    python protocol_verification/run_bambu.py lan 192.168.1.50 --serial 01P00A... --access-code 12345678            # read-only
    python protocol_verification/run_bambu.py lan 192.168.1.50 --serial 01P00A... --access-code 12345678 --write --motion --print --slow

    # Cloud: Bambu's broker, signed in as your Bambu account (asks for the password, and the emailed code if Bambu sends one)
    python protocol_verification/run_bambu.py cloud --serial 01P00A... --login you@example.com
    python protocol_verification/run_bambu.py cloud --serial 01P00A... --token TOKEN --uid 1234567     # an existing token
    python protocol_verification/run_bambu.py cloud --serial 01P00A... --login you@example.com --print --motion --print-file Benchy.gcode.3mf

Tiers add up: --write toggles the chamber light (restored), sends pause/resume/stop to an idle printer, a no-op G-code and an
unknown command; --motion sets the bed to 40 °C and back and runs the part fan (printer idle, bed clear), and lets the print tier
use the client's start payload unchanged (vibration calibration on: the axes move); --print (implies --write) uploads over FTPS and
runs a dwell-only print to the end, and with --motion too pauses, resumes and stops another (plate clear). The cloud cannot
upload, so --print there needs --print-file: a file already on the printer, which is a REAL print, so it also needs --motion and
runs once. --slow adds a 130 s idle-link observation.
Before --write/--motion/--print, disable this printer (or turn its queue off) in any running Themis.

Run the same printer both ways and diff the two findings files to see whether the cloud reports what the LAN does.
LAN runs also run the existing Bambu checks (FTPS files, AMS RFID, HMS alarms); --contract-only skips them.
Each run writes protocol_verification/captures/bambu-<transport>-<time>.jsonl (every MQTT message) and -findings.json.
Credentials never reach those files. Extra arguments go to pytest (e.g. -k b40).
"""
from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
LAN_EXTRA = ["test_bambu_files.py", "test_bambu_ams.py", "test_alarms.py"]


def _cloud_credentials(args) -> tuple[str, str]:
    from protocol_verification import bambu_cloud
    token = args.token or os.environ.get("THEMIS_VERIFY_BAMBU_CLOUD_TOKEN")      # env keeps it out of shell history and ps
    if not token:
        if not args.login:
            sys.exit("cloud needs --login EMAIL, --token TOKEN or THEMIS_VERIFY_BAMBU_CLOUD_TOKEN")
        password = getpass.getpass(f"Bambu password for {args.login}: ")
        token = bambu_cloud.login(args.region, args.login, password, lambda: input("Code Bambu emailed you: "))
    uid = args.uid or bambu_cloud.user_id(args.region, token)
    return token, uid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("transport", choices=("lan", "cloud"), help="the printer's own broker, or Bambu's cloud broker")
    ap.add_argument("host", nargs="?", help="lan: the printer's IP address")
    ap.add_argument("--serial", required=True, help="the printer's serial number (Settings > Device on the screen)")
    ap.add_argument("--access-code", help="lan: the LAN access code from the printer's screen")
    ap.add_argument("--login", metavar="EMAIL", help="cloud: sign in as this Bambu account (prompts for the password)")
    ap.add_argument("--token", help="cloud: an existing Bambu access token instead of --login (or set THEMIS_VERIFY_BAMBU_CLOUD_TOKEN, which stays out of shell history)")
    ap.add_argument("--uid", help="cloud: the account's user id (looked up from the token when omitted)")
    ap.add_argument("--region", choices=("us", "cn"), default="us", help="cloud: us (everywhere but China) or cn")
    ap.add_argument("--write", action="store_true", help="light (restored), commands on an idle printer, no-op G-code")
    ap.add_argument("--motion", action="store_true", help="bed to 40 °C and back, part fan (bed clear)")
    ap.add_argument("--print", dest="do_print", action="store_true", help="a dwell-only print, then pause/resume/stop one (plate clear)")
    ap.add_argument("--print-file", help="print this file already on the printer instead of uploading one (a REAL print)")
    ap.add_argument("--print-timeout", type=int, default=900, help="seconds to wait for the test print to finish (default 900)")
    ap.add_argument("--slow", action="store_true", help="a 130 s idle-link observation")
    ap.add_argument("--contract-only", action="store_true", help="lan: only the contract suite, not the other Bambu checks")
    args, extra = ap.parse_known_args(argv)

    env = dict(os.environ, PYTHONUTF8="1", THEMIS_VERIFY_BAMBU_TRANSPORT=args.transport, THEMIS_VERIFY_BAMBU_SERIAL=args.serial,
               THEMIS_VERIFY_BAMBU_PRINT_TIMEOUT=str(args.print_timeout))
    if args.transport == "lan":
        if not (args.host and args.access_code):
            ap.error("lan needs the printer's IP address and --access-code")
        env.update(THEMIS_VERIFY_BAMBU_HOST=args.host, THEMIS_VERIFY_BAMBU_ACCESS_CODE=args.access_code)
    else:
        token, uid = _cloud_credentials(args)
        env.update(THEMIS_VERIFY_BAMBU_CLOUD_TOKEN=token, THEMIS_VERIFY_BAMBU_CLOUD_UID=uid, THEMIS_VERIFY_BAMBU_CLOUD_REGION=args.region)
        if args.do_print and not (args.print_file and args.motion):
            print("NOTE: the cloud has no file upload: the print check needs --print-file (a real print) and --motion, or it skips.")
    if args.print_file:
        env["THEMIS_VERIFY_BAMBU_PRINT_FILE"] = args.print_file
    for flag, var in ((args.write or args.do_print, "THEMIS_VERIFY_ALLOW_WRITE"), (args.motion, "THEMIS_VERIFY_ALLOW_MOTION"),
                      (args.do_print, "THEMIS_VERIFY_ALLOW_PRINT"), (args.slow, "THEMIS_VERIFY_SLOW")):
        env[var] = "1" if flag else "0"
    if args.write or args.motion or args.do_print:
        print("NOTE: disable this printer (or its queue) in any running Themis first, so no job starts between checks.")
    if args.motion or args.do_print:
        print("WARNING: motion/print tiers heat, spin fans or print. Make sure the printer is idle and the plate is clear.")

    files = ["test_bambu_contract.py"] + ([] if args.transport == "cloud" or args.contract_only else LAN_EXTRA)
    cmd = [sys.executable, "-m", "pytest", *(str(HERE / f) for f in files), "-v", "-s", "-rA", "-p", "no:cacheprovider",
           "-p", "no:randomly", "-o", "addopts=", *extra]
    return subprocess.call(cmd, cwd=HERE.parent, env=env)


if __name__ == "__main__":
    sys.exit(main())
