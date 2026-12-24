"""Ask for and save the user's preferred name or callsign."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path


from modules.ini_settings import MAX_CALL_LENGTH, save_error


def _read_label(root: Path, language: str, label_id: str, fallback: str) -> str:
    try:
        return (root / "lang" / language / "labels" / label_id).read_text(
            encoding="utf-8-sig"
        ).strip()
    except OSError:
        return fallback


def _save_call(ini_path: Path, call: str) -> None:
    try:
        _write_call(ini_path, call)
    except (OSError, UnicodeError) as error:
        save_error(ini_path, error)


def _write_call(ini_path: Path, call: str, *, key: str = 'call') -> None:
    """Set a station identity field while preserving the rest of the INI."""
    contents = ini_path.read_text(encoding="utf-8-sig") if ini_path.exists() else ""
    newline = "\r\n" if "\r\n" in contents else "\n"
    lines = contents.splitlines(keepends=True)
    section_start: int | None = None
    section_end = len(lines)
    call_line: int | None = None

    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        header = re.match(r"^[ \t]*\[([^\]]+)\]", body)
        if header:
            if section_start is not None:
                section_end = index
                break
            if header.group(1).strip().casefold() == "yac":
                section_start = index
                continue
        if section_start is not None and re.match(
            rf"^[ \t]*{key}[ \t]*=", body, re.IGNORECASE
        ):
            call_line = index

    if section_start is None:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        if lines and lines[-1].strip():
            lines.append(newline)
        lines.extend((f"[yac]{newline}", f"{key}={call}{newline}"))
    elif call_line is not None:
        old_line = lines[call_line]
        ending = "\r\n" if old_line.endswith("\r\n") else "\n" if old_line.endswith("\n") else ""
        prefix = re.match(rf"^([ \t]*{key}[ \t]*=[ \t]*)", old_line, re.IGNORECASE)
        lines[call_line] = f"{prefix.group(1)}{call}{ending}"
    else:
        insertion = section_end
        while insertion > section_start + 1 and not lines[insertion - 1].strip():
            insertion -= 1
        lines.insert(insertion, f"{key}={call}{newline}")

    ini_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=ini_path.parent,
            prefix=f".{ini_path.name}.", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_file.write("".join(lines))
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, ini_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _draw_input(buffer: list[str], cursor: int, previous_length: int) -> int:
    """Redraw the short editable input and leave the cursor at its position."""
    value = "".join(buffer)
    width = max(previous_length, len(buffer))
    sys.stdout.write("\r" + " " * width + "\r" + value)
    if len(buffer) > cursor:
        sys.stdout.write("\b" * (len(buffer) - cursor))
    sys.stdout.flush()
    return len(buffer)


def _read_edit_key() -> str:
    if os.name == "nt":
        import msvcrt

        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):
            return {
                "K": "left", "M": "right", "G": "home", "O": "end", "S": "delete",
            }.get(msvcrt.getwch(), "")
        if key in ("\r", "\n"):
            return "enter"
        if key in ("\b", "\x7f"):
            return "backspace"
        if key == "\x03":
            raise KeyboardInterrupt
        return key

    import select

    key = sys.stdin.read(1)
    if key in ("\r", "\n"):
        return "enter"
    if key in ("\x7f", "\x08"):
        return "backspace"
    if key == "\x03":
        raise KeyboardInterrupt
    if key != "\x1b":
        return key

    sequence = ""
    for _ in range(3):
        if not select.select([sys.stdin], [], [], 0.05)[0]:
            break
        sequence += sys.stdin.read(1)
    return {
        "[D": "left", "[C": "right", "[H": "home", "[F": "end",
        "[3~": "delete", "OH": "home", "OF": "end",
    }.get(sequence, "")


def _edit_line(initial: str = "", *, max_length: int = MAX_CALL_LENGTH) -> str:
    """Read one echoed line with insertion, deletion, and cursor movement."""
    if os.name != "nt":
        if not sys.stdin.isatty():
            raise RuntimeError("Name entry requires an interactive terminal.")
        import termios
        import tty

        descriptor = sys.stdin.fileno()
        previous_settings = termios.tcgetattr(descriptor)
        tty.setraw(descriptor)
    else:
        previous_settings = None

    buffer = list(initial[:max_length])
    cursor = len(buffer)
    drawn_length = _draw_input(buffer, cursor, 0)
    try:
        while True:
            key = _read_edit_key()
            if key == "enter":
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(buffer)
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
                    del buffer[cursor - 1]
                    cursor -= 1
            elif key == "delete":
                if cursor < len(buffer):
                    del buffer[cursor]
            elif len(key) == 1 and key.isprintable():
                if len(buffer) < max_length:
                    buffer.insert(cursor, key)
                    cursor += 1
                else:
                    sys.stdout.write("\a")
            drawn_length = _draw_input(buffer, cursor, drawn_length)
    finally:
        if previous_settings is not None:
            termios.tcsetattr(descriptor, termios.TCSADRAIN, previous_settings)


def _confirm_entry(root: Path, language: str) -> bool:
    from modules import help_int, lang_sel

    confirmation = _read_label(root, language, 'l007', 'Continue Y/N?')
    print(confirmation, flush=True)
    while True:
        key = lang_sel.read_key().casefold()
        if key in ('y', 'n'):
            return key == 'y'
        if key == 'h':
            print(help_int.get_help(root, language, 'h028'))
            print(confirmation, flush=True)


def collect_name(
    root: Path, ini_path: Path, language: str
) -> str:
    """Collect a personal name separately from digital station identity."""
    prompt = _read_label(root, language, "l587", "Name?")
    entered_label = _read_label(root, language, "l588", "Name =")

    while True:
        print(prompt, flush=True)
        name = _edit_line("").strip()
        if not name:
            continue

        print(f'{entered_label} {name}')
        if _confirm_entry(root, language):
            try:
                _write_call(ini_path, name, key='name')
            except (OSError, UnicodeError) as error:
                save_error(ini_path, error)
            os.system("cls" if os.name == "nt" else "clear")
            return name
        print()


def offer_name(root: Path, ini_path: Path, language: str) -> None:
    """Give an existing operator a one-time choice of personal greeting."""
    from modules import help_int, lang_sel

    prompt = _read_label(root, language, 'l593', 'Add Name Y/N?')
    print(prompt, flush=True)
    while True:
        key = lang_sel.read_key().casefold()
        if key == 'y':
            collect_name(root, ini_path, language)
            return
        if key in ('n', 'b'):
            try:
                _write_call(ini_path, 'true', key='name_prompt_declined')
            except (OSError, UnicodeError) as error:
                save_error(ini_path, error)
            return
        if key == 'h':
            print(help_int.get_help(root, language, 'h028'))
        else:
            print(_read_label(root, language, 'l356', 'Invalid'))
        print(prompt, flush=True)


def valid_station_value(key, value):
    from modules.ft_decode_filter import CALL, grid_center

    if key == 'call':
        return (len(value) <= MAX_CALL_LENGTH and all(value.split('/'))
                and CALL.fullmatch(value.upper()) is not None)
    return grid_center(value) is not None


def edit_station(yac, root, language, read_key, key, current=''):
    from modules import chat_int, help_int, hints

    ini = root / 'yac.ini'
    prompt = (_read_label(root, language, 'l004', 'Callsign?') if key == 'call'
              else hints.get_hint(root, language, 'm009'))
    review = _read_label(root, language, 'l006' if key == 'call' else 'l446', '')
    confirmation = _read_label(root, language, 'l007', 'Continue Y/N?')
    while True:
        chat_int.show_response(prompt)
        value = _edit_line(current).strip().upper()
        if value in {'', 'B'}:
            return False
        if not valid_station_value(key, value):
            chat_int.show_invalid(root, language)
            continue
        chat_int.show_response(f'{review} {value}')
        chat_int.show_response(confirmation)
        while True:
            answer = read_key().casefold()
            if answer in {'b', ''}:
                return False
            if answer == 'n':
                current = value
                break
            if answer == 'y':
                yac._set_yac_value(ini, key, value)
                return True
            if answer == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h127'))
                chat_int.show_response(confirmation)
            else:
                chat_int.show_invalid(root, language)


def station_setup(yac, root, language, read_key):
    from modules import chat_int, help_int

    chat_int.show_response(_read_label(root, language, 'l589', 'Station Setup'))
    while True:
        key = read_key().casefold()
        if key in {'b', ''}:
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h127'))
        elif key in {'c', 'g'}:
            field = 'call' if key == 'c' else 'ft_grid'
            current = yac._read_settings(root / 'yac.ini').get(field, '')
            edit_station(yac, root, language, read_key, field, current)
            chat_int.show_response(_read_label(root, language, 'l589', 'Station Setup'))
        else:
            chat_int.show_invalid(root, language)
