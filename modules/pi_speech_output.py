"""Confirm the Pi's speech output by listening to a test phrase."""
from configparser import ConfigParser, Error
from dataclasses import replace
import logging
import os
from pathlib import Path
import sys
import time

from modules import chat_int, help_int, hints, lang_sel, pi_audio_output, piper_levels
from modules.espeak_speech import EspeakConfig

LOG = logging.getLogger('yac')


class PreviewExpired(Exception):
    pass


def save(device, home):
    path = home / '.config/yac/piper.ini'
    preferences = ConfigParser(interpolation=None)
    preferences.read(path, encoding='utf-8')
    if not preferences.has_section('piper'):
        preferences.add_section('piper')
    preferences['piper']['device'] = device
    piper_levels.write_preferences(path, preferences)


def choose(root, language, *, current=None, read_key=lang_sel.read_key):
    words = hints.get_hint(root, language, 'm113')
    devices = pi_audio_output.playback_devices()
    if current in devices:
        devices.remove(current)
        devices.insert(0, current)
    for device in devices:
        while True:
            print(f'{device}  {words}', file=getattr(sys.stdout, 'terminal', sys.stdout), flush=True)
            preview = None
            try:
                config = EspeakConfig.from_preferences(device)
                preview = piper_levels.start(root, config, language)
                preview.wait_until_ready(timeout=5)
                preview.say(words)
                preview.wait_until_spoken(timeout=10)
                if preview.error:
                    break
                deadline = time.monotonic() + 8

                def check_deadline():
                    if time.monotonic() >= deadline:
                        raise PreviewExpired

                key = read_key(idle_callback=check_deadline).casefold()
            except PreviewExpired:
                break
            except (OSError, ValueError, RuntimeError):
                LOG.exception('Speech output test failed for %s', device)
                break
            finally:
                if preview is not None:
                    preview.close()
            if key in {'\r', '\n'}:
                return device
            if key == 'b':
                return None
            if key == 'h':
                print(help_int.get_help(root, language, 'h102'), flush=True)
            else:
                chat_int.show_response(lang_sel.read_label(root, language, 'l356'))
    return None


def control(root, language, read_key, spoken):
    previous = spoken.speech
    replacement = None
    try:
        previous.wait_until_spoken(timeout=3)
    except RuntimeError:
        LOG.debug('Previous speech did not finish before output selection', exc_info=True)
    try:
        device = choose(root, language, current=previous.config.device, read_key=read_key)
        if device is None:
            chat_int.show_response(lang_sel.read_label(root, language, 'l355'))
            return
        if device == previous.config.device:
            save(device, Path.home())
            return
        replacement = piper_levels.start(root, replace(previous.config, device=device), language)
        replacement.wait_until_ready(timeout=5)
        save(device, Path.home())
    except (Error, OSError, ValueError, RuntimeError):
        LOG.exception('Could not change Pi speech output')
        chat_int.show_response(hints.get_hint(root, language, 'm114'))
        if replacement is not None:
            replacement.close()
        return
    spoken.speech = replacement
    spoken.failure_reported = False
    os.environ['YAC_PIPER_DEVICE'] = device
    previous.close()
