"""Record and audition RADE locally, without opening the radio output."""
from array import array
from pathlib import Path
import logging
import subprocess
import sys
import tempfile
import wave

from modules import audio_setup, chat_int, help_int
from modules.freedv_audio import Resampler, SPEECH_RATE
from modules.user_microphone import MicrophoneCheck, saved_gain

LOG = logging.getLogger('yac')
SECONDS = 10


def preview_sample(root, version, rate, samples, gain_db):
    folder = root / 'freedv'
    mode = ['--v2'] if version == 2 else []
    gain = 10 ** (gain_db / 20)
    samples = Resampler(rate, SPEECH_RATE).convert(samples)
    pcm = array('h', (max(-32768, min(32767, round(sample * gain * 32768))) for sample in samples))
    if isinstance(version, str):
        from modules.horizon import preview
        return preview(root, version, pcm)
    with tempfile.TemporaryDirectory(prefix='yac-rade-preview-') as scratch:
        speech, modem, decoded = (Path(scratch) / name for name in ('speech.wav', 'modem.wav', 'preview.wav'))
        with wave.open(str(speech), 'wb') as output:
            output.setparams((1, 2, SPEECH_RATE, 0, 'NONE', 'not compressed'))
            output.writeframes(pcm.tobytes())
        suffix = '.exe' if sys.platform == 'win32' else ''
        for program, source, target in (('rade_tx_wav', speech, modem),
                                        ('rade_rx_wav', modem, decoded)):
            subprocess.run([str(folder / (program + suffix)), '-v', '0', *mode, str(source), str(target)],
                           stdin=subprocess.DEVNULL, capture_output=True, check=True,
                           timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        with wave.open(str(decoded), 'rb') as output:
            if (output.getnchannels(), output.getsampwidth(), output.getframerate()) != (1, 2, SPEECH_RATE):
                raise ValueError('Unexpected RADE preview audio format')
            pcm = array('h', output.readframes(output.getnframes()))
        if not pcm:
            raise ValueError('RADE preview produced no speech')
        return array('f', (sample / 32768 for sample in pcm))


def control(yac, root, language, read_key, version, *, title='l542'):
    def say(token):
        chat_int.show_response(chat_int.label(root, language, token))

    settings = yac._read_settings(root / 'yac.ini')
    identity = settings.get('freedv_mic_identity')
    sample = None
    say('l577')
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        say('l291')
        say(title)
        return
    microphone = MicrophoneCheck(root, language, read_key, sd,
                                 lambda sd: audio_setup.user_microphones(sd, settings),
                                 audio_setup.listen_outputs, settings, {})
    while True:
        key = read_key().casefold()
        if key in {'b', ''}:
            say(title)
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h142' if title == 'l633' else 'h124'), read_key)
        elif key == 't':
            sample = None
            try:
                rate, raw = microphone.capture(identity, SECONDS)
                sample = preview_sample(root, version, rate, raw, saved_gain(settings))
            except (OSError, ValueError, KeyError, AttributeError, RuntimeError, wave.Error, sd.PortAudioError, subprocess.SubprocessError):
                LOG.debug('FreeDV preview failed', exc_info=True)
                say('l291')
            else:
                say('l212')
        elif key == 'p':
            if sample is None:
                say('l568')
            else:
                microphone.play_samples(SPEECH_RATE, sample)
        else:
            chat_int.show_invalid(root, language)
