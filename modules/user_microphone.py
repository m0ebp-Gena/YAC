"""Local microphone checks and gain for User Audio."""
from array import array
import logging
import math
from threading import Event

from modules import chat_int, help_int

LOG = logging.getLogger('yac')
GAIN_KEY = 'freedv_mic_gain_db'
MIN_GAIN = -24
MAX_GAIN = 24
RECORD_SECONDS = 5


def saved_gain(settings):
    try:
        return max(MIN_GAIN, min(MAX_GAIN, int(settings.get(GAIN_KEY, '0'))))
    except (TypeError, ValueError):
        return 0


class MicrophoneCheck:
    def __init__(self, root, language, read_key, sd, inputs, outputs, settings, pending, *, recording=None):
        self.root = root
        self.language = language
        self.read_key = read_key
        self.sd = sd
        self.inputs = inputs
        self.outputs = outputs
        self.settings = settings
        self.pending = pending
        self.gains = {settings.get('freedv_mic_identity'): saved_gain(settings)}
        if 'microphone' in pending:
            saved = pending['microphone'].values
            self.gains[saved['freedv_mic_identity']] = saved_gain(saved)
        self.recording = recording

    def say(self, token, **values):
        chat_int.show_response(chat_int.label(self.root, self.language, token).format(**values))

    def gain(self, identity):
        return self.gains.get(identity, 0)

    def adjust(self, identity):
        current = self.gain(identity)
        self.say('l560')
        while True:
            self.say('l561', gain=f'{current:+d}' if current else '0')
            while True:
                key = self.read_key().casefold()
                if not key:
                    return
                if key in {'\r', '\n', 'b'}:
                    self.gains[identity] = current
                    return
                if key == 'h':
                    help_int.show_paged(self.root, self.language,
                                        help_int.get_help(self.root, self.language, 'h122'),
                                        self.read_key)
                elif key in {'.', 'up', ',', 'down'}:
                    step = 1 if key in {'.', 'up'} else -1
                    current = max(MIN_GAIN, min(MAX_GAIN, current + step))
                    break
                else:
                    chat_int.show_invalid(self.root, self.language)

    def capture(self, identity, seconds):
        _, index, rate = self.inputs(self.sd)[identity]
        samples = array('f')
        size = rate * seconds * samples.itemsize
        data = bytearray()
        finished = Event()
        overflow = False

        def capture(buffer, frames, timing, status):
            nonlocal overflow
            overflow |= bool(status.input_overflow)
            data.extend(buffer[:size - len(data)])
            if len(data) == size:
                raise self.sd.CallbackStop

        self.say('l562')
        with self.sd.RawInputStream(device=index, samplerate=rate, channels=1, dtype='float32',
                                    callback=capture, finished_callback=finished.set) as stream:
            if not finished.wait(seconds + 3):
                stream.abort()
                raise TimeoutError('Microphone recording did not finish')
        samples.frombytes(data)
        if overflow or len(samples) != rate * seconds:
            raise ValueError('Incomplete microphone recording')
        if not all(map(math.isfinite, samples)):
            raise ValueError('Invalid microphone samples')
        return rate, samples

    def record(self, identity):
        self.recording = None
        try:
            rate, samples = self.capture(identity, RECORD_SECONDS)
        except (KeyError, OSError, ValueError, self.sd.PortAudioError):
            LOG.debug('Microphone recording failed', exc_info=True)
            self.say('l291')
            return

        self.recording = (identity, rate, samples, self.gain(identity))
        peak = max(map(abs, samples))
        adjusted = peak * 10 ** (self.gain(identity) / 20)
        if peak >= 0.99:
            self.say('l566')
        elif adjusted >= 1.0:
            self.say('l567')
        elif peak <= 0.0001:
            self.say('l565')
        elif adjusted < 0.03:
            self.say('l564')
        else:
            self.say('l563')

    def play(self, identity=None):
        if self.recording is None or (identity is not None and self.recording[0] != identity):
            self.say('l568')
            return
        recorded_device, rate, samples, recorded_gain = self.recording
        self.play_samples(rate, samples, self.gains.get(recorded_device, recorded_gain))

    def play_samples(self, source_rate, samples, gain_db=0):
        output = (self.pending['listen'].values if 'listen' in self.pending else
                  self.settings).get('freedv_listen_identity')
        from modules.freedv_audio import Resampler

        try:
            device = self.outputs(self.sd).get(output)
            if device is None:
                self.say('l569')
                return
            _, index, rate = device
            gain = 10 ** (gain_db / 20)
            samples = Resampler(source_rate, rate).convert(samples)
            adjusted = array('f', (max(-1.0, min(1.0, sample * gain)) for sample in samples)).tobytes()
            offset = 0
            finished = Event()

            def render(buffer, frames, timing, status):
                nonlocal offset
                chunk = adjusted[offset:offset + len(buffer)]
                offset += len(chunk)
                buffer[:] = chunk.ljust(len(buffer), b'\0')
                if offset == len(adjusted):
                    raise self.sd.CallbackStop

            with self.sd.RawOutputStream(device=index, samplerate=rate, channels=1, dtype='float32',
                                         callback=render, finished_callback=finished.set) as stream:
                if not finished.wait(len(adjusted) / (rate * 4) + 3):
                    stream.abort()
                    raise TimeoutError('Microphone playback did not finish')
        except (OSError, ValueError, self.sd.PortAudioError):
            LOG.debug('Microphone playback failed', exc_info=True)
            self.say('l291')
