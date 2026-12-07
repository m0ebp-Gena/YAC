"""Opt-in recovery for the USB Brailliant 40 after its idle timeout."""
import json
import logging
import os
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time

LOG = logging.getLogger('yac-braille-recovery')
IDLE = 'Baum Powerdown: idle timeout'
DEVICE = '0403:fe72'


class Recovery:
    def __init__(self, state):
        self.state = state
        self.enabled = state.is_file() and state.read_text(encoding='ascii').strip() == 'on'
        self.lock = threading.Lock()
        self.last_reset = float('-inf')

    def request(self, action):
        with self.lock:
            if action == 'toggle':
                action = 'off' if self.enabled else 'on'
                pending = self.state.with_suffix('.new')
                try:
                    pending.write_text(action + '\n', encoding='ascii')
                    pending.replace(self.state)
                finally:
                    pending.unlink(missing_ok=True)
                self.enabled = action == 'on'
            elif action != 'status':
                raise ValueError('Unknown request')
            return self.enabled

    def event(self, message):
        if message.strip().removeprefix('brltty: ') != IDLE:
            return
        with self.lock:
            now = time.monotonic()
            if not self.enabled or now - self.last_reset < 60:
                return
            self.last_reset = now
            devices = []
            for path in Path('/sys/bus/usb/devices').iterdir():
                try:
                    vendor = (path / 'idVendor').read_text().strip()
                    product = (path / 'idProduct').read_text().strip()
                except OSError:
                    continue
                if f'{vendor}:{product}' == DEVICE:
                    devices.append(path)
            if len(devices) != 1:
                LOG.warning('Expected a single supported Brailliant 40; skipped USB reset')
                return
            try:
                subprocess.run(['/usr/bin/usbreset', DEVICE], check=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                LOG.exception('Brailliant USB reset failed')


def serve(connection, recovery, authorized_uid):
    connection.settimeout(2)
    _, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != authorized_uid:
        return
    with connection.makefile('rb') as stream:
        try:
            request = stream.readline(32).decode('ascii').strip()
            reply = {'enabled': recovery.request(request)}
        except (OSError, ValueError):
            LOG.exception('Recovery request failed')
            reply = {'error': 'request failed'}
    connection.sendall(json.dumps(reply).encode('ascii') + b'\n')


def main():
    logging.basicConfig(level=logging.INFO)
    uid = int(os.environ['YAC_BRAILLE_UID'])
    recovery = Recovery(Path(os.environ['STATE_DIRECTORY']) / 'enabled')
    with socket.socket(fileno=3) as listener:
        listener.settimeout(1)
        journal = subprocess.Popen(
            ['/usr/bin/journalctl', '--follow', '--lines=0', '--output=cat',
             '_SYSTEMD_UNIT=brltty.service'], stdout=subprocess.PIPE, text=True)
        try:
            def watch():
                for message in journal.stdout:
                    recovery.event(message)

            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
            while watcher.is_alive():
                try:
                    client, _ = listener.accept()
                except TimeoutError:
                    continue
                with client:
                    try:
                        serve(client, recovery, uid)
                    except OSError:
                        LOG.warning('Recovery client disconnected')
            raise RuntimeError('BRLTTY event stream stopped')
        finally:
            journal.terminate()
            journal.wait(timeout=5)
            journal.stdout.close()


if __name__ == '__main__':
    main()
