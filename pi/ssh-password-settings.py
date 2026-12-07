#!/usr/bin/python3 -I
"""Toggle Pi SSH password authentication after the starter password is changed."""
import ctypes
import os
from pathlib import Path
import pwd
import subprocess
import tempfile


CONFIG = Path('/etc/ssh/sshd_config.d/00-yac-password.conf')
DISABLED = b'PasswordAuthentication no\n'
ENABLED = b'PasswordAuthentication yes\n'
SSHD = '/usr/sbin/sshd'
SYSTEMCTL = '/usr/bin/systemctl'


def eligible_account():
    account = pwd.getpwnam(os.environ['SUDO_USER'])
    if account.pw_uid == 0 or account.pw_uid != int(os.environ['SUDO_UID']):
        return False
    user = account.pw_name.encode('ascii') + b':'
    hashed = next((row.split(b':', 2)[1] for row in Path('/etc/shadow').read_bytes().splitlines()
                   if row.startswith(user)), b'')
    if not hashed or hashed.startswith((b'!', b'*')):
        return False
    crypt = ctypes.CDLL('libcrypt.so.1').crypt
    crypt.argtypes = (ctypes.c_char_p, ctypes.c_char_p)
    crypt.restype = ctypes.c_char_p
    starter = crypt(b'radio', hashed)
    return bool(starter and not starter.startswith(b'*') and starter != hashed)


def write_config(data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.chmod(0o644)
        temporary.replace(CONFIG)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=15, check=True).stdout


def main():
    if os.geteuid() != 0:
        return 1
    print('READY', flush=True)
    if CONFIG.is_symlink():
        return 3
    before = CONFIG.read_bytes()
    if before not in {DISABLED, ENABLED}:
        return 3
    enabling = before == DISABLED
    if enabling and not eligible_account():
        return 2
    after = ENABLED if enabling else DISABLED
    write_config(after)
    try:
        run(SSHD, '-t')
        if after.lower().strip() not in run(SSHD, '-T').splitlines():
            raise RuntimeError('SSH password authentication is overridden')
    except (OSError, RuntimeError, subprocess.SubprocessError):
        write_config(before)
        return 4
    try:
        run(SYSTEMCTL, 'restart', 'ssh.service')
    except (OSError, subprocess.SubprocessError):
        write_config(before)
        run(SYSTEMCTL, 'restart', 'ssh.service')
        return 5
    print('on' if enabling else 'off')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit(3) from None
