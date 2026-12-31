"""Streaming RADE audio, with radio input and user output."""
from array import array
from contextlib import contextmanager
import ctypes
import logging
import math
import os
from queue import Empty, Full, Queue
import sys
import tempfile
from threading import Event, Thread

from modules import audio_setup

LOG = logging.getLogger('yac')
MODEM_RATE = 8000
SPEECH_RATE = 16000


def engine_path(root):
    name = {'darwin': 'yac_rade.dylib', 'linux': 'yac_rade.so'}.get(sys.platform, 'yac_rade.dll')
    return root / 'freedv' / name


def enabled(root):
    return sys.platform in ('win32', 'darwin', 'linux') and engine_path(root).is_file()


def load_engine(path):
    if sys.platform == 'win32':
        return ctypes.CDLL(str(path), winmode=0x1100)
    return ctypes.CDLL(str(path))


@contextmanager
def capture_startup_diagnostics():
    """Keep native audio startup output out of the terminal."""
    if sys.platform not in ('darwin', 'linux'):
        yield
        return
    # RADE writes directly to the C stderr stream, bypassing Python's stderr.
    with tempfile.TemporaryFile() as output:
        original_stderr = os.dup(2)
        try:
            os.dup2(output.fileno(), 2)
            yield
        finally:
            try:
                os.dup2(original_stderr, 2)
            finally:
                os.close(original_stderr)
            output.seek(0)
            for line in output.read().decode('utf-8', errors='replace').splitlines():
                LOG.debug('FreeDV startup: %s', line)


class DeviceError(RuntimeError):
    def __init__(self, role):
        super().__init__(role)
        self.role = role


class Resampler:
    """Keep sample alignment across blocks, including at fractional ratios."""
    def __init__(self, source, target):
        self.source = source
        self.target = target
        self.phase = 0
        self.buffer = array('f')

    def convert(self, samples):
        if self.source == self.target:
            return samples
        self.buffer.extend(samples)
        result = array('f')
        while self.phase // self.target + 1 < len(self.buffer):
            index, fraction = divmod(self.phase, self.target)
            first, second = self.buffer[index:index + 2]
            result.append(first + (second - first) * fraction / self.target)
            self.phase += self.source
        consumed = min(len(self.buffer), self.phase // self.target)
        del self.buffer[:consumed]
        self.phase -= consumed * self.target
        return result


class Receiver:
    def __init__(self, path, version=1, *, on_heard=None):
        self.dll = load_engine(path)
        signatures = {
            'open': (ctypes.c_void_p, []),
            'close': (None, [ctypes.c_void_p]),
            'nin': (ctypes.c_int, [ctypes.c_void_p]),
            'capacity': (ctypes.c_int, [ctypes.c_void_p]),
            'decode': (ctypes.c_int, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
                                      ctypes.POINTER(ctypes.c_float)]),
        }
        for name, (result, args) in signatures.items():
            function = getattr(self.dll, 'yac_rade_' + name)
            function.restype = result
            function.argtypes = args
        open_mode = getattr(self.dll, 'yac_rade_open_mode', None)
        if open_mode is not None:
            open_mode.restype = ctypes.c_void_p
            open_mode.argtypes = [ctypes.c_int]
            self.handle = open_mode(version)
        elif version == 1:
            self.handle = self.dll.yac_rade_open()
        else:
            raise RuntimeError('Installed RADE decoder does not support mode selection')
        if not self.handle:
            raise RuntimeError('RADE initialization failed')
        self.speech = (ctypes.c_float * self.dll.yac_rade_capacity(self.handle))()
        self.buffer = array('f')
        self.on_heard = on_heard
        self.take_call = getattr(self.dll, 'yac_rade_take_call', None)
        if self.take_call is not None:
            self.take_call.restype = ctypes.c_int
            self.take_call.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char),
                                       ctypes.c_int, ctypes.POINTER(ctypes.c_float)]
            self.call = ctypes.create_string_buffer(21)
            self.snr = ctypes.c_float()

    def decode(self, samples):
        self.buffer.extend(samples)
        speech = array('f')
        while (count := self.dll.yac_rade_nin(self.handle)) <= len(self.buffer):
            block = (ctypes.c_float * count).from_buffer_copy(self.buffer)
            del self.buffer[:count]
            frames = self.dll.yac_rade_decode(self.handle, block, self.speech)
            speech.extend(self.speech[:frames])
            if self.take_call is not None and self.on_heard is not None:
                length = self.take_call(self.handle, self.call, len(self.call), ctypes.byref(self.snr))
                if length and math.isfinite(self.snr.value):
                    call = self.call.raw[:length].decode('ascii', errors='replace')
                    self.on_heard(call, round(self.snr.value))
        return speech

    def close(self):
        self.dll.yac_rade_close(self.handle)
        self.handle = None


class Listening:
    def __init__(self, root, settings, version=1, *, on_heard=None, receiver_factory=Receiver):
        import sounddevice as sd

        self.capture = Queue(maxsize=8)
        self.playback = Queue(maxsize=8)
        self.playing = bytearray()
        self.stopped = Event()
        self.worker = None
        self.input = self.output = self.receiver = None
        self.failed = False
        try:
            try:
                source = audio_setup.resolve(sd, settings['cw_audio_identity'])
                channel = int(settings.get('cw_audio_channel', 1))
                if not 1 <= channel <= source['channels']:
                    raise ValueError('Saved input channel unavailable')
                self.channel = channel
                self.down = Resampler(source['rate'], MODEM_RATE)
                self.input = sd.RawInputStream(
                    device=source['index'], samplerate=source['rate'], channels=channel,
                    dtype='float32', blocksize=source['rate'] // 50, callback=self.capture_audio)
                self.input.start()
            except (KeyError, TypeError, ValueError, OSError, sd.PortAudioError) as exc:
                raise DeviceError('recording') from exc

            try:
                _, index, rate = audio_setup.listen_outputs(sd)[settings['freedv_listen_identity']]
                self.up = Resampler(SPEECH_RATE, rate)
                self.output = sd.RawOutputStream(
                    device=index, samplerate=rate, channels=1, dtype='float32',
                    blocksize=rate // 50, callback=self.play_audio)
                self.output.start()
            except (KeyError, TypeError, ValueError, OSError, sd.PortAudioError) as exc:
                raise DeviceError('listen') from exc

            if isinstance(version, str):
                from modules.horizon import Codec
                self.receiver = Codec(root, version, on_heard=on_heard)
            else:
                self.receiver = receiver_factory(engine_path(root), version, on_heard=on_heard)
            self.worker = Thread(target=self.run, name='FreeDV receive', daemon=True)
            self.worker.start()
        except Exception:
            self.close()
            raise

    def capture_audio(self, data, frames, timing, status):
        try:
            self.capture.put_nowait(bytes(data))
        except Full:
            pass

    def play_audio(self, data, frames, timing, status):
        while len(self.playing) < len(data):
            try:
                self.playing.extend(self.playback.get_nowait())
            except Empty:
                break
        length = min(len(self.playing), len(data))
        data[:length] = bytes(self.playing[:length])
        data[length:] = bytes(len(data) - length)
        del self.playing[:length]

    def run(self):
        try:
            while not self.stopped.is_set():
                try:
                    data = self.capture.get(timeout=0.1)
                except Empty:
                    continue
                samples = array('f')
                samples.frombytes(data)
                modem = self.down.convert(samples[self.channel - 1::self.channel])
                speech = self.receiver.decode(modem)
                if speech:
                    speech = self.up.convert(speech)
                    for index, value in enumerate(speech):
                        speech[index] = min(1.0, max(-1.0, value))
                    try:
                        self.playback.put_nowait(speech.tobytes())
                    except Full:
                        pass
        except Exception:
            LOG.exception('FreeDV decoding failed')
            self.failed = True

    @property
    def active(self):
        return not self.failed and self.input.active and self.output.active

    def close(self):
        self.stopped.set()
        if self.worker is not None:
            self.worker.join()
        for stream in (self.input, self.output):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    LOG.exception('FreeDV audio cleanup failed')
        if self.receiver is not None:
            self.receiver.close()
