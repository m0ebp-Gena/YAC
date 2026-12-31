"""Pi login settings. Only the installed Pi helpers make changes."""
import getpass
import os
from pathlib import Path
import select
import subprocess

from modules import chat_int, help_int, hints, wifi_control


PASSWORD_HELPER = Path('/usr/local/libexec/yac-pi-password')
SSH_HELPER = Path('/usr/local/libexec/yac-pi-ssh-password')
SSH_CONFIG = Path('/etc/ssh/sshd_config.d/00-yac-password.conf')
AUTH_TIMEOUT = 12
SAVE_TIMEOUT = 60


class PasswordChangeError(RuntimeError):
    """Carry only a localized status identifier, never the terminal transcript."""


def change_password(current, replacement):
    command_line = ['/usr/bin/sudo', '-k', '-S', '-p', '', '--', str(PASSWORD_HELPER)]
    with subprocess.Popen(command_line, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as command:
        try:
            command.stdin.write(current.encode('utf-8') + b'\n')
            command.stdin.flush()
            if not select.select([command.stdout], [], [], AUTH_TIMEOUT)[0]:
                raise PasswordChangeError('m089')
            if command.stdout.readline(32) != b'READY\n':
                raise PasswordChangeError('m089')
            command.communicate(replacement.encode('utf-8') + b'\n', timeout=SAVE_TIMEOUT)
            if command.returncode:
                raise PasswordChangeError('m091')
        except BrokenPipeError:
            raise PasswordChangeError('m089') from None
        except subprocess.TimeoutExpired:
            raise PasswordChangeError('m092') from None
        finally:
            if command.poll() is None:
                command.kill()


def ssh_status():
    """Read the same two settings the installed Pi helper can switch."""
    if SSH_CONFIG.is_symlink():
        return None
    try:
        value = SSH_CONFIG.read_bytes()
    except OSError:
        return None
    return {b'PasswordAuthentication yes\n': 'l644',
            b'PasswordAuthentication no\n': 'l645'}.get(value)


def control(root, language, read_key, watch):
    def say(label):
        chat_int.show_response(chat_int.label(root, language, label))

    def help_text():
        chat_int.show_response(help_int.get_help(root, language, 'h090'))

    def prompt(message):
        return wifi_control.field(hints.get_hint(root, language, message), secret=True)

    def message(key):
        chat_int.show_response(hints.get_hint(root, language, key))

    def toggle_ssh(password):
        result = subprocess.run(['/usr/bin/sudo', '-k', '-S', '-p', '', '--', str(SSH_HELPER)],
                                input=password.encode('utf-8') + b'\n', stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=45)
        lines = result.stdout.splitlines()
        if lines[:1] != [b'READY']:
            message('m093')
        elif result.returncode:
            message({2: 'm083', 3: 'm094', 4: 'm095', 5: 'm096'}.get(result.returncode, 'm085'))
        elif lines[-1] in {b'on', b'off'}:
            say('l644' if lines[-1] == b'on' else 'l645')
        else:
            message('m085')

    def menu(title, choices):
        lines = [chat_int.label(root, language, title)]
        lines.extend(f'{key} {chat_int.label(root, language, label)}' for key, label in choices)
        chat_int.show_response('\n'.join(lines))
        key = read_key().casefold()
        if watch.lost or key in {'\x03', '\x04', ''}:
            raise EOFError
        return key

    def change_ssh(state):
        wifi_control.bridge({'action': 'private-start'})
        try:
            password = prompt('m078')
        finally:
            wifi_control.bridge({'action': 'private-end'})
        if not password or watch.lost:
            say('l355')
        elif not password.isprintable() or len(password.encode('utf-8')) > 256:
            say('l356')
        elif ssh_status() != state:
            message('m094')
        else:
            toggle_ssh(password)

    key = ''
    try:
        choices = [('1', 'l642')]
        if SSH_HELPER.is_file():
            choices.append(('2', 'l643'))
        choices.append(('B', 'l491'))
        ssh = False
        while True:
            state = ssh_status() if ssh else None
            if ssh and state is None:
                message('m094')
                ssh = False
                continue
            key = menu(state, [('B', 'l491'), ('C', 'l646')]) if ssh else menu('l641', choices)
            if key == 'b':
                if ssh:
                    ssh = False
                    continue
                return
            if key == 'h':
                help_text()
            elif ssh and key == 'c':
                change_ssh(state)
                return
            elif not ssh and key == '1':
                break
            elif not ssh and key == '2' and SSH_HELPER.is_file():
                ssh = True
            else:
                say('l356')
        wifi_control.bridge({'action': 'private-start'})
        try:
            current = prompt('m078')
            replacement = prompt('m079') if current else ''
            repeated = prompt('m080') if replacement else ''
        finally:
            wifi_control.bridge({'action': 'private-end'})
        if not all((current, replacement, repeated)) or watch.lost:
            say('l355')
            return
        if (replacement != repeated or replacement in {current, 'radio'}
                or any(not value.isprintable() or len(value.encode('utf-8')) > 256
                       for value in (current, replacement))):
            say('l356')
            return
        change_password(current, replacement)
        message('m081')
    except PasswordChangeError as failure:
        message(failure.args[0])
    except (EOFError, KeyboardInterrupt):
        say('l355')
    except (OSError, ValueError, subprocess.SubprocessError, getpass.GetPassWarning, wifi_control.WifiError):
        message('m085' if ssh else 'm082')
