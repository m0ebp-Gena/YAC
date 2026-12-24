"""Copy the retained portion of this YAC session to a desktop clipboard."""

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path


BACKUP_COUNT = 3
SESSION_MARKER = f'YAC debug session {uuid.uuid4().hex}'


def session_text(path):
    chunks = []
    for suffix in (*range(BACKUP_COUNT, 0, -1), 0):
        part = Path(f'{path}.{suffix}') if suffix else path
        try:
            chunks.append(part.read_text(encoding='utf-8', errors='replace'))
        except FileNotFoundError:
            continue
    log = ''.join(chunks)
    start = log.find(SESSION_MARKER)
    if start < 0:
        return ''
    return log[log.rfind('\n', 0, start) + 1:]


def copy(text):
    if sys.platform == 'win32':
        candidates = [(['clip.exe'], 'utf-16')]
    elif sys.platform == 'darwin':
        candidates = [(['/usr/bin/pbcopy'], 'utf-8')]
    else:
        candidates = []
        if os.environ.get('WAYLAND_DISPLAY'):
            candidates.append((['wl-copy', '--type', 'text/plain;charset=utf-8'], 'utf-8'))
        if os.environ.get('DISPLAY'):
            candidates.extend((command, 'utf-8') for command in (
                ['xclip', '-selection', 'clipboard'], ['xsel', '--clipboard', '--input']))
    for command, encoding in candidates:
        if not shutil.which(command[0]):
            continue
        try:
            result = subprocess.run(command, input=text.encode(encoding), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=4,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return True
    return False
