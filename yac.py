"""YAC startup: load preferences and establish a radio connection."""

from __future__ import annotations

import configparser
import argparse
import logging
import os
import re
import time
import sys
import tempfile
from pathlib import Path

from modules import debug_clipboard, elecraft_kx2, lang_sel
from modules import elecraft_kx3, icom_7100
from modules.build_info import private_build, yac_version
from modules.ini_settings import IniError
from modules.find_rad import RadioConnection, find_radios
from modules.signal_report import format_s_meter
from modules.icom_profile import CIV_MODELS, SUPPORTED_MODELS, load_profile
from modules import verify_settings, gain_control, power_control, filter_control, ts480_control, mic_gain, agc_control
from modules import speech_processor, split_control, antenna_control, access_control, update_control, wifi_control, setting_selector, offset_control
from modules import kenwood_split, qmx_control, radio_power, ts2000_control


DEBUG_LOG = logging.getLogger("yac")
VERSION = "001"
_yaesu_vfo_side = 0  # FTX-1 CAT: 0=MAIN, 1=SUB. Selection lasts this session.
UP_KEY = "."
DOWN_KEY = ","
_ICOM_VFO_SELECTION: dict[tuple[str, int], int] = {}


def _icom_supported(radio: RadioConnection) -> bool:
    return (
        radio.protocol == "CI-V" and radio.civ_address is not None
        and radio.model_id.casefold() in SUPPORTED_MODELS
    )


def _icom_profile(radio: RadioConnection) -> dict:
    return load_profile(project_root(), radio.model_id.casefold())


def _civ_supported(radio: RadioConnection) -> bool:
    return radio.protocol == "CI-V" and radio.civ_address is not None and radio.model_id.casefold() in CIV_MODELS


def _icom_read(radio: RadioConnection, name: str) -> bytes:
    command = _icom_profile(radio)["commands"]["read"][name]
    return _civ_exchange(radio, command[0], command[1] if len(command) > 1 else None)


def _icom_write(radio: RadioConnection, name: str, data: bytes) -> bytes:
    command = _icom_profile(radio)["commands"]["set"][name]
    return _civ_send(radio, command[0], command[1:] + data)


def _icom_active_vfo(radio: RadioConnection) -> int | None:
    command = _icom_profile(radio)["commands"]["read"].get("vfo_selection")
    if command is None:
        return None
    response = _icom_read(radio, "vfo_selection")
    data = _civ_response_data(response, radio.civ_address, *command)
    return data[0] if data in (b"\x00", b"\x01") else None


def _icom_select_vfo(root: Path, radio: RadioConnection, language: str, *, selected=None) -> str:
    """Select the first VFO/band, then alternate after acknowledgements."""
    key = (radio.port, radio.civ_address)
    if selected is None:
        selected = 1 - _ICOM_VFO_SELECTION[key] if key in _ICOM_VFO_SELECTION else 0
    response = _icom_write(radio, "vfo_b" if selected else "vfo_a", b"")
    acknowledgement = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
    if acknowledgement not in response:
        return _read_label(root, language, "l072", "NOT Understood.")
    if ("vfo_selection" in _icom_profile(radio)["commands"]["read"]
            and _icom_active_vfo(radio) != selected):
        return _radio_error(root, radio, language)
    _ICOM_VFO_SELECTION[key] = selected
    frequency = _current_frequency(root, radio)
    mode = _current_mode(radio)
    if frequency is None or mode is None:
        return _radio_error(root, radio, language)
    labels = _icom_profile(radio).get("vfo_labels", ["VFO A", "VFO B"])
    return f"{labels[selected]} {frequency} {_spoken_mode(mode, root, language)}"


def _ftx1(radio: RadioConnection) -> bool:
    return radio.protocol == "CAT" and radio.manufacturer_key == "yaesu" and radio.model_id == "0840"


def _yaesu_clarifier(radio: RadioConnection) -> bool:
    return (
        radio.protocol == "CAT" and radio.manufacturer_key == "yaesu"
        and radio.model_id in {"0761", "0800", "0840"}
    )


def _configure_debug(root: Path, enabled: bool) -> None:
    """Keep recent diagnostic sessions in the installation's logs directory."""
    from logging.handlers import RotatingFileHandler

    DEBUG_LOG.propagate = False
    if not enabled:
        DEBUG_LOG.setLevel(logging.CRITICAL + 1)
        for handler in DEBUG_LOG.handlers[:]:
            DEBUG_LOG.removeHandler(handler)
            handler.close()
        return
    if DEBUG_LOG.handlers:
        return
    log_directory = root / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_directory / "yac-debug.log", maxBytes=8 * 1024 * 1024,
                                  backupCount=debug_clipboard.BACKUP_COUNT, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    DEBUG_LOG.addHandler(handler)
    DEBUG_LOG.setLevel(logging.DEBUG)
    DEBUG_LOG.info("%s, YAC %s", debug_clipboard.SESSION_MARKER, yac_version(root, VERSION))


def _debug_control(root, language, read_key, watch):
    from modules import chat_int, help_int

    enabled = bool(DEBUG_LOG.handlers)
    while not watch.lost:
        chat_int.show_response(chat_int.label(root, language, 'l612' if enabled else 'l613'))
        key = read_key().casefold()
        if watch.lost or key == 'b':
            chat_int.show_back(root, language)
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h132'))
            continue
        if key == 'c':
            path = root / 'logs' / 'yac-debug.log'
            try:
                log = debug_clipboard.session_text(path)
            except OSError:
                log = ''
            if log and debug_clipboard.copy(log):
                chat_int.show_response(chat_int.label(root, language, 'l614'))
            else:
                label = chat_int.label(root, language, 'l615')
                chat_int.show_response(f'{label}\n{path}' if path.is_file() else label)
            return
        if key != 'j':
            chat_int.show_invalid(root, language)
            continue
        try:
            if not enabled:
                _configure_debug(root, True)
            _set_yac_value(root / 'yac.ini', 'debug', 'off' if enabled else 'on')
        except (IniError, OSError):
            if not enabled:
                _configure_debug(root, False)
            chat_int.show_response(_read_label(root, language, 'l025', 'INI Error'))
            return
        chat_int.show_response(chat_int.label(root, language, 'l613' if enabled else 'l612'))
        if enabled:
            _configure_debug(root, False)
        return


def project_root() -> Path:
    return Path(__file__).resolve().parent


def detect_platform() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform.casefold() or "unknown"


def _read_settings(ini_path: Path) -> dict[str, str]:
    from modules.ini_settings import read_settings
    return read_settings(ini_path)


def _set_yac_value(ini_path: Path, key: str, value: str, **other_values: str) -> None:
    from modules.ini_settings import save_error
    try:
        _write_yac_value(ini_path, key, value, **other_values)
    except (OSError, UnicodeError) as error:
        save_error(ini_path, error)


def _with_yac_value(contents: str, key: str, value: str) -> str:
    newline = "\r\n" if "\r\n" in contents else "\n"
    lines = contents.splitlines(keepends=True)
    start: int | None = None
    end = len(lines)
    setting_line: int | None = None
    for index, line in enumerate(lines):
        header = re.match(r"^[ \t]*\[([^\]]+)\]", line.rstrip("\r\n"))
        if header:
            if start is not None:
                end = index
                break
            if header.group(1).strip().casefold() == "yac":
                start = index
                continue
        if start is not None and re.match(
            rf"^[ \t]*{re.escape(key)}[ \t]*=", line.rstrip("\r\n"), re.IGNORECASE
        ):
            setting_line = index

    if start is None:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        if lines and lines[-1].strip():
            lines.append(newline)
        lines.extend((f"[yac]{newline}", f"{key}={value}{newline}"))
    elif setting_line is not None:
        line = lines[setting_line]
        ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
        prefix = re.match(rf"^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)", line, re.IGNORECASE)
        lines[setting_line] = f"{prefix.group(1)}{value}{ending}"
    else:
        insertion = end
        while insertion > start + 1 and not lines[insertion - 1].strip():
            insertion -= 1
        lines.insert(insertion, f"{key}={value}{newline}")

    return "".join(lines)


def _write_yac_value(ini_path: Path, key: str, value: str, **other_values: str) -> None:
    """Update [yac] values together without rewriting radio profiles."""
    contents = ini_path.read_text(encoding="utf-8-sig") if ini_path.exists() else ""
    for setting, entered in ((key, value), *other_values.items()):
        contents = _with_yac_value(contents, setting, entered)

    ini_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=ini_path.parent,
            prefix=f".{ini_path.name}.", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_file.write(contents)
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, ini_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _ensure_language(root: Path, ini_path: Path, language: str) -> str | None:
    from modules import lang_sel

    if language.casefold() in lang_sel.LANGUAGE_CODES:
        return language.casefold()
    selected = lang_sel.show_language_menu(root)
    if selected is None:
        return None
    lang_sel.set_language(ini_path, selected)
    return selected


def _read_label(root: Path, language: str, label_id: str, fallback: str) -> str:
    try:
        return (root / "lang" / language / "labels" / label_id).read_text(
            encoding="utf-8-sig"
        ).strip()
    except OSError:
        return fallback


def _radio_error(root, radio, language):
    watch = getattr(radio, '_yac_connection_watch', None)
    if watch is not None and watch.report_error():
        return ''  # The recovery announcement includes Radio Error and Reconnecting.
    return _read_label(root, language, 'l050', 'Radio Error')


def _show_welcome(root: Path, language: str, call: str) -> None:
    name = call.strip() or _read_label(root, language, "l105", "Radio Ham")
    greeting = _read_label(root, language, "l104", "Welcome {name}")
    version = _read_label(root, language, "l106", "Version {version}")
    print(greeting.format(name=name))
    print("Yet Another Controller?")
    print(version.format(version=yac_version(root, VERSION)))
    if private := private_build(root):
        print(private)
    sys.stdout.flush()


def _choose_radio(
    radios: list[RadioConnection], root: Path, language: str
) -> RadioConnection | None:
    """Use the only discovered radio, or ask which discovered profile to use."""
    from modules import lang_sel, help_int

    if not radios:
        return None
    if len(radios) == 1:
        return radios[0]

    print(_read_label(
        root, language, "l026",
        "Which Radio?",
    ))
    for index, radio in enumerate(radios, 1):
        print(f"{index}. {radio.model_name} ({radio.port}, {radio.baudrate} baud)")

    prompt = _read_label(root, language, "l027", "Profile?")
    help_hint = _read_label(root, language, "l074", "h: Help")
    chosen: RadioConnection | None = None
    while True:
        try:
            print(help_hint)
            print(prompt, flush=True)
            entered = lang_sel.read_key()
        except (EOFError, OSError, RuntimeError):
            break
        if entered.casefold() == "q":
            break
        if entered.casefold() == "h":
            print(help_int.get_help(root, language, "h030"))
            continue
        if not entered.isdecimal():
            continue
        number = int(entered)
        if 1 <= number <= len(radios):
            chosen = radios[number - 1]
            print(f"{number}. {chosen.model_name}", flush=True)
            break

    for radio in radios:
        if radio is not chosen:
            radio.close()
    return chosen


MODE_LABELS = {
    "1": "LSB", "2": "USB", "3": "CW-U", "4": "FM", "5": "AM",
    "6": "RTTY-L", "7": "CW-L", "8": "DATA-L", "9": "RTTY-U",
    "A": "DATA-FM", "B": "FM-N", "C": "DATA-U", "D": "AM-N",
    "E": "PSK", "F": "DATA-FM-N", "H": "C4FM-DN", "I": "C4FM-VW",
}
KENWOOD_MODE_LABELS = {
    "1": "LSB", "2": "USB", "3": "CW", "4": "FM", "5": "AM",
    "6": "RTTY", "7": "CW-R", "9": "RTTY-R",
}

CTCSS_TONES = (
    "67.0", "69.3", "71.9", "74.4", "77.0", "79.7", "82.5", "85.4",
    "88.5", "91.5", "94.8", "97.4", "100.0", "103.5", "107.2", "110.9",
    "114.8", "118.8", "123.0", "127.3", "131.8", "136.5", "141.3", "146.2",
    "151.4", "156.7", "159.8", "162.2", "165.5", "167.9", "171.3", "173.8",
    "177.3", "179.9", "183.5", "186.2", "189.9", "192.8", "196.6", "199.5",
    "203.5", "206.5", "210.7", "218.1", "225.7", "229.1", "233.6", "241.8",
    "250.3", "254.1",
)
ICOM_DCS_CODES = {
    23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54, 65, 71, 72, 73, 74, 114,
    115, 116, 122, 125, 131, 132, 134, 143, 145, 152, 155, 156, 162, 165,
    172, 174, 205, 212, 223, 225, 226, 243, 244, 245, 246, 251,
    252, 255, 261, 263, 265, 266, 271, 274, 306, 311, 315, 325, 331, 332,
    343, 346, 351, 356, 364, 365, 371, 411, 412, 413, 423, 431,
    432, 445, 446, 452, 454, 455, 462, 464, 465, 466, 503,
    506, 516, 523, 526, 532, 546, 565, 606, 612, 624, 627, 631, 632, 654,
    662, 664, 703, 712, 723, 731, 732, 734, 743, 754,
}
TS590_CTCSS = (
    "67.0", "69.3", "71.9", "74.4", "77.0", "79.7", "82.5", "85.4", "88.5", "91.5",
    "94.8", "97.4", "100.0", "103.5", "107.2", "110.9", "114.8", "118.8", "123.0",
    "127.3", "131.8", "136.5", "141.3", "146.2", "151.4", "156.7", "162.2", "167.9", "173.8",
    "179.9", "186.2", "192.8", "203.5", "206.5", "210.7", "218.1", "225.7", "229.1",
    "233.6", "241.8", "250.3", "254.1",
)
TS2000_CTCSS = tuple(tone for tone in TS590_CTCSS if tone not in {"69.3", "206.5", "229.1", "254.1"})


def _cat_exchange(radio: RadioConnection, command: str) -> str:
    if elecraft_kx3.is_trial(radio) and command not in elecraft_kx3.READS:
        DEBUG_LOG.warning("KX3 read-only test blocked CAT command %r", command)
        return ""
    """Send a CAT command and return its semicolon-terminated response."""
    stream = getattr(radio, "_decoder_cat", None)
    if stream is not None:
        return stream.exchange(command)
    serial = radio.serial
    DEBUG_LOG.debug("CAT TX port=%s baud=%s command=%r", radio.port, radio.baudrate, command)
    serial.reset_input_buffer()
    serial.write(command.encode("ascii"))
    serial.flush()
    response = bytearray()
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        waiting = getattr(serial, "in_waiting", 0)
        chunk = serial.read(min(waiting, 128) if waiting else 1)
        if chunk:
            response.extend(chunk)
            if b";" in response:
                break
    DEBUG_LOG.debug("CAT RX port=%s bytes=%r", radio.port, bytes(response))
    if command == "DS;" and radio.manufacturer_key == "elecraft":
        return response.decode("latin-1")
    return response.decode("ascii", errors="ignore").upper()


def _frequency_mhz(digits: str) -> str | None:
    if not digits.isdigit():
        return None
    hz = int(digits)
    if hz <= 0:
        return None
    mhz = f"{hz / 1_000_000:.6f}".rstrip("0").rstrip(".")
    return mhz


def _radio_command_file(root: Path, radio: RadioConnection, group: str, key: str) -> Path | None:
    """Resolve an operation file: model override first, then common default."""
    candidates = (
        root / radio.radio_id_path / group / key,
        root / radio.common_command_path / group / key,
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _civ_exchange(radio: RadioConnection, command: int, subcommand: int | None = None,
                  *, data: bytes = b"") -> bytes:
    """Issue one read-only CI-V request and return its response frame."""
    if icom_7100.is_trial(radio) and (data or (command, subcommand) not in icom_7100.READS):
        DEBUG_LOG.warning("IC-7100 trial blocked CI-V command %02X", command)
        return b""
    if radio.civ_address is None:
        return b""
    request = bytearray((0xFE, 0xFE, radio.civ_address, 0xE0, command))
    if subcommand is not None:
        request.append(subcommand)
    request.extend(data)
    request.append(0xFD)
    serial = radio.serial
    DEBUG_LOG.debug("CI-V TX port=%s frame=%s", radio.port, request.hex(" ").upper())
    serial.reset_input_buffer()
    serial.write(bytes(request))
    serial.flush()
    response = bytearray()
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        waiting = getattr(serial, "in_waiting", 0)
        chunk = serial.read(min(waiting, 128) if waiting else 1)
        if chunk:
            response.extend(chunk)
            acknowledgement = bytes((0xFE, 0xFE, 0xE0, radio.civ_address))
            if (
                _civ_response_data(bytes(response), radio.civ_address, command, subcommand) is not None
                or acknowledgement + b"\xFA\xFD" in response
            ):
                break
    DEBUG_LOG.debug("CI-V RX port=%s frame=%s", radio.port, bytes(response).hex(" ").upper())
    return bytes(response)


def _civ_send(radio: RadioConnection, command: int, data: bytes) -> bytes:
    """Send a CI-V command with a data area and return the radio response."""
    if icom_7100.is_trial(radio):
        DEBUG_LOG.warning("IC-7100 trial blocked CI-V write %02X", command)
        return b""
    if radio.civ_address is None:
        return b""
    request = bytearray((0xFE, 0xFE, radio.civ_address, 0xE0, command))
    request.extend(data)
    request.append(0xFD)
    serial = radio.serial
    DEBUG_LOG.debug("CI-V TX port=%s frame=%s", radio.port, request.hex(" ").upper())
    serial.reset_input_buffer()
    serial.write(bytes(request))
    serial.flush()
    response = bytearray()
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        waiting = getattr(serial, "in_waiting", 0)
        chunk = serial.read(min(waiting, 128) if waiting else 1)
        if chunk:
            response.extend(chunk)
            acknowledgement = bytes((0xFE, 0xFE, 0xE0, radio.civ_address))
            if (
                acknowledgement + b"\xFB\xFD" in response
                or acknowledgement + b"\xFA\xFD" in response
            ):
                break
    DEBUG_LOG.debug("CI-V RX port=%s frame=%s", radio.port, bytes(response).hex(" ").upper())
    return bytes(response)


def _civ_response_data(
    response: bytes, address: int, command: int, subcommand: int | None = None
) -> bytes | None:
    marker = bytes((0xFE, 0xFE, 0xE0, address, command))
    start = response.find(marker)
    if start < 0:
        return None
    start += len(marker)
    if subcommand is not None:
        if start >= len(response) or response[start] != subcommand:
            return None
        start += 1
    end = response.find(b"\xFD", start)
    if end < 0:
        return None
    data = response[start:end]
    if data[:1] in (b"\xFA", b"\xFB"):
        return None
    return data


def _civ_bcd_frequency(data: bytes | None) -> str | None:
    if data is None or len(data) != 5:
        return None
    # CI-V frequency digits are packed BCD and sent least-significant byte first.
    digits = "".join(f"{byte:02X}" for byte in reversed(data))
    if not digits.isdigit():
        return None
    return _frequency_mhz(digits)


def _tone_radio_kind(radio: RadioConnection) -> str | None:
    if radio.protocol == "CI-V" and radio.model_id.casefold() == "ic-7110":
        return "ic7110"
    if radio.protocol == "CI-V" and radio.model_id.casefold() in {"ic-705", "ic-9700"}:
        return "ic9700" if radio.model_id.casefold() == "ic-9700" else "ic705"
    if radio.protocol == "CI-V" and radio.model_id.casefold() in {"ic-7600", "ic-7610"}:
        return "icom_separate_tone"
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        if radio.model_id in {"0761", "0800", "0840"}:
            return "ftx1" if radio.model_id == "0840" else "ftdx10"
    if radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        if radio.model_id == "019":
            return "ts2000"
        if radio.model_id == "023":
            return "ts590"
    if ts480_control.variant(sys.modules[__name__], radio) is not None:
        return "ts480"
    return None


def _tone_band_supported(kind: str, frequency: str | None) -> bool:
    try:
        hz = int(round(float(frequency or "0") * 1_000_000))
    except ValueError:
        return False
    # Repeater-tone functions are intended for FM VHF/UHF, and 10/6 m on these rigs.
    if kind in {"ftdx10", "icom_separate_tone"}:
        return 28_000_000 <= hz <= 29_700_000 or 50_000_000 <= hz <= 54_000_000
    if kind == "ic7110":
        return (28_000_000 <= hz <= 29_700_000 or 50_000_000 <= hz <= 54_000_000
                or 70_000_000 <= hz <= 70_500_000 or 144_000_000 <= hz <= 148_000_000
                or 430_000_000 <= hz <= 450_000_000)
    if kind == "ts2000":
        return (28_000_000 <= hz <= 29_700_000 or 50_000_000 <= hz <= 54_000_000
                or 144_000_000 <= hz <= 148_000_000 or 430_000_000 <= hz <= 450_000_000
                or 1_240_000_000 <= hz <= 1_300_000_000)
    if kind == "ic9700":
        return (144_000_000 <= hz <= 148_000_000
                or 430_000_000 <= hz <= 450_000_000
                or 1_240_000_000 <= hz <= 1_300_000_000)
    if kind == "ts590":
        return 28_000_000 <= hz <= 29_700_000
    if kind == "ts480":
        return (28_000_000 <= hz <= 29_700_000
                or 50_000_000 <= hz <= 54_000_000)
    if kind == "ftx1":
        return (
            28_000_000 <= hz <= 29_700_000
            or 50_000_000 <= hz <= 54_000_000
            or 144_000_000 <= hz <= 148_000_000
            or 430_000_000 <= hz <= 450_000_000
        )
    return (
        28_000_000 <= hz <= 29_700_000
        or 50_000_000 <= hz <= 54_000_000
        or 144_000_000 <= hz <= 148_000_000
        or 420_000_000 <= hz <= 450_000_000
    )


def _tone_value(value: str, allow_dcs: bool, selection: str | None = None) -> tuple[str, str] | None:
    if selection is not None:
        if selection in {"DCS", "DCS N", "DCS I"}:
            if not allow_dcs or re.fullmatch(r"[0-7]{3}", value) is None:
                return None
            return (selection, value) if int(value) in ICOM_DCS_CODES else None
        if selection != "CTCSS" or re.fullmatch(r"[0-9]{2,3}(?:\.[0-9])?", value) is None:
            return None
        if len(value) > 5:
            return None
        tone = f"{float(value):.1f}"
        return ("CTCSS", tone) if tone in CTCSS_TONES else None
    normalized = value.strip().upper().replace("HZ", "").strip().replace(",", ".")
    if normalized.startswith("D"):
        digits = normalized[1:]
        if not allow_dcs or len(digits) != 3 or not digits.isdigit():
            return None
        code = int(digits)
        if code not in ICOM_DCS_CODES:
            return None
        return "DCS", f"{code:03d}"
    try:
        tone = f"{float(normalized):.1f}"
    except ValueError:
        return None
    if tone not in CTCSS_TONES:
        return None
    return "CTCSS", tone


class ToneCommandFileError(Exception):
    """A required tone command definition is missing or malformed."""


def _tone_command(
    radio: RadioConnection, kind: str, tone_kind: str, value: str, target: str,
) -> bool:
    """Apply a validated tone to a supported radio; target is TX or Both."""
    if kind == "ts2000":
        if tone_kind == "CTCSS":
            register, switch = ("TN", "TO") if target == "TX" else ("CN", "CT")
            number = f"{TS2000_CTCSS.index(value) + 1:02d}"
        elif tone_kind == "DCS" and target == "Both":
            register, switch = "QC", "DQ"
            number = f"{sorted(ICOM_DCS_CODES).index(int(value)):03d}"
        else:
            return False
        return ts2000_control.set_tone(sys.modules[__name__], radio, register, switch, number)
    if tone_kind == "CTCSS":
        tone_index = CTCSS_TONES.index(value)
        if kind in {"ts590", "ts480"}:
            # TS-590's CN/TN list has 42 entries, with its own numbering.
            if value not in TS590_CTCSS:
                return False
            index = TS590_CTCSS.index(value)
            if target == "TX":
                _cat_exchange(radio, f"TN{index:02d};")
                _cat_exchange(radio, "CT0;")
                _cat_exchange(radio, "TO1;")
                return (
                    f"TN{index:02d};" in _cat_exchange(radio, "TN;")
                    and "CT0;" in _cat_exchange(radio, "CT;")
                    and "TO1;" in _cat_exchange(radio, "TO;")
                )
            _cat_exchange(radio, f"CN{index:02d};")
            _cat_exchange(radio, "TO0;")
            _cat_exchange(radio, "CT1;")
            return (
                f"CN{index:02d};" in _cat_exchange(radio, "CN;")
                and "TO0;" in _cat_exchange(radio, "TO;")
                and "CT1;" in _cat_exchange(radio, "CT;")
            )
        if kind == "ftdx10":
            side = 1 if _yaesu_vfo_side and _ftx1(radio) else 0
            _cat_exchange(radio, f"CN{side}0{tone_index:03d};")
            _cat_exchange(radio, f"CT{side}{2 if target == 'TX' else 1};")
            return (
                re.search(rf"CN{side}0{tone_index:03d};", _cat_exchange(radio, f"CN{side}0;")) is not None
                and re.search(rf"CT{side}{2 if target == 'TX' else 1};", _cat_exchange(radio, f"CT{side};")) is not None
            )
        if kind == "ftx1":
            side = 1 if _yaesu_vfo_side else 0
            _cat_exchange(radio, f"CN{side}0{tone_index:03d};")
            _cat_exchange(radio, f"CT{side}{1 if target == 'TX' else 2};")
            return (
                re.search(rf"CN{side}0{tone_index:03d};", _cat_exchange(radio, f"CN{side}0;")) is not None
                and re.search(rf"CT{side}{1 if target == 'TX' else 2};", _cat_exchange(radio, f"CT{side};")) is not None
            )
        if kind == "icom_separate_tone":
            ack = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
            tone = bytes.fromhex(f"{int(round(float(value) * 10)):04d}")
            both = target == "Both"
            fields = [(0x1B, 0x00, tone)]
            if both:
                fields.append((0x1B, 0x01, tone))
            fields.extend([(0x16, 0x42, b"\x00" if both else b"\x01"),
                           (0x16, 0x43, b"\x01" if both else b"\x00")])
            for command, sub, payload in fields:
                if ack not in _civ_send(radio, command, bytes((sub,)) + payload):
                    return False
            for command, sub, payload in fields:
                actual = _civ_response_data(_civ_exchange(radio, command, sub),
                                            radio.civ_address, command, sub)
                if actual != (b"\x00" + payload if command == 0x1B else payload):
                    return False
            return True
        if kind in {"ic705", "ic9700", "ic7110"}:
            ack = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
            digits = f"{int(round(float(value) * 10)):04d}"
            data = bytes((0x00, int(digits[:2], 16), int(digits[2:], 16)))
            setting = data[1:] if kind == "ic7110" else data
            first = _civ_send(radio, 0x1B, bytes((0x00,)) + setting)
            second = _civ_send(radio, 0x1B, bytes((0x01,)) + setting) if target == "Both" else first
            mode = 0x01 if target == "TX" else 0x02
            third = _civ_send(radio, 0x16, bytes((0x5D, mode)))
            actual = _civ_response_data(_civ_exchange(radio, 0x16, 0x5D), radio.civ_address, 0x16, 0x5D)
            tx = _civ_response_data(_civ_exchange(radio, 0x1B, 0x00), radio.civ_address, 0x1B, 0x00)
            rx = _civ_response_data(_civ_exchange(radio, 0x1B, 0x01), radio.civ_address, 0x1B, 0x01) if target == 'Both' else data
            return ack in first and ack in second and ack in third and actual == bytes((mode,)) and tx == data and rx == data
    else:
        code = int(value)
        code_index = sorted(ICOM_DCS_CODES).index(code)
        inverted = tone_kind == "DCS I"
        if kind == "ftx1":
            if target == "TX":
                return False
            side = 1 if _yaesu_vfo_side else 0
            template = _radio_command_file(project_root(), radio, "set", "dcs_polarity")
            query = _radio_command_file(project_root(), radio, "read", "dcs_polarity")
            if template is None or query is None:
                raise ToneCommandFileError()
            try:
                template_text = template.read_text(encoding="ascii").strip()
                query_text = query.read_text(encoding="ascii").strip()
                if not all(token in template_text for token in ("{menu}", "{polarity}")) or "{menu}" not in query_text:
                    raise ToneCommandFileError()
                commands = [
                    (menu, template_text.format(menu=menu, polarity=int(inverted)), query_text.format(menu=menu))
                    for menu in ("010323", "010324")
                ]
            except (OSError, UnicodeError, ValueError, KeyError, IndexError) as error:
                raise ToneCommandFileError() from error
            # EX menu 01/03/23 and 24: receive and transmit DCS polarity.
            for menu, command, query_command in commands:
                _cat_exchange(radio, command)
                answer = _cat_exchange(radio, query_command)
                if f"EX{menu}{int(inverted)};" not in answer:
                    return False
            _cat_exchange(radio, f"CN{side}1{code_index:03d};")
            _cat_exchange(radio, f"CT{side}3;")
            return (
                re.search(rf"CN{side}1{code_index:03d};", _cat_exchange(radio, f"CN{side}1;")) is not None
                and re.search(rf"CT{side}3;", _cat_exchange(radio, f"CT{side};")) is not None
            )
        if kind in {"ic705", "ic9700", "ic7110"}:
            ack = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
            # 1B 02: TX polarity in the high nibble, RX in the low nibble.
            polarity = 0x11 if inverted else 0x00
            if target == "TX":
                current = _civ_response_data(_civ_exchange(radio, 0x1B, 0x02), radio.civ_address, 0x1B, 0x02)
                if current is None or len(current) != 3:
                    return False
                if current[0] not in {0x00, 0x01, 0x10, 0x11}:
                    return False
                polarity = (current[0] & 0x01) | (0x10 if inverted else 0x00)
            payload = bytes((0x02, polarity, int(value[0]), int(value[1:3], 16)))
            first = _civ_send(radio, 0x1B, payload)
            mode = 0x06 if target == "TX" else 0x03
            second = _civ_send(radio, 0x16, bytes((0x5D, mode)))
            actual = _civ_response_data(_civ_exchange(radio, 0x16, 0x5D), radio.civ_address, 0x16, 0x5D)
            dcs = _civ_response_data(_civ_exchange(radio, 0x1B, 0x02), radio.civ_address, 0x1B, 0x02)
            return ack in first and ack in second and actual == bytes((mode,)) and dcs == payload[1:]
    return False


def _set_tone(
    root: Path, radio: RadioConnection, language: str, raw_value: str, target: str,
    selection: str | None = None,
) -> str:
    kind = _tone_radio_kind(radio)
    if kind is None:
        return _read_label(root, language, "l129", "Not Supported")
    frequency = _current_frequency(root, radio)
    if _current_mode(radio) != "FM" or not _tone_band_supported(kind, frequency):
        return _read_label(root, language, "l129", "Not Supported")
    selected = _tone_value(raw_value, kind in {"ftx1", "ic705", "ic9700", "ic7110", "ts2000"}, selection)
    if selected is None:
        return _read_label(root, language, "l356", "Invalid tone/code. h: help")
    tone_kind, value = selected
    if kind == "ts2000":
        if tone_kind == "CTCSS" and value not in TS2000_CTCSS:
            return _read_label(root, language, "l356", "Invalid")
        if tone_kind != "CTCSS" and (tone_kind != "DCS" or target != "Both"):
            return _read_label(root, language, "l129", "Not Supported")
    if kind in {"ts590", "ts480"} and tone_kind == "CTCSS" and value not in TS590_CTCSS:
        return _read_label(root, language, "l356", "Invalid")
    if kind == "ftx1" and tone_kind != "CTCSS" and target == "TX":
        return _read_label(root, language, "l129", "Not Supported")
    try:
        success = _tone_command(radio, kind, tone_kind, value, target)
    except ToneCommandFileError:
        return _read_label(root, language, "l053", "Cmd File Error")
    except Exception:
        DEBUG_LOG.exception("Tone command failed model=%s value=%s target=%s", radio.model_id, value, target)
        success = False
    if not success:
        return _radio_error(root, radio, language)
    target_label = _read_label(root, language, "l103" if target == "Both" else "l102", target)
    return f"{tone_kind} {value}{' Hz' if tone_kind == 'CTCSS' else ''} {target_label}"


def _edit_tone(selection: str, initial: str = "") -> tuple[str, str]:
    """Edit a restricted numeric field and return the action and current text."""
    from modules import name_call_sel

    previous_settings = None
    if os.name != "nt":
        if not sys.stdin.isatty():
            raise RuntimeError("Tone entry requires an interactive terminal.")
        import termios
        import tty
        descriptor = sys.stdin.fileno()
        previous_settings = termios.tcgetattr(descriptor)
        tty.setraw(descriptor)
    buffer = list(initial)
    cursor = len(buffer)
    limit = 5 if selection == "CTCSS" else 3
    sys.stdout.write("\n")
    drawn = 0
    try:
        drawn = name_call_sel._draw_input(buffer, cursor, drawn)
        while True:
            key = name_call_sel._read_edit_key()
            if key.casefold() in {"i", "h", "q"} or key == "enter":
                return key.casefold(), "".join(buffer)
            if key == "left":
                cursor = max(0, cursor - 1)
            elif key == "right":
                cursor = min(len(buffer), cursor + 1)
            elif key == "home":
                cursor = 0
            elif key == "end":
                cursor = len(buffer)
            elif key == "backspace":
                if cursor:
                    cursor -= 1
                    del buffer[cursor]
            elif key == "delete":
                if cursor < len(buffer):
                    del buffer[cursor]
            elif len(key) == 1 and len(buffer) < limit:
                if key in "0123456789" or (key == "." and selection == "CTCSS" and "." not in buffer):
                    buffer.insert(cursor, key)
                    cursor += 1
            drawn = name_call_sel._draw_input(buffer, cursor, drawn)
    finally:
        if previous_settings is not None:
            termios.tcsetattr(descriptor, termios.TCSADRAIN, previous_settings)


def _tone_control(root: Path, radio: RadioConnection, language: str, call: str) -> None:
    from modules import chat_int, help_int, lang_sel

    kind = _tone_radio_kind(radio)
    if kind is None:
        chat_int.show_response(_read_label(root, language, "l129", "Not Supported"))
        return
    from modules import tone_status
    if kind == "ts2000" and _current_mode(radio) != "FM":
        chat_int.show_response(_read_label(root, language, "l129", "Not Supported"))
        return
    current = tone_status.report(sys.modules[__name__], root, radio, language, mode="FM")
    chat_int.show_response(current or _read_label(root, language, "l408", "Off"))
    selections = ("CTCSS", "DCS N", "DCS I") if kind in {"ftx1", "ic705", "ic9700", "ic7110"} else ("CTCSS",)
    if kind == "ts2000":
        selections = ("CTCSS", "DCS")
    labels = {"CTCSS": "l096", "DCS N": "l099", "DCS I": "l100"}
    index = 0
    value = ""
    while True:
        selection = selections[index]
        chat_int.show_response(_read_label(root, language, labels[selection], selection) if selection in labels else selection)
        action, value = _edit_tone(selection, value)
        if action == "q":
            sys.stdout.write("\n")
            chat_int.show_invalid(root, language)
            continue
        if action == "i":
            chat_int.show_request(call, action)
            index = (index + 1) % len(selections)
            value = ""
            continue
        if action == "h":
            chat_int.show_request(call, action)
            chat_int.show_response(help_int.get_help(root, language, "h004"))
            sys.stdout.write("\n")
            continue
        if not value:
            sys.stdout.write("\n")
            chat_int.show_back(root, language)
            return
        parsed = _tone_value(value, len(selections) > 1, selection)
        if (parsed is None or (kind in {"ts590", "ts480"} and parsed[1] not in TS590_CTCSS)
                or (kind == "ts2000" and selection == "CTCSS" and parsed[1] not in TS2000_CTCSS)):
            sys.stdout.write("\n")
            chat_int.show_response(_read_label(root, language, "l356", "Invalid tone/code. h: help"))
            sys.stdout.write("\n")
            continue
        sys.stdout.write("\n")
        automatic_both = kind in {"ftx1", "ts2000"} and selection != "CTCSS"
        while True:
            if automatic_both:
                key = "b"
            else:
                chat_int.show_response(_read_label(root, language, "l101", "TX/Both: t/b"))
                key = lang_sel.read_key().casefold()
            if key in {"\r", "\n", "enter"}:
                chat_int.show_back(root, language)
                return
            if key == "q":
                chat_int.show_invalid(root, language)
                continue
            if key not in {"t", "b", "h", "i"}:
                continue
            if not automatic_both:
                chat_int.show_request(call, key)
            if key == "h":
                chat_int.show_response(help_int.get_help(root, language, "h004"))
                sys.stdout.write("\n")
                continue
            if key == "i":
                index = (index + 1) % len(selections)
                value = ""
                break
            target = "TX" if key == "t" else "Both"
            response = _set_tone(root, radio, language, value, target, selection)
            chat_int.show_response(response)
            target_label = _read_label(root, language, "l103" if key == "b" else "l102", target)
            expected = f"{selection} {parsed[1]}{' Hz' if selection == 'CTCSS' else ''} {target_label}"
            if response == expected:
                return
            sys.stdout.write("\n")
            break


def _icom_offset_hz(radio: RadioConnection) -> int | None:
    """Read the Icom shared RIT/XIT offset in signed hertz."""
    if radio.civ_address is None:
        return None
    response = _icom_read(radio, "offset")
    data = _civ_response_data(response, radio.civ_address, 0x21, 0x00)
    if data is None or len(data) != 3:
        return None
    if any(value >> 4 > 9 or value & 0x0F > 9 for value in data[:2]):
        return None
    magnitude = int("".join(f"{value:02X}" for value in reversed(data[:2])))
    if data[2] not in (0x00, 0x01):
        return None
    return -magnitude if data[2] == 0x01 else magnitude


def _icom_clarifier_enabled(radio: RadioConnection, subcommand: int) -> bool | None:
    if radio.civ_address is None:
        return None
    if subcommand == 0x02 and not _icom_profile(radio).get("supports_xit", True):
        return False
    response = _icom_read(radio, "rit" if subcommand == 0x01 else "xit")
    data = _civ_response_data(response, radio.civ_address, 0x21, subcommand)
    if data is None or len(data) != 1 or data[0] not in (0x00, 0x01):
        return None
    return bool(data[0])


def _yaesu_offset_state(radio: RadioConnection, *, side: int | None = None) -> tuple[int, bool, bool] | None:
    side = (_yaesu_vfo_side if side is None else side) if _ftx1(radio) else 0
    response = _cat_exchange(radio, f"CF{side}01;")
    match = re.search(rf"CF{side}01([+-])(\d{{4}});", response)
    if not match:
        return None
    magnitude = int(match.group(2))
    offset = -magnitude if match.group(1) == "-" else magnitude
    response = _cat_exchange(radio, f"CF{side}00;")
    match = re.search(rf"CF{side}00([01])([01])000;", response)
    if not match:
        return None
    return offset, match.group(1) == "1", match.group(2) == "1"


def _set_icom_offset(radio: RadioConnection, offset_hz: int) -> None:
    magnitude = abs(offset_hz)
    digits = f"{magnitude:04d}"
    payload = bytes((
        int(digits[2:4], 16),
        int(digits[0:2], 16),
        0x01 if offset_hz < 0 else 0x00,
    ))
    _icom_write(radio, "offset", payload)


def _set_icom_clarifier_enabled(
    radio: RadioConnection, subcommand: int, enabled: bool,
) -> None:
    if subcommand == 0x02 and not _icom_profile(radio).get("supports_xit", True):
        return
    _icom_write(radio, "rit" if subcommand == 0x01 else "xit", bytes((int(enabled),)))


def _set_yaesu_offset(radio: RadioConnection, offset_hz: int) -> None:
    side = _yaesu_vfo_side if _ftx1(radio) else 0
    sign = "-" if offset_hz < 0 else "+"
    _cat_exchange(radio, f"CF{side}01{sign}{abs(offset_hz):04d};")


def _zero_offsets(radio: RadioConnection) -> bool:
    """Start a clarifier adjustment session with receive and transmit at zero."""
    if radio.protocol == "CAT" and radio.model_id == "020":
        return ts480_control.zero_offsets(sys.modules[__name__], radio)
    if _icom_supported(radio):
        _set_icom_offset(radio, 0)
        return _icom_offset_hz(radio) == 0
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        state = _yaesu_offset_state(radio)
        if state is None:
            return False
        _set_yaesu_offset(radio, 0)
        actual = _yaesu_offset_state(radio)
        return actual is not None and actual[0] == 0
    return False


def _set_yaesu_clarifier_state(
    radio: RadioConnection, receive: bool, transmit: bool,
    *, side: int | None = None,
) -> None:
    side = (_yaesu_vfo_side if side is None else side) if _ftx1(radio) else 0
    _cat_exchange(radio, f"CF{side}00{int(receive)}{int(transmit)}000;")


def _civ_frequency_bytes(hz: int) -> bytes:
    """Encode a CI-V frequency as five little-endian packed BCD bytes."""
    digits = f"{hz:010d}"
    return bytes(int(digits[index:index + 2], 16) for index in range(8, -1, -2))


def _icom_band_mode(hz: int) -> int:
    """Choose a useful default mode from the requested HF/VHF/UHF segment."""
    mhz = hz / 1_000_000
    # Requested HF convention: 160 m through 30 m LSB, 20 m through 6 m USB.
    if mhz < 14:
        return 0x00  # LSB
    if 50 <= mhz <= 54:
        # Region 1 FM/DV gateways, repeater and simplex channel segments.
        if 50.540 <= mhz < 50.580 or 50.700 <= mhz < 50.900 \
                or 51.200 <= mhz < 51.400 \
                or 51.410 <= mhz < 51.600 or 51.810 <= mhz < 52.000:
            return 0x05  # FM
        return 0x01  # USB for SSB/all-mode portions and 52 MHz+ default
    if 144 <= mhz <= 146:
        # Weak-signal and satellite sections are USB; the channelized voice
        # sections from 144.975 through 145.806 MHz use FM/DV.
        return 0x05 if 144.975 <= mhz < 145.806 else 0x01
    if 430 <= mhz <= 440:
        # Region 1 FM voice channels; weak-signal and satellite sections use USB.
        if 433.000 <= mhz < 433.588 or 434.600 <= mhz < 434.988 \
                or 438.000 <= mhz <= 440.000:
            return 0x05
        return 0x01
    return 0x01


# Preserve the last tuned frequency and mode for each Icom band during this run.
_ICOM_BAND_SETTINGS: dict[tuple, tuple[int, int, int | None]] = {}
AMATEUR_BANDS = (
    (1.8, 2.0, "l010", "160M"), (3.5, 4.0, "l011", "80M"),
    (5.25, 5.45, "l012", "60M"), (7.0, 7.3, "l013", "40M"),
    (10.1, 10.15, "l014", "30M"), (14.0, 14.35, "l015", "20M"),
    (18.068, 18.168, "l016", "17M"), (21.0, 21.45, "l017", "15M"),
    (24.89, 24.99, "l018", "12M"), (28.0, 29.7, "l019", "10M"),
    (50.0, 54.0, "l020", "6M"), (70.0, 71.0, "l021", "4M"),
    (108.0, 137.0, "l064", "Air"), (144.0, 148.0, "l022", "2M"),
    (420.0, 450.0, "l023", "70CM"),
    (1240.0, 1300.0, "l024", "23CM"),
)
SPOKEN_MODE_LABELS = {
    "CWU": "CW USB", "CWL": "CW LSB", "CWR": "CW Reverse",
    "RTTYL": "RTTY LSB", "RTTYU": "RTTY USB", "RTTYR": "RTTY Reverse",
    "DATAL": "Data LSB", "DATAU": "Data USB", "DATAR": "Data Reverse",
    "DATA": "Data", "DATAFM": "Data FM", "DATAFMN": "Data FM Narrow",
    "FMN": "FM Narrow", "AMN": "AM Narrow", "PSKR": "PSK Reverse",
    "C4FMDN": "C4FM DN", "C4FMVW": "C4FM VW",
}
STEP_SIZE_DEFAULTS = {
    "step_ssb": 1000,
    "step_am": 2500,
    "step_fm": 12500,
    "step_cw": 500,
}


def _spoken_mode(mode: str, root: Path | None = None, language: str = "en") -> str:
    """Format a mode for speech and braille at the point of display."""
    name = SPOKEN_MODE_LABELS.get(mode.replace('-', ''), mode.replace('-', ' '))
    from modules import chat_int
    labels = {"AM": "l481", "FM": "l482", "Data": "l609", "Reverse": "l610", "Narrow": "l611"}
    words = name.split(" ")
    if any(word in labels for word in words):
        root = root or project_root()
        name = " ".join(chat_int.label(root, language, labels[word],
                                      " ".join(word) if word in {"AM", "FM"} else word)
                        if word in labels else word for word in words)
    return name


def _step_size_key(mode: str | None) -> tuple[str, str] | None:
    """Map a reported radio mode to YAC's user-configured tuning increment."""
    if mode in {
        "LSB", "USB", "RTTY", "RTTYR", "RTTYL", "RTTYU", "DATA", "DATAR", "DATAL", "DATAU", "PSK",
    }:
        return "step_ssb", "SSB"
    if mode in {"CW", "CWU", "CWL", "CWR"}:
        return "step_cw", "CW"
    if mode in {"AM", "AMN"}:
        return "step_am", "AM"
    if mode in {
        "FM", "FMN", "DATAFM", "DATAFMN", "C4FMDN", "C4FMVW",
        "DV", "WFM",
    }:
        return "step_fm", "FM"
    return None


def _step_size_value(settings: dict[str, str], setting_key: str) -> int:
    """Read the effective YAC tuning step, including the established fallback."""
    try:
        value = int(settings.get(setting_key, STEP_SIZE_DEFAULTS[setting_key]))
    except (TypeError, ValueError):
        value = STEP_SIZE_DEFAULTS[setting_key]
    return value if value > 0 else STEP_SIZE_DEFAULTS[setting_key]


def _step_frequency(
    root: Path, radio: RadioConnection, language: str,
    settings: dict[str, str], direction: int,
) -> str:
    """Tune one YAC-configured step and verify the radio's frequency readback."""
    step_profile = _step_size_key(_current_mode(radio))
    if step_profile is None:
        return _read_label(root, language, "l072", "NOT Understood.")
    setting_key, _mode_name = step_profile
    step_hz = _step_size_value(settings, setting_key)
    current_frequency = _current_frequency(root, radio)
    if current_frequency is None:
        return _radio_error(root, radio, language)
    target_hz = round(float(current_frequency) * 1_000_000) + direction * step_hz
    if not 0 < target_hz <= 1_000_000_000:
        return _read_label(root, language, "l356", "Invalid")
    target_frequency = f"{target_hz // 1_000_000}.{target_hz % 1_000_000:06d}"
    return _set_frequency(
        root, radio, language, target_frequency, current_frequency,
    )


def _offset_label(root: Path, language: str, selection: int) -> str:
    label_id = ("l076", "l077", "l078")[selection]
    fallback = ("Receive", "Transmit", "Clear")[selection]
    return _read_label(root, language, label_id, fallback)


def _offset_action(
    root: Path, radio: RadioConnection, language: str,
    selection: int, direction: int,
) -> str:
    if getattr(radio, 'qmx_firmware', None):
        return offset_control.qmx_adjust(sys.modules[__name__], root, radio, language, selection, direction)
    if radio.protocol == "CAT" and radio.model_id in {"019", "023"}:
        return offset_control.kenwood_adjust(sys.modules[__name__], root, radio, language, selection, direction)
    if radio.protocol == "CAT" and radio.model_id == "020":
        return ts480_control.offset(sys.modules[__name__], root, radio, language, selection, direction)
    """Adjust the selected clarifier by 10 Hz, or clear both offsets."""
    icom = _icom_supported(radio)
    yaesu = _yaesu_clarifier(radio)
    if not (icom or yaesu):
        return _read_label(root, language, "l072", "NOT Understood.")

    if icom and selection == 1 and not _icom_profile(radio).get("supports_xit", True):
        return _read_label(root, language, "l129", "Not Supported")
    if icom:
        current_offset = _icom_offset_hz(radio)
        receive_enabled = _icom_clarifier_enabled(radio, 0x01)
        transmit_enabled = _icom_clarifier_enabled(radio, 0x02)
    else:
        current_state = _yaesu_offset_state(radio)
        if current_state is None:
            current_offset = None
            receive_enabled = transmit_enabled = None
        else:
            current_offset, receive_enabled, transmit_enabled = current_state
    if current_offset is None or receive_enabled is None or transmit_enabled is None:
        return _radio_error(root, radio, language)

    if selection == 2:
        if icom:
            _set_icom_offset(radio, 0)
            _set_icom_clarifier_enabled(radio, 0x01, False)
            _set_icom_clarifier_enabled(radio, 0x02, False)
            verified = (
                _icom_offset_hz(radio) == 0
                and _icom_clarifier_enabled(radio, 0x01) is False
                and _icom_clarifier_enabled(radio, 0x02) is False
            )
        else:
            _set_yaesu_offset(radio, 0)
            _set_yaesu_clarifier_state(radio, False, False)
            verified_state = _yaesu_offset_state(radio)
            verified = verified_state == (0, False, False)
        return (
            _offset_label(root, language, 2)
            if verified else _radio_error(root, radio, language)
        )

    target_offset = current_offset + direction * 10
    if not -9990 <= target_offset <= 9990:
        sign = _read_label(root, language, "l079" if current_offset > 0 else "l080", "")
        unit = _read_label(root, language, "l081", "Hertz")
        return f"{_offset_label(root, language, selection)} {sign} {abs(current_offset)} {unit}"
    if icom:
        _set_icom_offset(radio, target_offset)
        if _icom_offset_hz(radio) != target_offset:
            return _radio_error(root, radio, language)
        _set_icom_clarifier_enabled(
            radio, 0x01 if selection == 0 else 0x02, True,
        )
        actual_offset = _icom_offset_hz(radio)
        actual_enabled = _icom_clarifier_enabled(
            radio, 0x01 if selection == 0 else 0x02,
        )
    else:
        _set_yaesu_offset(radio, target_offset)
        state_after_offset = _yaesu_offset_state(radio)
        if state_after_offset is None or state_after_offset[0] != target_offset:
            return _radio_error(root, radio, language)
        _set_yaesu_clarifier_state(
            radio,
            True if selection == 0 else receive_enabled,
            True if selection == 1 else transmit_enabled,
        )
        actual_state = _yaesu_offset_state(radio)
        actual_offset = actual_state[0] if actual_state else None
        actual_enabled = (
            actual_state[1 if selection == 0 else 2] if actual_state else None
        )
    if actual_offset != target_offset or actual_enabled is not True:
        return _radio_error(root, radio, language)

    hz_label = _read_label(root, language, "l081", "Hertz")
    if target_offset == 0:
        value = _read_label(root, language, "l087", "Zero")
        return f"{_offset_label(root, language, selection)} {value} {hz_label}"
    sign_label = _read_label(
        root, language, "l079" if target_offset > 0 else "l080",
        "Plus" if target_offset > 0 else "Minus",
    )
    return f"{_offset_label(root, language, selection)} {sign_label} {abs(target_offset)} {hz_label}"


def _round_frequency_to_500_hz(
    root: Path, radio: RadioConnection, language: str,
) -> str:
    """Round the underlying VFO frequency, leaving clarifier offsets intact."""
    restore_clarifiers: tuple[bool, bool] | None = None
    if _icom_supported(radio):
        receive = _icom_clarifier_enabled(radio, 0x01)
        transmit = _icom_clarifier_enabled(radio, 0x02)
        if receive is None or transmit is None:
            return _radio_error(root, radio, language)
        restore_clarifiers = (receive, transmit)
        if receive:
            _set_icom_clarifier_enabled(radio, 0x01, False)
        if transmit:
            _set_icom_clarifier_enabled(radio, 0x02, False)
        if (
            _icom_clarifier_enabled(radio, 0x01) is not False
            or _icom_clarifier_enabled(radio, 0x02) is not False
        ):
            for subcommand, enabled in ((0x01, receive), (0x02, transmit)):
                if enabled:
                    _set_icom_clarifier_enabled(radio, subcommand, True)
            return _radio_error(root, radio, language)
    elif _yaesu_clarifier(radio):
        state = _yaesu_offset_state(radio)
        if state is None:
            return _radio_error(root, radio, language)
        restore_clarifiers = (state[1], state[2])
        if state[1] or state[2]:
            _set_yaesu_clarifier_state(radio, False, False)
            disabled_state = _yaesu_offset_state(radio)
            if disabled_state is None or disabled_state[1:] != (False, False):
                _set_yaesu_clarifier_state(radio, state[1], state[2])
                return _radio_error(root, radio, language)

    result = ""
    try:
        current_frequency = _current_frequency(root, radio)
        if current_frequency is None:
            result = _radio_error(root, radio, language)
        else:
            current_hz = round(float(current_frequency) * 1_000_000)
            target_hz = ((current_hz + 250) // 500) * 500
            if target_hz == current_hz:
                result = current_frequency
            else:
                target_frequency = f"{target_hz // 1_000_000}.{target_hz % 1_000_000:06d}"
                result = _set_frequency(
                    root, radio, language, target_frequency, current_frequency,
                )
    finally:
        if restore_clarifiers is not None:
            receive, transmit = restore_clarifiers
            if _icom_supported(radio):
                _set_icom_clarifier_enabled(radio, 0x01, receive)
                _set_icom_clarifier_enabled(radio, 0x02, transmit)
                restored = (
                    _icom_clarifier_enabled(radio, 0x01) is receive
                    and _icom_clarifier_enabled(radio, 0x02) is transmit
                )
            else:
                _set_yaesu_clarifier_state(radio, receive, transmit)
                state = _yaesu_offset_state(radio)
                restored = state is not None and state[1:] == (receive, transmit)
            if not restored:
                DEBUG_LOG.error("Could not restore clarifier state after frequency rounding")
                result = _radio_error(root, radio, language)
    return result


def _icom_band_change(radio: RadioConnection, direction: int) -> bool:
    """Move bands, restoring the last frequency and mode used this run."""
    centers = _icom_profile(radio)["bands_hz"]
    response = _icom_read(radio, "frequency")
    current = _civ_bcd_frequency(
        _civ_response_data(response, radio.civ_address, 0x03)
    )
    if current is None:
        return False
    current_hz = round(float(current) * 1_000_000)
    index = min(
        range(len(centers)),
        key=lambda candidate: abs(centers[candidate] - current_hz),
    )
    next_index = max(0, min(len(centers) - 1, index + direction))
    if next_index == index:
        return False
    active_vfo = _icom_active_vfo(radio)
    radio_key = (
        radio.port, radio.civ_address, radio.model_id.casefold(),
        active_vfo if active_vfo is not None else _ICOM_VFO_SELECTION.get((radio.port, radio.civ_address), -1),
    )
    mode_data = _civ_response_data(_icom_read(radio, "mode"), radio.civ_address, 0x04)
    if not mode_data or mode_data[0] not in _icom_profile(radio)["modes"]:
        return False
    current_mode = mode_data[0]
    current_filter = mode_data[1] if len(mode_data) > 1 else None
    _ICOM_BAND_SETTINGS[(*radio_key, index)] = (current_hz, current_mode, current_filter)
    saved_setting = _ICOM_BAND_SETTINGS.get((*radio_key, next_index))
    if saved_setting:
        target_hz, target_mode, target_filter = saved_setting
    else:
        target_hz = centers[next_index]
        target_mode = _icom_band_mode(target_hz)
        target_filter = None
    acknowledgement = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
    def apply(hz: int, mode: int, filter_number: int | None) -> bool:
        response = _icom_write(radio, "e", _civ_frequency_bytes(hz))
        if acknowledgement not in response:
            return False
        frequency = _current_frequency(project_root(), radio)
        if frequency is None or round(float(frequency) * 1_000_000) != hz:
            return False
        # Omitting the filter selects the radio's default for a new band;
        # returning to a remembered band restores its previous filter.
        payload = bytes((mode,)) + (bytes((filter_number,)) if filter_number is not None else b"")
        response = _icom_write(radio, "m", payload)
        actual_mode = _civ_response_data(_icom_read(radio, "mode"), radio.civ_address, 0x04)
        return (
            acknowledgement in response and bool(actual_mode) and actual_mode[0] == mode
            and (filter_number is None or actual_mode[1:2] == bytes((filter_number,)))
        )
    try:
        if apply(target_hz, target_mode, target_filter):
            return True
    except Exception:
        DEBUG_LOG.exception("Icom band change failed port=%s", radio.port)
    try:
        restored = apply(current_hz, current_mode, current_filter)
        DEBUG_LOG.warning("Icom band change rejected; previous settings restored=%s", restored)
    except Exception:
        DEBUG_LOG.exception("Could not restore Icom band settings port=%s", radio.port)
    return False


def _current_frequency(root: Path, radio: RadioConnection, *, allow_sub=False) -> str | None:
    """Read and format the active VFO frequency for a supported radio."""
    if icom_7100.is_trial(radio):
        return icom_7100.frequency(sys.modules[__name__], root, radio)
    if _civ_supported(radio):
        response = _icom_read(radio, "frequency")
        return _civ_bcd_frequency(
            _civ_response_data(response, radio.civ_address, 0x03)
        )
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        command = "FB;" if _ftx1(radio) and _yaesu_vfo_side else "FA;"
        response = _cat_exchange(radio, command)
        prefix = command[:2]
        match = re.search(rf"{prefix}(\d{{5,11}});", response)
        return _frequency_mhz(match.group(1)) if match else None
    if radio.protocol == "CAT" and radio.manufacturer_key in {"kenwood", "elecraft"}:
        if radio.model_id == "019":
            if allow_sub:
                from modules.kenwood_split import Unavailable
                receiver = ts2000_control.Receiver(sys.modules[__name__], radio)
                try:
                    routing = receiver.routing()
                    if routing[1] == '1' and receiver.read('SB', '[01]') == '1':
                        return _frequency_mhz(receiver.frequency('FC'))
                except Unavailable:
                    return None
            side = ts2000_control.vfo(_cat_exchange, radio)
        elif radio.model_id == "020":
            side = ts480_control.vfo(sys.modules[__name__], radio)
        else:
            side = '0'
        if side is None:
            return None
        prefix = 'FB' if side == '1' else 'FA'
        response = _cat_exchange(radio, prefix + ';')
        match = re.search(rf"{prefix}(\d{{11}});", response)
        return _frequency_mhz(match.group(1)) if match else None
    return None


def _current_mode(radio: RadioConnection) -> str | None:
    """Read the active mode as the compact key used by radio controls."""
    if icom_7100.is_trial(radio):
        return icom_7100.mode(sys.modules[__name__], project_root(), radio)
    if _civ_supported(radio):
        response = _icom_read(radio, "mode")
        data = _civ_response_data(response, radio.civ_address, 0x04)
        mode = _icom_profile(radio)["modes"].get(data[0]) if data else None
    elif radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        side = _yaesu_vfo_side if _ftx1(radio) else 0
        response = _cat_exchange(radio, f"MD{side};")
        match = re.search(rf"MD{side}([0-9A-FHI]);", response)
        mode = MODE_LABELS.get(match.group(1)) if match else None
    elif radio.manufacturer_key == "elecraft":
        mode = elecraft_kx2.MODES.get(_current_mode_code(radio))
    elif radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        response = _cat_exchange(radio, "MD;")
        match = re.search(r"MD([0-9]);", response)
        mode = KENWOOD_MODE_LABELS.get(match.group(1)) if match else None
    else:
        mode = None
    if mode is None:
        return None
    return mode.replace("-", "")


def _current_mode_code(radio: RadioConnection) -> int | str | None:
    if _civ_supported(radio):
        response = _icom_read(radio, "mode")
        data = _civ_response_data(response, radio.civ_address, 0x04)
        return data[0] if data and data[0] in _icom_profile(radio)["modes"] else None
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        side = _yaesu_vfo_side if _ftx1(radio) else 0
        response = _cat_exchange(radio, f"MD{side};")
        match = re.search(rf"MD{side}([0-9A-FHI]);", response)
        return match.group(1) if match else None
    if radio.manufacturer_key == "elecraft":
        return elecraft_kx2.read_mode(_cat_exchange, radio)
    if radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        response = _cat_exchange(radio, "MD;")
        match = re.search(r"MD([0-9]);", response)
        return match.group(1) if match and match.group(1) in KENWOOD_MODE_LABELS else None
    return None


def _available_modes(radio: RadioConnection) -> list[tuple[int | str, str]]:
    if radio.manufacturer_key == "elecraft":
        modes = elecraft_kx2.modes(_cat_exchange, radio)
        if "4" not in dict(modes) and _current_mode_code(radio) == "4":
            modes.insert(3, ("4", "FM"))
        return modes
    if _civ_supported(radio):
        modes = list(_icom_profile(radio)["modes"].items())
        if radio.model_id.casefold() == "ic-9700":
            frequency = _current_frequency(project_root(), radio)
            satellite = _civ_response_data(
                _civ_exchange(radio, 0x16, 0x5A), radio.civ_address, 0x16, 0x5A,
            ) if frequency is not None and float(frequency) >= 1240 else None
            if frequency is None or float(frequency) < 1240 or satellite != b"\x00":
                modes = [(code, label) for code, label in modes if code != 0x22]
        return modes
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        modes = MODE_LABELS.items()
        if not _ftx1(radio):
            modes = ((code, label) for code, label in modes if code not in {"H", "I"})
        return [(code, label) for code, label in modes]
    if radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        return list(KENWOOD_MODE_LABELS.items())
    return []


def _set_mode(radio: RadioConnection, mode_code: int | str) -> bool:
    if _civ_supported(radio):
        if mode_code not in dict(_available_modes(radio)):
            return False
        response = _icom_write(radio, "m", bytes((int(mode_code),)))
        acknowledgement = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
        if acknowledgement not in response:
            return False
    elif radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        side = _yaesu_vfo_side if _ftx1(radio) else 0
        _cat_exchange(radio, f"MD{side}{mode_code};")
    elif radio.manufacturer_key == "elecraft":
        if mode_code not in dict(_available_modes(radio)):
            return False
        _cat_exchange(radio, f"MD{mode_code};")
    elif radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        if radio.model_id == "019":
            receiver = ts2000_control.Receiver(sys.modules[__name__], radio)
            try:
                routing = receiver.routing()
                if routing[1] == '1':
                    if mode_code not in ts2000_control.SUB_MODES or receiver.read('SB', '[01]') != '1':
                        return False
                    receiver.receiving(routing)
                    receiver.write('MD', mode_code, '[45]')
                    return receiver.routing() == routing
                if mode_code not in KENWOOD_MODE_LABELS or ts2000_control.vfo(_cat_exchange, radio) is None:
                    return False
            except (kenwood_split.Unavailable, OSError, RuntimeError):
                return False
        _cat_exchange(radio, f"MD{mode_code};")
    else:
        return False
    return _current_mode_code(radio) == mode_code


def _frequency_entry(root, radio, language):
    from modules import chat_int, help_int

    receiver = None
    if radio.protocol == 'CAT' and radio.model_id == '019':
        from modules.kenwood_split import Unavailable
        receiver = ts2000_control.Receiver(sys.modules[__name__], radio)
        try:
            target = receiver.frequency_target()
            original_frequency = _frequency_mhz(receiver.frequency(target[1]))
        except (Unavailable, OSError, RuntimeError):
            return _radio_error(root, radio, language)
    else:
        original_frequency = _current_frequency(root, radio)
    if original_frequency is None:
        return _radio_error(root, radio, language)
    while True:
        chat_int.show_response(original_frequency + " MHz")
        chat_int.show_frequency_prompt(root, language)
        try:
            frequency = input().strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if frequency.casefold() != "h":
            if receiver is not None:
                if not frequency:
                    return _read_label(root, language, 'l355', 'Aborted')
                invalid = _read_label(root, language, 'l356', 'Invalid')
                try:
                    hz = round(float(frequency) * 1_000_000)
                except (ValueError, OverflowError):
                    return invalid
                ranges = (ts2000_control.SUB_FREQUENCY_RANGES if target[1] == 'FC'
                          else ts2000_control.frequency_ranges(root))
                if not any(low <= hz <= high for low, high in ranges):
                    return invalid
                try:
                    actual = receiver.set_frequency(target, hz)
                except (Unavailable, OSError, RuntimeError):
                    return _radio_error(root, radio, language)
                return (_frequency_mhz(actual) if actual is not None
                        else _read_label(root, language, 'l063', 'Freq Restored'))
            return _dispatch(root, radio, language, "e", frequency, original_frequency)
        chat_int.show_response(help_int.get_help(root, language, "h033"))


def _radio_mode_control(root, radio, language, call, read_radio_key, watch, on_change=None, *, top_level=False,
                        exit_commands=(), help_id="h003", forward_command=True):
    from modules import chat_int

    modes = _available_modes(radio)
    routing = None
    if radio.protocol == 'CAT' and radio.model_id == '019':
        receiver = ts2000_control.Receiver(sys.modules[__name__], radio)
        try:
            routing = receiver.routing()
        except (kenwood_split.Unavailable, OSError, RuntimeError):
            chat_int.show_response(_radio_error(root, radio, language))
            return
        if routing[1] == '1':
            modes = [(code, name) for code, name in modes if code in ts2000_control.SUB_MODES]
    current = _current_mode_code(radio)
    choices = tuple(code for code, _ in modes)
    if current not in choices:
        chat_int.show_response(_radio_error(root, radio, language))
        return

    def describe(code):
        return _mode_name(radio, code, root, language)

    def apply(code):
        if routing is not None:
            try:
                if receiver.routing() != routing:
                    return _radio_error(root, radio, language)
            except (kenwood_split.Unavailable, OSError, RuntimeError):
                return _radio_error(root, radio, language)
        if not _set_mode(radio, code):
            return _radio_error(root, radio, language)
        if on_change is not None:
            on_change()
        return describe(code)

    return setting_selector.control(root, language, choices, current, describe,
                                    apply, read_radio_key, watch, help_id, forward_command=forward_command,
                                    top_level=top_level, exit_commands=exit_commands)


def _tune_dx_spot(root, radio, language, frequency, mode):
    result = _set_frequency(root, radio, language, frequency)
    if not mode or not result.replace('.', '', 1).isdigit():
        return result

    if mode == "SSB":
        mhz = float(result)
        mode = "LSB" if mhz < 10 and not 5 <= mhz < 6 else "USB"
    if mode == "CW":
        names = ("CW", "CW-U", "CW-L", "CW-R")
    elif mode == "RTTY":
        names = ("RTTY", "RTTY-L", "RTTY-U", "RTTY-R")
    elif mode in {"FT8", "FT4", "JS8", "PSK31"}:
        names = ("DATA-U", "DATA", "USB")
    else:
        names = (mode,)

    available = {name: code for code, name in _available_modes(radio)}
    codes = [available[name] for name in names if name in available]
    current = _current_mode_code(radio)
    if not codes:
        return f'{result}, {_read_label(root, language, "l129", "Not Supported")}'
    if current == codes[0] or (mode in {"CW", "RTTY"} and current in codes):
        return f"{result}, {_mode_name(radio, current, root, language)}"
    if not _set_mode(radio, codes[0]):
        return f"{result}, {_radio_error(root, radio, language)}"
    return f"{result}, {_mode_name(radio, codes[0], root, language)}"


def _mode_name(radio: RadioConnection, mode_code: int | str, root=None, language="en") -> str:
    if _civ_supported(radio):
        mode = _icom_profile(radio)["modes"][int(mode_code)]
    elif radio.manufacturer_key == "elecraft":
        mode = elecraft_kx2.MODES[str(mode_code)]
    elif radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        mode = KENWOOD_MODE_LABELS[str(mode_code)]
    else:
        mode = MODE_LABELS[str(mode_code)]
    return _spoken_mode(mode, root, language)


def _band_name(root: Path, language: str, frequency: str) -> str:
    try:
        mhz = float(frequency)
    except ValueError:
        return "?"
    for lower, upper, label_id, short_label in AMATEUR_BANDS:
        if lower <= mhz <= upper:
            return _read_label(root, language, label_id, short_label)
    return "?"


def _band_status(root: Path, language: str, frequency: str, mode: str | None) -> str:
    """Format compact band, frequency, and mode status for chat_int."""
    return " ".join((_band_name(root, language, frequency), frequency, _spoken_mode(mode or "?", root, language)))


def _band_change(root: Path, radio: RadioConnection, language: str, direction: int) -> str:
    if radio.protocol == "CAT" and radio.manufacturer_key == "kenwood" and radio.model_id == "019":
        if ts2000_control.change_band(sys.modules[__name__], radio, direction):
            frequency = _current_frequency(root, radio)
            mode = _current_mode(radio)
            if frequency and mode is not None:
                return _band_status(root, language, frequency, mode)
        return _read_label(root, language, "l061", "Band Error")
    if getattr(radio, 'qmx_firmware', None):
        if qmx_control.change_band(_cat_exchange, radio, direction):
            frequency = _current_frequency(root, radio)
            if frequency:
                return _band_status(root, language, frequency, _current_mode(radio))
        return _read_label(root, language, "l061", "Band Error")
    if radio.manufacturer_key == "elecraft":
        if elecraft_kx2.change_band(_cat_exchange, radio, direction):
            frequency = _current_frequency(root, radio)
            if frequency:
                return _band_status(root, language, frequency, _current_mode(radio))
        return _read_label(root, language, "l061", "Band Error")
    direction_name = "up" if direction > 0 else "down"
    DEBUG_LOG.info(
        "Band request direction=%s model=%s protocol=%s port=%s baud=%s",
        direction_name, radio.model_name, radio.protocol, radio.port, radio.baudrate,
    )
    if _icom_supported(radio):
        if _icom_band_change(radio, direction):
            frequency = _current_frequency(root, radio)
            if frequency:
                mode = _current_mode(radio)
                DEBUG_LOG.info("Band change succeeded direction=%s frequency_mhz=%s mode=%s", direction_name, frequency, mode)
                return _band_status(root, language, frequency, mode)
            DEBUG_LOG.warning("Icom acknowledged band change but frequency readback failed")
            return _radio_error(root, radio, language)
        DEBUG_LOG.warning("Icom band change failed (frequency query, boundary, or missing CI-V ACK)")
        return _read_label(root, language, "l061", "Band Error")
    if radio.protocol == "CAT" and radio.manufacturer_key == "kenwood":
        if radio.model_id == "020" and ts480_control.variant(sys.modules[__name__], radio) is None:
            return _read_label(root, language, "l129", "Not Supported")
        command_path = _radio_command_file(root, radio, "set", "b")
        current_frequency = _current_frequency(root, radio)
        if command_path is None or current_frequency is None:
            return _read_label(root, language, "l057", "Missing Handler")
        try:
            profile: dict[str, str] = {}
            for line in command_path.read_text(encoding="ascii").splitlines():
                key, value = line.split("=", 1)
                profile[key.strip().casefold()] = value.strip()
            bands = [
                (int(entry.split(":", 1)[0]), int(entry.split(":", 1)[1]))
                for entry in profile["bands"].split(",")
            ]
            current_hz = round(float(current_frequency) * 1_000_000)
            current_index = min(
                range(len(bands)),
                key=lambda index: abs(bands[index][1] - current_hz),
            )
            target_index = max(0, min(len(bands) - 1, current_index + direction))
            if target_index == current_index:
                return _band_status(root, language, current_frequency, _current_mode(radio))
            command_template = profile["up" if direction > 0 else "down"]
            command = command_template.format(band=f"{bands[target_index][0]:02d}")
        except (OSError, ValueError, KeyError, IndexError):
            DEBUG_LOG.exception("Could not load Kenwood band-change profile from %s", command_path)
            return _read_label(root, language, "l061", "Band Error")
        _cat_exchange(radio, command if command.endswith(";") else command + ";")
        frequency = _current_frequency(root, radio)
        if frequency:
            mode = _current_mode(radio)
            actual_hz = round(float(frequency) * 1_000_000)
            actual_index = min(
                range(len(bands)),
                key=lambda index: abs(bands[index][1] - actual_hz),
            )
            if actual_index == target_index:
                DEBUG_LOG.info("Kenwood band change succeeded direction=%s frequency_mhz=%s mode=%s", direction_name, frequency, mode)
                return _band_status(root, language, frequency, mode)
        DEBUG_LOG.warning("Kenwood band command did not reach the requested band index=%s", target_index)
        return _read_label(root, language, "l061", "Band Error")
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        command_path = _radio_command_file(root, radio, "set", "b")
        if command_path is None:
            return _read_label(root, language, "l057", "Missing Handler")
        try:
            commands = {}
            for line in command_path.read_text(encoding="ascii").splitlines():
                key, value = line.split("=", 1)
                commands[key.strip().casefold()] = value.strip()
            command = commands["up" if direction > 0 else "down"]
            if _ftx1(radio):
                command = re.sub(r"(?<=BU|BD)\d(?=;?$)", str(_yaesu_vfo_side), command)
        except (OSError, ValueError, KeyError):
            DEBUG_LOG.exception("Could not load Yaesu band-change command from %s", command_path)
            return _read_label(root, language, "l061", "Band Error")
        _cat_exchange(radio, command if command.endswith(";") else command + ";")
        frequency = _current_frequency(root, radio)
        if frequency:
            mode = _current_mode(radio)
            DEBUG_LOG.info("Band change sent direction=%s frequency_mhz=%s mode=%s", direction_name, frequency, mode)
            return _band_status(root, language, frequency, mode)
        DEBUG_LOG.warning("Yaesu band command sent, but frequency readback failed")
        return _radio_error(root, radio, language)
    DEBUG_LOG.warning("No band-change handler for protocol=%s model=%s", radio.protocol, radio.model_id)
    return _read_label(root, language, "l057", "Missing Handler")


def _civ_bcd_value(data: bytes | None) -> str | None:
    if not data or any(value >> 4 > 9 or value & 0x0F > 9 for value in data):
        return None
    return str(int("".join(f"{value:02X}" for value in data)))


def _icom_status(root: Path, radio: RadioConnection, language: str, command_path: Path) -> str:
    try:
        spec = {}
        for line in command_path.read_text(encoding="ascii").splitlines():
            key, value = line.split("=", 1)
            spec[key.strip().casefold()] = value.strip()
        frequency_command = int(spec["frequency"], 16)
        mode_command = int(spec["mode"], 16)
        signal_bytes = bytes.fromhex(spec["signal"])
        if len(signal_bytes) != 2:
            raise ValueError("signal spec must contain command and subcommand")
    except (OSError, ValueError, KeyError):
        return _read_label(root, language, "l053", "Cmd File Error")

    frequency_response = _civ_exchange(radio, frequency_command)
    mode_response = _civ_exchange(radio, mode_command)
    signal_response = _civ_exchange(radio, signal_bytes[0], signal_bytes[1])
    frequency = _civ_bcd_frequency(
        _civ_response_data(frequency_response, radio.civ_address, frequency_command)
    )
    mode_data = _civ_response_data(mode_response, radio.civ_address, mode_command)
    signal_data = _civ_response_data(
        signal_response, radio.civ_address, signal_bytes[0], signal_bytes[1]
    )
    mode = None
    if mode_data:
        mode = _icom_profile(radio)["modes"].get(mode_data[0], "?")
    signal_raw = _civ_bcd_value(signal_data)
    if frequency and mode and signal_raw is not None:
        signal = format_s_meter(int(signal_raw), radio.model_id)
        return f"{signal} {frequency} {_spoken_mode(mode, root, language)}"
    return _radio_error(root, radio, language)


def _frequency_ranges(radio):
    if radio.protocol == "CAT" and radio.manufacturer_key == "yaesu":
        minimum_hz = 30_000
        maximum_hz = 75_000_000 if radio.model_id == "0761" else 470_000_000 if radio.model_id == "0840" else 0
    elif radio.manufacturer_key == "elecraft":
        minimum_hz, maximum_hz = elecraft_kx2.FREQUENCY_RANGE
    elif radio.protocol == "CAT" and radio.model_id == "019":
        return ts2000_control.frequency_ranges(project_root())
    elif radio.protocol == "CAT" and radio.manufacturer_key == "kenwood" and radio.model_id in {"023", "020"}:
        minimum_hz, maximum_hz = 30_000, 60_000_000
    elif _civ_supported(radio):
        profile = _icom_profile(radio)
        minimum_hz, maximum_hz = profile["minimum_hz"], profile["maximum_hz"]
    else:
        return ()

    if maximum_hz == 0:
        return ()
    if _civ_supported(radio):
        return profile.get("frequency_ranges_hz", ((minimum_hz, maximum_hz),))
    return ((minimum_hz, maximum_hz),)


def _set_frequency(
    root: Path, radio: RadioConnection, language: str, value: str,
    original_frequency: str | None = None,
) -> str:
    if not value.strip():
        return _read_label(root, language, "l355", "Aborted")
    try:
        mhz = float(value)
        hz = round(mhz * 1_000_000)
    except (ValueError, OverflowError):
        return _read_label(root, language, "l356", "Invalid")

    ranges = _frequency_ranges(radio)
    if not ranges:
        return _read_label(root, language, "l057", "Missing Handler")
    if not any(low <= hz <= high for low, high in ranges):
        return _read_label(root, language, "l356", "Invalid")

    original_frequency = original_frequency or _current_frequency(root, radio)
    if original_frequency is None:
        return _radio_error(root, radio, language)
    original_hz = round(float(original_frequency) * 1_000_000)
    command_attempted = False
    command_acknowledged = True
    cat_command: str | None = None

    if radio.protocol == "CI-V":
        if radio.civ_address is None:
            return _read_label(root, language, "l057", "Missing Handler")
        command_attempted = True
        acknowledgement = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD))
        try:
            response = _icom_write(radio, "e", _civ_frequency_bytes(hz))
            if acknowledgement not in response:
                DEBUG_LOG.warning("Icom frequency set did not receive CI-V ACK for %s Hz", hz)
                command_acknowledged = False
        except Exception:
            DEBUG_LOG.exception("Icom frequency command failed port=%s", radio.port)
            command_acknowledged = False
    else:
        template_path = _radio_command_file(root, radio, "set", "e")
        if template_path is None:
            return _read_label(root, language, "l053", "Cmd File Error")
        try:
            template = template_path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return _read_label(root, language, "l053", "Cmd File Error")
        if radio.manufacturer_key in {"kenwood", "elecraft"}:
            if radio.model_id == "019":
                side = ts2000_control.vfo(_cat_exchange, radio)
                if side is None:
                    return _read_label(root, language, "l129", "Not Supported")
                template = re.sub(r'^FA', 'FB' if side == '1' else 'FA', template)
            elif radio.model_id == "020":
                side = ts480_control.vfo(sys.modules[__name__], radio)
                if side is None:
                    return _radio_error(root, radio, language)
                template = re.sub(r'^FA', 'FB' if side == '1' else 'FA', template)
            digits = f"{hz:011d}"
            cat_command = re.sub(r"\?{11}", digits, template, count=1)
        else:
            digits = f"{hz:09d}"
            if _ftx1(radio) and _yaesu_vfo_side:
                template = re.sub(r"^FA", "FB", template, count=1)
            cat_command = re.sub(r"\?{9}", digits, template, count=1)
        if cat_command == template:
            return _read_label(root, language, "l053", "Cmd File Error")
        command_attempted = True
        try:
            _cat_exchange(radio, cat_command)
        except Exception:
            DEBUG_LOG.exception("CAT frequency command failed port=%s", radio.port)

    try:
        actual_frequency = _current_frequency(root, radio)
    except Exception:
        DEBUG_LOG.exception("Could not read frequency after setting port=%s", radio.port)
        actual_frequency = None
    verified = (
        actual_frequency is not None
        and abs(round(float(actual_frequency) * 1_000_000) - hz) <= (0 if _civ_supported(radio) else 10)
        and command_acknowledged
    )
    if not verified:
        DEBUG_LOG.warning("Frequency set readback mismatch requested_hz=%s actual_mhz=%s", hz, actual_frequency)
        restored = not command_attempted
        if command_attempted:
            try:
                if radio.protocol == "CI-V":
                    restore_response = _icom_write(
                        radio, "e", _civ_frequency_bytes(original_hz)
                    )
                    restore_ack = bytes((
                        0xFE, 0xFE, 0xE0, radio.civ_address, 0xFB, 0xFD
                    ))
                    restored = restore_ack in restore_response
                elif cat_command is not None and radio.manufacturer_key in {"kenwood", "elecraft"}:
                    restore_digits = f"{original_hz:011d}"
                    restore_command = re.sub(r"\?{11}", restore_digits, template, count=1)
                    _cat_exchange(radio, restore_command)
                    restored = True
                elif cat_command is not None:
                    restore_digits = f"{original_hz:09d}"
                    restore_command = re.sub(
                        r"\?{9}", restore_digits,
                        template, count=1,
                    )
                    _cat_exchange(radio, restore_command)
                    restored = True
                restored_frequency = _current_frequency(root, radio)
                restored = (
                    restored
                    and restored_frequency is not None
                    and abs(
                        round(float(restored_frequency) * 1_000_000) - original_hz
                    ) <= (0 if _civ_supported(radio) else 10)
                )
            except Exception:
                DEBUG_LOG.exception("Could not restore previous frequency port=%s", radio.port)
                restored = False
        if restored:
            DEBUG_LOG.info("Previous frequency restored frequency_mhz=%s", original_frequency)
            return _read_label(
                root, language, "l063",
                "Freq Restored",
            )
        return _radio_error(root, radio, language)
    DEBUG_LOG.info("Frequency set verified requested_hz=%s actual_mhz=%s", hz, actual_frequency)
    return actual_frequency


def _radio_status(root: Path, radio: RadioConnection, language: str) -> str:
    if icom_7100.is_trial(radio):
        return icom_7100.read_status(sys.modules[__name__], root, radio, language)
    if elecraft_kx3.is_trial(radio):
        return elecraft_kx3.read_status(sys.modules[__name__], root, radio, language)
    if radio.manufacturer_key == "elecraft":
        frequency = _current_frequency(root, radio)
        mode = _current_mode(radio)
        if frequency and mode:
            signal = elecraft_kx2.signal(_cat_exchange, radio)
            return f"{signal} {frequency} {_spoken_mode(mode, root, language)}"
        return _radio_error(root, radio, language)
    if _civ_supported(radio):
        from modules import dualwatch
        if dualwatch.supported(sys.modules[__name__], radio):
            status = dualwatch.status(sys.modules[__name__], root, radio, language)
            if status is not None:
                return status
        command_path = _radio_command_file(root, radio, "read", "w")
        if command_path is None:
            return _radio_error(root, radio, language)
        return _icom_status(root, radio, language, command_path)
    if radio.protocol != "CAT" or radio.manufacturer_key not in {"yaesu", "kenwood"}:
        return _read_label(root, language, "l057", "Missing Handler")
    if _ftx1(radio):
        frequency = _current_frequency(root, radio)
        mode = _current_mode(radio)
        side = _yaesu_vfo_side
        signal_response = _cat_exchange(radio, f"SM{side};")
        meter_match = re.search(rf"SM{side}(\d{{3}});", signal_response)
        if meter_match is None:
            # Some FTX-1 firmware answers SM1 with an SM0 prefix. RM0 returns
            # separately identified Main/Sub readings; do not guess the SM side.
            meters = re.search(r"RM0(\d{3})(\d{3});", _cat_exchange(radio, "RM0;"))
            if meters:
                raw = meters.group(1 + side)
                signal_response = f"SM{side}{raw};"
                meter_match = re.search(rf"SM{side}(\d{{3}});", signal_response)
        if meter_match:
            DEBUG_LOG.debug("FTX-1 S-meter side=%s raw=%s", "SUB" if side else "MAIN", meter_match.group(1))
        else:
            DEBUG_LOG.warning("FTX-1 S-meter response did not match expected side=%s response=%r", side, signal_response)
        signal = format_s_meter(int(meter_match.group(1)), radio.model_id) if meter_match else "S ?"
        return f"{signal} {frequency} {_spoken_mode(mode, root, language)}" if frequency and mode else _radio_error(root, radio, language)
    if radio.manufacturer_key == "kenwood":
        if radio.model_id == '019':
            from modules.kenwood_split import Unavailable
            receiver = ts2000_control.Receiver(sys.modules[__name__], radio)
            try:
                routing = receiver.routing()
                selection = receiver.selection(routing)
                info = receiver.read('IF', r'\d{11}[^;]{24}')
                side = routing[1]
                signal = receiver.read('SM' + side, r'\d{4}')
                if receiver.routing() != routing:
                    raise Unavailable('Receiver changed')
            except (Unavailable, OSError, RuntimeError):
                return _radio_error(root, radio, language)
            frequency = _frequency_mhz(info[:11])
            mode = KENWOOD_MODE_LABELS.get(info[27])
            if not frequency or not mode:
                return _radio_error(root, radio, language)
            name = _read_label(root, language, {'a': 'l523', 'b': 'l524', 'sub': 'l525', None: 'l526'}[selection], '')
            tx = _read_label(root, language, 'l525' if routing[0] == '1' else 'l526', '')
            return f'{name} S {int(signal)} {frequency} {_spoken_mode(mode, root, language)}, TX {tx}'
        if radio.model_id == "020":
            frequency = _current_frequency(root, radio)
            mode = _current_mode(radio)
            if getattr(radio, 'qmx_firmware', None):
                match = re.fullmatch(r'SM([+-]?\d+(?:\.\d+)?);',
                                     _cat_exchange(radio, 'SM;').strip())
                if match:
                    value = match.group(1)
                    sign = ('l080' if value.startswith('-') else 'l079')
                    # Keep the documented dB reading; no unverified S-unit calibration.
                    signal = f'S {value} dB'
                    if value.startswith(('-', '+')):
                        spoken = _read_label(root, language, sign, 'Minus' if value[0] == '-' else 'Plus')
                        signal = f'S {spoken} {value[1:]} dB'
                else:
                    signal = 'S ?'
            else:
                match = re.search(r'SM0(\d{4});', _cat_exchange(radio, 'SM0;'))
                signal = f'S {int(match.group(1))}' if match else 'S ?'
            return f'{signal} {frequency} {_spoken_mode(mode, root, language)}' if frequency and mode else _radio_error(root, radio, language)
        command_path = _radio_command_file(root, radio, "read", "w")
        if command_path is None:
            return _radio_error(root, radio, language)
        try:
            commands = [part.strip() for part in command_path.read_text(encoding="ascii").split(";") if part.strip()]
        except (OSError, UnicodeError):
            return _read_label(root, language, "l053", "Cmd File Error")
        responses = "".join(_cat_exchange(radio, command + ";") for command in commands)
        frequency_match = re.search(r"FA(\d{11});", responses)
        mode_match = re.search(r"MD([1-9]);", responses)
        meter_match = re.search(r"SM0(\d{4});", responses)
        frequency = _frequency_mhz(frequency_match.group(1)) if frequency_match else None
        mode = KENWOOD_MODE_LABELS.get(mode_match.group(1)) if mode_match else None
        # Kenwood reports the displayed S-meter bar dots (0000-0030), not a
        # calibrated raw strength scale; retain the reading without conversion.
        signal = f"S {int(meter_match.group(1))}" if meter_match else "S ?"
        if frequency and mode:
            return f"{signal} {frequency} {_spoken_mode(mode, root, language)}"
        return _radio_error(root, radio, language)
    command_path = _radio_command_file(root, radio, "read", "w")
    if command_path is None:
        return _read_label(root, language, "l053", "Cmd File Error")
    try:
        commands = [part.strip() for part in command_path.read_text(encoding="ascii").split(";") if part.strip()]
    except (OSError, UnicodeError):
        return _read_label(root, language, "l053", "Cmd File Error")
    responses = ""
    for command in commands:
        responses += _cat_exchange(radio, command + ";")
    frequency_match = re.search(r"FA(\d{5,11});", responses)
    mode_match = re.search(r"MD0([0-9A-F]);", responses)
    meter_match = re.search(r"SM0(\d{3});", responses)
    frequency = _frequency_mhz(frequency_match.group(1)) if frequency_match else None
    mode = None
    if mode_match:
        mode = MODE_LABELS.get(mode_match.group(1), "?")
    signal = (
        format_s_meter(int(meter_match.group(1)), radio.model_id)
        if meter_match else "S ?"
    )
    if frequency and mode:
        return f"{signal} {frequency} {_spoken_mode(mode, root, language)}"
    return _radio_error(root, radio, language)


def _dispatch(
    root: Path, radio: RadioConnection, language: str, command: str,
    argument: str | None, original_frequency: str | None = None,
) -> str | None:
    if elecraft_kx3.is_trial(radio) or icom_7100.is_trial(radio):
        if command == 'w':
            return _radio_status(root, radio, language)
        if command == 'v':
            trial = icom_7100 if icom_7100.is_trial(radio) else elecraft_kx3
            return trial.verify(sys.modules[__name__], root, radio, language)
        return _read_label(root, language, 'l620', 'Read Only')
    if command == "t":
        from modules import tuner_control
        return tuner_control.tune(sys.modules[__name__], root, radio, language)
    if command == "w":
        from modules import tone_status
        status = _radio_status(root, radio, language)
        if not status:
            return ''
        tone = tone_status.report(sys.modules[__name__], root, radio, language)
        return f"{status}, {tone}" if tone else status
    if command == "e" and argument is not None:
        return _set_frequency(root, radio, language, argument, original_frequency)
    if command == "h":
        from modules import help_int

        return help_int.get_help(root, language)
    return _read_label(root, language, "l049", "Command not available yet.")


def connect_radio(ini_path: Path | None = None) -> RadioConnection | None:
    """Load the user's language and discover the selected radio."""
    root = project_root()
    ini_path = (ini_path or root / "yac.ini").expanduser().resolve()
    settings = _read_settings(ini_path)

    platform = detect_platform()
    saved_platform = settings.get("platform", "")
    if saved_platform.casefold() != platform.casefold():
        language = settings.get("lang", "").casefold()
        if language not in lang_sel.LANGUAGE_CODES:
            language = "en"
        _set_yac_value(ini_path, "platform", platform)

    settings = _read_settings(ini_path)
    language = _ensure_language(root, ini_path, settings.get("lang", ""))
    if language is None:
        return None
    settings = _read_settings(ini_path)
    from modules.name_call_sel import collect_name, offer_name

    saved_name = settings.get("name") or settings.get("call", "")
    if not saved_name and getattr(sys.stdout, "speech", None) is not None:
        from modules import piper_levels
        piper_levels.choose_voice(root, language, lang_sel.read_key, sys.stdout, first_run=True)
    _show_welcome(root, language, saved_name)
    time.sleep(1)
    if not saved_name:
        collect_name(root, ini_path, language)
    elif not settings.get("name") and settings.get("name_prompt_declined") != "true":
        offer_name(root, ini_path, language)
    from modules import region_plan, hints
    region = region_plan.selected(_read_settings(ini_path))
    hint = hints.get_hint(root, language, 'm000', region=region)
    if hint:
        print(hint, flush=True)
    print(_read_label(root, language, "l058", "Searching for a connected radio."))
    sys.stdout.flush()
    DEBUG_LOG.info("Starting configured-port probe and radio discovery")
    from modules import freedv_trial
    if freedv_trial.demo():
        from modules.dummy_radio import create_dummy_radio
        return create_dummy_radio()
    radios = find_radios(ini_path)
    DEBUG_LOG.info("Radio discovery returned %d radio(s)", len(radios))
    if not radios:
        from modules.dummy_radio import create_dummy_radio
        port_hint = {"windows": "m141", "macos": "m142", "linux": "m142"}.get(platform)
        if port_hint:
            print(hints.get_hint(root, language, port_hint), flush=True)
        print(hints.get_hint(root, language, "m143"), flush=True)
        DEBUG_LOG.info("Loading in-memory FT-DX10 demo")
        return create_dummy_radio()
    return _choose_radio(radios, root, language)


def _main(argv: list[str] | None = None) -> int:
    argument_parser = argparse.ArgumentParser(description="Yet Another Controller?")
    argument_parser.add_argument(
        "--debug", action="store_true",
        help="write radio command diagnostics to logs/yac-debug.log",
    )
    args = argument_parser.parse_args(argv)
    root = project_root()
    startup_settings = _read_settings(root / "yac.ini")
    debug_enabled = args.debug or startup_settings.get("debug", "").strip().casefold() not in {
        "0", "false", "no", "off",
    }
    try:
        _configure_debug(root, debug_enabled)
    except OSError as error:
        print(f"Could not enable YAC debug logging: {error}", file=sys.stderr)
    DEBUG_LOG.info("Starting YAC")
    try:
        radio = connect_radio(root / "yac.ini")
    except IniError:
        raise
    except (OSError, configparser.Error, RuntimeError) as error:
        print(f"YAC could not start: {error}", file=sys.stderr)
        return 1
    if radio is None:
        settings = _read_settings(root / "yac.ini")
        language = settings.get("lang", "en") or "en"
        print(_read_label(
            root, language, "l355", "Aborted"
        ), file=sys.stderr)
        return 1

    settings = _read_settings(root / "yac.ini")
    language = settings.get("lang", "en") or "en"
    label = _read_label(root, language, "l107", "No radio detected. Using simulated FT-DX10.") if radio.is_dummy else _read_label(root, language, "l008", "Radio Connected")
    DEBUG_LOG.info(
        "Radio ready model=%s id=%s protocol=%s port=%s baud=%s address=%s",
        radio.model_name, radio.model_id, radio.protocol, radio.port,
        radio.baudrate, radio.civ_address,
    )

    from modules import chat_int, lang_sel
    pending_key: str | None = None
    call = settings.get("name") or settings.get("call") or "YAC"
    chat_int.show_prompt(call)
    if radio.is_dummy:
        chat_int.show_response(label)
    else:
        chat_int.show_response(f"{label} {radio.model_name}")
    from modules.connection_watch import ConnectionWatch, RecoveryExpired
    def announce_connection(event):
        if event == 'lost':
            chat_int.show_response(_read_label(root, language, 'l050', 'Radio Error'))
        key, fallback = {'lost': ('l109', 'Reconnecting'),
                         'restored': ('l110', 'Radio Restored'),
                         'aborting': ('l367', 'Aborting')}[event]
        chat_int.show_response(_read_label(root, language, key, fallback))
    def recovery_state():
        frequency = watch_frequency()
        return frequency if frequency is not None and _current_mode(radio) is not None else None
    def watch_frequency():
        if radio.protocol == 'CAT' and radio.model_id == '019':
            return _current_frequency(root, radio, allow_sub=True)
        return _current_frequency(root, radio)
    watch = ConnectionWatch(radio, watch_frequency, announce_connection,
                            read_recovery_state=recovery_state)
    radio._yac_connection_watch = watch
    from modules.decoder_control import DecoderManager
    decoders = DecoderManager(sys.modules[__name__], root, radio, language)
    check_speech = getattr(sys.stdout, 'check_speech', None)

    def read_radio_key(idle_callback=None):
        watch.tick()
        if radio.is_dummy and decoders.session is None and idle_callback is None and check_speech is None:
            return lang_sel.read_key()
        def idle():
            if check_speech is not None:
                check_speech()
            decoders.tick()
            watch.tick()
            if idle_callback is not None:
                idle_callback()
        return lang_sel.read_key(idle_callback=idle)
    prompt_open = True
    where_details_next = False
    confirmed_quit = False
    try:
        with watch.command():
            chat_int.show_response(_dispatch(root, radio, language, "w", None) or "")
        while True:
            with watch.command():
                if pending_key is not None:
                    key, pending_key = pending_key, None
                else:
                    try:
                        key = read_radio_key()
                    except (RuntimeError, OSError) as error:
                        print(f"\n{error}", file=sys.stderr)
                        break
                if not key:
                    continue
                key = key.casefold()
                if getattr(radio, '_swr_pending', None) is not None and key not in {'g', 'q', 'h', 'w'}:
                    chat_int.show_response(_read_label(root, language, 'l373', 'Restore failed'))
                    from modules import hints
                    chat_int.show_response(hints.get_hint(root, language, 'm153'))
                    continue
                if key != "w":
                    where_details_next = False
                DEBUG_LOG.debug("Top-level key=%r", key)
                chat_int.show_request(call, key, prompt_open=prompt_open)
                prompt_open = False
                if key == "q":
                    from modules import quit_control
                    if not quit_control.confirm(root, language, read_radio_key):
                        continue
                    confirmed_quit = True
                    chat_int.show_goodbye(root, language, call)
                    sys.stdout.flush()
                    time.sleep(1)
                    break
                if watch.lost:
                    if key == "h":
                        from modules import help_int
                        chat_int.show_response(help_int.get_help(root, language, 'h029'))
                    else:
                        chat_int.show_response(_read_label(root, language, 'l109', 'Reconnecting'))
                    continue
                if elecraft_kx3.is_trial(radio) or icom_7100.is_trial(radio):
                    trial = icom_7100 if icom_7100.is_trial(radio) else elecraft_kx3
                    response = trial.control(sys.modules[__name__], root, radio, language,
                                                    key, read_radio_key, watch, decoders)
                elif key == "w":
                    has_details = split_control.has_report(root, radio)
                    if radio.protocol == 'CAT' and radio.model_id == '019':
                        has_details = _cat_exchange(radio, 'DC;').strip() == 'DC00;'
                    if has_details and where_details_next:
                        if radio.protocol == 'CI-V' and radio.model_id == 'BA':
                            from modules import dualwatch
                            response = dualwatch.selected_band_details(sys.modules[__name__], root, radio, language)
                        else:
                            response = split_control.report(sys.modules[__name__], root, radio, language)
                    else:
                        response = _dispatch(root, radio, language, key, None)
                    where_details_next = has_details and not where_details_next
                elif key == "e":
                    response = _frequency_entry(root, radio, language)
                elif key == "m":
                    pending_key = _radio_mode_control(root, radio, language, call, read_radio_key, watch,
                                                      top_level=True)
                    response = None
                elif key == "b":
                    frequency = _current_frequency(root, radio)
                    if frequency is None:
                        chat_int.show_response(_radio_error(root, radio, language))
                        continue
                    chat_int.show_response(
                        _read_label(root, language, "l090", "Band Select {band}").format(
                            band=_band_name(root, language, frequency))
                    )
                    while True:
                        try:
                            band_key = read_radio_key()
                        except (RuntimeError, OSError) as error:
                            print(f"\n{error}", file=sys.stderr)
                            break
                        if watch.lost:
                            pending_key = band_key or "w"
                            break
                        band_key = band_key.casefold()
                        if not band_key:
                            continue
                        if band_key in {UP_KEY, DOWN_KEY, "up", "down"}:
                            direction = 1 if band_key in {UP_KEY, "up"} else -1
                            DEBUG_LOG.debug("Band adjustment key=%r", band_key)
                            chat_int.show_request(call, band_key)
                            chat_int.show_adjustment(root, language, _band_change(root, radio, language, direction))
                        elif band_key == "h":
                            from modules import help_int
                            chat_int.show_request(call, band_key)
                            chat_int.show_response(help_int.get_help(root, language, "h002"))
                        elif band_key in {"\r", "\n"}:
                            chat_int.show_back(root, language)
                            break
                        elif band_key in chat_int.TOP_LEVEL_COMMANDS:
                            DEBUG_LOG.debug("Leaving band adjustment and queueing command key=%r", band_key)
                            pending_key = band_key
                            break
                        else:
                            chat_int.show_invalid(root, language)
                    response = None
                elif key == "c":
                    from modules import cw_control
                    pending_key = cw_control.control(
                        sys.modules[__name__], root, radio, language, read_radio_key, watch)
                    response = None
                elif key == "f":
                    pending_key = filter_control.control(
                        sys.modules[__name__], root, radio, language,
                        call, read_radio_key, watch)
                    response = None
                elif key in {"a", "r"}:
                    pending_key = gain_control.control(
                        sys.modules[__name__], root, radio, language, key,
                        call, read_radio_key, watch)
                    response = None
                elif key == "v":
                    response = verify_settings.verify(sys.modules[__name__], root, radio, language)
                elif key in {"p", "u"}:
                    name, help_id = ("preamp", "h071") if key == "p" else ("attenuator", "h072")
                    pending_key = verify_settings.select(
                        sys.modules[__name__], root, radio, language, name, read_radio_key,
                        watch, help_id, forward_command=True)
                    response = None
                elif key == "s":
                    response = _read_label(root, language, "l068", "Settings")
                    chat_int.show_response(response)
                    response = None
                    recovery_selected = False
                    while True:
                        try:
                            settings_key = read_radio_key()
                        except (RuntimeError, OSError) as error:
                            print(f"\n{error}", file=sys.stderr)
                            response = None
                            break
                        if watch.lost:
                            pending_key = settings_key or "w"
                            break
                        if not settings_key:
                            continue
                        settings_key = settings_key.casefold()
                        if settings_key not in {"k", "h", "b", "q"}:
                            recovery_selected = False
                        if settings_key == "w":
                            wifi_control.control(root, language, read_radio_key, watch)
                            break
                        if settings_key == "f":
                            from modules import setup_files
                            setup_files.control(sys.modules[__name__], root, language, read_radio_key)
                            break
                        if (settings_key == "d" and os.environ.get("YAC_PI_WIFI") == "1"
                                and getattr(sys.stdout, "speech", None)):
                            from modules import pi_speech_output
                            pi_speech_output.control(root, language, read_radio_key, sys.stdout)
                            break
                        if settings_key == "c" and wifi_control.enabled():
                            from modules import pi_password
                            pi_password.control(root, language, read_radio_key, watch)
                            break
                        if settings_key == "r":
                            from modules import region_control
                            region_control.control(sys.modules[__name__], root, language,
                                                   read_radio_key, watch)
                            break
                        if settings_key == "i":
                            from modules import radio_info
                            radio_info.control(sys.modules[__name__], root, radio, language)
                            break
                        if settings_key == "j":
                            _debug_control(root, language, read_radio_key, watch)
                            break
                        if settings_key == "u":
                            if update_control.confirm(root, language, read_radio_key):
                                return update_control.REQUEST
                            break
                        if settings_key == "g":
                            from modules import general_volume
                            if general_volume.available():
                                general_volume.control(root, language, read_radio_key, watch)
                                break
                        if settings_key == "k":
                            from modules import braille_recovery
                            if braille_recovery.available():
                                braille_recovery.control(root, language, toggle=recovery_selected)
                                recovery_selected = True
                                continue
                        if settings_key == "l":
                            if getattr(sys.stdout, "speech", None) is not None:
                                from modules import piper_levels
                                if piper_levels.choose_voice(root, language, read_radio_key, sys.stdout,
                                                             watch=watch):
                                    pending_key = "w"
                                break
                        if settings_key in {"y", "l"}:
                            access_control.control(root, language, read_radio_key, watch,
                                                   modes=settings_key == "y")
                            break
                        if settings_key == "o":
                            radio_power.control(sys.modules[__name__], root, language, read_radio_key, watch)
                            break
                        if settings_key == "s":
                            DEBUG_LOG.debug("Settings key=%r", settings_key)
                            chat_int.show_request(call, settings_key)
                            from modules import step_control
                            step_control.control(sys.modules[__name__], root, radio, language, settings)
                            break
                        if settings_key == "e":
                            result = speech_processor.control(
                                sys.modules[__name__], root, radio, language, read_radio_key, watch
                            )
                            if result == 'unavailable':
                                chat_int.show_response(_read_label(root, language, "l068", "Settings"))
                                continue
                            break
                        if settings_key == "a":
                            chat_int.show_response(agc_control.cycle(
                                sys.modules[__name__], root, radio, language,
                                read_key=read_radio_key, watch=watch))
                            break
                        if settings_key == "h":
                            from modules import help_int
                            help_id = "h088" if recovery_selected else "h009"
                            chat_int.show_response(help_int.get_help(root, language, help_id))
                            continue
                        if settings_key == "m":
                            mic_gain.control(sys.modules[__name__], root, radio, language, read_radio_key, watch)
                            break
                        if settings_key == "n":
                            from modules import monitor_control
                            pending_key = monitor_control.control(
                                sys.modules[__name__], root, radio, language, read_radio_key, watch)
                            break
                        if settings_key == "p":
                            chat_int.show_request(call, settings_key)
                            power_control.edit(sys.modules[__name__], root, radio, language)
                            break
                        if settings_key == "t":
                            chat_int.show_request(call, settings_key)
                            from modules import tuner_control
                            tuner_control.control(sys.modules[__name__], root, radio, language,
                                                  read_radio_key, watch)
                            break
                        if settings_key == "v":
                            setting_selector.vfo(sys.modules[__name__], root, radio, language, read_radio_key, watch)
                            break
                        if settings_key == "b":
                            break
                        if settings_key in {"k", "q"}:
                            chat_int.show_invalid(root, language)
                            continue
                        DEBUG_LOG.debug("Leaving Settings and queueing command key=%r", settings_key)
                        pending_key = settings_key
                        response = None
                        break
                    if pending_key is None and not watch.lost:
                        chat_int.show_back(root, language)
                elif key == "g":
                    from modules import swr_control
                    swr_control.control(sys.modules[__name__], root, radio, language,
                                        read_radio_key, watch)
                    response = None
                elif key == "d":
                    if decoders.control(read_radio_key) == "u":
                        if update_control.confirm(root, language, read_radio_key):
                            return update_control.REQUEST
                        if not watch.lost:
                            chat_int.show_back(root, language)
                    response = None
                elif key == "y":
                    from modules import memories
                    memories.control(sys.modules[__name__], root, radio, language, read_radio_key, watch)
                    response = None
                elif key == "j":
                    from modules import dx_spots, name_call_sel, region_plan
                    station_settings = _read_settings(root / "yac.ini")
                    station_call = station_settings.get("call", "")
                    if not name_call_sel.valid_station_value("call", station_call):
                        chat_int.show_response(_read_label(root, language, 'l590', 'No Callsign'))
                        if not name_call_sel.edit_station(sys.modules[__name__], root, language,
                                                          read_radio_key, "call"):
                            chat_int.show_back(root, language)
                            response = None
                            continue
                        station_call = _read_settings(root / "yac.ini").get("call", "")
                    dx_spots.control(
                        root, language, station_call, read_radio_key,
                        lambda frequency, mode: (_radio_error(root, radio, language) if watch.lost
                                                 else _tune_dx_spot(root, radio, language, frequency, mode)),
                        region_plan.selected(station_settings),
                        lambda: (_read_label(root, language, 'l109', 'Reconnecting') if watch.lost
                                 else _dispatch(root, radio, language, "w", None) or ""))
                    response = None
                elif key == "k":
                    from modules import lock_control
                    pending_key = lock_control.control(
                        sys.modules[__name__], root, radio, language, read_radio_key, watch)
                    response = None
                elif key == "x":
                    pending_key = antenna_control.control(
                        sys.modules[__name__], root, radio, language, read_radio_key, watch)
                    response = None
                elif key == "l":
                    split_control.control(sys.modules[__name__], root, radio, language, read_radio_key)
                    response = None
                elif key == "i":
                    response = None
                    try:
                        _tone_control(root, radio, language, call)
                    except (RuntimeError, OSError) as error:
                        print(f"\n{error}", file=sys.stderr)
                    except (EOFError, KeyboardInterrupt):
                        print()
                elif key == "o":
                    pending_key = offset_control.control(sys.modules[__name__], root, radio, language,
                                                         call, read_radio_key, watch)
                    response = None
                elif key in {UP_KEY, DOWN_KEY, "up", "down"}:
                    direction = 1 if key in {UP_KEY, "up"} else -1
                    chat_int.show_adjustment(root, language, _step_frequency(
                        root, radio, language, settings, direction))
                    response = None
                elif key == "z":
                    response = _round_frequency_to_500_hz(root, radio, language)
                else:
                    response = _dispatch(root, radio, language, key, None)
                chat_int.show_response(response or "")
    except RecoveryExpired:
        return 1
    finally:
        try:
            decoders.close()
            from modules import swr_control
            restore_error = swr_control.recover(radio)
            if restore_error:
                chat_int.show_response(_read_label(root, language, restore_error, 'Restore failed'))
            if (confirmed_quit and not elecraft_kx3.is_trial(radio) and not icom_7100.is_trial(radio)
                    and not watch.lost and not restore_error
                    and radio_power.setting(_read_settings(root / 'yac.ini')) == 'stop'):
                try:
                    radio_power.power_off(radio)
                except OSError:
                    DEBUG_LOG.exception("Radio power-off failed")
                    chat_int.show_response(_read_label(root, language, 'l050', 'Radio Error'))
        finally:
            radio.close()
            del radio._yac_connection_watch
    return 0


def main(argv: list[str] | None = None) -> int:
    from modules.update_lock import application_lock
    from modules.piper_speech import output as speech_output
    root = project_root()
    try:
        with speech_output(root):
            try:
                with application_lock(root):
                    result = _main(argv)
                if result == update_control.REQUEST:
                    return update_control.run(root)
                return result
            except IniError as error:
                print(_read_label(root, error.language, 'l025', 'INI Error'))
            except RuntimeError as error:
                print(str(error), file=sys.stderr)
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
