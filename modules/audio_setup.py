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
WINDOWS_DEFAULT_AUDIO = frozenset({
    'microsoft sound mapper - input', 'microsoft sound mapper - output',
    'primary sound capture driver', 'primary sound driver',
})
LINUX_GENERIC_AUDIO = frozenset({'pipewire', 'pulse', 'default'})
LINUX_AUDIO_PLUGINS = LINUX_GENERIC_AUDIO | {
    'sysdefault', 'lavrate', 'samplerate', 'speexrate', 'speex', 'upmix', 'vdownmix', 'dmix', 'dsnoop',
}
RECEIVE_CLEAR = {'cw_audio_identity': '', 'cw_audio_device': '', 'cw_audio_channel': '1',
                 'ft_audio_input': ''}


@dataclass(frozen=True)
class DeviceChoice:
    values: dict[str, str]
    validate: Callable[[], None]


def save_choices(yac, ini, choices):
    settings = yac._read_settings(ini)
    values = {}
    for selected in choices.values():
        selected.validate()
        values.update(selected.values)
    output = values.get('ft_audio_output', settings.get('ft_audio_output'))
    playback_changed = 'playback' in choices and output != settings.get('ft_audio_output')
    drive_device = values.get('ft_test_drive_device')
    if ('playback' in choices and not output) or (
            (playback_changed or 'drive' in choices) and output and drive_device != output):
        values.update(ft_test_drive='', ft_test_drive_device='')
    key = next(iter(values))
    yac._write_yac_value(ini, key, values.pop(key), **values)


def clear_device(yac, root, language, pending, role, values, *, staged=True):
    choice = DeviceChoice(values, lambda: None)
    if staged:
        pending[role] = choice
        chat_int.show_response(chat_int.label(root, language, 'l576'))
        return None
    try:
        save_choices(yac, root / 'yac.ini', {role: choice})
    except Exception:
        LOG.exception('Could not clear audio device: %s', role)
        chat_int.show_response(chat_int.label(root, language, 'l291'))
        return None
    chat_int.show_response(chat_int.label(root, language, 'l290'))
    return True


def clear_unavailable(yac, root, language, read_key, pending, role, values, *, staged=True):
    """Allow clearing a saved choice even while the old device is unplugged."""
    settings = pending[role].values if role in pending else yac._read_settings(root / 'yac.ini')
    if not any(settings.get(key) and settings[key] != value for key, value in values.items()):
        return None
    while True:
        key = read_key().casefold()
        if key in {'b', ''}:
            return None
        if key == 'x':
            return clear_device(yac, root, language, pending, role, values, staged=staged)
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h014'), read_key)
        else:
            chat_int.show_invalid(root, language)


def confirm_save(root, language, read_key, *, allow_back=False):
    chat_int.show_response(hints.get_hint(root, language, 'm112'))
    while True:
        key = read_key().casefold()
        if key == 'y':
            return True
        if key in ('n', '', '\x03', '\x04'):
            return False
        if key == 'b' and allow_back:
            return None
        chat_int.show_invalid(root, language)


def device_menu(yac, root, language, read_key, *, prepare_input=None, test_output=None, routing=None):
    pending = {}
    recording = None
    menu = chat_int.label(root, language, 'l493', 'Audio Setup')
    groups = {'a': 'l536', 'u': 'l537'}
    radio = {'r': 'l076', 'p': 'l457', 'd': 'l492'}
    if routing is not None:
        groups['o'] = 'l580'
    user = {'l': 'l538', 'm': 'l559'}
    group = None
    selected = None
    chat_int.show_response(menu)
    while True:
        key = read_key().casefold()
        group_items = {'l536': radio, 'l537': user}.get(group, groups)
        choices = tuple(group_items.values())
        if key == 'b' and group is not None:
            selected = tuple(groups.values()).index(group)
            chat_int.show_response(chat_int.label(root, language, group))
            group = None
            continue
        if key == 'b' and pending:
            ini = root / 'yac.ini'
            settings = yac._read_settings(ini)
            changes = {name: choice for name, choice in pending.items()
                       if any(settings.get(key) != value for key, value in choice.values.items())}
            if changes:
                try:
                    save_choices(yac, ini, changes)
                except Exception:
                    LOG.exception('Audio setup save failed')
                    chat_int.show_response(chat_int.label(root, language, 'l291', 'Audio unavailable'))
                    chat_int.show_response(menu)
                    continue
                chat_int.show_response(chat_int.label(root, language, 'l290', 'Audio Saved'))
        if key in ('b', ''):
            chat_int.show_response(chat_int.label(root, language, 'l272', 'Decoders'))
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h014'), read_key)
        elif group == 'l537' and key in {'t', 'p'}:
            recording = user_microphone_command(yac, root, language, read_key, pending, recording, key)
        elif key in (',', 'down', '.', 'up'):
            step = 1 if key in (',', 'down') else -1
            selected = (0 if step == 1 else len(choices) - 1) if selected is None else (
                selected + step) % len(choices)
            chat_int.show_response(chat_int.label(root, language, choices[selected]))
        else:
            shortcuts = group_items if group is not None else {**groups, **radio}
            item = shortcuts.get(key)
            if key in ('\r', '\n') and selected is not None:
                item = choices[selected]
            if item is None:
                chat_int.show_invalid(root, language)
                continue
            if key in shortcuts:
                chat_int.show_response(chat_int.label(root, language, item))
                if group is not None:
                    selected = choices.index(item)
            if item in ('l536', 'l537'):
                group = item
                selected = None
                continue
            if item == 'l076':
                finished = control(yac, root, language, read_key, prepare_input=prepare_input,
                                   pending=pending, keep_on_back=True)
            elif item == 'l457':
                finished = select_ft_output(yac, root, language, read_key, test_output=test_output,
                                            pending=pending, keep_on_back=True)
            elif item == 'l538':
                finished = select_listen_output(yac, root, language, read_key, pending, keep_on_back=True)
            elif item == 'l559':
                recording = user_microphone_command(yac, root, language, read_key, pending, recording, 'm')
                finished = None
            elif item == 'l580':
                routing()
                finished = None
            else:
                finished = False
                if test_output is None:
                    chat_int.show_response(chat_int.label(root, language, 'l129', 'Not Supported'))
                else:
                    device = selected_playback_device(yac, root, pending)
                    if device is not None:
                        test_output(device, pending)
                    else:
                        chat_int.show_response(chat_int.label(root, language, 'l457', 'Playback'))
                        finished = select_ft_output(yac, root, language, read_key, test_output=test_output,
                                                    pending=pending, keep_on_back=True)
            if finished == 'm026':
                return finished
            if group is None and item in radio.values():
                item = 'l536'
                selected = choices.index(item)
            chat_int.show_response(chat_int.label(root, language, item))


def listen_outputs(sd):
    hosts = sd.query_hostapis()
    outputs = [(d['name'], hosts[d['hostapi']]['name'], i, input_rate(d))
               for i, d in enumerate(sd.query_devices()) if d['max_output_channels'] > 0
               and not is_windows_default_audio(d['name'])]
    counts = Counter(device[:2] for device in outputs)
    return {json.dumps({'name': name, 'host': host}): (name, index, rate)
            for name, host, index, rate in outputs if counts[name, host] == 1}


def select_listen_output(yac, root, language, read_key, pending, *, keep_on_back=False):
    return select_user_device(yac, root, language, read_key, pending, 'listen',
                              'freedv_listen_identity', listen_outputs, 'output', 'h014',
                              keep_on_back=keep_on_back)


def is_windows_default_audio(name):
    return sys.platform == 'win32' and name.strip().casefold() in WINDOWS_DEFAULT_AUDIO


def linux_picker_choices(choices, name, *, saved=()):
    """Prefer named endpoints, keeping the saved choice and fallback devices."""
    if sys.platform != 'linux':
        return choices
    if not any(name(choice).strip().casefold() not in LINUX_AUDIO_PLUGINS for choice in choices):
        return choices
    return [choice for choice in choices
            if name(choice) in saved or name(choice).strip().casefold() not in LINUX_GENERIC_AUDIO]


def audio_identity_matches(device, identity):
    try:
        saved = json.loads(identity or '{}')
        saved_name = saved.get('name')
        saved_host = saved.get('host')
    except (AttributeError, TypeError, ValueError):
        return False
    if not isinstance(saved_name, str) or not saved_name.strip():
        return False
    saved_name = saved_name.strip().casefold()
    name = device['name'].strip().casefold()
    if name == saved_name:
        return True
    if sys.platform != 'win32':
        return False
    # MME can expose the same Windows endpoint with a 31-character name.
    return (device['host'] == 'MME' and len(name) == 31 and saved_name.startswith(name)
            or saved_host == 'MME' and len(saved_name) == 31 and name.startswith(saved_name))


def user_microphones(sd, radio_settings):
    ft_name = radio_settings.get('ft_audio_input')
    ft_key = ft_input_key(ft_name) if ft_name and sys.platform in ('linux', 'darwin') else None

    def is_radio(device):
        return (audio_identity_matches(device, radio_settings.get('cw_audio_identity'))
                or (ft_key is not None and cw_input_key(device) == ft_key))

    choices = [device for device in inputs(sd)
               if not is_windows_default_audio(device['name']) and not is_radio(device)]
    counts = Counter((device['name'], device['host']) for device in choices)
    return {json.dumps({'name': device['name'], 'host': device['host']}):
            (device['name'], device['index'], device['rate'])
            for device in choices if counts[device['name'], device['host']] == 1}


def user_microphone_command(yac, root, language, read_key, pending, recording, key):
    from modules.user_microphone import MicrophoneCheck

    def available(sd):
        radio = yac._read_settings(root / 'yac.ini')
        if 'recording' in pending:
            radio = {**radio, **pending['recording'].values}
        return user_microphones(sd, radio)

    try:
        import sounddevice as sd
        settings = yac._read_settings(root / 'yac.ini')
        if key == 't':
            selected = pending['microphone'].values if 'microphone' in pending else settings
            identity = selected.get('freedv_mic_identity')
            can_record = identity in available(sd)
    except Exception:
        LOG.exception('User microphone setup unavailable')
        chat_int.show_response(chat_int.label(root, language, 'l291'))
        return recording

    microphone = MicrophoneCheck(root, language, read_key, sd, available, listen_outputs,
                                 settings, pending, recording=recording)
    if key == 'p':
        microphone.play()
    elif key == 't' and can_record:
        microphone.record(identity)
    else:
        if key == 't':
            chat_int.show_response(chat_int.label(root, language, 'l559'))
        select_user_device(yac, root, language, read_key, pending, 'microphone',
                           'freedv_mic_identity', available, 'input', 'h121', microphone=microphone,
                           keep_on_back=True)
        if key == 't':
            chat_int.show_response(chat_int.label(root, language, 'l537'))
    return microphone.recording


def wait_for_audio_prompt():
    """On the Pi, aplay holds the USB speaker until speech finishes."""
    speech = getattr(sys.stdout, 'speech', None)
    if not sys.platform.startswith('linux') or speech is None:
        return False
    speech.wait_until_spoken(timeout=10)
    return True


def select_user_device(yac, root, language, read_key, pending, role, key_name,
                       enumerate_devices, direction, help_topic, *, microphone=None, keep_on_back=False):
    clear_values = {key_name: ''}
    if role == 'microphone':
        from modules.user_microphone import GAIN_KEY
        clear_values[GAIN_KEY] = ''
    try:
        spoken = wait_for_audio_prompt()
        import sounddevice as sd
        devices = enumerate_devices(sd)
        if spoken and role == 'listen' and not devices and not sd.query_devices():
            # PortAudio caches an empty first scan even after aplay exits.
            # Only refresh if there are no device indices in use.
            sd._terminate()
            sd._initialize()
            devices = enumerate_devices(sd)
    except Exception:
        LOG.exception('User audio device enumeration failed: %s', role)
        devices = {}
    unavailable = chat_int.label(root, language, 'l291', 'Audio unavailable')
    if not devices:
        chat_int.show_response(unavailable)
        return clear_unavailable(yac, root, language, read_key, pending, role, clear_values)
    settings = yac._read_settings(root / 'yac.ini')
    saved = (pending[role].values if role in pending else settings).get(key_name)
    identities = linux_picker_choices(list(devices), lambda identity: devices[identity][0],
                                      saved=(devices[saved][0],) if saved in devices else ())
    position = identities.index(saved) if saved in devices else None
    while True:
        if position is not None:
            chat_int.show_response(devices[identities[position]][0])
        elif role == 'microphone' and saved and identities:
            chat_int.show_response(chat_int.label(root, language, 'l619'))
            chat_int.show_response(hints.get_hint(root, language, 'm199'))
        elif saved:
            chat_int.show_response(unavailable)
        else:
            chat_int.show_response(chat_int.label(root, language, 'l410'))
        while True:
            key = read_key().casefold()
            if key == 'h':
                help_int.show_paged(root, language, help_int.get_help(root, language, help_topic), read_key)
            elif not key or (key == 'b' and (not keep_on_back or position is None)):
                return
            elif key == 'x':
                return clear_device(yac, root, language, pending, role, clear_values)
            elif key in {'.', ',', 'up', 'down'}:
                step = 1 if key in {'.', 'up'} else -1
                position = max(0, min(len(identities) - 1, position + step)) if position is not None else 0
                break
            elif microphone is not None and key in {'g', 't', 'p'}:
                if position is None:
                    chat_int.show_response(chat_int.label(root, language, 'l410'))
                    continue
                identity = identities[position]
                if key == 'g':
                    microphone.adjust(identity)
                    chat_int.show_response(chat_int.label(root, language, 'l559'))
                    break
                if key == 't':
                    microphone.record(identity)
                else:
                    microphone.play(identity)
            elif key in {'\r', '\n', 'b'} and position is not None:
                identity = identities[position]

                def validate():
                    wait_for_audio_prompt()
                    device = enumerate_devices(sd).get(identity)
                    if device is None:
                        raise ValueError(f'User audio device missing or ambiguous: {role}')
                    _, index, rate = device
                    check = sd.check_input_settings if direction == 'input' else sd.check_output_settings
                    check(device=index, channels=1, dtype='float32', samplerate=rate)

                values = {key_name: identity}
                if microphone is not None:
                    values[GAIN_KEY] = str(microphone.gain(identity))
                pending[role] = DeviceChoice(values, validate)
                return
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


def select_ft_output(yac, root, language, read_key, *, test_output=None, pending=None, engine=None,
                     keep_on_back=False):
    staged = pending is not None
    pending = {} if pending is None else pending
    ini = root / 'yac.ini'
    settings = yac._read_settings(ini)
    engine = engine if engine is not None else configured_engine(root, settings)
    clear_values = {'ft_audio_output': ''}
    if not engine.is_file():
        saved_output = (pending['playback'].values if 'playback' in pending else settings).get('ft_audio_output')
        if saved_output:
            chat_int.show_response(chat_int.label(root, language, 'l291'))
            return clear_unavailable(yac, root, language, read_key, pending, 'playback',
                                     clear_values, staged=staged)
        return 'm026'
    try:
        names = Counter(audio_devices(engine, '--list-output-devices'))
        devices = [name for name, count in names.items() if name and count == 1]
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        LOG.exception('FT playback device enumeration failed')
        devices = []
    if not devices:
        chat_int.show_response(chat_int.label(root, language, 'l291', 'Audio unavailable'))
        return clear_unavailable(yac, root, language, read_key, pending, 'playback',
                                 clear_values, staged=staged)

    saved = (pending['playback'].values['ft_audio_output'] if 'playback' in pending
             else settings.get('ft_audio_output'))
    devices = linux_picker_choices(devices, lambda name: name, saved=(saved,))
    position = devices.index(saved) if saved in devices else 0
    selected = saved in devices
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
        elif key == 'x':
            return clear_device(yac, root, language, pending, 'playback', clear_values, staged=staged)
        elif key == 'v':
            reading = last_readings.get(devices[position])
            chat_int.show_response(reading or hints.get_hint(root, language, 'm035'))
        elif key == 't' and test_output is not None:
            device = devices[position]
            candidate = {**pending, 'playback': playback_choice(device)}
            finished, reading = test_output(device, candidate)
            if finished:
                pending.update(candidate)
                return True
            last_readings[device] = reading
            chat_int.show_response(chat_int.label(root, language, 'l457', 'Playback'))
            chat_int.show_response(device)
        elif key in ('.', ',', 'up', 'down'):
            direction = 1 if key in ('.', 'up') else -1
            position = min(len(devices) - 1, max(0, position + direction))
            selected = True
            chat_int.show_response(devices[position])
        elif key in ('b', '\r', '\n'):
            device = devices[position]
            choice = playback_choice(device)
            if key == 'b' and (not keep_on_back or not selected):
                return
            if staged:
                pending['playback'] = choice
                return
            try:
                save_choices(yac, ini, {'playback': choice})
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


def radio_output_index(sd, devices, name):
    """Resolve the radio playback name saved by Audio Setup in PortAudio."""
    outputs = [i for i, device in enumerate(devices) if device['max_output_channels'] > 0]
    pcm = alsa_pcm(name) if sys.platform == 'linux' else None
    if pcm is not None:
        hosts = sd.query_hostapis()
        matches = [i for i in outputs if alsa_cw_pcm({
            'name': devices[i]['name'], 'host': hosts[devices[i]['hostapi']]['name'],
        }) == pcm]
    else:
        matches = [i for i in outputs if devices[i]['name'] == name]
        if len(matches) > 1:
            hosts = sd.query_hostapis()
            matches = [i for i in matches
                       if hosts[devices[i]['hostapi']]['name'] in {'Windows WASAPI', 'WASAPI'}]
    if len(matches) != 1:
        raise ValueError('Radio playback device unavailable or ambiguous')
    return matches[0]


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


def control(yac, root, language, read_key, *, prepare_input=None, pending=None, engine=None,
            keep_on_back=False):
    staged = pending is not None
    pending = {} if pending is None else pending
    def label(token, **values):
        return yac._read_label(root, language, token, '').format(**values)
    ini = root / 'yac.ini'
    settings = yac._read_settings(ini)
    recording_settings = pending['recording'].values if 'recording' in pending else settings

    def operator_microphone():
        chosen = pending['microphone'].values if 'microphone' in pending else yac._read_settings(ini)
        return chosen.get('freedv_mic_identity')

    ft_names = []
    if sys.platform in ('linux', 'darwin'):
        engine = engine if engine is not None else configured_engine(root, settings)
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
            return clear_unavailable(yac, root, language, read_key, pending, 'recording',
                                     RECEIVE_CLEAR, staged=staged)
        sd, all_devices = None, []
    microphone = operator_microphone()
    if microphone:
        operator_inputs = [device for device in all_devices if audio_identity_matches(device, microphone)]
        all_devices = [device for device in all_devices if device not in operator_inputs]
        if ft_names:
            mic_keys = {key for device in operator_inputs if (key := cw_input_key(device)) is not None}
            ft_names = [name for name in ft_names if ft_input_key(name) not in mic_keys]
    if not all_devices and not ft_names:
        chat_int.show_response(label('l293'))
        return clear_unavailable(yac, root, language, read_key, pending, 'recording',
                                 RECEIVE_CLEAR, staged=staged)
    devices = normal_inputs(all_devices)
    channel = 1
    saved = None
    try:
        if sd is not None:
            candidate = resolve(sd, recording_settings['cw_audio_identity'])
            saved = candidate if candidate in all_devices else None
            devices = normal_inputs(all_devices, saved)
    except (KeyError, ValueError, TypeError):
        pass
    if ft_names:
        devices = native_ft_inputs(devices, ft_names)
    devices = linux_picker_choices(devices, lambda device: device['name'], saved=(
        recording_settings.get('ft_audio_input'), saved['name'] if saved else None,
    ))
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
                if audio_identity_matches(live, operator_microphone()):
                    raise ValueError('This input is assigned as the user microphone')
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
        if key == 'b' and (not keep_on_back or not described):
            return
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h014'), read_key)
        elif key == 'x':
            return clear_device(yac, root, language, pending, 'recording', RECEIVE_CLEAR, staged=staged)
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
        elif key in ('v', '\r', '\n', 'b'):
            if not described:
                chat_int.show_response(label('l410'))
                continue
            device = devices[position]
            ft_name = device.get('ft_name')
            if key == 'v' and not device['channels']:
                chat_int.show_response(label('l129'))
                continue
            if key != 'v' and staged:
                pending['recording'] = recording_choice(device, channel)
                return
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
                    save_choices(yac, ini, {'recording': recording_choice(device, channel)})
                    chat_int.show_response(label('l448' if ft_name and not device['channels'] else 'l290'))
                    return True
            except Exception:
                LOG.exception('Audio selection/check failed')
                chat_int.show_response(label('l291'))
        elif key:
            chat_int.show_invalid(root, language)


def configure_freedv_device(yac, root, language, read_key, role):
    """Open the requested Audio Setup control and save a confirmed selection."""
    pending = {}
    chat_int.show_response(chat_int.label(root, language, 'l493', 'Audio Setup'))
    if role == 'recording':
        chat_int.show_response(chat_int.label(root, language, 'l076'))
        control(yac, root, language, read_key, pending=pending)
    else:
        chat_int.show_response(chat_int.label(root, language, 'l538'))
        select_listen_output(yac, root, language, read_key, pending)
    if role not in pending or not confirm_save(root, language, read_key, allow_back=True):
        return False
    try:
        save_choices(yac, root / 'yac.ini', pending)
    except Exception:
        LOG.exception('FreeDV audio setup save failed')
        chat_int.show_response(chat_int.label(root, language, 'l291'))
        return False
    chat_int.show_response(chat_int.label(root, language, 'l290'))
    return True


def configure_radio_device(yac, root, language, read_key, role, engine, *, prepare_input=None):
    """Open one radio audio selector and save only its confirmed choice."""
    pending = {}
    if role == 'recording':
        chat_int.show_response(chat_int.label(root, language, 'l076'))
        control(yac, root, language, read_key, pending=pending, engine=engine,
                prepare_input=prepare_input)
    else:
        chat_int.show_response(chat_int.label(root, language, 'l457'))
        select_ft_output(yac, root, language, read_key, pending=pending, engine=engine)
    if role not in pending or not confirm_save(root, language, read_key, allow_back=True):
        return False
    try:
        save_choices(yac, root / 'yac.ini', pending)
    except (OSError, RuntimeError, ValueError):
        LOG.exception('Guided radio audio setup could not save %s', role)
        chat_int.show_response(chat_int.label(root, language, 'l291'))
        return False
    chat_int.show_response(chat_int.label(root, language, 'l290'))
    return True
