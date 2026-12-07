"""Adjust the current Pi Piper voice and save the launcher preferences."""
from configparser import ConfigParser, Error
from dataclasses import replace
import logging
import os
from pathlib import Path
import tempfile

from modules import chat_int, help_int, hints, piper_catalog
from modules.espeak_speech import EspeakConfig, EspeakSpeech, PITCH_LIMITS, RATE_LIMITS
from modules.piper_speech import Config, Speech, model_speakers

LOG = logging.getLogger('yac')


def save(config, *, select=True):
    path = Path.home() / '.config/yac/piper.ini'
    preferences = ConfigParser(interpolation=None)
    preferences.read(path, encoding='utf-8')
    if not preferences.has_section('piper'):
        preferences.add_section('piper')
    if isinstance(config, Config):
        preferences['piper'].update(backend='piper', model=str(config.model),
                                    volume=str(config.volume), length_scale=str(config.length_scale),
                                    speaker_id=str(config.speaker_id) if config.speaker_id is not None else '')
    else:
        if select:
            preferences['piper']['backend'] = 'espeak'
        if not preferences.has_section('espeak'):
            preferences.add_section('espeak')
        preferences['espeak'].update(rate=str(config.rate), pitch=str(config.pitch))
    write_preferences(path, preferences)


def write_preferences(path, preferences):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         delete=False) as stream:
            pending = Path(stream.name)
            preferences.write(stream)
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def start(root, config, language):
    if isinstance(config, EspeakConfig):
        return EspeakSpeech(config, root / 'logs/yac-espeak.log', language)
    return Speech(config, root / 'logs/yac-piper.log')


def voice_name(model):
    voice = piper_catalog.CATALOG.get(model.stem)
    if voice:
        return voice.short_name
    return model.stem.split('-', 1)[-1].replace('_', ' ').replace('-', ' ')


def voice_details(root, language, model, size, *, speaker=None):
    region = model.stem.split('-', 1)[0].split('_')[-1]
    quality = model.stem.rsplit('-', 1)[-1]
    quality_label = {'x_low': 'l473', 'low': 'l474', 'medium': 'l475', 'high': 'l476'}.get(quality)
    if quality_label:
        quality = chat_int.label(root, language, quality_label)
    region = 'UK' if region == 'GB' else region
    gender_label = {'male': 'l487', 'female': 'l488', 'mixed': 'l489'}.get(
        piper_catalog.gender(model, speaker), 'l490')
    gender = chat_int.label(root, language, gender_label)
    return f'{region} {quality} {gender} {size:.1f} MB'


def recommended_voice(language, voices):
    try:
        board = Path('/proc/device-tree/model').read_text(encoding='ascii').lower()
    except (OSError, UnicodeError):
        return None
    if any(name in board for name in ('raspberry pi 5 ', 'raspberry pi 500')):
        qualities = ('medium', 'low', 'x_low')
    elif any(name in board for name in ('raspberry pi 4 model b', 'raspberry pi 400')):
        qualities = ('low', 'x_low', 'medium')
    else:
        return None
    preferred = piper_catalog.DEFAULT_VOICES.get(language)
    for voice in voices:
        if voice.stem == preferred:
            return voice
    for quality in qualities:
        for voice in voices:
            if voice.stem.endswith('-' + quality):
                return voice
    return None


def download_voice(root, language, read_key, watch, folder, installed):
    def label(key):
        return chat_int.label(root, language, key)

    available = [voice for key, voice in piper_catalog.CATALOG.items()
                 if key.startswith(language + '_') and folder / Path(voice.path).name not in installed]
    if not available:
        chat_int.show_response(label('l477'))
        return None
    voices = available
    regions = sorted({voice.locale for voice in available})
    selected = 0
    show_choice = True
    moved = False
    chat_int.show_response(label('l472'))
    while not watch.lost:
        voice = voices[selected]
        model = Path(voice.path)
        if show_choice:
            chat_int.show_response(f'{voice.short_name} {voice.size_mb:.1f} MB', movement=moved)
        show_choice = True
        moved = False
        key = read_key().casefold()
        if watch.lost or key in {'b', '\x03', '\x04'}:
            return None
        if key in {'.', ','}:
            selected = (selected + (1 if key == '.' else -1)) % len(voices)
            moved = True
        elif key == 'r' and len(regions) > 1:
            region = regions[(regions.index(voice.locale) + 1) % len(regions)]
            voices = [entry for entry in available if entry.locale == region]
            selected = 0
            moved = True
        elif key == 'i':
            chat_int.show_response(voice_details(root, language, model, voice.size_mb))
            show_choice = False
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h085'))
            show_choice = False
        elif key in {'\r', '\n'}:
            chat_int.show_response(f'{voice.short_name} {voice.size_mb:.1f} MB')
            chat_int.show_response(label('l471'))
            while not watch.lost:
                answer = read_key().casefold()
                if answer in {'y', 'n', 'b', '\x03', '\x04'}:
                    break
            if watch.lost or answer in {'b', '\x03', '\x04'}:
                return None
            if answer == 'y':
                chat_int.show_response(label('l469'))
                try:
                    model = piper_catalog.install(voice, folder)
                except (OSError, ValueError):
                    LOG.exception('Could not download a Piper voice')
                    chat_int.show_response(label('l478'))
                    show_choice = False
                    continue
                chat_int.show_response(label('l479'))
                return model
    return None


def choose_speaker(root, language, read_key, speakers, current, watch, *, first_run=False):
    back_key = 'q' if first_run else 'b'
    title = chat_int.label(root, language, 'l483')
    selected = current if current is not None else 0
    response = ''
    moved = False
    while watch is None or not watch.lost:
        name = speakers[selected].replace('_', ' ')
        text = f'{title} {selected + 1}' + (f' {name}' if name else '')
        chat_int.show_response(response or text, movement=moved)
        response, moved = '', False
        key = read_key().casefold()
        if (watch is not None and watch.lost) or key in {back_key, '\x03', '\x04'}:
            return None
        if key in {'\r', '\n'}:
            return selected
        if key in {'.', ','}:
            selected = (selected + (1 if key == '.' else -1)) % len(speakers)
            moved = True
        elif key == 'h':
            response = help_int.get_help(root, language, 'h096' if first_run else 'h087')
        elif key == 'g':
            chat_int.finish_response()
            try:
                print(f'{title} 1-{len(speakers)}?', end=' ', flush=True)
                entry = input().strip()
            except (EOFError, KeyboardInterrupt):
                print()
                continue
            if entry.isascii() and entry.isdecimal() and len(entry) <= len(str(len(speakers))):
                number = int(entry)
                if 1 <= number <= len(speakers):
                    selected = number - 1
                    continue
            if entry and entry.casefold() != back_key:
                response = chat_int.label(root, language, 'l356')
    return None


def choose_voice(root, language, read_key, output, *, watch=None, first_run=False):
    """Return whether the user confirmed and saved a voice."""
    def label(key):
        return chat_int.label(root, language, key)

    back_key = 'q' if first_run else 'b'
    previous = output.speech.config
    folder = Path.home() / '.local/share/piper'
    models = sorted(model for model in folder.glob(f'{language}_*-*.onnx')
                    if Path(str(model) + '.json').is_file())
    if first_run and not models and isinstance(previous, EspeakConfig):
        chat_int.show_response(label('l463'))
        return False
    choices = [None, *models]
    preferred = recommended_voice(language, models) if first_run else getattr(previous, 'model', None)
    selected = choices.index(preferred) if preferred in choices else 0
    chat_int.show_response(label('l464'))
    if first_run:
        chat_int.show_response(hints.get_hint(root, language, 'm097'))
    if watch is not None:
        chat_int.show_response(label('l480'))
    if watch is not None:
        chat_int.show_response(label('l466'))
    show_choice = True
    moved = False
    while True:
        model = choices[selected]
        name = voice_name(model) if model else 'eSpeak'
        if show_choice:
            chat_int.show_response(f'{selected} {name}' if selected < 10 else name, movement=moved)
        show_choice = True
        moved = False
        key = read_key().casefold()
        if (watch is not None and watch.lost) or key in {back_key, '\x03', '\x04'}:
            return False
        if key == 'l' and watch is not None:
            if isinstance(previous, EspeakConfig):
                espeak_levels(root, language, read_key, watch, output)
                return False
            return control(root, language, read_key, watch, output)
        if key == 'h':
            help_id = 'h086' if first_run else 'h083' if watch is not None else 'h095'
            chat_int.show_response(help_int.get_help(root, language, help_id))
            show_choice = False
            continue
        if key == 'i' and model:
            try:
                size = model.stat().st_size / 1_000_000
            except OSError:
                chat_int.show_response(label('l465'))
            else:
                speaker = ((previous.speaker_id or 0)
                           if isinstance(previous, Config) and previous.model == model else None)
                chat_int.show_response(voice_details(root, language, model, size, speaker=speaker))
            show_choice = False
            continue
        if key == 'm' and watch is not None:
            downloaded = download_voice(root, language, read_key, watch, folder, models)
            if watch.lost:
                return False
            if downloaded:
                models.append(downloaded)
                choices.append(downloaded)
                selected = len(choices) - 1
            continue
        if key in {'.', ','}:
            step = 1 if key == '.' else -1
            selected = (selected + step) % len(choices)
            moved = True
            continue
        choose_another_speaker = key == 's' and model is not None
        if len(key) == 1 and key in '0123456789' and int(key) < len(choices):
            selected = int(key)
        elif key not in {'\r', '\n'} and not choose_another_speaker:
            continue
        model = choices[selected]
        name = voice_name(model) if model else 'eSpeak'
        old_speech = output.speech
        keep_candidate = False
        try:
            if model:
                speaker = previous.speaker_id if isinstance(previous, Config) and previous.model == model else None
                if choose_another_speaker:
                    speakers = model_speakers(model)
                    if not speakers:
                        chat_int.show_response(label('l129'))
                        show_choice = False
                        continue
                    speaker = choose_speaker(root, language, read_key, speakers, speaker, watch,
                                             first_run=first_run)
                    if speaker is None:
                        continue
                if isinstance(previous, Config):
                    candidate = replace(previous, model=model, speaker_id=speaker)
                else:
                    candidate = Config.from_settings({
                        'piper_python': os.environ.get('YAC_PIPER_PYTHON', '~/.local/piper-venv/bin/python'),
                        'piper_model': str(model), 'piper_device': previous.device,
                        'piper_volume': os.environ.get('YAC_PIPER_VOLUME', '1'),
                        'piper_length_scale': os.environ.get('YAC_PIPER_LENGTH_SCALE', '0.9'),
                        'piper_speaker_id': str(speaker) if speaker is not None else '',
                    })
                if first_run:
                    candidate = replace(candidate, length_scale=100 / piper_catalog.DEFAULT_RATE)
            else:
                candidate = (previous if isinstance(previous, EspeakConfig)
                             else EspeakConfig.from_preferences(previous.device))
            prompt = label('l007')
            old_speech.discard_pending()
            chat_int.show_response(label('l469'))
            try:
                old_speech.wait_until_spoken()
            except RuntimeError:
                LOG.exception('Voice change wait prompt did not finish playing')
            old_speech.close()
            output.speech = start(root, candidate, language)
            output.speech.wait_until_ready()
            chat_int.show_response(name)
            if isinstance(candidate, Config) and candidate.speaker_id is not None:
                chat_int.show_response(f'{label("l483")} {candidate.speaker_id + 1}')
            chat_int.show_response(label('l470'))
            chat_int.show_response(prompt)
            while True:
                answer = read_key().casefold()
                if watch is not None and watch.lost:
                    answer = back_key
                if answer in {'y', 'n', back_key, '\x03', '\x04'}:
                    break
            if answer == 'y':
                save(candidate)
                keep_candidate = True
        except (OSError, ValueError, RuntimeError, Error):
            LOG.exception('Voice preview or saving failed')
            answer = 'failed'
        finally:
            if not keep_candidate and old_speech.closing:
                try:
                    if output.speech is not old_speech:
                        output.speech.close()
                finally:
                    output.speech = start(root, previous, language)
        if answer == 'failed':
            chat_int.show_response(label('l465'))
        elif answer != 'n':
            return keep_candidate


def espeak_levels(root, language, read_key, watch, output):
    def announce(field, *, movement=False):
        title = chat_int.label(root, language, 'l300' if field == 'rate' else 'l302')
        units = ' WPM' if field == 'rate' else ''
        chat_int.show_response(f'{title} {getattr(config, field)}{units}', movement=movement)

    config = output.speech.config
    fields = {'r': 'rate', 'p': 'pitch'}
    field = 'rate'
    announce('rate')
    announce('pitch')
    while not watch.lost:
        key = read_key().casefold()
        if watch.lost:
            return
        if key in {'\r', '\n', '\x03', '\x04'}:
            chat_int.show_done(root, language)
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h089'))
        elif key in fields:
            field = fields[key]
            announce(field)
        elif key in {'.', ',', 'up', 'down'}:
            minimum, maximum = RATE_LIMITS if field == 'rate' else PITCH_LIMITS
            step = 10 if field == 'rate' else 5
            value = min(maximum, max(minimum, getattr(config, field) + (step if key in {'.', 'up'} else -step)))
            updated = replace(config, **{field: value})
            if updated != config:
                try:
                    save(updated, select=False)
                except (OSError, ValueError, Error):
                    chat_int.show_response(chat_int.label(root, language, 'l025'))
                    return
                output.speech.update_levels(updated)
                config = updated
            announce(field, movement=True)
        elif key:
            chat_int.show_invalid(root, language)


def control(root, language, read_key, watch, output):
    def announce(label, value='', *, movement=False):
        chat_int.show_response(f'{chat_int.label(root, language, label)} {value}'.rstrip(),
                               movement=movement)

    def show_current(config):
        chat_int.show_response(voice_name(config.model))
        announce('l300', f'{round(100 / config.length_scale)}%')
        announce('l301', f'{round(100 * config.volume)}%')

    config = output.speech.config
    show_current(config)
    field = None
    while not watch.lost:
        key = read_key().casefold()
        if watch.lost:
            return False
        if key in {'\r', '\n'}:
            chat_int.show_done(root, language)
            return False
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h082'))
        elif key == 't':
            show_current(config)
        elif key in {'r', 'v'}:
            field = key
            if field == 'r':
                announce('l300', f'{round(100 / config.length_scale)}%')
            else:
                announce('l301', f'{round(100 * config.volume)}%')
        elif key == 'o':
            return choose_voice(root, language, read_key, output)
        elif field and key in {'.', ',', 'up', 'down'}:
            try:
                step = 5 if key in {'.', 'up'} else -5
                if field == 'r':
                    rate = min(200, max(25, round(100 / config.length_scale) + step))
                    updated = replace(config, length_scale=100 / rate)
                else:
                    volume = min(100, max(5, round(100 * config.volume) + step))
                    updated = replace(config, volume=volume / 100)
                if updated != config:
                    save(updated)
                output.speech.update_levels(updated)
                config = updated
            except (OSError, ValueError, RuntimeError):
                LOG.exception('Could not apply Piper preferences')
                announce('l025')
                return False
            if field == 'r':
                announce('l300', f'{round(100 / config.length_scale)}%', movement=True)
            else:
                announce('l301', f'{round(100 * config.volume)}%', movement=True)
        elif key:
            chat_int.show_invalid(root, language)
    return False
