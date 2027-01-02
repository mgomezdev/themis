from __future__ import annotations

from .._protocols.gcode_controls import GcodeControls
import ftplib
import io
import json
import threading
from copy import deepcopy
import logging
import ssl
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import dataclass, field, replace
from typing import Callable, ClassVar, Any

import paho.mqtt.client as mqtt

from . import camera, rfid, slot_filament
from .status import BambuPrint, BambuReport
from .._protocols.config_values import as_bool
from .._protocols.payload import PayloadWarnings, decode_payload, present
from ...enums import PrinterState as NormState
from ...services.filament_tuple import split_type

from ...services.abstract_printer_client import (
    SlotFilament, SlotFilamentError,
    AbstractPrinterClient,
    ConnectionField,
    Alarm,
    DiscoveredPrinter,
    PrinterCapabilities,
    FileTooLargeError,
    PrinterFile,
    StartPrintOptions,
)
import asyncio
import socket
from collections.abc import AsyncGenerator, Iterator
from ...services.discovery_net import Network
from ..printer_topology import PrinterTopology

logger = logging.getLogger(__name__)

MQTT_PORT = 8883
SLOT_REPLY_TIMEOUT_S = 8.0   # the P1S answers a slot write within about a second
_JOIN_TIMEOUT = 2.0          # how long disconnect() waits for the MQTT thread; callers run it on the event loop
FTPS_PORT = 990  # Bambu LAN file transfer is implicit FTPS


# SSDP (OpenBambuAPI "ssdp"): printers announce `NOTIFY * HTTP/1.1` to 239.255.255.250 on UDP 1990 (2021 on newer
# firmware) and answer an `M-SEARCH` for this search target. Headers carry the serial (USN), model code, name.
SSDP_PORTS = (1990, 2021)
BAMBU_SSDP_ST = "urn:bambulab-com:device:3dprinter:1"
BAMBU_MSEARCH = (
    "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\n"
    f"ST: {BAMBU_SSDP_ST}\r\n\r\n"
).encode()
BAMBU_MODELS = {                                  # DevModel.bambu.com → product name
    "BL-P001": "X1 / X1 Carbon", "BL-P002": "X1E", "C11": "P1P", "C12": "P1S",
    "N1": "A1 mini", "N2S": "A1", "O1D": "H2D",
}


def parse_ssdp_headers(datagram: bytes) -> dict[str, str]:
    """Header name (lower-cased) → value of an SSDP NOTIFY / M-SEARCH response; {} if it isn't one."""
    try:
        text = datagram.decode("utf-8", "replace")
    except Exception:
        return {}
    lines = text.replace("\r", "").split("\n")
    if not lines or not (lines[0].startswith("NOTIFY") or lines[0].startswith("HTTP/1.1 200")):
        return {}
    out: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def bambu_from_ssdp(ip: str, datagram: bytes) -> DiscoveredPrinter | None:
    h = parse_ssdp_headers(datagram)
    if h.get("nt", h.get("st", "")) != BAMBU_SSDP_ST and "devmodel.bambu.com" not in h:
        return None
    code = h.get("devmodel.bambu.com")
    serial = h.get("usn") or None
    # The address is the datagram's SENDER, never its `Location:` header — any LAN host can forge that header and
    # would otherwise steer the add-printer prefill (and the access code the user types next) to an attacker.
    return DiscoveredPrinter(
        printer_type="bambu", ip=ip, model=BAMBU_MODELS.get(code or "", code),
        name=h.get("devname.bambu.com"), serial=serial,
        connection_config={"ip_address": ip, "serial_number": serial or ""},
    )


# Directories of the printer's SD card that hold printable files (OpenBambuAPI ftp docs: sliced projects are
# STORed to the root; Bambu Studio / Handy use /cache). Listed together, ids are paths relative to the root.
_FILE_DIRS = ("", "cache")
_PRINTABLE_SUFFIXES = (".3mf", ".gcode")
_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def parse_unix_list_line(line: str) -> tuple[str, int, bool, str | None] | None:
    """Parse one `ls -l` style FTP LIST line -> (name, size, is_dir, modified_iso|None); None if unparseable.

    `-rw-r--r--    1 0        0         1234567 Oct 01 12:30 My Part.gcode.3mf`
    `drwxr-xr-x    2 0        0            4096 Sep 14  2025 cache`
    The date is "Mon DD HH:MM" (this/last year, no year given) or "Mon DD  YYYY". Names may contain spaces.
    """
    parts = line.rstrip("\r\n").split(None, 8)
    if len(parts) < 9 or parts[0][:1] not in ("-", "d", "l"):
        return None
    try:
        size = int(parts[4])
    except ValueError:
        return None
    name = parts[8]
    if parts[0][0] == "l" and " -> " in name:
        name = name.split(" -> ", 1)[0]
    modified = None
    month = _MONTHS.get(parts[5])
    if month:
        try:
            day = int(parts[6])
            if ":" in parts[7]:
                hh, mm = (int(x) for x in parts[7].split(":"))
                now = datetime.now(timezone.utc)
                dt = datetime(now.year, month, day, hh, mm, tzinfo=timezone.utc)
                if dt > now:                       # a time-of-day date is never in the future: it was last year
                    dt = dt.replace(year=now.year - 1)
            else:
                dt = datetime(int(parts[7]), month, day, tzinfo=timezone.utc)
            modified = dt.isoformat()
        except ValueError:
            pass
    return name, size, parts[0][0] == "d", modified


class _ImplicitFTP_TLS(ftplib.FTP_TLS):
    """ftplib only does *explicit* FTPS; Bambu printers speak *implicit* FTPS on
    990 (the control socket is TLS from the first byte). Wrap the socket in TLS as
    soon as it's set."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sock = None

    @property
    def sock(self) -> socket.socket | None:
        return self._sock

    @sock.setter
    def sock(self, value: socket.socket | None) -> None:  # pyright: ignore[reportIncompatibleVariableOverride] -- deliberately replaces FTP's plain `sock` attribute (wrap on assign)
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=None)
        self._sock = value


_STG_IDLE = (-1, 255)      # X1 reports -1, P1 and A1 report 255


@dataclass
class PrinterState:
    connected: bool = False
    state: str = "unknown"
    stg_cur: int | None = None                              # None = not reported yet; _STG_IDLE = no stage running
    current_print: str | None = None
    progress: float = 0.0
    remaining_time: int = 0
    layer_num: int = 0
    total_layers: int = 0
    temperatures: dict = field(default_factory=dict)
    raw_data: dict = field(default_factory=dict)
    hms_errors: list = field(default_factory=list)
    model: str | None = None
    firmware: str | None = None
    fan_model: int = 0
    fan_aux: int = 0
    fan_box: int = 0
    # AMS: parsed loaded-filament trays (see _parse_ams) + the active global tray id.
    ams_trays: list = field(default_factory=list)
    ams_tray_now: int | None = None


def serialize_bambu(state: PrinterState, printer_id: int) -> dict:
    return {
        "printer_type": "bambu",
        "id": printer_id,
        "connected": state.connected,
        "state": getattr(state, "state", "unknown"),
        "current_print": getattr(state, "current_print", None),
        "progress": getattr(state, "progress", 0.0),
        "remaining_time": getattr(state, "remaining_time", 0),
        "layer_num": getattr(state, "layer_num", 0),
        "total_layers": getattr(state, "total_layers", 0),
        "temperatures": getattr(state, "temperatures", {}),
        "fan_model": getattr(state, "fan_model", 0),
        "fan_aux": getattr(state, "fan_aux", 0),
        "fan_box": getattr(state, "fan_box", 0),
        "speed_factor": 1.0,
        "klippy_state": "ready" if state.connected else "disconnected",
        "cover_url": None,
    }


def _is_tray_id(loc: tuple) -> bool:
    """A tray whose `id` is malformed is skipped whole (its slot is unknown, so it must not be filed under slot 0)."""
    return len(loc) >= 3 and loc[-1] == "id" and loc[-3] == "tray"


def _forget_sent(client: mqtt.Client, mid: int) -> None:
    """Drop a QoS 1 message from paho's outbox once it is queued on the live link: each command is sent at most once (one the link
    drops under can be lost, but is never repeated).

    Commands need QoS 1 on the wire (the printer drops QoS 0), but the printer does not reliably send the PUBACK, and paho keeps an
    unacknowledged message for the life of the client. It would re-send a stale stop or start on the next reconnect, stop sending
    after 20 of them (its in-flight limit), and never let `loop_stop()` return. paho 1.x has no public way to do this."""
    with client._out_message_mutex:
        client._out_messages.pop(mid, None)
        client._inflight_messages = len(client._out_messages)


class BambuMQTTClient(GcodeControls, AbstractPrinterClient):
    printer_type: ClassVar[str] = "bambu"
    SSDP_PORTS: ClassVar[tuple[int, ...]] = SSDP_PORTS      # discovery listens for announcements on these

    @classmethod
    async def discover_host(cls, net: Network, ip: str) -> DiscoveredPrinter | None:
        """A Bambu printer in LAN mode exposes MQTT (8883) and FTPS (990). Both open is the signature; a unicast
        SSDP M-SEARCH (works across VLANs, unlike multicast) adds serial / model / name when the printer answers."""
        import asyncio
        mqtt_open, ftps_open = await asyncio.gather(net.tcp_open(ip, MQTT_PORT, 1.0), net.tcp_open(ip, FTPS_PORT, 1.0))
        if not (mqtt_open and ftps_open):
            return None
        reply = await net.udp_request(ip, SSDP_PORTS[0], BAMBU_MSEARCH, 1.0)
        found = bambu_from_ssdp(ip, reply) if reply else None
        if found is not None:
            return found
        return DiscoveredPrinter(printer_type="bambu", ip=ip, connection_config={"ip_address": ip, "serial_number": ""},
                                 note="Serial number not announced — read it from the printer's screen")

    @classmethod
    def parse_announcement(cls, ip: str, datagram: bytes) -> DiscoveredPrinter | None:
        return bambu_from_ssdp(ip, datagram)

    # `start_print` always sends `project_file` (a 3MF); starting plain gcode is not verified — see
    # protocol_verification/ — so pre-sliced .gcode jobs are not offered to Bambu printers.
    raw_gcode_supported = False
    print_artifact_kind = "gcode_3mf"
    sliced_archive_supported = True

    def __init__(
        self,
        ip_address: str,
        serial_number: str,
        access_code: str,
        on_state_change: Callable | None = None,
        on_print_start: Callable | None = None,
        on_print_complete: Callable | None = None,
        on_filament_change: Callable | None = None,
        on_layer_change: Callable | None = None,
        bed_leveling: bool | str = True,
        flow_cali: bool | str = False,
        timelapse: bool | str = False,
        use_ams: bool | str = True,
    ) -> None:
        self._ip = ip_address
        self._serial_number = serial_number
        self._access_code = access_code
        self._on_state_change = on_state_change
        self._on_print_start = on_print_start
        self._on_print_complete = on_print_complete
        self._on_filament_change = on_filament_change
        self._on_layer_change = on_layer_change
        # Per-printer print defaults (start_print uses them unless StartPrintOptions overrides).
        self._bed_leveling = as_bool(bed_leveling)
        self._flow_cali = as_bool(flow_cali)
        self._timelapse = as_bool(timelapse)
        self._use_ams = as_bool(use_ams)
        self._payload_warnings = PayloadWarnings(logger)    # throttled "dropped malformed field" warnings
        self._topology_report = {}
        self._topology_received = threading.Event()
        self._closed = False                                # disconnect() was called: wakes a waiting topology read empty-handed
        self._topology_lock = threading.Lock()
        self._slot_write_lock = threading.Lock()            # one slot write at a time: a reply is matched by its sequence id
        self._slot_write_seq = 0
        self._slot_write_id: str | None = None
        self._slot_reply: dict | None = None
        self._slot_replied = threading.Event()
        self.state = PrinterState()                         # replaced, never changed in place: see `_handle_message`
        self._state_lock = threading.Lock()                 # held while `state` is read, copied and replaced
        self._state_reported = False                        # the printer has told this client its gcode_state at least once
        self._client: mqtt.Client | None = None
        self._loop = None

    @classmethod
    def connection_fields(cls) -> list[ConnectionField]:
        return [
            ConnectionField(name="ip_address", label="IP Address", field_type="text", placeholder="192.168.1.x"),
            ConnectionField(name="serial_number", label="Serial Number", field_type="text", placeholder="01P00A...",
                            quick_add=True),
            ConnectionField(name="access_code", label="Access Code", field_type="password", quick_add=True),
            ConnectionField(name="use_ams", label="Use AMS", field_type="number", default=1, required=False, connects=False,
                            help_text="1 = print from the AMS (auto-detected filaments), 0 = external spool."),
            ConnectionField(name="bed_leveling", label="Auto bed leveling", field_type="number", default=1, required=False, connects=False,
                            help_text="1 = run bed leveling before each print, 0 = skip."),
            ConnectionField(name="flow_cali", label="Flow calibration", field_type="number", default=0, required=False, connects=False,
                            help_text="1 = run dynamic flow calibration before printing, 0 = off."),
            ConnectionField(name="timelapse", label="Timelapse", field_type="number", default=0, required=False, connects=False,
                            help_text="1 = record a timelapse, 0 = off."),
        ]

    @property
    def connected(self) -> bool:
        return self.state.connected

    def connect(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self._closed = False
        client = mqtt.Client()
        client.username_pw_set("bblp", self._access_code)
        client.tls_set(cert_reqs=False)
        client.tls_insecure_set(True)
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        client.enable_logger(logger)  # route paho's socket/handshake errors into our log
        self._client = client
        logger.info("Bambu %s: opening MQTT connection on %d", self._ip, MQTT_PORT)
        client.connect_async(self._ip, MQTT_PORT)
        client.loop_start()

    def disconnect(self, timeout: int = 0) -> None:
        """Close the link without ever blocking the caller (often the event loop) for more than `_JOIN_TIMEOUT`.

        paho's `loop_stop()` joins its thread with no timeout, and that thread can outlive the request: it waits for unacknowledged
        QoS 1 messages, or for a TLS handshake the printer never finishes. So disconnect first (which ends the loop), and join on
        a helper thread."""
        client, self._client = self._client, None
        if client:
            client.on_connect = client.on_message = client.on_disconnect = None    # a late callback must not revive the state
            client.disconnect()
            stopper = threading.Thread(target=client.loop_stop, name=f"bambu-stop-{self._ip}", daemon=True)
            stopper.start()
            stopper.join(_JOIN_TIMEOUT)
            if stopper.is_alive():
                logger.warning("Bambu %s: the MQTT thread is still closing after %.0f s; leaving it to finish", self._ip, _JOIN_TIMEOUT)
        self._set_connected(False)
        self._closed = True
        self._topology_received.set()                       # nothing more will come: let a waiting topology read end now

    @property
    def file_upload_supported(self) -> bool:
        return True

    @contextmanager
    def _ftps(self) -> Iterator[_ImplicitFTP_TLS]:
        """Logged-in implicit-FTPS session (port 990, user `bblp`, access code, self-signed TLS, encrypted data
        channel). Always closed on exit."""
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ftp = _ImplicitFTP_TLS(context=ctx)
        try:
            ftp.connect(self._ip, FTPS_PORT, timeout=30)
            ftp.login("bblp", self._access_code)
            ftp.prot_p()
            yield ftp
            try:
                ftp.quit()
            except Exception:
                pass
        finally:
            try:
                ftp.close()
            except Exception:
                pass

    def upload_file(self, data: bytes, filename: str) -> bool:
        """Upload the sliced .gcode.3mf to the printer over implicit FTPS."""
        try:
            with self._ftps() as ftp:
                ftp.storbinary(f"STOR {filename}", io.BytesIO(data))
            return True
        except Exception:
            logger.exception("FTPS upload to %s:%d failed (%s, %d bytes)",
                             self._ip, FTPS_PORT, filename, len(data))
            return False

    def list_files(self, directory: str = "/") -> list[PrinterFile]:
        """Printable files (.3mf / .gcode) on the SD card: the root plus /cache (`directory` is ignored — the
        listing is flat). No per-file metadata (that would mean downloading each archive). Connection, login
        and listing failures RAISE so callers can tell "no files" from "couldn't look"; only a missing /cache
        (a 550 on that LIST) is tolerated."""
        out: list[PrinterFile] = []
        with self._ftps() as ftp:
            for d in _FILE_DIRS:
                lines: list[str] = []
                try:
                    ftp.retrlines(f"LIST /{d}" if d else "LIST", lines.append)
                except ftplib.error_perm:
                    if not d:
                        raise                      # the root must list; only /cache may legitimately be absent
                    continue
                for line in lines:
                    parsed = parse_unix_list_line(line)
                    if parsed is None:
                        continue
                    name, size, is_dir, modified = parsed
                    if is_dir or not name.lower().endswith(_PRINTABLE_SUFFIXES):
                        continue
                    out.append(PrinterFile(id=f"{d}/{name}" if d else name, name=name, size=size,
                                           modified_at=modified))
        return out

    def delete_file(self, file_id: str) -> bool:
        try:
            self._validate_file_id(file_id)
            with self._ftps() as ftp:
                ftp.delete(file_id)
            return True
        except Exception:
            logger.exception("FTPS delete of %s on %s failed", file_id, self._ip)
            return False

    def download_file(self, file_id: str, max_bytes: int | None = None) -> bytes | None:
        try:
            self._validate_file_id(file_id)
            chunks: list[bytes] = []
            total = 0

            def take(chunk: bytes) -> None:
                nonlocal total
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise FileTooLargeError(f"{file_id} is larger than {max_bytes} bytes")
                chunks.append(chunk)

            with self._ftps() as ftp:
                ftp.retrbinary(f"RETR {file_id}", take)
            return b"".join(chunks)
        except FileTooLargeError:
            raise
        except Exception:
            logger.exception("FTPS download of %s from %s failed", file_id, self._ip)
            return None

    def serialize_state(self, printer_id: int) -> dict:
        return serialize_bambu(self.state, printer_id)

    def get_capabilities(self) -> PrinterCapabilities:
        return PrinterCapabilities(
            pause_resume=True,
            chamber_light=True,
            layer_inspect=True,
            timelapse=True,
            gcode=True,
            camera=True,
            bed_levelling=True,
            vibration_cali=True,
            axis_jog=True,
            home_axes=True,
            nozzle_temp=True,
            direct_upload=True,
            file_browser=True,
            file_delete=True,
            file_download=True,
            slot_filament_write=True,
            # TODO(recordings): Bambu timelapses are not served yet (`recordings` stays False until it can be tested on
            # hardware). Expected shape: FTPS (same session as list_files) `/timelapse/*.mp4` (older firmware: `.avi`), previews
            # in `/timelapse/thumbnail/<stem>.jpg`; implement list_recordings / open_recording (RETR with REST for a byte range)
            # / open_recording_thumbnail / delete_recording, add a protocol_verification check, then flip the flag.
        )

    @property
    def camera_rtsp_url(self) -> str | None:
        if camera.uses_jpeg_port(self._serial_number):
            return None
        return f"rtsps://bblp:{self._access_code}@{self._ip}:322/streaming/live/1"

    @property
    def camera_mjpeg_url(self) -> str | None:
        return None

    @property
    def camera_configured(self) -> bool:
        return True

    def camera_unavailable_reason(self) -> str | None:
        if self.camera_rtsp_url and not camera.ffmpeg_available():
            return "ffmpeg not available for RTSP streaming"
        return None

    async def camera_stream(self) -> AsyncGenerator[bytes, None]:
        url = self.camera_rtsp_url
        async for chunk in camera.stream_rtsp_ffmpeg(url) if url else camera.stream_jpeg_port(self._ip, self._access_code):
            yield chunk

    async def camera_snapshot(self) -> bytes | None:
        url = self.camera_rtsp_url
        if not url:
            return await camera.grab_jpeg_port(self._ip, self._access_code)
        return await camera.grab_rtsp_frame(url)

    @property
    def is_idle(self) -> bool:
        if self.state.state == NormState.IDLE:
            return True
        if self.state.state == NormState.FINISH and self.state.stg_cur in _STG_IDLE:
            return True
        return False

    @property
    def is_printing(self) -> bool:
        return self.state.state in (NormState.RUNNING, NormState.PAUSE)

    def get_alarms(self) -> list[Alarm]:
        from .alarms import hms_alarms
        return hms_alarms(self.state.hms_errors)

    def request_status_update(self) -> None:
        self._publish({"pushing": {"command": "pushall", "version": 1, "push_target": 1}})

    def send_gcode(self, gcode: str) -> bool:
        return self._publish({"print": {"command": "gcode_line", "param": f"{gcode}\n", "sequence_id": "0"}})

    @staticmethod
    def _parse_ams(p: dict) -> list[dict]:
        """Flatten the Bambu AMS report into loaded-filament dicts (one per non-empty
        tray) compatible with the queue engine's filament matcher. Global tray id =
        unit*4 + tray (external/virtual spool = 254). Color is 8-hex RGBA → #RRGGBB."""
        out: list[dict] = []

        def add(global_id: int, unit_id: int | None, tray: dict) -> None:
            ttype = (tray.get("tray_type") or "").strip()
            if not ttype:
                return  # empty slot
            color8 = (tray.get("tray_color") or "").strip()
            color = f"#{color8[:6]}" if len(color8) >= 6 else "#888888"
            base, _ = split_type(ttype)
            subtype, known = slot_filament.reported_subtype(tray)
            out.append({
                "slot": global_id,
                "ams_tray_id": global_id,
                "position_id": str(global_id),
                "ams_unit": unit_id,
                "filament_id": tray.get("tray_info_idx") or None,
                "name": (tray.get("tray_sub_brands") or ttype).strip(),
                "manufacturer": rfid.manufacturer(tray),           # decoded from the spool's tag; None when untagged / unknown
                "type": base,
                "subtype": subtype,
                "color": color,
                **({} if known else {"named_subtypes": slot_filament.named_subtypes(base)}),
            })

        ams = p.get("ams") or {}
        for unit in ams.get("ams", []) or []:
            try:
                unit_id = int(unit.get("id", 0))
            except (TypeError, ValueError):
                unit_id = 0
            for tray in unit.get("tray", []) or []:
                try:
                    tray_id = int(tray.get("id", 0))
                except (TypeError, ValueError):
                    continue
                add(unit_id * 4 + tray_id, unit_id, tray)

        vt = p.get("vt_tray")  # external spool holder
        if isinstance(vt, dict):
            add(254, None, vt)
        return out

    def get_loaded_filaments(self) -> list:
        return list(self.state.ams_trays)

    def refresh_topology(self, configuration: dict) -> PrinterTopology:
        from ..printer_topology import PrinterTopology
        self._topology_received.clear()
        self.request_status_update()
        if not self._topology_received.wait(5) or self._closed:
            raise ValueError("No complete topology report received")
        with self._topology_lock:
            report = deepcopy(self._topology_report)
        sizes = configuration.get('nozzle_sizes_mm') or [configuration.get('fitted_nozzle_mm') or report.get('nozzle_diameter')]
        if len(sizes) != 1 or sizes[0] is None:
            raise ValueError("Supply the installed nozzle size for this printer")
        loaded = {str(f['slot']): f for f in self._parse_ams(report)}
        positions = []
        for unit in (report.get('ams') or {}).get('ams', []):
            for tray in range(4):
                key = str(int(unit['id']) * 4 + tray)
                positions.append({'id': key, 'filament': loaded.get(key), 'reported': True})
        if not positions:
            positions = [{'id': '254', 'filament': loaded.get('254'), 'reported': True}]
        return PrinterTopology.model_validate({'tools': [{'id': 'T0', 'nozzle_mm': sizes[0]}],
                                              'positions': positions, 'swapping': len(positions) > 1})

    def set_slot_filament(self, position_id: str, filament: SlotFilament) -> None:
        """Send `ams_filament_setting` and wait for the printer's own answer to it: a message that was merely sent proves nothing."""
        with self._slot_write_lock:
            if not self.connected:
                raise SlotFilamentError("The printer is offline.", unreachable=True)
            if self.is_printing:
                raise SlotFilamentError("The printer is printing. Try again when the print is done.")
            if self.state.state == NormState.UNKNOWN:               # also PREPARE and SLICING: a print that is about to run
                raise SlotFilamentError("The printer is busy. Try again when it is idle.")
            try:
                tray_id = int(position_id)
            except ValueError:
                raise SlotFilamentError("The printer does not report this AMS slot.") from None
            with self._topology_lock:
                report = deepcopy(self._topology_report)
            tray = slot_filament.check_slot(report, tray_id)
            self._slot_write_seq += 1
            sent = slot_filament.message(tray_id, filament, f"slot-{self._slot_write_seq}")
            self._slot_reply = None
            self._slot_replied.clear()
            self._slot_write_id = sent["sequence_id"]
            try:
                if not self._publish({"print": sent}):
                    raise SlotFilamentError("The printer is offline.", unreachable=True)
                if not self._slot_replied.wait(SLOT_REPLY_TIMEOUT_S):
                    raise SlotFilamentError("The printer did not confirm the change.", unreachable=True)
            finally:
                self._slot_write_id = None
            reply = self._slot_reply or {}
            if str(reply.get("result") or "").casefold() != "success":
                raise SlotFilamentError(f"The printer refused the change: {reply.get('reason') or 'no reason given'}.")
            if tray.get("cali_idx") not in (None, -1, "-1"):
                # The slot still points at the previous filament's flow calibration: back to the default, as Bambu Studio does.
                self._publish({"print": {
                    "sequence_id": "0", "command": "extrusion_cali_sel", "cali_idx": -1, "filament_id": sent["tray_info_idx"],
                    "ams_id": sent["ams_id"], "slot_id": sent["slot_id"], "tray_id": tray_id,
                    "nozzle_diameter": str(report.get("nozzle_diameter") or "0.4")}})

    def _take_slot_reply(self, p: dict) -> None:
        if p.get("command") == "ams_filament_setting" and "result" in p and str(p.get("sequence_id")) == self._slot_write_id:
            self._slot_reply = p
            self._slot_replied.set()

    def start_print(self, file_name: str, options: StartPrintOptions | None = None) -> bool:
        opts = options or StartPrintOptions()
        payload: dict = {
            "print": {
                "command": "project_file",
                "param": opts.gcode_path or f"Metadata/plate_{opts.plate_id}.gcode",
                "subtask_name": file_name,
                "url": f"ftp://{file_name}",
                "bed_type": "auto",
                # Print flags are per-printer config (set via connection fields);
                # the job only supplies the file, plate, and AMS mapping.
                "bed_levelling": self._bed_leveling,
                "flow_cali": self._flow_cali,
                "vibration_cali": True,
                "layer_inspect": False,
                "timelapse": self._timelapse,
                "use_ams": self._use_ams,
            }
        }
        if opts.slot_plan:
            from .routing import ams_mapping
            from ...services.filament_matching import SlotUse
            mapping = ams_mapping([SlotUse(p.get('model_filament'), p['slot']) for p in opts.slot_plan], opts.loaded_filaments or [])
            if mapping is not None:
                payload["print"]["ams_mapping"] = mapping
        return self._publish(payload)

    def stop_print(self) -> bool:
        return self._publish({"print": {"command": "stop", "sequence_id": "0"}})

    def pause_print(self) -> bool:
        return self._publish({"print": {"command": "pause", "sequence_id": "0"}})

    def resume_print(self) -> bool:
        return self._publish({"print": {"command": "resume", "sequence_id": "0"}})

    def set_chamber_light(self, on: bool) -> bool:
        mode = "on" if on else "off"
        sent = [self._publish({"system": {"command": "ledctrl", "led_node": node, "led_mode": mode}})
                for node in ("chamber_light", "chamber_light2")]
        return all(sent)

    def _publish(self, payload: dict) -> bool:
        client = self._client
        if not client:
            return False
        info = client.publish(
            f"device/{self._serial_number}/request",
            json.dumps(payload),
            qos=1,
        )
        _forget_sent(client, info.mid)
        return info.rc != mqtt.MQTT_ERR_NO_CONN

    def _set_connected(self, connected: bool) -> None:
        with self._state_lock:
            self.state = replace(self.state, connected=connected)

    def _on_connect(self, client: mqtt.Client, userdata: object, flags: dict[str, int], rc: int) -> None:
        if rc == 0:
            self._set_connected(True)
            logger.info("Bambu %s: MQTT connected", self._ip)
            client.subscribe(f"device/{self._serial_number}/report", qos=1)
            self.request_status_update()
        else:
            self._set_connected(False)
            try:
                reason = mqtt.connack_string(rc)
            except Exception:
                reason = str(rc)
            logger.warning(
                "Bambu %s: MQTT connection refused (rc=%s: %s) — check the access code/serial, "
                "or the printer's single LAN connection may be held by another app (Bambu Studio/Handy).",
                self._ip, rc, reason,
            )

    def _on_disconnect(self, client: mqtt.Client, userdata: object, rc: int) -> None:
        self._set_connected(False)
        if rc != 0:
            logger.warning("Bambu %s: MQTT disconnected unexpectedly (rc=%s)", self._ip, rc)

    def control_endpoint(self) -> tuple[str, int]:
        return (self._ip, MQTT_PORT)

    def _on_message(self, client: mqtt.Client, userdata: object, msg: mqtt.MQTTMessage) -> None:
        try:
            data = json.loads(msg.payload)
        except Exception:
            return
        self._handle_message(data)

    def _handle_message(self, raw_data: dict) -> None:
        who = f"Bambu {self._ip}"
        report, data = decode_payload(BambuReport, raw_data, printer=who, warnings=self._payload_warnings,
                                       drop_item_on=_is_tray_id)
        if report is None or report.print is None:
            return
        pm: BambuPrint = report.print
        p = data["print"]                                 # the cleaned dict: the fields that failed are gone
        self._take_slot_reply(p)
        with self._topology_lock:
            before = deepcopy(self._topology_report)
            for key in ('nozzle_diameter', 'vt_tray'):
                if key in p:
                    self._topology_report[key] = p[key]
            if isinstance(p.get('ams'), dict) and 'ams' in p['ams']:
                self._topology_report['ams'] = p['ams']
                self._topology_received.set()
            changed = before != self._topology_report
        if changed:
            self.notify_topology_changed()
        # The message is applied to a copy that then replaces `self.state`: other threads (API reads, the callbacks scheduled below)
        # hold a whole snapshot, never one that changes under them.
        with self._state_lock:
            prev_state, first_state = self.state.state, not self._state_reported
            state = replace(self.state)
            if present(pm, "gcode_state"):
                self._state_reported = True
                state.state = {
                    "IDLE": NormState.IDLE,
                    "RUNNING": NormState.RUNNING,
                    "PAUSE": NormState.PAUSE,
                    "FINISH": NormState.FINISH,
                    "FAILED": NormState.FAILED,
                }.get(pm.gcode_state, NormState.UNKNOWN)
            if pm.hms is not None:
                state.hms_errors = pm.hms            # present = the full current list (empty list = all cleared)
            if present(pm, "stg_cur"):
                state.stg_cur = pm.stg_cur
            if present(pm, "subtask_name"):
                state.current_print = pm.subtask_name
            if present(pm, "mc_percent"):
                state.progress = pm.mc_percent
            if present(pm, "mc_remaining_time"):
                state.remaining_time = pm.mc_remaining_time
            if present(pm, "layer_num"):
                state.layer_num = pm.layer_num
            if present(pm, "total_layer_num"):
                state.total_layers = pm.total_layer_num
            temps: dict = {}
            if present(pm, "nozzle_temper"):
                temps["nozzle"] = pm.nozzle_temper
            if present(pm, "bed_temper"):
                temps["bed"] = pm.bed_temper
            if present(pm, "chamber_temper"):
                temps["chamber"] = pm.chamber_temper
            if temps:
                state.temperatures = {**state.temperatures, **temps}      # a partial report keeps the other heaters' last readings
            # Fans report as 0–15 gears; scale to a 0–100 percentage.
            if present(pm, "cooling_fan_speed"):
                state.fan_model = round(pm.cooling_fan_speed / 15 * 100)
            if present(pm, "big_fan1_speed"):
                state.fan_aux = round(pm.big_fan1_speed / 15 * 100)
            if present(pm, "big_fan2_speed"):
                state.fan_box = round(pm.big_fan2_speed / 15 * 100)

            # AMS: parse trays into loaded-filament dicts and notify on change.
            ams_changed = False
            if "ams" in p or "vt_tray" in p:
                new_trays = self._parse_ams(p)
                if new_trays != state.ams_trays:
                    state.ams_trays = new_trays
                    ams_changed = True
                tray_now = pm.ams.tray_now if pm.ams else None
                if tray_now not in (None, "", "255"):
                    try:
                        state.ams_tray_now = int(tray_now)
                    except (TypeError, ValueError):
                        pass

            state.raw_data = data                      # the cleaned message
            self.state = state
        if ams_changed and self._on_filament_change and self._loop:
            import asyncio
            asyncio.run_coroutine_threadsafe(
                self._on_filament_change(state.ams_trays), self._loop
            )
        if self._on_state_change and self._loop:
            import asyncio
            asyncio.run_coroutine_threadsafe(
                self._on_state_change(state), self._loop
            )
        # A printer rests in FINISH after a print, so a first report of FINISH is an old print, not one that just ended. One that Themis
        # started and that ended while it was away is caught by the queue's reconcile, and its plate gate was set before the start.
        # A print started elsewhere that both began and ended unseen looks the same as an old one, so it sets no gate.
        just_finished = state.state == NormState.FINISH and prev_state != NormState.FINISH and not first_state
        if self._on_print_complete and self._loop and just_finished:
            import asyncio
            asyncio.run_coroutine_threadsafe(
                self._on_print_complete(state), self._loop
            )
