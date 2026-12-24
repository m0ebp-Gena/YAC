"""User-operated processor settings with verified cancellation; never keys TX."""
import logging
import re
from time import monotonic

from modules import chat_int, help_int, mic_gain, verify_settings as settings

LOG = logging.getLogger('yac')


class ProcessorStateUnavailable(Exception):
    """A radio replied, but did not report an On or Off state."""


def profile(yac, radio):
    base = mic_gain.profile(yac, radio)
    if base is None:
        return None
    family = base['family']
    if family in {'xiegu', 'elecraft'}:
        return None
    if family == 'icom':
        return {'family': family, 'status': {'protocol': 'civ', 'read': '16 44', 'set': '16 44'},
                'status_codes': ('00', '01'),
                'level': {'protocol': 'civ', 'read': '14 0E', 'set': '14 0E', 'encoding': 'bcd'},
                'maximum': 255, 'step': 26}
    if family == 'yaesu':
        status = {'protocol': 'cat', 'read': 'PR0;', 'set': 'PR0{value};', 'pattern': r'PR0([12]);'}
        ftdx10 = radio.model_id == '0761'
        if ftdx10:
            # Hardware accepted PR00 and PR01, and rejected PR02.
            status.update(pattern=r'PR0([012]);', unavailable='2')
        return {'family': family,
                'status': status,
                'status_codes': ('0', '1') if ftdx10 else ('1', '2'),
                'off_level_writable': ftdx10,
                'level': {'protocol': 'cat', 'read': 'PL;', 'set': 'PL{value};', 'pattern': r'PL(\d{3});', 'minimum': 0, 'maximum': 100},
                'maximum': 100, 'step': 1}
    return {'family': family, 'maximum': 100, 'step': 1, 'status_codes': ('0', '1'),
            'status': {'protocol': 'cat', 'read': 'PR;', 'set': 'PR{value};', 'pattern': r'PR([01]);'}}


def read(yac, radio, spec):
    raw = settings.read(yac, radio, spec['status'])
    if raw is not None and raw == spec['status'].get('unavailable'):
        raise ProcessorStateUnavailable
    off, on = spec['status_codes']
    if raw not in (off, on):
        return None
    if spec['family'] == 'kenwood':
        match = re.search(r'PL(\d{3})(\d{3});', yac._cat_exchange(radio, 'PL;'))
        levels = tuple(int(v) for v in match.groups()) if match else None
    else:
        value = settings.read(yac, radio, spec['level'])
        levels = (int(value),) if value is not None else None
    if levels is None or any(v > spec['maximum'] for v in levels):
        return None
    return raw == on, levels


def set_status(yac, radio, spec, enabled):
    return settings._write(yac, radio, spec['status'], spec['status_codes'][int(enabled)])


def set_levels(yac, radio, spec, levels):
    if spec['family'] == 'kenwood':
        yac._cat_exchange(radio, 'PL' + ''.join(f'{v:03d}' for v in levels) + ';')
        return True
    value = f'{levels[0]:04d}' if spec['family'] == 'icom' else f'{levels[0]:03d}'
    return settings._write(yac, radio, spec['level'], value)


def context(yac, root, radio):
    mode = yac._current_mode(radio)
    frequency = yac._current_frequency(root, radio)
    if mode is None or frequency is None:
        return None
    receiver = getattr(yac, '_yaesu_vfo_side', 0)
    if radio.protocol == 'CI-V':
        receiver = getattr(yac, '_ICOM_VFO_SELECTION', {}).get((radio.port, radio.civ_address))
    elif radio.manufacturer_key == 'kenwood':
        match = re.search(r'FR([012]);', yac._cat_exchange(radio, 'FR;'))
        if not match:
            return None
        receiver = match[1]
    return mode, frequency, receiver


def supported_mode(spec, mode):
    return mode in ({'LSB', 'USB', 'AM', 'FM'} if spec['family'] == 'kenwood' else {'LSB', 'USB'})


def reveal_level(yac, root, radio, spec, original, entry_context):
    """Read a hidden retained level in receive, leaving processing Off."""
    if context(yac, root, radio) != entry_context or mic_gain.tx_state(yac, radio, spec) is not False:
        return None
    revealed = None
    disabled = False
    try:
        if set_status(yac, radio, spec, True):
            state = read(yac, radio, spec)
            if state is not None and state[0]:
                revealed = (False, state[1])
    finally:
        # Remember the recoverable baseline even if switching Off fails.
        radio._processor_pending = {'original': revealed or original, 'context': entry_context}
        if context(yac, root, radio) == entry_context and mic_gain.tx_state(yac, radio, spec) is False:
            if set_status(yac, radio, spec, False):
                state = read(yac, radio, spec)
                disabled = state is not None and state[0] is False
    if not disabled:
        return None
    radio._processor_pending = None
    return revealed


def restore(yac, root, radio, spec, original, entry_context):
    """Do not send setters if already unchanged, context differs or TX is active."""
    if context(yac, root, radio) != entry_context or mic_gain.tx_state(yac, radio, spec) is not False:
        return False
    current = read(yac, radio, spec)
    if current is None:
        return False
    if current == original:
        return True
    if spec.get('off_level_writable'):
        # Switching Off can clear the level. Restore it after the switch.
        if current[0] != original[0]:
            if not set_status(yac, radio, spec, original[0]):
                return False
            current = read(yac, radio, spec)
        if current is None or current[0] != original[0]:
            return False
        if current[1] == original[1]:
            return True
        return set_levels(yac, radio, spec, original[1]) and read(yac, radio, spec) == original
    # Disable before restoring levels, then restore the original switch state.
    if current[0] and not set_status(yac, radio, spec, False):
        return False
    if current[1] != original[1] and not set_levels(yac, radio, spec, original[1]):
        return False
    if spec['family'] == 'yaesu' and original[0] is False:
        if not set_status(yac, radio, spec, True):
            return False
        verified = read(yac, radio, spec) == (True, original[1])
        if not set_status(yac, radio, spec, False):
            return False
        final = read(yac, radio, spec)
        return verified and final is not None and final[0] is False
    if not set_status(yac, radio, spec, original[0]):
        return False
    return read(yac, radio, spec) == original


def compression(yac, radio, spec):
    if spec['family'] == 'icom':
        return settings.read(yac, radio, {'protocol': 'civ', 'read': '15 14', 'encoding': 'bcd'})
    if spec['family'] == 'yaesu':
        match = re.search(r'RM3(\d{3})000;', yac._cat_exchange(radio, 'RM3;'))
        value = int(match[1]) if match else None
        return value if value is not None and value <= 255 else None
    match = re.search(r'RM2(\d{4});', yac._cat_exchange(radio, 'RM;'))
    value = int(match[1]) if match else None
    limit = 10 if radio.model_id == '020' else 30
    return value if value is not None and value <= limit else None


def control(yac, root, radio, language, read_key, watch):
    def say(token, **values):
        chat_int.show_response(settings._label(yac, root, language, token, **values))
    spec = profile(yac, radio)
    if spec is None:
        say('l129')
        return
    entry_context = context(yac, root, radio)
    if entry_context is None:
        chat_int.show_response(yac._radio_error(root, radio, language))
        return
    if not supported_mode(spec, entry_context[0]):
        say('l129')
        return
    try:
        entry_state = read(yac, radio, spec)
    except ProcessorStateUnavailable:
        say('l327')
        return 'unavailable'
    original = entry_state
    if original is None:
        chat_int.show_response(yac._radio_error(root, radio, language))
        return
    if mic_gain.tx_state(yac, radio, spec) is not False:
        say('l217')
        return
    pending = getattr(radio, '_processor_pending', None)
    if pending:
        if pending['context'] != entry_context:
            say('l003')
            return
        original = pending['original']
        say('l003')
    selected = 0
    peak = mic_gain.Peak()
    monitoring = False
    next_sample = 0
    changed_context = False
    def describe(state, *, movement=False):
        enabled, levels = state
        status = settings._label(yac, root, language, 'l232' if enabled else 'l233')
        if not enabled:
            chat_int.show_response(status)
            return
        value = round(levels[selected] * 10 / 255, 1) if spec['family'] == 'icom' else levels[selected]
        token = ('l235' if selected else 'l234') if spec['family'] == 'kenwood' else 'l236'
        level = settings._label(yac, root, language, token, value=value)
        chat_int.show_response(f'{status}\n{level}', movement=movement)
    def context_error(actual):
        if actual is None:
            return 'l050'
        for index, token in enumerate(('l001', 'l005', 'l009')):
            if actual[index] != entry_context[index]:
                return token
        return None

    def report(token):
        if token == 'l050':
            chat_int.show_response(yac._radio_error(root, radio, language))
        else:
            say(token)
    def tick():
        nonlocal next_sample, changed_context
        if not monitoring or watch.lost or changed_context or monotonic() < next_sample:
            return
        next_sample = monotonic() + 0.3
        error = context_error(context(yac, root, radio))
        if error:
            changed_context = True
            report(error)
            return
        tx = mic_gain.tx_state(yac, radio, spec)
        use_alc = spec['family'] == 'kenwood' and selected == 1
        meter = (mic_gain.alc(yac, radio, spec) if use_alc else compression(yac, radio, spec)) if tx else None
        result = peak.sample(tx, meter)
        if result == 'unknown':
            say('l214' if use_alc else 'l239')
        elif result is not None:
            say('l213' if use_alc else 'l238', value=result)
    describe(entry_state)
    chat_int.show_response(help_int.get_help(root, language, 'h010'))
    try:
        while not watch.lost:
            key = read_key(idle_callback=tick).casefold() if monitoring else read_key().casefold()
            if watch.lost or changed_context:
                break
            if key in {'\r', '\n', 'n', '\x03', '\x04'}:
                if key in {'\r', '\n'}:
                    radio._processor_pending = None
                    return
                if not getattr(radio, '_processor_pending', None) or restore(yac, root, radio, spec, original, entry_context):
                    radio._processor_pending = None
                    say('l241')
                    return
                say('l003')
                continue
            if key == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h010'))
            elif key == ' ':
                chat_int.show_response(help_int.get_help(root, language, 'h010'))
                say('l007')
                while True:
                    answer = read_key().casefold()
                    if watch.lost:
                        break
                    if answer == 'n':
                        break
                    if answer == 'q':
                        chat_int.show_invalid(root, language)
                    if answer == 'h':
                        chat_int.show_response(help_int.get_help(root, language, 'h010'))
                    if answer == 'y':
                        monitoring = True
                        peak.reset()
                        say('l212')
                        break
            elif key in {'i', 'o'} and spec['family'] == 'kenwood':
                selected = 0 if key == 'i' else 1
                peak.reset()
                state = read(yac, radio, spec)
                if state is None:
                    chat_int.show_response(yac._radio_error(root, radio, language))
                else:
                    describe(state)
            elif key == 'v':
                state = read(yac, radio, spec)
                chat_int.show_response(yac._radio_error(root, radio, language)) if state is None else describe(state)
            elif key == 'e' or key in {yac.UP_KEY, yac.DOWN_KEY, 'up', 'down'}:
                error = context_error(context(yac, root, radio))
                if error:
                    report(error)
                    break
                transmitting = mic_gain.tx_state(yac, radio, spec)
                if transmitting is None:
                    report('l050')
                    break
                if transmitting:
                    say('l217')
                    continue
                state = read(yac, radio, spec)
                if state is None:
                    chat_int.show_response(yac._radio_error(root, radio, language))
                    continue
                if key != 'e' and not state[0]:
                    say('l233')
                    continue
                target = state
                if key == 'e':
                    target = (not state[0], state[1])
                else:
                    levels = list(state[1])
                    minimum = 1 if spec['family'] == 'yaesu' else 0
                    levels[selected] = max(minimum, min(spec['maximum'], levels[selected] + (spec['step'] if key in {yac.UP_KEY, 'up'} else -spec['step'])))
                    target = (state[0], tuple(levels))
                if target == state:
                    describe(state, movement=key != 'e')
                    continue
                if (key == 'e' and not state[0] and spec['family'] == 'yaesu'
                        and not spec.get('off_level_writable') and state[1] == (0,)):
                    # Only an explicit On request permits discovering a hidden level.
                    revealed = reveal_level(yac, root, radio, spec, state, entry_context)
                    if revealed is None:
                        say('l003')
                        continue
                    original = revealed
                    target = (True, revealed[1])
                radio._processor_pending = {'original': original, 'context': entry_context}
                LOG.debug('Processor original=%s context=%s target=%s', original, entry_context, target)
                ok = set_status(yac, radio, spec, target[0]) if key == 'e' else set_levels(yac, radio, spec, target[1])
                actual = read(yac, radio, spec)
                verified = actual is not None and (actual[0] == target[0] if key == 'e' and spec['family'] == 'yaesu' else actual == target)
                if not ok or not verified:
                    chat_int.show_response(yac._radio_error(root, radio, language))
                else:
                    peak.reset()
                    describe(actual, movement=key != 'e')
            elif key:
                chat_int.show_invalid(root, language)
    except ProcessorStateUnavailable:
        say('l327')
    except (EOFError, KeyboardInterrupt, RuntimeError, OSError):
        pass
    finally:
        # Interrupted sessions attempt undo only if the original context is safe.
        if getattr(radio, '_processor_pending', None):
            try:
                if not watch.lost and restore(yac, root, radio, spec, original, entry_context):
                    radio._processor_pending = None
                    say('l241')
                else:
                    say('l003')
            except (OSError, RuntimeError, ProcessorStateUnavailable):
                say('l003')
        chat_int.show_done(root, language)
