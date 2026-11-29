"""Pi-only control for the local automatic braille recovery service."""
import json
import os
from pathlib import Path
import socket
import sys

from modules import chat_int

SOCKET = Path('/run/yac-braille-recovery.sock')


def available():
    return sys.platform == 'linux' and (SOCKET.exists()
        or os.environ.get('YAC_PI_IMAGE') == '1'
        or os.environ.get('YAC_GENERAL_VOLUME') == '1')


def request(action):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        connection.connect(str(SOCKET))
        connection.sendall(action.encode('ascii') + b'\n')
        with connection.makefile('rb') as stream:
            reply = json.loads(stream.readline(128))
    if not isinstance(reply.get('enabled'), bool):
        raise ValueError('Invalid recovery response')
    return reply['enabled']


def control(root, language, *, toggle=False):
    try:
        enabled = request('toggle' if toggle else 'status')
        key = 'l484' if enabled else 'l485'
    except (OSError, ValueError):
        key = 'l486'
    chat_int.show_response(chat_int.label(root, language, key))
