"""Keyboard access to the radio's transmit monitor."""
from modules import chat_int, help_int, ts480_control, verify_settings

YAESU_MODELS = {'0761', '0800', '0840'}
ICOM_MODELS = {'ic-705', 'ic-7110', 'ic-7300', 'ic-7300mk2', 'ic-7600', 'ic-7610', 'ic-9700'}


def profile(yac, radio):
    family = radio.manufacturer_key
    model = radio.model_id.casefold()
    if family == 'yaesu' and model in YAESU_MODELS:
        return (
            {'protocol': 'cat', 'read': 'ML0;', 'set': 'ML0{value};', 'pattern': r'ML0(00[01]);'},
            {'protocol': 'cat', 'read': 'ML1;', 'set': 'ML1{value};',
             'pattern': r'ML1(\d{3});', 'minimum': 0, 'maximum': 100},
        )
    if family == 'icom' and model in ICOM_MODELS:
        return (
            {'protocol': 'civ', 'read': '16 45', 'set': '16 45'},
            {'protocol': 'civ', 'read': '14 15', 'set': '14 15',
             'encoding': 'bcd', 'maximum': 255},
        )
    if family == 'kenwood' and model == '023':
        maximum = 20
    elif family == 'kenwood' and model == '019':
        maximum = 9
    elif family == 'kenwood' and model == '020' and ts480_control.variant(yac, radio) is not None:
        maximum = 9
    elif family == 'elecraft' and model == 'kx2':
        maximum = 60
    else:
        return None
    return None, {'protocol': 'cat', 'read': 'ML;', 'set': 'ML{value};',
                  'pattern': r'ML(\d{3});', 'minimum': 0, 'maximum': maximum}


def control(yac, root, radio, language, read_key, watch):
    def say(token, *, movement=False, **values):
        chat_int.show_response(yac._read_label(root, language, token, '').format(**values),
                               movement=movement)

    spec = profile(yac, radio)
    if spec is None:
        say('l129')
        return
    switch, level = spec
    civ = level['protocol'] == 'civ'
    step = 3 if civ else 1
    off, on = ('00', '01') if civ else ('000', '001')

    def read():
        if switch:
            state = verify_settings.read(yac, radio, switch)
            if state == off:
                return False, None
            if state != on:
                return None, None
        value = verify_settings.read(yac, radio, level)
        if value is None:
            return (True if switch else None), None
        value = int(value)
        return bool(switch or value), value

    def describe(state, value, *, movement=False):
        if state is False:
            say('l458')
        elif state is None:
            say('l292')
        elif value is None:
            say('l459')
            say('l292')
        else:
            shown = f'{round(value * 100 / 255)}%' if civ else value
            say('l460', value=shown, movement=movement)

    describe(*read())
    while True:
        key = read_key().casefold()
        if watch.lost:
            return key or 'w'
        if key in {'\r', '\n'}:
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h081'))
            continue
        if key not in {'n', '.', ',', 'up', 'down'}:
            if key:
                chat_int.show_invalid(root, language)
            continue

        state, value = read()
        if state is None:
            describe(state, value)
            continue
        if key == 'n' and switch:
            changed = verify_settings._write(yac, radio, switch, off if state else on)
            actual, actual_level = read()
            if changed and actual is not None and actual != state:
                describe(actual, actual_level)
            else:
                chat_int.show_response(yac._radio_error(root, radio, language))
            continue
        if key == 'n':
            # On radios where zero is off, remember the last live level for
            # this connection. The KX2 keeps a different level per mode.
            mode = yac._current_mode_code(radio) if radio.manufacturer_key == 'elecraft' else None
            remembered = getattr(radio, '_monitor_levels', {})
            if state:
                remembered[mode] = value
                radio._monitor_levels = remembered
            target = 0 if state else remembered.get(mode, 1)
        elif not state or value is None:
            describe(state, value)
            continue
        else:
            target = min(level['maximum'], max(0 if switch else 1,
                                               value + (step if key in {'.', 'up'} else -step)))

        if target == value:
            describe(state, value, movement=key != 'n')
            continue
        encoded = f'{target:04d}' if civ else f'{target:03d}'
        changed = verify_settings._write(yac, radio, level, encoded)
        actual, actual_level = read()
        if changed and actual_level == target:
            describe(actual, actual_level, movement=key != 'n')
        else:
            chat_int.show_response(yac._radio_error(root, radio, language))
