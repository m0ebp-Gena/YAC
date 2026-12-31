"""FT8 and FT4 reception through Jimmy Next's Nexus engine host."""

import argparse
import json
import logging
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time


HEADER = struct.Struct('>III')
DECODE_HEADER = (0xADBCCBDA, 3, 2)
DECODE_FIELDS = struct.Struct('>BIidI')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LOG = logging.getLogger('yac.nexus')
SESSION_TOKEN = re.compile(r'("sessionToken"\s*:\s*")[^"]*')
CHANNEL_ENV = 'YAC_NEXUS_INPUT_CHANNEL'
CHANNEL_CAPABILITY = 'yac-input-channel-v1'
NATIVE_CIV_ENV = 'YAC_NEXUS_NATIVE_CIV'
NATIVE_CIV_CAPABILITY = 'yac-native-civ-v1'
LINUX_ARM64_ENGINE = Path('modules/nexus-linux-aarch64/jimmy-engine-host')
LINUX_ARM64_WSPR_ENGINE = Path('modules/nexus-linux-aarch64-wspr/jimmy-engine-host')
LINUX_X86_64_ENGINE = Path('modules/nexus-linux-x86_64/jimmy-engine-host')
MACOS_ARM64_ENGINE = Path('modules/nexus-macos-arm64/jimmy-engine-host')
LINUX_ENGINE_MACHINES = {'linux-arm64': 183, 'linux-x86_64': 62}
MACOS_ENGINE_MACHINES = {'macos-arm64': 0x0100000C, 'macos-x86_64': 0x01000007}
WINDOWS_ENGINE_MACHINES = {'windows-x86_64': 0x8664}
BUNDLED_ENGINES = {
    'linux-arm64': LINUX_ARM64_ENGINE,
    'linux-x86_64': LINUX_X86_64_ENGINE,
    'macos-arm64': MACOS_ARM64_ENGINE,
}
BUNDLED_WSPR_ENGINES = {
    'linux-arm64': LINUX_ARM64_WSPR_ENGINE,
    'linux-x86_64': LINUX_X86_64_ENGINE,
}
SUPPORT_DIR = Path('ft-support')
WSPR_ENGINE = SUPPORT_DIR / 'jimmy-engine-host-wspr.exe'
WSPR_ENGINES = {
    **BUNDLED_WSPR_ENGINES,
    'windows-x86_64': WSPR_ENGINE,
    'macos-x86_64': SUPPORT_DIR / 'wspr-macos-x86_64/jimmy-engine-host',
    'macos-arm64': MACOS_ARM64_ENGINE,
}
COUNTRY_DATA = Path('rad_cmds/ft-country')
COUNTRY_FILES = ('cty.dat', 'cty.dat_copyright.txt')


def engine_target():
    if sys.platform not in ('linux', 'darwin', 'win32') or struct.calcsize('P') != 8:
        return None
    machine = platform.machine().lower()
    if sys.platform == 'win32':
        return 'windows-x86_64' if machine in ('amd64', 'x86_64') else None
    if machine in ('aarch64', 'arm64'):
        return 'macos-arm64' if sys.platform == 'darwin' else 'linux-arm64'
    if machine == 'x86_64':
        return 'macos-x86_64' if sys.platform == 'darwin' else 'linux-x86_64'
    return None


def downloaded_engine(target):
    return Path('nexus-engines') / target / 'jimmy-engine-host'


def wspr_engine(root):
    relative = WSPR_ENGINES.get(engine_target())
    return root / relative if relative is not None else None


def support_engine(target):
    return SUPPORT_DIR / ('jimmy-engine-host.exe' if target in WINDOWS_ENGINE_MACHINES
                          else 'jimmy-engine-host')


def country_file(root):
    installed = root / SUPPORT_DIR / COUNTRY_FILES[0]
    return installed if installed.is_file() else root / COUNTRY_DATA / COUNTRY_FILES[0]


def configured_engine(root, settings):
    path = settings.get('ft_engine', '').strip()
    if path and (root / path).is_file():
        return root / path
    if target := engine_target():
        managed = root / support_engine(target)
        if managed.is_file():
            return managed
        if path:
            return root / path
        if target in WINDOWS_ENGINE_MACHINES:
            for legacy in ('nexus', '_internal/nexus'):
                engine = root / legacy / managed.name
                if engine.is_file():
                    return engine
            return managed
        if bundled_wspr := BUNDLED_WSPR_ENGINES.get(target):
            if (root / bundled_wspr).is_file():
                return root / bundled_wspr
        engine = root / downloaded_engine(target)
        if target in BUNDLED_ENGINES and not engine.is_file():
            return root / BUNDLED_ENGINES[target]
        return engine
    return root / path


def alsa_pcm(name):
    match = re.fullmatch(r'[^:]+:CARD=([^,]+)(?:,DEV=(\d+))?', name)
    return (match[1], int(match[2] or 0)) if match else None


def read_text(packet, offset):
    (size,) = struct.unpack_from('>I', packet, offset)
    start = offset + 4
    end = start + size
    if end > len(packet):
        raise ValueError('Incomplete text field')
    return packet[start:end].decode('utf-8'), end


def decode_message(packet):
    """Return the on-air message and its display line from the Nexus feed."""
    try:
        if HEADER.unpack_from(packet) != DECODE_HEADER:
            return None
        _, offset = read_text(packet, HEADER.size)  # Sending instance ID
        new, time_ms, snr, _, _ = DECODE_FIELDS.unpack_from(packet, offset)
        _, offset = read_text(packet, offset + DECODE_FIELDS.size)  # Mode marker
        message, offset = read_text(packet, offset)
        _, off_air = struct.unpack_from('>BB', packet, offset)
    except (struct.error, ValueError):
        return None

    if not new or off_air or time_ms >= 86_400_000 or not message.isprintable():
        return None
    hours, seconds = divmod(time_ms // 1000, 3600)
    minutes, seconds = divmod(seconds, 60)
    signal = f'{snr:+d}' if snr else '0'
    return message, f'{hours:02d}:{minutes:02d}:{seconds:02d} UTC. {message}. {signal} dB.'


def supports_native_civ(engine):
    try:
        result = subprocess.run(
            [str(engine), '--yac-native-civ-support'], cwd=engine.parent,
            capture_output=True, timeout=5, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == NATIVE_CIV_CAPABILITY.encode('ascii')


def audio_devices(engine, flag, *, select_channel=False):
    command = [str(engine), flag]
    if select_channel:
        command.append('--yac-channel-support')
    result = subprocess.run(
        command, cwd=engine.parent, capture_output=True, encoding='utf-8', timeout=10,
        creationflags=NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError(f'Could not list audio devices. Engine exit code {result.returncode}.')
    devices = result.stdout.splitlines()
    if select_channel:
        if devices[:1] != [CHANNEL_CAPABILITY]:
            raise RuntimeError('Nexus engine does not support selecting an input channel')
        devices = devices[1:]
    return devices


def require_device(engine, flag, name, *, select_channel=False):
    devices = audio_devices(engine, flag, select_channel=select_channel)
    if devices.count(name) != 1:
        available = '\n'.join(devices) or 'None'
        raise RuntimeError(f'Audio device unavailable. {name}\nAvailable devices\n{available}')


def linux_receive_output(engine, input_device):
    """Choose a local playback-only card for the engine's idle output."""
    inputs = audio_devices(engine, '--list-devices')
    capture_cards = {pcm[0] for name in inputs + [input_device] if (pcm := alsa_pcm(name))}
    outputs = audio_devices(engine, '--list-output-devices')
    return next((name for name in outputs
                 if (pcm := alsa_pcm(name)) and pcm[0] not in capture_cards), '')


def macos_receive_output(engine, input_device):
    inputs = set(audio_devices(engine, '--list-devices')) | {input_device}
    outputs = audio_devices(engine, '--list-output-devices')
    return next((name for name in outputs if name not in inputs and outputs.count(name) == 1), '')


def control(port, command, timeout=0.5):
    with socket.create_connection(('127.0.0.1', port), timeout=timeout) as connection:
        connection.sendall((command + '\n').encode('ascii'))
        with connection.makefile('rb') as response:
            reply = response.readline(1_048_576)
    if LOG.isEnabledFor(logging.DEBUG):
        message = SESSION_TOKEN.sub(r'\1[redacted]', reply.decode('utf-8', errors='replace'))
        LOG.debug('Control %s reply=%r', command.partition(' ')[0], message.rstrip())
    return reply


def log_process_output(stream, token):
    with stream:
        for line in iter(stream.readline, b''):
            if LOG.isEnabledFor(logging.DEBUG):
                message = line.decode('utf-8', errors='replace').replace(token, '[redacted]')
                LOG.debug('Engine %r', message.rstrip())


class NexusReceive:
    def __init__(self, output, engine, input_device, output_device, callsign, grid, mode='FT8',
                 *, input_channel=None, radio_args=None, native_civ=False):
        self.output = output
        self.engine = engine
        self.input_device = input_device
        self.input_channel = input_channel
        self.output_device = output_device
        self.callsign, self.grid, self.mode = callsign, grid, mode
        self.listener = self.process = None
        self.output_thread = None
        self.control_port = None
        self.radio_args = radio_args
        self.native_civ = native_civ
        self.session_token = None
        self.error = None

    def start(self):
        if self.mode in ('JS8', 'MSK144') and self.radio_args is not None:
            raise ValueError(f'{self.mode} receive does not use CAT')
        if (not all((self.input_device, self.output_device, self.callsign, self.grid)) or
                (not self.radio_args and self.input_device.casefold() == self.output_device.casefold())):
            raise ValueError('Configure radio input, non-radio output, callsign and grid')
        require_device(self.engine, '--list-devices', self.input_device,
                       select_channel=self.input_channel is not None)
        require_device(self.engine, '--list-output-devices', self.output_device)
        env = os.environ.copy()
        env.pop(CHANNEL_ENV, None)
        env.pop(NATIVE_CIV_ENV, None)
        if self.native_civ:
            env[NATIVE_CIV_ENV] = '1'
        if self.input_channel is not None:
            env[CHANNEL_ENV] = str(self.input_channel)
        token = secrets.token_hex(16)
        try:
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.listener.bind(('127.0.0.1', 0))
            self.listener.setblocking(False)
            address, port = self.listener.getsockname()
            with socket.socket() as candidate:
                candidate.bind(('127.0.0.1', 0))
                control_port = candidate.getsockname()[1]
            # Model zero leaves CAT disconnected. Only select the receive mode
            # after confirming that the control port belongs to our child process.
            command = [
                str(self.engine), '--device', self.input_device, '--output-device', self.output_device,
                '--mycall', self.callsign, '--mygrid', self.grid,
                '--rig-model', '0', '--ptt-method', 'vox', '--control-port', str(control_port),
                '--session-token', token, '--clock-check', 'off', '--wsjtx-out', f'{address}:{port}',
            ]
            if self.radio_args:
                command.extend(self.radio_args)
                env['PATH'] = os.pathsep.join((
                    str(self.engine.parent / 'hamlib'), str(self.engine.parent), env.get('PATH', ''),
                ))
            self.process = subprocess.Popen(command, cwd=self.engine.parent, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, env=env,
                                            creationflags=NO_WINDOW)
            if self.process.stdout is not None:
                self.output_thread = threading.Thread(
                    target=log_process_output, args=(self.process.stdout, token), daemon=True)
                self.output_thread.start()
            deadline = time.monotonic() + (10 if self.mode == "JS8" else 3)
            while self.process.poll() is None and time.monotonic() < deadline:
                try:
                    snapshot = json.loads(control(control_port, 'SNAPSHOT'))
                except (ConnectionRefusedError, TimeoutError):
                    time.sleep(0.05)
                    continue
                if snapshot.get('sessionToken') != token:
                    raise RuntimeError('Unexpected Nexus engine on the control port')
                if self.mode == 'JS8':
                    from modules.js8_receive import enter
                    enter(lambda line: control(control_port, line))
                elif control(control_port, f'SET_TIER {self.mode}').split()[:2] != [b'OK', self.mode.encode('ascii')]:
                    raise RuntimeError('Nexus engine could not select the decode mode')
                self.control_port = control_port
                self.session_token = token
                return
            raise RuntimeError(f'Nexus engine did not start. Exit code {self.process.poll()}')
        except BaseException:
            self.close()
            raise

    def poll(self):
        if self.process.poll() is not None:
            self.error = f'Nexus engine exited with code {self.process.returncode}'
            return
        # Bound the work done per YAC keyboard poll, even during a busy FT8 slot.
        for _ in range(32):
            try:
                packet = self.listener.recv(65535)
            except BlockingIOError:
                return
            except OSError as error:
                self.error = str(error)
                return
            decoded = decode_message(packet)
            if decoded is not None:
                LOG.debug('Decode %r', decoded[1])
                self.output(*decoded)

    def halt_tx(self):
        if self.control_port is None or self.process is None or self.process.poll() is not None:
            raise RuntimeError('Nexus engine is not running')
        if control(self.control_port, 'HALT_TX').strip() != b'OK':
            raise RuntimeError('Nexus did not acknowledge HALT_TX')

    def command(self, command):
        if self.control_port is None or self.process is None or self.process.poll() is not None:
            raise RuntimeError('Nexus engine is not running')
        return control(self.control_port, command)

    def shutdown_radio(self):
        if self.control_port is None or self.process is None or self.process.poll() is not None:
            raise RuntimeError('Nexus engine is not running')
        reply = json.loads(control(self.control_port, f'SHUTDOWN {self.session_token}', timeout=5))
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('Nexus did not exit after releasing the radio') from error
        if reply.get('unkeyed') is not True:
            raise RuntimeError('Nexus did not confirm release')

    def close(self):
        self.control_port = None
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        if self.process is not None:
            process, self.process = self.process, None
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError('Nexus engine did not stop') from error
        if self.output_thread is not None:
            self.output_thread.join(timeout=1)
            self.output_thread = None


def receive(engine, input_device, output_device, callsign, grid):
    session = NexusReceive(lambda _message, line: print(line, flush=True), engine, input_device,
                           output_device, callsign, grid)
    try:
        session.start()
        print('Listening for FT8 decodes. Control+C stops.', flush=True)
        while not session.error:
            session.poll()
            time.sleep(0.1)
        raise RuntimeError(session.error)
    finally:
        session.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', type=Path, help='Path to the jimmy-engine-host executable')
    parser.add_argument('--input', required=True, help='Exact radio audio input name')
    parser.add_argument('--output', required=True, help='Exact non-radio output name, such as PC speakers')
    parser.add_argument('--call', required=True, help='Station callsign required by the engine')
    parser.add_argument('--grid', required=True, help='Maidenhead locator required by the engine')
    args = parser.parse_args(argv)
    engine = args.engine.resolve()
    if not engine.is_file():
        parser.error(f'Engine executable unavailable at {engine}')
    if args.input.strip().casefold() == args.output.strip().casefold():
        parser.error('Choose a separate non-radio audio output')
    try:
        receive(engine, args.input, args.output, args.call.strip().upper(), args.grid.strip().upper())
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f'{error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
