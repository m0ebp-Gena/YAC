"""Optional local Piper speech, isolated from radio control and terminal display.

The helper uses the existing Piper Python environment and keeps one voice
loaded. Importing this module neither imports Piper nor opens an audio device.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import io
import json
import logging
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

LOG = logging.getLogger('yac')


def model_speakers(model):
    with Path(str(model) + '.json').open(encoding='utf-8') as stream:
        data = json.load(stream)
    count = data.get('num_speakers', 1)
    names = {number: name for name, number in (data.get('speaker_id_map') or {}).items()}
    return tuple(names.get(number, '') for number in range(count)) if count > 1 else ()


@dataclass(frozen=True)
class Config:
    python: Path
    model: Path
    player: str
    device: str = 'default'
    length_scale: float = 0.9
    volume: float = 1.0
    speaker_id: int | None = None

    @classmethod
    def from_settings(cls, settings):
        """Require the user's existing model; never download or choose a voice."""
        # Keep the virtual environment's interpreter path even when it is a symlink.
        python = Path(settings.get('piper_python', '~/.local/piper-venv/bin/python')).expanduser().absolute()
        model_name = settings.get('piper_model', '').strip()
        if not model_name:
            raise ValueError('piper_model is required')
        model = Path(model_name).expanduser().resolve()
        player = shutil.which('aplay')
        device = settings.get('piper_device', 'default').strip()
        length_scale = float(settings.get('piper_length_scale', '0.9'))
        volume = float(settings.get('piper_volume', '1'))
        if not python.is_file() or not model.is_file() or not Path(str(model) + '.json').is_file():
            raise ValueError('Piper interpreter, model or model configuration missing')
        if not player or not device or device.startswith('-') or any(c in device for c in '\0\r\n'):
            raise ValueError('Piper playback configuration unavailable')
        if not math.isfinite(length_scale) or not 0.25 <= length_scale <= 4:
            raise ValueError('Invalid Piper length scale')
        if not math.isfinite(volume) or not 0 <= volume <= 1:
            raise ValueError('Invalid Piper volume')
        speaker = settings.get('piper_speaker_id', '').strip()
        speaker_id = int(speaker) if speaker else None
        if speaker_id is not None and not 0 <= speaker_id < len(model_speakers(model)):
            raise ValueError('Unknown Piper speaker')
        return cls(python, model, player, device, length_scale, volume, speaker_id)

    def command(self):
        return [str(self.python), '-u', str(Path(__file__).resolve()), '--worker',
                str(self.model), self.player, self.device, str(self.length_scale), str(self.volume)]


class Speech:
    """A bounded background queue; synthesis/playback never blocks a key press."""
    def __init__(self, config, log_path, *, capacity=16):
        self.config, self.log_path = config, Path(log_path)
        self.pending = deque(maxlen=capacity)
        self.condition = threading.Condition()
        self.startup = threading.Event()
        self.closing = False
        self.playing = False
        self.cancel_path = None
        self.stopped = False
        self.process = None
        self.error = None
        self.cleanup_error = None
        self.dropped = 0
        self.thread = threading.Thread(target=self._run, name='yac-piper', daemon=True)
        self.thread.start()

    def say(self, text, *, movement=False):
        # Keep Unicode language text; exclude terminal control characters.
        text = ''.join(c for c in text if c in '\n\t' or c.isprintable()).strip()
        if not text:
            return
        with self.condition:
            if self.closing or self.error:
                return
            if movement:
                self.pending = deque((entry for entry in self.pending if not entry[1]),
                                     maxlen=self.pending.maxlen)
                if self.cancel_path is not None:
                    try:
                        self.cancel_path.touch()
                    except FileNotFoundError:
                        pass  # The speech worker has already stopped.
            if len(self.pending) == self.pending.maxlen:
                self.dropped += 1
            self.pending.append((text, movement))
            self.condition.notify()

    def update_levels(self, config):
        with self.condition:
            self.config = config

    def request_options(self):
        if not isinstance(self.config, Config):
            return {}
        options = {'length_scale': self.config.length_scale, 'volume': self.config.volume}
        if self.config.speaker_id is not None:
            options['speaker_id'] = self.config.speaker_id
        return options

    def discard_pending(self):
        with self.condition:
            self.pending.clear()

    def wait_until_ready(self, timeout=20):
        if not self.startup.wait(timeout) or self.error or not self.thread.is_alive():
            raise RuntimeError('Speech worker did not become ready')

    def wait_until_spoken(self, timeout=15):
        with self.condition:
            finished = self.condition.wait_for(
                lambda: self.stopped or (not self.pending and not self.playing), timeout)
            if not finished or self.stopped:
                raise RuntimeError('Speech playback did not complete')

    def check_worker(self):
        with self.condition:
            if self.error or self.closing or self.process is None:
                return
            status = self.process.poll()
            if status is not None:
                self.error = f'Speech worker exited with status {status}'
                self.condition.notify_all()

    def _run(self):
        process = None
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with (tempfile.TemporaryDirectory(prefix='yac-speech-') as scratch,
                  self.log_path.open('a', encoding='utf-8') as errors):
                process = subprocess.Popen(self.config.command(), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=errors, text=True, encoding='utf-8',
                    start_new_session=True)
                with self.condition:
                    self.process = process
                    if self.closing and not self.pending:
                        return
                ready = json.loads(process.stdout.readline())
                if ready != {'ready': True}:
                    raise RuntimeError('Piper helper did not become ready')
                self.startup.set()
                while True:
                    with self.condition:
                        self.condition.wait_for(lambda: self.pending or self.closing or self.error)
                        if self.error or not self.pending:
                            break
                        text, movement = self.pending.popleft()
                        request = {'text': text}
                        self.playing = True
                        if movement:
                            self.cancel_path = Path(scratch) / 'cancel'
                            request['cancel'] = str(self.cancel_path)
                        request.update(self.request_options())
                    process.stdin.write(json.dumps(request, ensure_ascii=False) + '\n')
                    process.stdin.flush()
                    reply = json.loads(process.stdout.readline())
                    if reply != {'done': True}:
                        raise RuntimeError('Piper speech failed; see helper log')
                    with self.condition:
                        if self.cancel_path is not None:
                            self.cancel_path.unlink(missing_ok=True)
                            self.cancel_path = None
                        self.playing = False
                        self.condition.notify_all()
        except Exception as error:
            if not self.closing:
                self.error = str(error)
                LOG.exception('Piper speech stopped; terminal text remains available')
        finally:
            with self.condition:
                self.cancel_path = None
                self.stopped = True
                self.condition.notify_all()
            self.startup.set()
            if process is not None:
                try:
                    self._stop_process(process)
                except Exception as error:
                    self.cleanup_error = str(error)
                    LOG.exception('Piper helper cleanup failed')

    @staticmethod
    def _stop_process(process):
        # The helper and its aplay child share a private process group on Linux.
        # Stop both, so an interrupted announcement cannot leave playback behind.
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                pipe.close()

    def close(self, drain_timeout=3):
        with self.condition:
            self.closing = True
            self.condition.notify_all()
        # Give short final responses time to finish, then stop long playback.
        self.thread.join(timeout=drain_timeout)
        if self.thread.is_alive():
            with self.condition:
                self.pending.clear()
                process = self.process
            if process is not None:
                self._stop_process(process)
            self.thread.join(timeout=4)
        if self.thread.is_alive():
            raise RuntimeError('Piper worker cleanup did not finish')
        if self.cleanup_error:
            raise RuntimeError('Piper helper cleanup failed: ' + self.cleanup_error)


class SpokenOutput:
    """Keep the terminal/braille output intact while submitting complete text."""
    def __init__(self, terminal, speech, failure_notice='', failure_stream=None, *, root=None, language='en'):
        self.terminal, self.speech = terminal, speech
        self.pending = ''
        self.failure_notice = failure_notice
        self.failure_stream = failure_stream
        self.failure_reported = False
        self.root = root
        self.language = language
        self.fallback_attempted = None
        self.lock = threading.RLock()

    def __getattr__(self, name):
        return getattr(self.terminal, name)

    def set_speech_language(self, language):
        self.language = language
        if hasattr(self.speech, 'set_language'):
            self.speech.set_language(language)

    @property
    def error(self):
        return self.speech.error

    def say(self, text):
        self.speech.say(text)

    def write_movement(self, text):
        with self.lock:
            self._submit()
            result = self.terminal.write(text)
            self.speech.say(text, movement=True)
            return result

    def write(self, text):
        with self.lock:
            result = self.terminal.write(text)
            # Editing redraws and terminal escape sequences are not announcements.
            if not any(c in text for c in '\r\b\x1b'):
                self.pending += text
                if text.endswith('\n'):
                    self._submit()
            return result

    def _submit(self):
        text, self.pending = self.pending, ''
        if text.strip():
            self.say(text)

    def _can_fallback(self):
        return (self.root is not None and isinstance(getattr(self.speech, 'config', None), Config)
                and self.fallback_attempted is not self.speech)

    def check_speech(self):
        """Check for a failed worker while the controller is waiting for input."""
        with self.lock:
            check_worker = getattr(self.speech, 'check_worker', None)
            if check_worker is not None:
                check_worker()
            if not self.speech.error:
                return
            if self._can_fallback():
                from modules import chat_int, hints
                from modules.espeak_speech import EspeakConfig, EspeakSpeech
                self.fallback_attempted = self.speech
                replacement = None
                try:
                    config = EspeakConfig.from_preferences(self.speech.config.device)
                    config.command()
                    self.speech.close()
                    replacement = EspeakSpeech(config, self.root / 'logs/yac-espeak.log', self.language)
                    replacement.wait_until_ready(timeout=5)
                except (OSError, ValueError, RuntimeError):
                    LOG.exception('Could not switch failed Piper speech to eSpeak')
                    if replacement is not None:
                        try:
                            replacement.close()
                        except RuntimeError:
                            LOG.exception('Could not clean up the failed eSpeak worker')
                else:
                    self.speech = replacement
                    self.failure_reported = False
                    chat_int.show_response(hints.get_hint(self.root, self.language, 'm075'))
                    return
            self._report_failure()

    def _report_failure(self):
        if self.speech.error and not self.failure_reported:
            self.failure_reported = True
            if self.failure_notice:
                print(self.failure_notice, file=self.failure_stream or sys.stderr, flush=True)

    def flush(self):
        with self.lock:
            self.terminal.flush()
            self._submit()
            if not self._can_fallback():
                self._report_failure()


@contextmanager
def output(root):
    """Explicit Linux-only opt-in; existing screen-reader operation is default."""
    if sys.platform != 'linux':
        yield
        return
    from modules.ini_settings import IniError, read_settings
    try:
        settings = dict(read_settings(Path(root) / 'yac.ini'))
    except IniError:
        yield
        return
    # A private launcher can enable speech for its child without rewriting the
    # normal installation's preferences or changing the user's screen reader.
    for name in ('speech_backend', 'piper_python', 'piper_model', 'piper_device',
                 'piper_length_scale', 'piper_volume', 'piper_speaker_id'):
        override = os.environ.get('YAC_' + name.upper())
        if override is not None:
            settings[name] = override
    backend = settings.get('speech_backend', '').casefold()
    if backend == 'piper' and os.environ.get('YAC_SPEECH_BACKEND') and not settings.get('call'):
        from modules.espeak_speech import EspeakConfig
        try:
            EspeakConfig(settings.get('piper_device', 'default')).command()
        except OSError:
            pass
        else:
            backend = 'espeak'
    if backend not in {'piper', 'espeak'}:
        yield
        return
    terminal, terminal_error = sys.stdout, sys.stderr
    speech = None
    try:
        if backend == 'espeak':
            from modules.espeak_speech import EspeakConfig, EspeakSpeech
            config = EspeakConfig.from_preferences(settings.get('piper_device', 'default'))
            config.command()
            speech = EspeakSpeech(config, Path(root) / 'logs/yac-espeak.log', settings.get('lang'))
        else:
            speech = Speech(Config.from_settings(settings), Path(root) / 'logs/yac-piper.log')
    except (OSError, ValueError):
        LOG.exception('Speech setup failed; using terminal text')
        from modules import hints
        print(hints.get_hint(root, settings.get('lang', 'en') or 'en', 'm074'), file=sys.stderr)
    if speech is None:
        yield
        return
    from modules import hints
    notice = hints.get_hint(root, settings.get('lang', 'en') or 'en', 'm074')
    spoken = SpokenOutput(terminal, speech, notice, terminal_error, root=Path(root),
                          language=settings.get('lang', 'en') or 'en')
    spoken_error = SpokenOutput(terminal_error, spoken)
    sys.stdout, sys.stderr = spoken, spoken_error
    try:
        yield
    finally:
        sys.stdout, sys.stderr = terminal, terminal_error
        try:
            spoken.flush()
            spoken_error.flush()
        finally:
            spoken.speech.close(drain_timeout=8)


def play_audio(player, device, data, cancelled=None):
    command = [player, '-q', '-D', device, '-t', 'wav']
    if cancelled is None:
        subprocess.run(command, input=data, stdout=subprocess.DEVNULL, check=True, timeout=120)
        return
    if cancelled.exists():
        return
    # Give the player the complete WAV and an EOF, even if it reads slowly.
    # Waiting in short intervals then affects playback only, not input writes.
    with tempfile.TemporaryFile() as audio:
        audio.write(data)
        audio.seek(0)
        with subprocess.Popen(command, stdin=audio, stdout=subprocess.DEVNULL) as playback:
            deadline = time.monotonic() + 120
            try:
                while not cancelled.exists():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, 120)
                    try:
                        result = playback.wait(timeout=min(0.05, remaining))
                    except subprocess.TimeoutExpired:
                        continue
                    if result:
                        raise subprocess.CalledProcessError(result, command)
                    return
            finally:
                if playback.poll() is None:
                    playback.kill()
                    playback.wait()


def worker(model, player, device, length_scale, volume):
    """Run only in the existing Piper environment; load the selected voice once."""
    import wave
    from piper import PiperVoice, SynthesisConfig
    voice = PiperVoice.load(model)
    defaults = float(length_scale), float(volume), None
    levels = defaults
    synthesis = SynthesisConfig(length_scale=levels[0], volume=levels[1])
    print(json.dumps({'ready': True}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        text = request['text']
        cancelled = Path(request['cancel']) if 'cancel' in request else None
        if not isinstance(text, str):
            raise ValueError('Invalid speech text')
        requested = (request.get('length_scale', defaults[0]), request.get('volume', defaults[1]),
                     request.get('speaker_id'))
        if requested != levels:
            levels = requested
            options = {'speaker_id': levels[2]} if levels[2] is not None else {}
            synthesis = SynthesisConfig(length_scale=levels[0], volume=levels[1], **options)
        if cancelled is not None and cancelled.exists():
            print(json.dumps({'done': True}), flush=True)
            continue
        chunks = iter(voice.synthesize(text, syn_config=synthesis))
        first = next(chunks, None)
        # Blank/punctuation-only text can produce no audio chunks. Do not
        # construct a WAV without a format or stop the speech service for it.
        if first is not None:
            audio = io.BytesIO()
            with wave.open(audio, 'wb') as wav:
                wav.setnchannels(first.sample_channels)
                wav.setsampwidth(first.sample_width)
                wav.setframerate(first.sample_rate)
                wav.writeframes(first.audio_int16_bytes)
                for chunk in chunks:
                    if cancelled and cancelled.exists():
                        break
                    wav.writeframes(chunk.audio_int16_bytes)
            play_audio(player, device, audio.getvalue(), cancelled)
        print(json.dumps({'done': True}), flush=True)


if __name__ == '__main__':
    if len(sys.argv) != 7 or sys.argv[1] != '--worker':
        raise SystemExit('Internal Piper speech worker')
    worker(*sys.argv[2:])
