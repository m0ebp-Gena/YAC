"""Select YAC's audio devices without changing system defaults."""
from collections import Counter
from dataclasses import dataclass
from typing import Callable
import json
import logging
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
from modules import chat_int, help_int, hints
from modules.nexus_ft8 import alsa_pcm, audio_devices, configured_engine, require_device

LOG = logging.getLogger('yac')


@dataclass(frozen=True)
class DeviceChoice:
    values: dict[str, str]
    validate: Callable[[], None]


def save_choices(yac, ini, pending, name, choice):
    choices = {**pending, name: choice}
    values = {}
    for selected in choices.values():
        selected.validate()
        values.update(selected.values)
    key = next(iter(values))
    yac._write_yac_value(ini, key, values.pop(key), **values)


def confirm_save(root, language, read_key):
    chat_int.show_response(hints.get_hint(root, language, 'm112'))
    while True:
        key = read_key().casefold()
        if key == 'y':
            return True
        if key in ('n', '', '\x03', '\x04'):
            return False
        chat_int.show_invalid(root, language)


def device_menu(yac, root, language, read_key, *, prepare_input=None, test_output=None):
    pending = {}
    menu = chat_int.label(root, language, 'l493', 'Audio Setup')
    shortcuts = {'r': 'l076', 'p': 'l457', 'd': 'l492'}
    choices = tuple(shortcuts.values())
    selected = None
    chat_int.show_response(menu)
    while True:
        key = read_key().casefold()
        if key in ('b', ''):
            chat_int.show_response(chat_int.label(root, language, 'l272', 'Decoders'))
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h014'), read_key)
        elif key in (',', 'down', '.', 'up'):
            step = 1 if key in (',', 'down') else -1
            selected = (0 if step == 1 else len(choices) - 1) if selected is None else (
                selected + step) % len(choices)
            chat_int.show_response(chat_int.label(root, language, choices[selected]))
        elif key in shortcuts or (key in ('\r', '\n') and selected is not None):
            if key in shortcuts:
                item = shortcuts[key]
                selected = choices.index(item)
                chat_int.show_response(chat_int.label(root, language, item))
            else:
                item = choices[selected]
            if item == 'l076':
                finished = control(yac, root, language, read_key, prepare_input=prepare_input,
                                   pending=pending, ask_to_save=True)
            elif item == 'l457':
                finished = select_ft_output(yac, root, language, read_key, test_output=test_output,
                                            pending=pending, ask_to_save=True)
            else:
                finished = False
                if test_output is None:
                    chat_int.show_response(chat_int.label(root, language, 'l129', 'Not Supported'))
                else:
                    device = selected_playback_device(yac, root, pending)
                    if device is not None:
                        finished, _ = test_output(device, pending)
                    else:
                        chat_int.show_response(chat_int.label(root, language, 'l457', 'Playback'))
                        finished = select_ft_output(yac, root, language, read_key, test_output=test_output,
                                                    pending=pending, ask_to_save=True)
            if finished == 'm026':
                return finished
            if finished:
                chat_int.show_response(chat_int.label(root, language, 'l272'))
                return
            chat_int.show_response(menu)
        else:
            chat_int.show_invalid(root, language)


def selected_playback_device(yac, root, pending):
    settings = yac._read_settings(root / 'yac.ini')
    device = (pending['playback'].values['ft_audio_output'] if 'playback' in pending
              else settings.get('ft_audio_output'))
    if not device:
        return None
    engine = configured_engine(root, settings)
    try:
        require_device(engine, '--list-output-devices', device)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None
    return device


def select_ft_output(yac, root, language, read_key, *, test_output=None, pending=None,
                     ask_to_save=False):
    pending = {} if pending is None else pending
    ini = root / 'yac.ini'
    settings = yac._read_settings(ini)
    engine = configured_engine(root, settings)
    if not engine.is_file():
        return 'm026'
    try:
        names = Counter(audio_devices(engine, '--list-output-devices'))
        devices = [name for name, count in names.items() if name and count == 1]
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        LOG.exception('FT playback device enumeration failed')
        devices = []
    if not devices:
        chat_int.show_response(chat_int.label(root, language, 'l291', 'Audio unavailable'))
        return

    saved = (pending['playback'].values['ft_audio_output'] if 'playback' in pending
             else settings.get('ft_audio_output'))
    position = devices.index(saved) if saved in devices else 0
    last_readings = {}

    def playback_choice(device):
        return DeviceChoice({'ft_audio_output': device},
                            lambda: require_device(engine, '--list-output-devices', device))

    chat_int.show_response(hints.get_hint(root, language, 'm028'))
    chat_int.show_response(chat_int.label(root, language, 'l398'))
    chat_int.show_response(chat_int.label(root, language, 'l399'))
    chat_int.show_response(devices[position])
    while True:
        key = read_key().casefold()
        if not key:
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h014'), read_key)
        elif key == 'v':
            reading = last_readings.get(devices[position])
            chat_int.show_response(reading or hints.get_hint(root, language, 'm035'))
        elif key == 't' and test_output is not None:
            device = devices[position]
            finished, reading = test_output(device, {**pending, 'playback': playback_choice(device)})
            if finished:
                return True
            last_readings[device] = reading
        elif key in ('.', ',', 'up', 'down'):
            direction = 1 if key in ('.', 'up') else -1
            position = min(len(devices) - 1, max(0, position + direction))
            chat_int.show_response(devices[position])
        elif key in ('b', '\r', '\n'):
            device = devices[position]
            choice = playback_choice(device)
            if key == 'b':
                pending['playback'] = choice
                return
            if ask_to_save and not confirm_save(root, language, read_key):
                return True
            try:
                save_choices(yac, ini, pending, 'playback', choice)
            except Exception:
                LOG.exception('Audio device selection failed')
                chat_int.show_response(chat_int.label(root, language, 'l291', 'Audio unavailable'))
                continue
            chat_int.show_response(chat_int.label(root, language, 'l290', 'Audio Saved'))
            return True
        elif key:
            chat_int.show_invalid(root, language)


def inputs(sd):
    hosts = sd.query_hostapis()
    return [dict(index=i, name=d['name'], host=hosts[d['hostapi']]['name'],
                 channels=int(d['max_input_channels']), rate=input_rate(d))
            for i, d in enumerate(sd.query_devices()) if d['max_input_channels'] > 0]


def input_rate(device):
    return round(device.get('default_samplerate', 48000))


def normal_inputs(devices, saved=None):
    """One plain list; prefer full Windows endpoint names, retaining saved input."""
    if sys.platform == 'win32':
        choices = []
        for host in ('Windows WASAPI', 'WASAPI', 'Windows DirectSound', 'MME'):
            choices = [d for d in devices if d['host'] == host and d['name'] not in {
                'Microsoft Sound Mapper - Input', 'Primary Sound Capture Driver'}]
            if choices:
                break
        if not choices:
            choices = [d for d in devices if d['host'] == devices[0]['host']] if devices else []
    else:
        choices = list(devices)
    if saved is not None and saved not in choices:
        # Retain the actual saved interface, rather than silently migrating
        # capture. A unique identical full name needs no second list entry.
        same_name = [i for i, d in enumerate(choices) if d['name'] == saved['name']]
        if len(same_name) == 1:
            choices[same_name[0]] = saved
        else:
            choices.append(saved)
    return choices


def resolve(sd, identity):
    saved = json.loads(identity)
    matches = [d for d in inputs(sd) if d['name'] == saved['name'] and d['host'] == saved['host']]
    if len(matches) != 1:
        raise ValueError('Saved audio input missing or ambiguous')
    return matches[0]


def alsa_cw_pcm(device):
    if device['host'] != 'ALSA':
        return None
    name = device['name']
    match = re.search(r'\(hw:(\d+),(\d+)\)$', name)
    if not match:
        return alsa_pcm(name)
    try:
        card = Path(f'/proc/asound/card{match[1]}/id').read_text(encoding='ascii').strip()
    except (OSError, UnicodeError):
        return None
    return card, int(match[2])


def ft_input_key(name):
    return name if sys.platform == 'darwin' else alsa_pcm(name)


def cw_input_key(device):
    if sys.platform == 'darwin':
        return device['name'] if device['host'] == 'Core Audio' else None
    return alsa_cw_pcm(device)


def native_ft_inputs(cw_devices, ft_names):
    """Pair inputs only when both backends identify the same unique input."""
    choices = [dict(device) for device in cw_devices]
    cw_keys = [cw_input_key(device) for device in choices]
    for name in ft_names:
        key = ft_input_key(name)
        if key is not None and cw_keys.count(key) == 1:
            choices[cw_keys.index(key)]['ft_name'] = name
        else:
            choices.append(dict(name=name, channels=0, ft_name=name))
    return choices


def level(sd, device, channel, rate=48000):
    # Shared input only. The user explicitly requests this one-second check.
    sd.check_input_settings(device=device, channels=channel, dtype='float32', samplerate=rate)
    with sd.RawInputStream(device=device, channels=channel, dtype='float32',
                           samplerate=rate, blocksize=round(rate / 50)) as stream:
        data, overflow = stream.read(rate)
    if overflow:
        raise ValueError('Audio input overflow')
    values = struct.unpack('<' + 'f'*(len(data)//4), data)[channel-1::channel]
    if not values or any(not math.isfinite(v) for v in values):
        raise ValueError('Invalid audio samples')
    rms = math.sqrt(sum(v*v for v in values)/len(values))
    return round(100*rms, 1), any(abs(v) >= 0.99 for v in values)


def control(yac, root, language, read_key, *, prepare_input=None, pending=None,
            ask_to_save=False):
    pending = {} if pending is None else pending
    def label(token, **values):
        return yac._read_label(root, language, token, '').format(**values)
    ini = root / 'yac.ini'
    settings = yac._read_settings(ini)
    recording_settings = pending['recording'].values if 'recording' in pending else settings
    ft_names = []
    if sys.platform in ('linux', 'darwin'):
        engine = configured_engine(root, settings)
        if engine.is_file():
            try:
                ft_names = audio_devices(engine, '--list-devices')
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                LOG.exception('FT audio input enumeration failed')
    try:
        import sounddevice as sd
        all_devices = inputs(sd)
    except Exception:
        if not ft_names:
            LOG.exception('Audio input enumeration failed')
            chat_int.show_response(label('l292'))
            return
        sd, all_devices = None, []
    if not all_devices and not ft_names:
        chat_int.show_response(label('l293'))
        return
    devices = normal_inputs(all_devices)
    channel = 1
    saved = None
    try:
        if sd is not None:
            saved = resolve(sd, recording_settings['cw_audio_identity'])
            devices = normal_inputs(all_devices, saved)
    except (KeyError, ValueError, TypeError):
        pass
    if ft_names:
        devices = native_ft_inputs(devices, ft_names)
    position = next((i for i, d in enumerate(devices)
                     if d.get('ft_name') and d['ft_name'] == recording_settings.get('ft_audio_input')), None)
    if position is None and saved is not None:
        position = next(i for i, d in enumerate(devices) if d.get('index') == saved['index'])
    if position is not None and saved is not None and devices[position].get('index') == saved['index']:
        try:
            channel = min(saved['channels'], max(1, int(recording_settings.get('cw_audio_channel', '1'))))
        except (ValueError, TypeError):
            position = None
    def recording_choice(device, channel):
        ft_name = device.get('ft_name')
        values = {'ft_audio_input': ft_name} if ft_name else {}
        if device['channels']:
            identity = json.dumps({'name': device['name'], 'host': device['host']})
            values.update(cw_audio_channel=str(channel), cw_audio_identity=identity)

        def validate():
            if ft_name:
                require_device(engine, '--list-devices', ft_name)
            if device['channels']:
                # Re-enumerate to avoid saving a stale index after a hotplug.
                live = resolve(sd, identity)
                if prepare_input is not None:
                    prepare_input()
                sd.check_input_settings(device=live['index'], channels=channel,
                                        dtype='float32', samplerate=live['rate'])
                if ft_name and cw_input_key(live) != ft_input_key(ft_name):
                    raise ValueError('CW and FT inputs no longer match')

        return DeviceChoice(values, validate)

    def describe():
        device = devices[position]
        token = 'l287' if device['channels'] else 'l447'
        chat_int.show_response(label(token, number=position+1, total=len(devices),
                                    name=device['name'], channel=channel,
                                    channels=device['channels']))
    described = position is not None
    if described:
        describe()
    else:
        position = 0
        has_saved = any(recording_settings.get(key) for key in ('cw_audio_identity', 'cw_audio_device', 'ft_audio_input'))
        chat_int.show_response(label('l292' if has_saved else 'l410'))
    chat_int.show_response(label('l398'))
    chat_int.show_response(label('l399'))
    while True:
        key = read_key().casefold()
        if not key:
            return
        if key == 'b':
            if described:
                pending['recording'] = recording_choice(devices[position], channel)
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h014'), read_key)
        elif key in ('.', ',', 'up', 'down'):
            if described:
                direction = 1 if key in ('.', 'up') else -1
                position = min(len(devices) - 1, max(0, position + direction))
            channel = 1
            describe()
            described = True
        elif key == 'c':
            if not devices[position]['channels']:
                chat_int.show_response(label('l129'))
                continue
            channel = channel % devices[position]['channels'] + 1
            describe()
            described = True
        elif key in ('v', '\r', '\n'):
            if not described:
                chat_int.show_response(label('l410'))
                continue
            device = devices[position]
            ft_name = device.get('ft_name')
            if key == 'v' and not device['channels']:
                chat_int.show_response(label('l129'))
                continue
            if key != 'v' and ask_to_save and not confirm_save(root, language, read_key):
                return True
            try:
                if key == 'v':
                    identity = json.dumps({'name': device['name'], 'host': device['host']})
                    live = resolve(sd, identity)
                    if prepare_input is not None:
                        prepare_input()
                    chat_int.show_response(label('l288'))
                    value, clipped = level(sd, live['index'], channel, live['rate'])
                    chat_int.show_response(label('l289', value=value))
                    if clipped:
                        chat_int.show_response(label('l294'))
                else:
                    save_choices(yac, ini, pending, 'recording', recording_choice(device, channel))
                    chat_int.show_response(label('l448' if ft_name and not device['channels'] else 'l290'))
                    return True
            except Exception:
                LOG.exception('Audio selection/check failed')
                chat_int.show_response(label('l291'))
        elif key:
            chat_int.show_invalid(root, language)
