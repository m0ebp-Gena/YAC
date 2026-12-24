"""Cycle only documented AGC choices; preserve custom time constants."""
from modules import verify_settings as settings, ts480_control


def profile(yac, radio):
    model_id = radio.model_id.casefold()
    if radio.protocol == 'CI-V' and model_id == 'g90':
        return {'protocol': 'civ', 'read': '16 12', 'set': '16 12',
                'choices': ['01', '02', '03', '00'],
                'labels': {'01': 'l221', '02': 'l223', '03': 'l517', '00': 'l225'},
                'family': 'xiegu'}
    if radio.protocol == 'CI-V' and yac._icom_supported(radio):
        return {'protocol': 'civ', 'read': '16 12', 'set': '16 12',
                'choices': ['01', '02', '03'], 'labels': {'01': 'l221', '02': 'l222', '03': 'l223'},
                'family': 'icom'}
    if radio.protocol == 'CAT' and radio.manufacturer_key == 'elecraft' and model_id == 'kx2':
        return {'protocol': 'cat', 'read': 'GT;', 'set': 'GT{value};',
                'pattern': r'GT(00[24]);', 'choices': ['002', '004'],
                'labels': {'002': 'l221', '004': 'l223'}, 'family': 'elecraft'}
    if radio.protocol == 'CAT' and radio.manufacturer_key == 'yaesu' and radio.model_id in {'0761', '0800', '0840'}:
        side = yac._yaesu_vfo_side if radio.model_id == '0840' else 0
        return {'protocol': 'cat', 'read': f'GT{side};', 'set': f'GT{side}' + '{value};',
                'pattern': rf'GT{side}([0-6]);', 'choices': ['1', '2', '3', '4', '0'],
                'labels': {'0': 'l225', '1': 'l221', '2': 'l222', '3': 'l223',
                           '4': 'l226', '5': 'l227', '6': 'l228'}, 'family': 'yaesu', 'side': side}
    if radio.protocol == 'CAT' and radio.manufacturer_key == 'kenwood':
        if radio.model_id == '019':
            choices = [f'{level:03d}' for level in range(21)]
            labels = {value: 'l522' for value in choices[1:]}
            labels['000'] = 'l225'
            return {'protocol': 'cat', 'read': 'GT;', 'set': 'GT{value};',
                    'pattern': r'GT(0(?:[01][0-9]|20));', 'choices': choices,
                    'labels': labels, 'family': 'kenwood', 'main_only': True}
        if radio.model_id == '023':
            return {'protocol': 'cat', 'read': 'GC;', 'set': 'GC{value};', 'pattern': r'GC([012]);',
                    'choices': ['2', '1', '0'], 'labels': {'0': 'l225', '1': 'l223', '2': 'l221'}, 'family': 'kenwood'}
        if radio.model_id == '020' and ts480_control.variant(yac, radio) is not None:
            return {'protocol': 'cat', 'read': 'GT;', 'set': 'GT{value};', 'pattern': r'GT(00[012]);',
                    'choices': ['001', '002', '000'], 'labels': {'000': 'l225', '001': 'l221', '002': 'l223'}, 'family': 'kenwood'}
    return None


def _describe(yac, root, radio, language, spec, value):
    token = spec['labels'][value]
    result = settings._label(yac, root, language, token, value=int(value) if token == 'l522' else value)
    if spec['family'] == 'yaesu' and radio.model_id == '0840':
        result = ('Main' if spec['side'] == 0 else 'Sub') + ' ' + result
    return result


def cycle(yac, root, radio, language, *, advance=True, read_key=None, watch=None):
    def label(token):
        return settings._label(yac, root, language, token)
    spec = profile(yac, radio)
    if spec is None or not settings.available_on_receiver(yac, radio, spec):
        return label('l129')
    mode = yac._current_mode(radio)
    if mode is None:
        return yac._radio_error(root, radio, language)
    if spec['family'] == 'icom' and (mode.startswith('FM') or mode in {'WFM', 'DV', 'DD'}):
        return label('l230')
    if spec['family'] == 'kenwood' and mode.startswith('FM'):
        return label('l129')
    current = settings.read(yac, radio, spec)
    if current not in spec['labels']:
        return yac._radio_error(root, radio, language)
    if not advance:
        return _describe(yac, root, radio, language, spec, current)
    # Yaesu Auto is returned as Auto-Fast/Mid/Slow, not writable value 4.
    selected = '4' if spec['family'] == 'yaesu' and current in {'4', '5', '6'} else current
    def describe(value):
        return _describe(yac, root, radio, language, spec, current if value == selected else value)

    if read_key is None:
        choices = spec['choices']
        return _apply(yac, root, radio, language, spec, mode,
                      choices[(choices.index(selected) + 1) % len(choices)])
    from modules import setting_selector

    def apply(target):
        if not settings.available_on_receiver(yac, radio, spec):
            return label('l129')
        if settings.read(yac, radio, spec) != current:
            return yac._radio_error(root, radio, language)
        return _apply(yac, root, radio, language, spec, mode, target)

    return setting_selector.control(root, language, spec['choices'], selected,
                                    describe, apply, read_key, watch, 'h091')


def _apply(yac, root, radio, language, spec, mode, target):
    def label(token):
        return settings._label(yac, root, language, token)

    if not settings.available_on_receiver(yac, radio, spec):
        return label('l129')
    actual_mode = yac._current_mode(radio)
    if actual_mode != mode:
        return yac._radio_error(root, radio, language) if actual_mode is None else label('l001')
    if not settings._write(yac, radio, spec, target):
        return yac._radio_error(root, radio, language)
    actual = settings.read(yac, radio, spec)
    verified = actual in {'4', '5', '6'} if target == '4' and spec['family'] == 'yaesu' else actual == target
    if not verified:
        return yac._radio_error(root, radio, language)
    return _describe(yac, root, radio, language, spec, actual)
