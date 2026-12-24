"""Receive/transmit offset selection; clearing is always explicit."""
from modules import chat_int, help_int, kenwood_split, qmx_control, ts480_control


def _turn_offset_off(yac, radio, error):
    receive = error.kind == 'rit'
    index = 1 if receive else 2
    if radio.protocol == 'CI-V':
        enabled = yac._icom_clarifier_enabled(radio, index)
        if enabled is True:
            yac._set_icom_clarifier_enabled(radio, index, False)
            enabled = yac._icom_clarifier_enabled(radio, index)
        return enabled is False
    if radio.manufacturer_key == 'yaesu':
        state = yac._yaesu_offset_state(radio, side=error.side)
        if state is None:
            return False
        target = (state[0], False if receive else state[1], state[2] if receive else False)
        if state != target:
            yac._set_yaesu_clarifier_state(radio, *target[1:], side=error.side)
        return yac._yaesu_offset_state(radio, side=error.side) == target
    state = _kenwood_state(yac, radio)
    if state[index]:
        yac._cat_exchange(radio, 'RT0;' if receive else 'XT0;')
    target = (state[0], False if receive else state[1], state[2] if receive else False)
    return _kenwood_state(yac, radio) == target


def offer_offset_off(yac, root, radio, language, error, read_key, tx_state):
    label = lambda token, fallback: yac._read_label(root, language, token, fallback)
    receive = error.kind == 'rit'
    chat_int.show_response(label('l532' if receive else 'l533', 'RIT On' if receive else 'XIT On'))
    chat_int.show_response(label('l534', 'Turn Off Y/N?'))
    while True:
        try:
            key = read_key().casefold()
        except (EOFError, KeyboardInterrupt):
            return
        if key in {'n', 'b', ''}:
            return
        if key == 'y':
            try:
                verified = tx_state() is False and _turn_offset_off(yac, radio, error)
            except (OSError, RuntimeError, ValueError):
                verified = False
            if not verified:
                chat_int.show_response(yac._radio_error(root, radio, language))
            return
        chat_int.show_invalid(root, language)


def qmx_adjust(yac, root, radio, language, selection, direction):
    label = lambda token: yac._read_label(root, language, token, '')
    if selection == 1:
        return label('l129')
    amount = qmx_control.adjust_rit(yac._cat_exchange, radio, selection, direction)
    if amount is None:
        return yac._radio_error(root, radio, language)
    if selection == 2:
        return label('l078')
    return f'{yac._offset_label(root, language, 0)} {amount:+d} {label("l081")}'


def _kenwood_state(yac, radio):
    state = kenwood_split.status(yac, radio)
    if state[4] != '0' or state[6] != '0':
        raise kenwood_split.Unavailable
    return int(state[1]), state[2] == '1', state[3] == '1'


def kenwood_adjust(yac, root, radio, language, selection, direction):
    label = lambda token: yac._read_label(root, language, token, '')
    send = lambda command: yac._cat_exchange(radio, command)
    try:
        offset, receive, transmit = _kenwood_state(yac, radio)
        if selection == 2:
            if offset:
                if not (receive or transmit):
                    send('RT1;')
                    if not _kenwood_state(yac, radio)[1]:
                        raise kenwood_split.Unavailable
                send('RC;')
            send('RT0;')
            send('XT0;')
            if _kenwood_state(yac, radio) != (0, False, False):
                raise kenwood_split.Unavailable
            return label('l078')
        target = offset + direction * 10
        limit = 99999 if radio.model_id == '019' else 9990
        if -limit <= target <= limit:
            command = ('RT', 'XT')[selection]
            enabled = (receive, transmit)[selection]
            if not enabled:
                send(command + '1;')
            try:
                if _kenwood_state(yac, radio)[selection + 1] is not True:
                    raise kenwood_split.Unavailable
                send('RU00010;' if direction > 0 else 'RD00010;')
                if _kenwood_state(yac, radio)[0] != target:
                    raise kenwood_split.Unavailable
            except (kenwood_split.Unavailable, OSError, RuntimeError):
                if not enabled:
                    send(command + '0;')
                raise
            offset = target
        prefix = yac._offset_label(root, language, selection)
        sign = label('l079' if offset > 0 else 'l080') + ' ' if offset else ''
        return f'{prefix} {sign}{abs(offset)} {label("l081")}'
    except (kenwood_split.Unavailable, OSError, RuntimeError):
        return yac._radio_error(root, radio, language)


def verify(yac, root, radio, language):
    if getattr(radio, 'qmx_firmware', None):
        qmx_state = qmx_control.rit_state(yac._cat_exchange, radio)
        state = (*qmx_state, False) if qmx_state is not None else None
    elif radio.protocol == 'CAT' and radio.model_id == '020':
        state = ts480_control.offset_state(yac, radio) if ts480_control.variant(yac, radio) is not None else None
    elif radio.protocol == 'CAT' and radio.model_id in {'019', '023'}:
        try:
            state = _kenwood_state(yac, radio)
        except (kenwood_split.Unavailable, OSError, RuntimeError):
            state = None
    elif yac._icom_supported(radio):
        state = (yac._icom_offset_hz(radio), yac._icom_clarifier_enabled(radio, 1),
                 yac._icom_clarifier_enabled(radio, 2))
    elif yac._yaesu_clarifier(radio):
        state = yac._yaesu_offset_state(radio)
    else:
        return yac._read_label(root, language, 'l129', '')
    if state is None or any(value is None for value in state):
        return yac._radio_error(root, radio, language)
    def value(selection):
        amount = state[0] if state[selection + 1] else 0
        sign = yac._read_label(root, language, 'l079' if amount > 0 else 'l080', '') + ' ' if amount else ''
        return f'{yac._offset_label(root, language, selection)} {sign}{abs(amount)}'
    return value(0) + ', ' + value(1)


def control(yac, root, radio, language, call, read_key, watch):
    selection = 0
    chat_int.show_response(yac._offset_label(root, language, selection))
    while True:
        try:
            key = read_key().casefold()
        except (RuntimeError, OSError, EOFError, KeyboardInterrupt):
            return None
        if watch.lost:
            return key or 'w'
        if not key:
            continue
        if key in {'\r', '\n'}:
            chat_int.show_back(root, language)
            return None
        if key == 'o':
            selection = 1 - selection
            chat_int.show_response(yac._offset_label(root, language, selection))
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h040'))
        elif key == 'v':
            chat_int.show_response(verify(yac, root, radio, language))
        elif key in {'c', '.', ',', 'up', 'down'}:
            chat_int.show_request(call, key)
            response = yac._offset_action(root, radio, language, 2 if key == 'c' else selection,
                                          -1 if key in {',', 'down'} else 1)
            if key == 'c':
                chat_int.show_response(response)
            else:
                chat_int.show_adjustment(root, language, response)
        else:
            chat_int.show_response(chat_int.label(root, language, 'l356', 'Invalid'))
