#!/usr/bin/python3 -I
"""Change only the account authenticated by sudo for this command."""
import os
import pwd
import re
import subprocess
import sys


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        return 1
    user = os.environ.get('SUDO_USER', '')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', user):
        return 1
    account = pwd.getpwnam(user)
    if account.pw_uid == 0 or account.pw_uid != int(os.environ.get('SUDO_UID', '-1')):
        return 1
    print('READY', flush=True)
    raw = sys.stdin.buffer.readline(258)
    if not raw.endswith(b'\n') or not 1 <= len(raw) - 1 <= 256:
        return 1
    password = raw[:-1].decode('utf-8')
    if password == 'radio' or not password.isprintable():
        return 1
    result = subprocess.run(['/usr/sbin/chpasswd'], input=user.encode('ascii') + b':' + raw,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
                            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
    return result.returncode


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit(1) from None
