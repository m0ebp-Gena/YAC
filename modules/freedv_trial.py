"""Opt-in Pi recording trial using the standalone RADE V1 tools."""
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from modules import chat_int, help_int, hints
from modules import freedv_reporter

LOG = logging.getLogger('yac')


def enabled():
    return sys.platform == 'linux' and bool(os.environ.get('YAC_FREEDV_TEST'))


def demo():
    return enabled() and os.environ.get('YAC_FREEDV_LIVE') != '1'


def control(root, language, read_key, tune, is_dummy, read_frequency=None):
    def announce():
        chat_int.show_response(chat_int.label(root, language, 'l531', 'FreeDV Test'))
        chat_int.show_response(hints.get_hint(root, language, 'm159'))

    announce()
    while True:
        key = read_key().casefold()
        if key in {'b', ''}:
            return
        if key == 'j':
            freedv_reporter.control(root, language, read_key, tune,
                                    read_frequency() if read_frequency else None)
            announce()
        elif key == 's' and is_dummy:
            run(root, language, read_key)
            announce()
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h114'))
        else:
            chat_int.show_invalid(root, language)


def run(root, language, read_key):
    def say(hint):
        chat_int.show_response(hints.get_hint(root, language, hint))

    folder = Path(os.environ['YAC_FREEDV_TEST'])
    device = os.environ.get('YAC_FREEDV_LISTEN_DEVICE')
    if not device:
        say('m139')
        return

    chat_int.show_response(chat_int.label(root, language, 'l531', 'FreeDV Test'))
    speech = getattr(sys.stdout, 'speech', None)
    with tempfile.TemporaryDirectory(prefix='yac-freedv-') as scratch:
        decoded = Path(scratch) / 'decoded.wav'
        try:
            subprocess.run(
                [str(folder / 'build/rade/rade_rx_wav'), '-v', '0',
                 str(folder / 'recordings/rade-v1-signal.wav'), str(decoded)],
                capture_output=True, check=True, timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            LOG.exception('FreeDV trial could not decode the recording')
            say('m149')
            return

        player = None
        try:
            while True:
                if speech is not None:
                    speech.wait_until_spoken(timeout=5)
                player = subprocess.Popen(
                    ['aplay', '-q', '-D', device, str(decoded)],
                    stdin=subprocess.DEVNULL,
                )
                while True:
                    key = read_key().casefold()
                    if key in ('b', ''):
                        return
                    if key == 's' and player.poll() is not None:
                        break
                    if key == 'v':
                        result = player.poll()
                        say('m150' if result is None else 'm151' if result == 0 else 'm149')
                    elif key == 'h':
                        chat_int.show_response(help_int.get_help(root, language, 'h114'))
                    else:
                        chat_int.show_invalid(root, language)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            LOG.exception('FreeDV trial playback failed')
            say('m149')
        finally:
            if player is not None and player.poll() is None:
                player.terminate()
                try:
                    player.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    player.kill()
                    player.wait()
