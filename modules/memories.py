"""YAC's quick frequency and mode bookmarks."""
import json
import logging
import re

from modules import chat_int, help_int
from modules.ini_settings import IniError


LOG = logging.getLogger('yac')
KEY = 'quick_bookmarks'
FREQUENCY = re.compile(r'[0-9]{1,5}(?:\.[0-9]{1,6})?')


def read_bookmarks(value):
    stored = json.loads(value)
    if not isinstance(stored, list):
        raise ValueError('Quick bookmarks must be a list')
    entries = []
    for entry in stored:
        if (not isinstance(entry, list) or len(entry) != 2
                or not all(isinstance(item, str) for item in entry)
                or not FREQUENCY.fullmatch(entry[0]) or not entry[1]):
            raise ValueError('Invalid quick bookmark')
        entries.append(tuple(entry))
    return entries


def control(app, root, radio, language, read_key, watch):
    def label(key):
        return chat_int.label(root, language, key)

    chat_int.show_response(label('l500'))
    while True:
        key = read_key().casefold()
        if key == 'b':
            chat_int.show_back(root, language)
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h100'))
        elif key == 'q':
            if quick_bookmarks(app, root, radio, language, read_key, watch):
                chat_int.show_back(root, language)
                return
            chat_int.show_response(label('l500'))
        elif key:
            chat_int.show_invalid(root, language)


def quick_bookmarks(app, root, radio, language, read_key, watch):
    """Return True when B leaves the list for Top Level."""
    ini = root / 'yac.ini'
    try:
        entries = read_bookmarks(app._read_settings(ini).get(KEY, '[]'))
    except (OSError, ValueError, IniError):
        LOG.exception('Could not load quick bookmarks')
        chat_int.show_response(chat_int.label(root, language, 'l504'))
        return False

    index = 0

    def selection():
        if not entries:
            return chat_int.label(root, language, 'l502')
        frequency, mode = entries[index]
        if language in {'de', 'es', 'pl'}:
            frequency = frequency.replace('.', ',')
        return f'{frequency} MHz, {app._spoken_mode(mode, root, language)}'

    def store(updated):
        try:
            app._write_yac_value(ini, KEY, json.dumps(updated))
        except (OSError, UnicodeError):
            LOG.exception('Could not write quick bookmarks')
            chat_int.show_response(chat_int.label(root, language, 'l504'))
            return False
        return True

    def confirm_delete():
        prompt = chat_int.label(root, language, 'l509')
        chat_int.show_response(prompt)
        while True:
            key = read_key().casefold()
            if key in ('\r', '\n'):
                return True
            if key == 'b':
                return False
            if key == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h105'))
                chat_int.show_response(prompt)
            elif key:
                chat_int.show_invalid(root, language)

    title = chat_int.label(root, language, 'l501')
    chat_int.show_response(f'{title}. {selection()}')
    while True:
        key = read_key().casefold()
        if key == 'b':
            return True
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h101'))
        elif key == 'd':
            if entries and confirm_delete():
                updated = entries[:index] + entries[index + 1:]
                if not store(updated):
                    continue
                entries = updated
                index = min(index, len(entries) - 1) if entries else 0
            chat_int.show_response(selection())
        elif key in ('.', ',', 'up', 'down'):
            if entries:
                direction = 1 if key in ('.', 'up') else -1
                index = (index + direction) % len(entries)
            chat_int.show_response(selection(), movement=True)
        elif key in ('\r', '\n', 's'):
            if watch.lost:
                chat_int.show_response(chat_int.label(root, language, 'l109'))
            elif key == 's':
                frequency = app._current_frequency(root, radio)
                mode = dict(app._available_modes(radio)).get(app._current_mode_code(radio))
                if not frequency or not FREQUENCY.fullmatch(frequency) or not mode:
                    chat_int.show_response(app._radio_error(root, radio, language))
                    continue
                entry = frequency, mode
                updated = [entry, *(item for item in entries if item != entry)]
                if not store(updated):
                    continue
                entries, index = updated, 0
                saved = chat_int.label(root, language, 'l503')
                chat_int.show_response(f'{saved}. {selection()}')
            elif entries:
                result, recalled = _recall(app, root, radio, language, *entries[index])
                if recalled:
                    chat_int.show_response(app._dispatch(root, radio, language, 'w', None))
                else:
                    chat_int.show_response(result)
            else:
                chat_int.show_response(selection())
        elif key:
            chat_int.show_invalid(root, language)


def _recall(app, root, radio, language, frequency, mode):
    modes = {name: code for code, name in app._available_modes(radio)}
    if mode not in modes:
        return chat_int.label(root, language, 'l129'), False
    original_frequency = app._current_frequency(root, radio)
    original_mode = app._current_mode_code(radio)
    if original_frequency is None or original_mode is None:
        return app._radio_error(root, radio, language), False
    result = app._set_frequency(root, radio, language, frequency, original_frequency)
    if not FREQUENCY.fullmatch(result):
        return result, False
    try:
        if app._current_mode_code(radio) == modes[mode] or app._set_mode(radio, modes[mode]):
            return result, True
    except (OSError, RuntimeError):
        LOG.exception('Could not recall bookmark mode')
    try:
        restored_frequency = app._set_frequency(root, radio, language, original_frequency)
        restored_mode = (app._current_mode_code(radio) == original_mode
                         or app._set_mode(radio, original_mode))
        if FREQUENCY.fullmatch(restored_frequency) and restored_mode:
            return app._radio_error(root, radio, language), False
    except (OSError, RuntimeError):
        LOG.exception('Could not restore tuning after bookmark recall')
    return chat_int.label(root, language, 'l373'), False
