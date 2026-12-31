"""Ten local voice slots. Only an explicit T can pass a saved take to CAT."""
from array import array
from pathlib import Path
import logging
import sys
import tempfile
import wave

from modules import audio_setup, chat_int, freedv_preview, help_int
from modules.decoder_trace import read_command
from modules.freedv_audio import Resampler, SPEECH_RATE
from modules.user_microphone import MicrophoneCheck, saved_gain

LOG = logging.getLogger('yac')
LIMIT = 60


def save(path, pcm):
    if not 0 < len(pcm) <= LIMIT * SPEECH_RATE:
        raise ValueError('Invalid recording length')
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        scratch = Path(temp.name)
    try:
        with wave.open(str(scratch), 'wb') as out:
            out.setparams((1, 2, SPEECH_RATE, 0, 'NONE', 'not compressed'))
            out.writeframes(pcm.tobytes())
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def load(path):
    if not path.exists():
        return None
    with wave.open(str(path), 'rb') as source:
        size = source.getnframes()
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, SPEECH_RATE):
            raise ValueError('Unexpected voice recording format')
        if not 0 < size <= LIMIT * SPEECH_RATE:
            raise ValueError('Invalid recording length')
        pcm = array('h', source.readframes(size))
        if len(pcm) != size:
            raise ValueError('Truncated voice recording')
        return pcm


def control(yac, root, language, read_key, version, slot, transmit, pause, resume):
    if len(slot) != 1 or slot not in '1234567890':
        raise ValueError('Invalid recording slot')
    path = root / 'freedv-macros' / (slot + '.wav')

    def label(code):
        return chat_int.label(root, language, code)

    def announce(pcm):
        state = label('l622')
        if pcm is not None:
            seconds = (len(pcm) + SPEECH_RATE - 1) // SPEECH_RATE
            state = f"{label('l623')} {seconds} s"
        chat_int.show_response(f'{slot} {state}')

    def confirm_delete():
        while True:
            chat_int.show_response(f"{slot} {label('l628')}")
            answer = read_command(read_key, 'FreeDV delete')
            if answer == 'y':
                return True
            if answer in {'n', 'b', ''}:
                return False
            if answer == 'h':
                help_int.show_paged(root, language, help_int.get_help(root, language, 'h140' if isinstance(version, str) else 'h137'), read_key)
            else:
                chat_int.show_invalid(root, language)

    def wait_speech():
        speech = getattr(sys.stdout, 'speech', None)
        if speech is not None:
            speech.wait_until_spoken(timeout=10)

    def local(record):
        import sounddevice as sd
        settings = yac._read_settings(root / 'yac.ini')
        mic = MicrophoneCheck(root, language, read_key, sd,
                              lambda api: audio_setup.user_microphones(api, settings),
                              audio_setup.listen_outputs, settings, {})
        if settings.get('freedv_listen_identity') not in audio_setup.listen_outputs(sd):
            mic.say('l569')
            return None
        if record:
            if settings.get('freedv_mic_identity') not in audio_setup.user_microphones(sd, settings):
                mic.say('l619')
                return None
            mic.say('l624')
            while True:
                key = read_command(read_key, 'FreeDV record')
                if key == ' ':
                    break
                if key in {'b', ''}:
                    return None
                mic.say('l624')
            mic.say('l562')
            wait_speech()
            take = mic.capture(settings.get('freedv_mic_identity'), LIMIT, stop_key=read_key)
            if take is None:
                return None
            rate, raw = take
            gain = 10 ** (saved_gain(settings) / 20)
            samples = Resampler(rate, SPEECH_RATE).convert(raw)
            pcm = array('h', (max(-32768, min(32767, round(v * gain * 32768))) for v in samples))
        else:
            pcm = saved
        mic.say('l626')
        decoded = freedv_preview.preview_sample(root, version, SPEECH_RATE,
                                               array('f', (v / 32768 for v in pcm)), 0)
        wait_speech()
        played = mic.play_samples(SPEECH_RATE, decoded, stop_key=read_key)
        if not played or not record:
            return None
        mic.say('l625')
        while True:
            answer = read_command(read_key, 'FreeDV keep')
            if answer == 'y':
                save(path, pcm)
                return pcm
            if answer in {'n', 'b', ''}:
                return None
            mic.say('l625')

    try:
        saved = load(path)
    except (OSError, wave.Error, EOFError, ValueError):
        LOG.exception('Cannot read FreeDV slot %s', slot)
        chat_int.show_response(label('l291'))
        saved = None
    announce(saved)
    while True:
        key = read_command(read_key, 'FreeDV slot ' + slot)
        if key in {'b', ''}:
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h140' if isinstance(version, str) else 'h137'), read_key)
            announce(saved)
        elif key in {'d', 'p', 't'} and saved is None:
            announce(saved)
        elif key == 'd':
            if confirm_delete():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    LOG.exception('Cannot delete FreeDV slot %s', slot)
                    chat_int.show_response(label('l291'))
                    continue
                announce(None)
                return
            announce(saved)
        elif key == 't':
            transmit(saved)
        elif key in {'r', 'p'}:
            listening = pause()
            try:
                candidate = local(key == 'r')
            except Exception:
                LOG.exception('FreeDV slot %s failed', slot)
                chat_int.show_response(label('l291'))
                continue
            finally:
                if listening:
                    resume()
            if candidate is not None:
                chat_int.show_response(f"{slot} {label('l627')}")
                return
            else:
                announce(saved)
        else:
            chat_int.show_invalid(root, language)
