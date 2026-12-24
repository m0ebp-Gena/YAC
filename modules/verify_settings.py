"""Model-specific settings, with live readback and language-file labels.

No state is cached: controls on the radio can change these values at any time.
An absent catalog feature means unsupported; a failed read means unknown.
"""
import json
import re


def available_on_receiver(yac, radio, feature):
    return not feature.get('main_only') or bool(
        re.fullmatch(r'DC[01]0;', yac._cat_exchange(radio, 'DC;').strip()))


def catalog(root, radio, yac=None):
    path = root / radio.radio_id_path / 'settings.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if radio.protocol == 'CAT' and radio.model_id == '020' and yac is not None:
        from modules import ts480_control
        firmware = re.fullmatch(r'(\d+)_(\d+)_(\d+)QMX\+?', getattr(radio, 'qmx_firmware', '') or '')
        if firmware and tuple(map(int, firmware.groups())) >= (1, 3, 0):
            data.update(json.loads(path.with_name('qmx-settings.json').read_text(encoding='utf-8')))
        variant = None if firmware else ts480_control.variant(yac, radio)
        if variant is not None:
            extra = path.with_name('ts480-settings.json')
            data.update(json.loads(extra.read_text(encoding='utf-8')))
            maximum = ts480_control.profile(yac, radio)['maximum_watts'][variant]
            data['power']['maximum'] = maximum
            data['power']['mode_fraction'] = {'5': 0.25}
            if variant == '0':
                data['power']['band_maximum'] = [{'minimum_mhz': 50, 'watts': 100}]
            if variant != '1':
                data.pop('tuner', None)
    return data


def _command(spec, name, band):
    return spec[name].replace('{band}', str(band))


def band(yac, radio):
    frequency = yac._current_frequency(yac.project_root(), radio)
    if frequency is None:
        return None
    hz = float(frequency) * 1_000_000
    return 0 if hz < 100_000_000 else 1 if hz < 300_000_000 else 2


def read(yac, radio, spec, selected_band=0, *, distinguish_rejection=False):
    if spec['protocol'] == 'kx2_nr':
        from modules.elecraft_kx2 import noise_reduction_state
        return noise_reduction_state(yac._cat_exchange, radio)
    if spec['protocol'] == 'civ':
        command = bytes.fromhex(spec['read'])
        if 'receiver' in spec:
            receiver = spec['receiver']
            response = yac._civ_exchange(radio, 0x29, receiver, data=command)
            data = yac._civ_response_data(response, radio.civ_address, 0x29, receiver)
            data = data[len(command):] if data is not None and data.startswith(command) else None
        else:
            sub = command[1] if len(command) > 1 else None
            response = yac._civ_exchange(radio, command[0], sub)
            data = yac._civ_response_data(response, radio.civ_address, command[0], sub)
        if data is None:
            if distinguish_rejection:
                rejection = bytes((0xFE, 0xFE, 0xE0, radio.civ_address, 0xFA, 0xFD))
                if rejection in response:
                    return 'rejected'
            return None
        if spec.get('encoding') == 'bcd':
            if len(data) not in spec.get('read_widths', (2,)) or any(b >> 4 > 9 or b & 15 > 9 for b in data):
                return None
            value = int(data.hex())
            return value if 0 <= value <= 255 else None
        if len(data) != 1:
            return None
        value = data.hex().upper()
        return spec.get('read_aliases', {}).get(value, value)
    response = yac._cat_exchange(radio, _command(spec, 'read', selected_band))
    match = re.search(_command(spec, 'pattern', selected_band), response)
    if not match:
        return None
    value = match.group(1)
    if spec.get('binary_state'):
        return '01' if int(value) else '00'
    if 'minimum' in spec and not spec['minimum'] <= int(value) <= spec['maximum']:
        return None
    return value


def _write(yac, radio, spec, value, selected_band=0):
    if spec['protocol'] == 'kx2_nr':
        if yac._cat_exchange(radio, 'MN;').strip() != 'MN255;':
            return False
        yac._cat_exchange(radio, spec['set'])
        return True  # The caller verifies the new state from the NR icon.
    if spec['protocol'] == 'civ':
        command = bytes.fromhex(spec['set'])
        if 'receiver' in spec:
            command = bytes((0x29, spec['receiver'])) + command
        result = yac._civ_send(radio, command[0], command[1:] + bytes.fromhex(value))
        return bytes((254, 254, 224, radio.civ_address, 251, 253)) in result
    yac._cat_exchange(radio, _command(spec, 'set', selected_band).replace('{value}', value))
    return True  # CAT setters need not reply; the caller always reads back.


def _label(yac, root, language, token, **values):
    return yac._read_label(root, language, token, '').format(**values)


def _states(spec, selected_band):
    return spec.get('band_states', {}).get(str(selected_band), spec.get('states', {}))


def _tuner_state(yac, radio, spec, *, distinguish_rejection=False):
    value = (read(yac, radio, spec, distinguish_rejection=True)
             if distinguish_rejection else read(yac, radio, spec))
    if value in (None, 'rejected'):
        return value
    if spec.get('selection'):
        selection = read(yac, radio, spec['selection'])
        if selection not in spec['selection']['states']:
            return None
        if value not in spec['states']:
            return None
        if spec['states'][value] == 'l130':
            return 'tuning'
        if selection == spec.get('atas_selection'):
            return 'atas'
        if spec['states'][value] == 'l121':
            return 'off'
        return selection
    return spec.get('aliases', {}).get(value, value) if value in spec['states'] else None


def _select_tuner(yac, radio, spec, current, target):
    """Change selection with readback; recover the previous idle state on failure."""
    raw = read(yac, radio, spec)
    selection = read(yac, radio, spec['selection'])
    if raw not in spec['states'] or selection not in spec['selection']['states']:
        return False
    if spec['states'][raw] == 'l130':
        return False  # Never restore a tuning-start command.

    def write_checked(setting, value):
        return _write(yac, radio, setting, value) and read(yac, radio, setting) == value

    def restore():
        if read(yac, radio, spec['selection']) == selection and read(yac, radio, spec) == raw:
            return
        # Stop if selection cannot be restored: enabling another tuner is unsafe.
        if write_checked(spec['selection'], selection):
            write_checked(spec, raw)

    if spec.get('selection_first'):
        # DX10 ATAS can keep reporting enabled after a bypass request.
        # Change the tuner-routing menu first; do not require the old
        # device to confirm Off before allowing the operator to leave it.
        selected = (spec['off_selection'] if target == 'off' and current == 'atas'
                    else selection if target == 'off'
                    else spec['atas_selection'] if target == 'atas' else target)
        if selected != selection and not write_checked(spec['selection'], selected):
            restore()
            return False
        if target != 'atas':
            enabled = spec['off'] if target == 'off' else spec['enable'][selected]
            if not write_checked(spec, enabled):
                restore()
                return False
        if _tuner_state(yac, radio, spec) != target:
            restore()
            return False
        return True

    off = spec['off'].replace('{selection}', raw[:2])
    if raw != off and not write_checked(spec, off):
        restore()
        return False
    selected = (spec['off_selection'] if target == 'off' and current == 'atas'
                else selection if target == 'off'
                else spec.get('atas_selection') if target == 'atas' else target)
    if selected != selection and not write_checked(spec['selection'], selected):
        restore()
        return False
    enabled = (spec['off_from_atas'] if target == 'off' and current == 'atas'
               else off if target == 'off' else spec['enable'][selected])
    if enabled != off or selected != selection:
        if not write_checked(spec, enabled):
            restore()
            return False
    if _tuner_state(yac, radio, spec) != target:
        restore()
        return False
    return True


def describe(yac, root, radio, language, name, spec, *, verification=False):
    if name == 'tuner' and spec.get('kind') == 'ftx1':
        from modules import ftx_tuner
        return ftx_tuner.describe(yac, root, radio, language)
    if name == 'tuner' and spec.get('show_selection_and_state'):
        raw = read(yac, radio, spec)
        selected = read(yac, radio, spec['selection'])
        selection_label = spec['selection']['states'].get(selected)
        state_label = spec['states'].get(raw)
        if selection_label and state_label:
            return _label(yac, root, language, selection_label) + ', ' + _label(yac, root, language, state_label)
        return _label(yac, root, language, 'l128')
    selected_band = band(yac, radio) if spec.get('band_states') else 0
    value = (_tuner_state(yac, radio, spec, distinguish_rejection=verification and spec.get('omit_rejected_in_verify'))
             if name == 'tuner' else
             read(yac, radio, spec, selected_band) if selected_band is not None else None)
    if name == 'tuner' and value == 'rejected':
        return ''
    if name == 'power' and value is not None:
        if 'watts_at_zero' in spec:
            from modules.power_control import native_to_watts
            return _label(yac, root, language, 'l119', value=round(native_to_watts(spec, int(value))))
        if spec.get('encoding') == 'bcd':
            return _label(yac, root, language, 'l120', value=round(value * 100 / 255))
        return _label(yac, root, language, 'l119', value=int(value))
    states = _states(spec, selected_band)
    if name == 'tuner' and spec.get('selection'):
        states = dict(spec['selection']['states'], off='l121', atas='l124', tuning='l130')
    if value in states:
        return _state_label(yac, root, language, states, value)
    if name == 'attenuator':
        return yac._radio_error(root, radio, language)
    return _label(yac, root, language, {'preamp':'l126',
                                     'power':'l127', 'tuner':'l128'}[name])


def verify(yac, root, radio, language):
    from modules import lock_control
    features = catalog(root, radio, yac)
    responses = [describe(yac, root, radio, language, name, features[name], verification=True)
                 for name in ('attenuator', 'preamp', 'power', 'tuner') if name in features]
    responses = [response for response in responses if response]
    lock = lock_control.active_status(yac, root, radio, language)
    if lock:
        responses.append(lock)
    return ', '.join(responses) or _label(yac, root, language, 'l129')


def cycle(yac, root, radio, language, name, *, direction=1):
    spec = catalog(root, radio, yac).get(name)
    if spec is None:
        return _label(yac, root, language, 'l129')
    if name == 'tuner' and spec.get('kind') == 'ftx1':
        from modules import ftx_tuner
        return ftx_tuner.cycle(yac, root, radio, language, direction=direction)
    selected_band = band(yac, radio) if spec.get('band_states') else 0
    if selected_band is None:
        return describe(yac, root, radio, language, name, spec)
    current = _tuner_state(yac, radio, spec) if name == 'tuner' else read(yac, radio, spec, selected_band)
    choices = spec.get('cycle', list(_states(spec, selected_band)))
    if current not in choices:
        # Unknown or actively tuning: do not invent a starting state.
        return describe(yac, root, radio, language, name, spec)
    target = choices[(choices.index(current) + direction) % len(choices)]
    return _apply(yac, root, radio, language, name, spec, selected_band, current, target)


def _apply(yac, root, radio, language, name, spec, selected_band, current, target):
    if name == 'tuner' and spec.get('selection'):
        if not _select_tuner(yac, radio, spec, current, target):
            return yac._radio_error(root, radio, language)
    elif not _write(yac, radio, spec, target, selected_band):
        return yac._radio_error(root, radio, language)
    actual = _tuner_state(yac, radio, spec) if name == 'tuner' else read(yac, radio, spec, selected_band)
    if actual != target:
        return yac._radio_error(root, radio, language)
    return describe(yac, root, radio, language, name, spec)



def _state_label(yac, root, language, states, value):
    return _label(yac, root, language, states[value], value=value.lstrip('0') or '0')


def select(yac, root, radio, language, name, read_key, watch, help_id, *, forward_command=False):
    from modules import chat_int, setting_selector

    spec = catalog(root, radio, yac).get(name)
    if spec is None:
        chat_int.show_response(_label(yac, root, language, 'l129'))
        return
    if spec.get('toggle'):
        chat_int.show_response(cycle(yac, root, radio, language, name))
        return
    if name == 'tuner' and spec.get('kind') == 'ftx1':
        from modules import ftx_tuner
        return ftx_tuner.select(yac, root, radio, language, read_key, watch, help_id)
    selected_band = band(yac, radio) if spec.get('band_states') else 0
    if selected_band is None:
        chat_int.show_response(yac._radio_error(root, radio, language))
        return
    states = _states(spec, selected_band)
    if name == 'tuner' and spec.get('selection'):
        states = dict(spec['selection']['states'], off='l121', atas='l124', tuning='l130')
    choices = tuple(spec.get('cycle', states))

    def read_current():
        return _tuner_state(yac, radio, spec) if name == 'tuner' else read(yac, radio, spec, selected_band)

    current = read_current()
    if current not in choices:
        chat_int.show_response(describe(yac, root, radio, language, name, spec))
        return

    def apply(target):
        if (spec.get('band_states') and band(yac, radio) != selected_band) or read_current() != current:
            return yac._radio_error(root, radio, language)
        return _apply(yac, root, radio, language, name, spec, selected_band, current, target)

    return setting_selector.control(root, language, choices, current,
                                    lambda value: _state_label(yac, root, language, states, value),
                                    apply, read_key, watch, help_id, forward_command=forward_command,
                                    top_level=forward_command)
