"""Adjust the ALSA playback mixer for the Pi's speech output."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from modules import chat_int, help_int, hints


def available():
    return os.environ.get('YAC_GENERAL_VOLUME') == '1'


def command(*args):
    return subprocess.check_output(args, text=True, encoding='utf-8', timeout=3,
                                   stderr=subprocess.PIPE, env=dict(os.environ, LC_ALL='C'))


def mixer(device):
    explicit = re.fullmatch(r'(?:plug)?hw:(?:CARD=)?([\w-]+)(?:,(?:DEV=)?\d+)?', device)
    if explicit:
        card = explicit[1]
        card_id = (Path('/proc/asound') / f'card{card}' / 'id').read_text().strip() if card.isdecimal() else card
        base = ('amixer', '-c', card)
    elif device == 'default':
        base = ('amixer', '-D', 'default')
        info = command(*base, 'info')
        match = re.search(r"^Card\s+\S+\s+'([^']+)'", info, re.MULTILINE)
        card_id = match[1] if match else 'default'
    else:
        raise ValueError('Unknown ALSA playback device')

    identity = f'alsa-{card_id}'
    controls = re.findall(r"Simple mixer control '(.*)',(\d+)", command(*base, 'scontrols'))
    for name in ('Master', 'PCM', 'Speaker', 'Headphone'):
        for control, index in controls:
            if control == name:
                args = (*base, 'sget', f'{control},{index}')
                details = command(*args)
                if re.search(r'Capabilities:.*\bpvolume\b', details):
                    return args, f'{identity}/{control},{index}'
    raise ValueError('No supported ALSA playback volume control')


def level(args):
    details = command(*args)
    levels = re.findall(r'Playback \d+ \[(\d+)%\]', details)
    if not levels:
        raise ValueError('ALSA playback level is unavailable')
    return max(map(int, levels))


def set_level(args, value):
    command(*args[:-2], 'sset', args[-1], f'{value}%')


def preferences(home=None):
    return (home or Path.home()) / '.config/yac/alsa-volume.json'


def read_saved(home=None):
    try:
        values = json.loads(preferences(home).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(values, dict) or any(type(value) is not int or not 0 <= value <= 100
                                           for value in values.values()):
        raise ValueError('Invalid saved ALSA volume')
    return values


def save_level(identity, volume, home=None):
    path = preferences(home)
    values = read_saved(home)
    if values.get(identity) == volume:
        return
    values[identity] = volume
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         delete=False) as stream:
            pending = Path(stream.name)
            json.dump(values, stream)
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def restore(device, home=None):
    saved = read_saved(home)
    if not saved:
        return
    args, identity = mixer(device)
    if identity in saved and level(args) != saved[identity]:
        set_level(args, saved[identity])


def control(root, language, read_key, watch):
    def announce(value, *, movement=False):
        name = chat_int.label(root, language, 'l467')
        chat_int.show_response(f'{name} {value}%', movement=movement)

    try:
        args, identity = mixer(os.environ.get('YAC_PIPER_DEVICE', 'default'))
        current = level(args)
        announce(current)
        while not watch.lost:
            key = read_key().casefold()
            if watch.lost:
                return
            if key in {'\r', '\n', '\x03', '\x04'}:
                chat_int.show_done(root, language)
                return
            if key == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h084'))
                announce(current)
            elif key in {'.', ',', 'up', 'down'}:
                target = min(100, max(0, current + (5 if key in {'.', 'up'} else -5)))
                if target != current:
                    set_level(args, target)
                current = level(args)
                announce(current, movement=True)
                try:
                    save_level(identity, current)
                except (OSError, ValueError):
                    chat_int.show_response(hints.get_hint(root, language, 'm076'))
            elif key:
                chat_int.show_invalid(root, language)
    except (OSError, ValueError, subprocess.SubprocessError):
        chat_int.show_response(chat_int.label(root, language, 'l468'))
