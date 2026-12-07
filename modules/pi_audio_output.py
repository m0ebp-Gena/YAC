"""Select local Pi speech and boot-cue output without using HDMI."""
import argparse
from array import array
from configparser import ConfigParser
import math
from pathlib import Path
import re
import subprocess
import time

from modules.cw_audio import MORSE


SAMPLE_RATE = 16000
PLAYER = ('/usr/bin/aplay', '-q', '-t', 'raw', '-r', str(SAMPLE_RATE), '-f', 'S16_LE', '-c', '1')
MORSE_CODES = {letter: marks for marks, letter in MORSE.items()}


def playback_devices(base=Path('/proc/asound')):
    devices = []
    for card in sorted(base.glob('card[0-9]*')):
        try:
            identifier = (card / 'id').read_text().strip()
        except OSError:
            continue
        if not re.fullmatch(r'[A-Za-z0-9_-]+', identifier) or 'hdmi' in identifier.casefold():
            continue
        for pcm in sorted(card.glob('pcm*p')):
            match = re.fullmatch(r'pcm(\d+)p', pcm.name)
            if match:
                devices.append((not (card / 'usbid').is_file(), identifier, match[1]))
    return [f'plughw:CARD={card},DEV={pcm}' for _, card, pcm in sorted(devices)]


def select(preferred='default', *, wait=4):
    match = re.fullmatch(r'(?:plug)?hw:(?:CARD=)?([\w-]+)(?:,(?:DEV=)?(\d+))?', preferred)
    saved = f'plughw:CARD={match[1]},DEV={match[2] or 0}' if match else None
    deadline = time.monotonic() + wait
    while True:
        devices = playback_devices()
        if saved in devices:
            devices.remove(saved)
            devices.insert(0, saved)
        for device in devices:
            try:
                result = subprocess.run([*PLAYER, '-D', device],
                                        input=bytes(3200), stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0:
                return device
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.25)


def morse_audio(text):
    unit = round(SAMPLE_RATE * 1.2 / 15)
    ramp = SAMPLE_RATE // 200
    output = array('h')
    words = text.upper().split()
    for word_index, word in enumerate(words):
        if word_index:
            output.extend([0] * (7 * unit))
        for letter_index, letter in enumerate(word):
            if letter_index:
                output.extend([0] * (3 * unit))
            for mark_index, mark in enumerate(MORSE_CODES[letter]):
                if mark_index:
                    output.extend([0] * unit)
                samples = unit if mark == '.' else 3 * unit
                for index in range(samples):
                    envelope = min(index, samples - 1 - index, ramp) / ramp
                    output.append(round(0.6 * 32767 * envelope * math.sin(math.tau * 950 * index / SAMPLE_RATE)))
    return output.tobytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cue', type=Path, help='Play this Morse cue on the selected output')
    args = parser.parse_args()
    config = ConfigParser(interpolation=None)
    config.read(Path.home() / '.config/yac/piper.ini', encoding='utf-8')
    device = select(config.get('piper', 'device', fallback='default'))
    if device is None:
        print('No usable non-HDMI audio output.')
        return 0
    print(device, flush=True)
    if args.cue:
        audio = morse_audio(args.cue.read_text(encoding='ascii'))
        return subprocess.run([*PLAYER, '-D', device], input=audio, timeout=10).returncode
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
