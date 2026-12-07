"""Select the radio's upper-sideband audio mode for digital presets."""
import re


def select(yac, radio):
    if yac._civ_supported(radio):
        profile = yac._icom_profile(radio)
        command = profile['commands']['read'].get('selected_mode')
        if command:
            selector = command[1]
            if 'receiver_prefix' in profile:
                selector = yac._icom_active_vfo(radio)
                if selector is None:
                    return False
            return _civ_data_usb(yac, radio, command[0], selector)

    modes = {name: code for code, name in yac._available_modes(radio)}
    target = next((modes[name] for name in ('DATA-U', 'DATA', 'USB') if name in modes), None)
    if target is None:
        return False
    if yac._current_mode_code(radio) != target and not yac._set_mode(radio, target):
        return False
    if radio.protocol == 'CAT' and radio.model_id == '023':
        state = yac._cat_exchange(radio, 'DA;').strip()
        if not re.fullmatch(r'DA[01];', state):
            return False
        if state != 'DA1;':
            yac._cat_exchange(radio, 'DA1;')
            return yac._cat_exchange(radio, 'DA;').strip() == 'DA1;'
    return True


def _civ_data_usb(yac, radio, command, selector):
    def read():
        response = yac._civ_exchange(radio, command, selector)
        return yac._civ_response_data(response, radio.civ_address, command, selector)

    current = read()
    if not current or len(current) != 3 or current[1] not in (0, 1, 2, 3):
        return False
    if current[0] == 1 and current[1]:
        return True
    # Retain the selected filter when the radio reports a usable slot.
    filter_slot = current[2] if current[2] in (1, 2, 3) else 1
    target = bytes((1, current[1] or 1, filter_slot))
    reply = yac._civ_send(radio, command, bytes((selector,)) + target)
    ack = bytes((0xfe, 0xfe, 0xe0, radio.civ_address, 0xfb, 0xfd))
    return ack in reply and read() == target
