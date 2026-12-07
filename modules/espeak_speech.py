"""Offline speech for the Pi, including native-language setup prompts."""
from configparser import ConfigParser, Error
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

if __package__:
    from modules.piper_speech import Speech, play_audio
else:
    from piper_speech import Speech, play_audio

VOICES = {'en': 'en-gb', 'de': 'de', 'pl': 'pl', 'es': 'es'}
RATE_LIMITS = (80, 450)
PITCH_LIMITS = (0, 99)


@dataclass(frozen=True)
class EspeakConfig:
    device: str = 'default'
    rate: int = 175
    pitch: int = 50

    @classmethod
    def from_preferences(cls, device):
        preferences = ConfigParser(interpolation=None)
        try:
            preferences.read(Path.home() / '.config/yac/piper.ini', encoding='utf-8')
            rate = preferences.getint('espeak', 'rate', fallback=175)
            pitch = preferences.getint('espeak', 'pitch', fallback=50)
        except Error as error:
            raise ValueError('Invalid eSpeak preferences') from error
        if not RATE_LIMITS[0] <= rate <= RATE_LIMITS[1] or not PITCH_LIMITS[0] <= pitch <= PITCH_LIMITS[1]:
            raise ValueError('eSpeak level out of range')
        return cls(device, rate, pitch)

    def command(self):
        local = Path.home() / '.local/espeak-ng/usr'
        executable = shutil.which('espeak-ng') or str(local / 'bin/espeak-ng')
        player = shutil.which('aplay')
        if not Path(executable).is_file() or not player:
            raise OSError('eSpeak NG or aplay is unavailable')
        return [sys.executable, '-u', __file__, '--worker', executable, player, self.device]


class EspeakSpeech(Speech):
    def __init__(self, config, log_path, language):
        self.set_language(language)
        super().__init__(config, log_path)

    def set_language(self, language):
        self.voice = VOICES.get(language, VOICES['en'])

    def say(self, text, *, movement=False):
        if text.strip():
            super().say(self.voice + '\t' + text, movement=movement)

    def request_options(self):
        return {'rate': self.config.rate, 'pitch': self.config.pitch}


def worker(executable, player, device):
    command = [executable]
    environment = dict(os.environ)
    local = Path.home() / '.local/espeak-ng/usr'
    if Path(executable).is_relative_to(local):
        data = next((local / 'lib').glob('*/espeak-ng-data'))
        command.append('--path=' + str(data.parent))
        environment['LD_LIBRARY_PATH'] = str(data.parent)
    print(json.dumps({'ready': True}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        voice, text = request['text'].split('\t', 1)
        cancelled = Path(request['cancel']) if 'cancel' in request else None
        if cancelled is None or not cancelled.exists():
            rate = str(request.get('rate', 175))
            pitch = str(request.get('pitch', 50))
            audio = subprocess.run([*command, '-v', voice, '-s', rate, '-p', pitch, '--stdout', '--stdin'],
                                   input=text.encode(), stdout=subprocess.PIPE,
                                   env=environment, check=True).stdout
            play_audio(player, device, audio, cancelled)
        print(json.dumps({'done': True}), flush=True)


if __name__ == '__main__':
    worker(*sys.argv[2:])
