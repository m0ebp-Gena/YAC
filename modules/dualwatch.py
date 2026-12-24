"""Read and verify Dualwatch without changing receiver selection."""
from modules import setting_selector
from modules.signal_report import format_s_meter


def selected_band_details(yac, root, radio, language):
    """Report the IC-7110 control target without switching bands."""
    from modules import tone_status

    def label(token, fallback):
        return yac._read_label(root, language, token, fallback)

    active = yac._icom_active_vfo(radio)
    if active not in (0, 1):
        return yac._radio_error(root, radio, language)
    frequency = yac._current_frequency(root, radio)
    mode = yac._current_mode(radio)
    if not frequency or not mode:
        return yac._radio_error(root, radio, language)
    side = label('l514', 'Sub') if active else label('l513', 'Main')
    lines = [f'{side} {frequency} {yac._spoken_mode(mode, root, language)}']

    routing = _read(yac, radio, 'split')
    if routing == b'\x00':
        lines.append(label('l251', 'Simplex'))
    elif routing == b'\x01':
        lines.append(label('l250', 'Split On'))
    elif routing in (b'\x11', b'\x12'):
        lines.append(label('l254', 'Repeater On'))
    else:
        lines.append(yac._radio_error(root, radio, language))

    tone = tone_status.report(yac, root, radio, language, mode=mode, compact=True)
    if tone:
        lines.append(tone)
    watch_label = {b'\x00': ('l510', 'Dualwatch Off'), b'\x01': ('l511', 'Dualwatch On')}
    lines.append(label(*watch_label.get(_read(yac, radio, 'dualwatch'), ('l512', 'Dualwatch ?'))))
    return '\n'.join(lines)


def supported(yac, radio):
    return (yac._icom_supported(radio)
            and 'dualwatch' in yac._icom_profile(radio)['commands']['read'])


def _read(yac, radio, name):
    command = yac._icom_profile(radio)['commands']['read'][name]
    return yac._civ_response_data(yac._icom_read(radio, name), radio.civ_address, *command)


def control(yac, root, radio, language, read_key, watch):
    def label(token):
        return yac._read_label(root, language, token, '')

    def describe(value):
        return label({b'\x00': 'l510', b'\x01': 'l511'}.get(value, 'l512'))

    def apply(value):
        if _read(yac, radio, 'dualwatch') not in choices:
            return describe(None)
        reply = yac._icom_write(radio, 'dualwatch', value)
        ack = bytes((0xfe, 0xfe, 0xe0, radio.civ_address, 0xfb, 0xfd))
        if ack in reply and _read(yac, radio, 'dualwatch') == value:
            return describe(value)
        return yac._radio_error(root, radio, language)

    choices = (b'\x00', b'\x01')
    return setting_selector.control(root, language, choices, _read(yac, radio, 'dualwatch'),
                                    describe, apply, read_key, watch, 'h107',
                                    top_level=True, exit_commands=('b',))


def status(yac, root, radio, language):
    profile = yac._icom_profile(radio)
    if 'receiver_prefix' not in profile:
        return None  # This radio's relative VFO commands are not Main/Sub reads.
    dual = _read(yac, radio, 'dualwatch')
    if dual == b'\x00':
        return None
    if dual != b'\x01':
        return yac._read_label(root, language, 'l512', 'Dualwatch ?')

    active = yac._icom_active_vfo(radio)
    prefix = int(profile['receiver_prefix'], 16)
    names = [yac._read_label(root, language, token, fallback)
             for token, fallback in (('l513', 'Main'), ('l514', 'Sub'))]
    unknown = yac._read_label(root, language, 'l409', 'Unknown')
    selected = yac._read_label(root, language, 'l515', 'Control {side}')
    lines = [selected.format(side=names[active] if active in (0, 1) else unknown)]
    for side, command_name in enumerate(('selected', 'unselected')):
        # The IC-7610's 25/26 operands are fixed Main/Sub, independent of control selection.
        frequency = yac._civ_bcd_frequency(_read(yac, radio, f'{command_name}_frequency'))
        mode = _read(yac, radio, f'{command_name}_mode')
        reply = yac._civ_exchange(radio, prefix, side, data=b'\x15\x02')
        meter = yac._civ_response_data(reply, radio.civ_address, prefix, side)
        raw = yac._civ_bcd_value(meter[2:]) if meter and meter[:2] == b'\x15\x02' else None
        signal = format_s_meter(int(raw), radio.model_id) if raw is not None else 'S ?'
        mode_name = profile['modes'].get(mode[0]) if mode else None
        spoken = yac._spoken_mode(mode_name, root, language) if mode_name else '?'
        lines.append(f'{names[side]} {signal} {frequency or "?"} {spoken}')
    return '\n'.join(lines)
