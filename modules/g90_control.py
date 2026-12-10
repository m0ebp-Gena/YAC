"""Read G90 settings whose CI-V replies can be identified without guessing units."""
import logging

from modules import chat_int

LOG = logging.getLogger('yac')


def is_g90(radio):
    return radio.protocol == 'CI-V' and radio.model_id.casefold() == 'g90'


def _read(yac, radio, command, subcommand=None):
    reply = yac._civ_exchange(radio, command, subcommand)
    return yac._civ_response_data(reply, radio.civ_address, command, subcommand)


def report_cw(yac, root, radio, language, key):
    subcommand, label = {'k': (0x0C, 'l528'), 'p': (0x09, 'l529'),
                         'd': (0x0F, 'l530')}[key]
    try:
        raw = _read(yac, radio, 0x14, subcommand)
        LOG.debug('G90 CW readback subcommand=%02x reply=%s', subcommand, raw)
        digits = raw.hex() if raw else ''
        if len(digits) not in (2, 4) or not digits.isdecimal() or int(digits) > 255:
            raise ValueError('Invalid G90 CW setting encoding')
        status = yac._read_label(root, language, label, '').format(value=int(digits))
    except (OSError, RuntimeError, ValueError):
        status = yac._radio_error(root, radio, language)
    chat_int.show_response(status)


def report_split(yac, root, radio, language):
    try:
        state = _read(yac, radio, 0x0F)
    except (OSError, RuntimeError, ValueError):
        state = None
    label = {b'\x00': 'l251', b'\x01': 'l250'}.get(state, 'l129')
    return yac._read_label(root, language, label, '')
