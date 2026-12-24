"""Display compact YAC responses for speech and braille.

This module owns presentation only. Key bindings, terminal input, and radio
commands are orchestrated by yac.py.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path


_response_open = False
_stream_open = False
LOG = logging.getLogger('yac.output')


def finish_response() -> None:
    """Advance only when needed, keeping a response under the cursor until then."""
    global _response_open, _stream_open
    if _response_open:
        sys.stdout.write("\n")
        _response_open = False
    _stream_open = False


def label(root: Path, language: str, key: str, fallback: str = "") -> str:
    """Read one localized label, using the supplied fallback if unavailable."""
    try:
        return (root / "lang" / language / "labels" / key).read_text(
            encoding="utf-8-sig"
        ).strip()
    except OSError:
        return fallback


def show_prompt(call: str) -> None:
    global _response_open
    _response_open = False


def show_request(call: str, request: str, *, prompt_open: bool = False) -> None:
    """Command keys are deliberately silent; responses start their own lines."""


def show_frequency_prompt(root: Path, language: str) -> None:
    finish_response()
    sys.stdout.write(label(root, language, "l033", "New Freq") + " ")
    sys.stdout.flush()


def show_step_size_prompt(root: Path, language: str, mode: str, value: int) -> None:
    show_response(f"{mode} {value} Hz")
    prompt = label(root, language, "l069", "New Step")
    finish_response()
    sys.stdout.write(prompt + " ")
    sys.stdout.flush()


def show_response(response: str, *, movement: bool = False) -> None:
    global _response_open
    if response:
        LOG.debug('Response %r', response)
        # Keep the terminal cursor on the response so cursor-following braille
        # displays leave that response under the user's fingertips. The next
        # request starts a new transcript line after its key has been read.
        finish_response()
        write_movement = getattr(sys.stdout, "write_movement", None) if movement else None
        if write_movement is None:
            sys.stdout.write(response)
        else:
            write_movement(response)
        sys.stdout.flush()
        _response_open = True


TOP_LEVEL_COMMANDS = frozenset('abcdefgijlmoprstuvwxz')


def show_invalid(root: Path, language: str) -> None:
    show_response(label(root, language, 'l356', 'Invalid'))


def show_adjustment(root, language, response):
    """Replace older adjustment speech while keeping status errors in the queue."""
    if response:
        failures = (label(root, language, key)
                    for key in ('l050', 'l061', 'l072', 'l127', 'l129', 'l356', 'l373', 'l374'))
        show_response(response, movement=not any(text and response.startswith(text) for text in failures))


def show_stream(text: str) -> None:
    """Append received text; ordinary responses keep their separate lines."""
    global _response_open, _stream_open
    if text:
        LOG.debug('Stream %r', text)
        if not _stream_open:
            finish_response()
        sys.stdout.write(text)
        sys.stdout.flush()
        _response_open = _stream_open = True


def show_goodbye(root: Path, language: str, call: str = "") -> None:
    finish_response()
    goodbye = label(root, language, "l032", "Bye")
    print(f"{goodbye} {call.strip()}".rstrip())



def show_back(root: Path, language: str) -> None:
    show_response(label(root, language, "l207", "Top Level"))


def show_done(root: Path, language: str) -> None:
    show_response(label(root, language, "l354", "Done"))
