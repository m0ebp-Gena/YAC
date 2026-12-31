"""Repair live audio on installed YAC Pi images without leaving speech."""
import getpass
import importlib
import logging
import os
import subprocess

from modules import chat_int, help_int, hints, wifi_control

LOG = logging.getLogger('yac.update')
PORTAUDIO = 'import ctypes; ctypes.CDLL("libportaudio.so.2")'
AUDIO = 'import sounddevice as sd; sd.get_portaudio_version()'


def _works(python, probe):
    return subprocess.run([str(python), '-I', '-B', '-c', probe],
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=20).returncode == 0


def _password(root, language):
    # Same console echo protection as S C. Never use the logged key reader.
    wifi_control.bridge({'action': 'private-start'})
    try:
        return wifi_control.field(hints.get_hint(root, language, 'm078'), secret=True)
    finally:
        wifi_control.bridge({'action': 'private-end'})


def _portaudio(password):
    # Only the distribution package manager runs as root. Do not cache sudo
    # authentication, pass a password on the command line or log its output.
    for args in (['update'], ['install', '-y', '--no-remove', '--no-install-recommends', 'libportaudio2']):
        result = subprocess.run(
            ['/usr/bin/sudo', '-k', '-S', '-p', '', '--', '/usr/bin/apt-get',
             '-o', 'Acquire::Retries=1', '-o', 'Acquire::http::Timeout=30', *args],
            input=password.encode('utf-8') + b'\n', stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, cwd='/', timeout=600)
        if result.returncode:
            LOG.warning('Pi audio apt %s returned %s', args[0], result.returncode)
            return 'm089' if result.returncode == 1 else 'm207'
    return None


def _install(root, language, python, system_missing):
    def report(code):
        chat_int.show_response(hints.get_hint(root, language, code))

    if system_missing:
        try:
            password = _password(root, language)
        except (getpass.GetPassWarning, wifi_control.WifiError, OSError, subprocess.SubprocessError):
            chat_int.show_response(chat_int.label(root, language, 'l347'))
            return
        if not password:
            chat_int.show_response(chat_int.label(root, language, 'l355'))
            return
        if not password.isprintable() or len(password.encode('utf-8')) > 256:
            chat_int.show_invalid(root, language)
            return
        report('m205')
        error = _portaudio(password)
        del password
        if error:
            report(error)
            return
        if not _works(python, PORTAUDIO):
            report('m207')
            return
    if not _works(python, AUDIO):
        report('m206')
        result = subprocess.run(
            [str(python), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check',
             '--no-input', 'install', '--only-binary=:all:', 'sounddevice>=0.5,<1'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=root, timeout=300)
        if result.returncode or not _works(python, AUDIO):
            LOG.warning('Pi audio Python check failed, pip exit %s', result.returncode)
            report('m208')
            return
        importlib.invalidate_caches()
    report('m209')


def offer(root, language, read_key):
    """Return False only to cancel the rest of the update."""
    if not wifi_control.enabled():
        return True
    python = root / '.venv/bin/python'
    if not python.is_file() or os.geteuid() == 0:
        return True
    try:
        if _works(python, AUDIO):
            return True
        system_missing = not _works(python, PORTAUDIO)
        while True:
            chat_int.show_response(hints.get_hint(root, language, 'm204'))
            key = read_key().casefold()
            if key == 'n':
                return True
            if key in ('', 'b', '\x03', '\x04'):
                return False
            if key == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h027'))
            elif key == 'y':
                _install(root, language, python, system_missing)
                return True
            else:
                chat_int.show_invalid(root, language)
    except (KeyboardInterrupt, EOFError):
        return False
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        LOG.warning('Pi audio installation failed: %s', type(error).__name__)
        chat_int.show_response(hints.get_hint(root, language, 'm210'))
        return True
