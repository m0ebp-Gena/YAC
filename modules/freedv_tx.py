"""Live RADE microphone encoding and operator-controlled radio transmission."""
from array import array
import ctypes
import logging
from queue import Empty, Full, Queue
from threading import Event, Thread
import time

from modules import audio_routing, audio_setup, region_plan, split_control, swr_radio
from modules.freedv_audio import MODEM_RATE, SPEECH_RATE, Resampler, engine_path, load_engine
from modules.user_microphone import saved_gain

LOG = logging.getLogger('yac')
FRAME = SPEECH_RATE // 100


class Encoder:
    def __init__(self, path, version):
        dll = load_engine(path)
        handle = ctypes.c_void_p
        samples = ctypes.POINTER(ctypes.c_float)
        for suffix, result, args in (
            ('open', handle, [ctypes.c_int]),
            ('close', None, [handle]),
            ('capacity', ctypes.c_int, [handle]),
            ('encode', ctypes.c_int, [handle, ctypes.POINTER(ctypes.c_int16), samples]),
            ('finish', ctypes.c_int, [handle, samples]),
        ):
            function = getattr(dll, 'yac_rade_tx_' + suffix)
            function.restype, function.argtypes = result, args
        self.dll = dll
        self.handle = dll.yac_rade_tx_open(version)
        if not self.handle:
            raise RuntimeError('RADE encoder initialization failed')
        self.audio = (ctypes.c_float * dll.yac_rade_tx_capacity(self.handle))()

    def encode(self, pcm):
        block = (ctypes.c_int16 * FRAME).from_buffer_copy(pcm)
        count = self.dll.yac_rade_tx_encode(self.handle, block, self.audio)
        return self.audio[:count]

    def finish(self):
        count = self.dll.yac_rade_tx_finish(self.handle, self.audio)
        return self.audio[:count]

    def close(self):
        self.dll.yac_rade_tx_close(self.handle)


def make_encoder(root, version, settings):
    if isinstance(version, str):
        from modules.horizon import Codec
        codec = Codec(root, version)
        try:
            codec.identify(settings)
        except Exception:
            codec.close()
            raise
        return codec
    return Encoder(engine_path(root), version)


def radio_playback(sd, settings):
    playback = settings['ft_audio_output']
    drive = int(settings['ft_test_drive'])
    if playback != settings.get('ft_test_drive_device') or not 1 <= drive <= 100:
        raise ValueError('Save radio playback and drive before transmitting')
    devices = sd.query_devices()
    output_index = audio_setup.radio_output_index(sd, devices, playback)
    output_rate = round(devices[output_index]['default_samplerate'])
    channels = min(2, int(devices[output_index]['max_output_channels']))
    if channels < 1 or output_rate <= 0:
        raise ValueError('Invalid radio playback device')
    return output_index, output_rate, channels, drive / 100


class Streaming:
    def __init__(self, root, settings, version):
        import sounddevice as sd

        output_index, output_rate, self.channels, self.drive = radio_playback(sd, settings)
        _, mic_index, mic_rate = audio_setup.user_microphones(sd, settings)[settings['freedv_mic_identity']]
        self.down = Resampler(mic_rate, SPEECH_RATE)
        self.up = Resampler(MODEM_RATE, output_rate)
        self.mic_gain = 10 ** (saved_gain(settings) / 20)
        self.queue = Queue(maxsize=20)
        self.playback = Queue(maxsize=24)
        self.playing = bytearray()
        self.primed = False
        self.ending = Event()
        self.aborted = Event()
        self.done = Event()
        self.drained = Event()
        self.stop_callback = sd.CallbackStop
        self.abort_callback = sd.CallbackAbort
        self.error = None
        self.input = self.output = self.encoder = self.worker = None
        try:
            self.encoder = make_encoder(root, version, settings)
            self.output = sd.RawOutputStream(device=output_index, channels=self.channels,
                                             samplerate=output_rate, dtype='float32',
                                             blocksize=output_rate // 50, callback=self.render,
                                             finished_callback=self.drained.set)
            self.input = sd.RawInputStream(device=mic_index, channels=1, samplerate=mic_rate,
                                           dtype='float32', blocksize=mic_rate // 50, callback=self.capture)
        except Exception:
            self.close()
            raise

    def capture(self, data, _frames, _timing, status):
        if self.ending.is_set() or self.aborted.is_set():
            return
        if status.input_overflow:
            self.error = 'Microphone device overrun'
            self.aborted.set()
            return
        try:
            self.queue.put_nowait(bytes(data))
        except Full:
            self.error = 'Microphone encode queue full'
            self.aborted.set()

    def render(self, data, _frames, _timing, _status):
        if self.aborted.is_set():
            data[:] = bytes(len(data))
            raise self.abort_callback
        if not self.primed:
            self.primed = self.playback.qsize() >= 2 or self.done.is_set()
        if self.primed:
            while len(self.playing) < len(data):
                try:
                    self.playing.extend(self.playback.get_nowait())
                except Empty:
                    break
        size = min(len(self.playing), len(data))
        data[:size] = self.playing[:size]
        data[size:] = bytes(len(data) - size)
        del self.playing[:size]
        if self.done.is_set() and not self.playing and self.playback.empty():
            raise self.stop_callback

    def start(self):
        self.output.start()
        self.input.start()
        self.worker = Thread(target=self.run, name='FreeDV transmit', daemon=True)
        self.worker.start()

    def play(self, waveform):
        if waveform and not self.aborted.is_set():
            audio = self.up.convert(array('f', waveform))
            samples = array('f', (sample * self.drive for sample in audio for _ in range(self.channels)))
            try:
                self.playback.put_nowait(samples.tobytes())
            except Full as error:
                raise RuntimeError('Radio playback queue full') from error

    def run(self):
        pcm = array('h')
        try:
            while not self.aborted.is_set():
                try:
                    data = self.queue.get(timeout=0.04)
                except Empty:
                    if self.ending.is_set():
                        break
                    continue
                speech = array('f')
                speech.frombytes(data)
                pcm.extend(max(-32768, min(32767, round(value * self.mic_gain * 32768)))
                           for value in self.down.convert(speech))
                while len(pcm) >= FRAME and not self.aborted.is_set():
                    self.play(self.encoder.encode(pcm[:FRAME]))
                    del pcm[:FRAME]
            if not self.aborted.is_set():
                if pcm:
                    pcm.extend([0] * (FRAME - len(pcm)))
                    self.play(self.encoder.encode(pcm))
                self.play(self.encoder.finish())
        except Exception as error:
            self.error = str(error)
            LOG.exception('FreeDV transmit audio failed')
        finally:
            self.done.set()

    def finish(self):
        self.ending.set()
        if not self.drained.wait(2) or self.error:
            raise RuntimeError(self.error or 'Timed out draining the FreeDV over')

    def close(self):
        self.aborted.set()
        for stream in (self.input, self.output):
            if stream is not None:
                try:
                    stream.abort()
                except Exception:
                    LOG.exception('FreeDV audio abort failed')
        if self.worker is not None:
            self.worker.join(timeout=2)
            if self.worker.is_alive():
                LOG.error('FreeDV audio worker did not stop')
                return
        for stream in (self.input, self.output):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    LOG.exception('FreeDV audio stream close failed')
        if self.encoder is not None:
            self.encoder.close()


class Prepared:
    """Encode a bounded recording completely before allowing PTT."""

    def __init__(self, root, settings, version, pcm):
        import sounddevice as sd

        index, rate, channels, gain = radio_playback(sd, settings)
        if not 0 < len(pcm) <= 60 * SPEECH_RATE:
            raise ValueError('Invalid FreeDV recording or radio output')
        encoder = make_encoder(root, version, settings)
        waveform = array('f')
        try:
            for offset in range(0, len(pcm), FRAME):
                block = pcm[offset:offset + FRAME]
                block.extend([0] * (FRAME - len(block)))
                waveform.extend(encoder.encode(block))
            waveform.extend(encoder.finish())
        finally:
            encoder.close()
        if not waveform or len(waveform) > 65 * MODEM_RATE:
            raise ValueError('Invalid FreeDV over length')
        audio = Resampler(MODEM_RATE, rate).convert(waveform)
        self.data = memoryview(array('f', (v * gain for v in audio for _ in range(channels)))).cast('B')
        self.offset = 0
        self.duration = len(audio) / rate
        self.error = None
        self.done = Event()
        self.stop = sd.CallbackStop
        self.abort = sd.CallbackAbort
        self.output = sd.RawOutputStream(device=index, channels=channels, samplerate=rate,
                                         dtype='float32', blocksize=rate // 50,
                                         callback=self.render, finished_callback=self.done.set)

    def render(self, buffer, frames, timing, status):
        if status.output_underflow:
            self.error = 'FreeDV recording underrun'
            buffer[:] = bytes(len(buffer))
            raise self.abort
        chunk = self.data[self.offset:self.offset + len(buffer)]
        self.offset += len(chunk)
        buffer[:len(chunk)] = chunk
        if self.offset == len(self.data):
            buffer[len(chunk):] = bytes(len(buffer) - len(chunk))
            raise self.stop

    def start(self):
        self.output.start()

    def close(self):
        try:
            self.output.abort()
        finally:
            self.output.close()


class _Drained(Exception):
    """End the keyboard wait after the last sample has reached the device."""


def cancel_pending(read_key):
    """Consume commands queued during preparation before keying the rig."""
    def idle():
        raise _Drained

    try:
        read_key(idle)
    except _Drained:
        return False
    return True


def play_once(rig, stream, read_key, on_air):
    watch = rig.radio._yac_connection_watch
    deadline = time.monotonic() + stream.duration + 3
    next_status = time.monotonic() + 1

    def check():
        nonlocal next_status
        if stream.error or watch.lost:
            raise RuntimeError(stream.error or 'FreeDV connection lost')
        if stream.done.is_set():
            if stream.offset != len(stream.data):
                raise RuntimeError('Incomplete FreeDV over')
            raise _Drained
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError('FreeDV playback timed out')
        if now >= next_status:
            next_status = now + 1
            if rig.tx_state() is not True:
                raise RuntimeError('FreeDV transmit state lost')

    try:
        rig.tx(True)
        stream.start()
        on_air()
        while True:
            check()
            if read_key(check).casefold() in {'x', 'b', ' ', ''}:
                break
    except _Drained:
        pass
    finally:
        rig.tx(False)


USB_WIDTH_HZ = 3_000


def voice_frequency_allowed(root, region, hz):
    # Only operator-started digital speech and one-shot voice recordings.
    # Timed modes still use the regional plan without this exception.
    if region_plan.on_60m(hz):
        return hz + USB_WIDTH_HZ <= region_plan.BAND_60M[1]
    return all(region_plan.contains(root, region, hz + offset) for offset in (0, USB_WIDTH_HZ))


def power_setting(rig):
    from modules import power_control
    value = int(rig.read('power'))
    watts = power_control.native_to_watts(rig.power, value)
    if not 0 <= watts <= 10000:
        raise ValueError('Invalid power reading')
    return watts


def check_radio(yac, root, radio, rig, settings):
    if rig.family == 'icom':
        # CI-V mode 01 alone cannot distinguish USB from USB-D.
        mode = rig.read('mode')
        usb = mode[:2] == bytes((1, 0))
    else:
        mode = yac._current_mode_code(radio)
        usb = mode == '2'
    if not usb or rig.tx_state() is not False:
        raise ValueError('Select USB with the radio in receive')
    if split_control.Radio(yac, root, radio).prepare().on:
        raise ValueError('Turn split off before FreeDV transmit')
    hz = region_plan.transmit_frequency(yac, root, radio)
    region = region_plan.selected(settings)
    if hz is None or not voice_frequency_allowed(root, region, hz):
        raise ValueError('FreeDV transmit frequency unavailable')
    return mode, hz


def over(rig, stream, read_key, on_air):
    """Keep CAT unkeying independent of whether audio can finish."""
    watch = rig.radio._yac_connection_watch
    next_status = time.monotonic() + 1

    def check():
        nonlocal next_status
        if stream.error or stream.done.is_set() or watch.lost:
            raise RuntimeError(stream.error or 'FreeDV transmit interrupted')
        now = time.monotonic()
        if now >= next_status:
            next_status = now + 1
            if rig.tx_state() is not True:
                raise RuntimeError('FreeDV transmit state lost')

    try:
        rig.tx(True)
        stream.start()
        on_air()
        while True:
            check()
            if read_key(check).casefold() in {'x', 'b', ''}:
                stream.finish()
                break
    finally:
        rig.tx(False)
