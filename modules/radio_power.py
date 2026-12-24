"""Optional power-off after confirmed quit."""

import logging
import re

from modules import chat_int, find_rad, setting_selector


LOG = logging.getLogger('yac')
OPTIONS = ('off', 'stop')
LABELS = (('l453', 'Off'), ('l451', 'Stop only'))
YAESU_USB_POWER = frozenset({'0761', '0800'})
CAT_POWER_OFF = {
    '0761': b'PS0;', '0800': b'PS0;', '0840': b'PS0;',  # Yaesu
    # TS-2000 uses PS0 to stop and PS1 to start, despite the reversed
    # parameter descriptions in the English instruction manual.
    '019': b'PS0;', '020': b'PS0;', '021': b'PS9;',
    '023': b'PS9;', '024': b'PS0;',
    'kx2': b'PS0;',
}
CIV_POWER = frozenset({
    'ic-705', 'ic-7100', 'ic-7110', 'ic-7300', 'ic-7300mk2', 'ic-7600', 'ic-7610', 'ic-9700',
})
def setting(settings):
    value = settings.get('radio_power', 'off').casefold()
    # Preserve the quit preference from legacy Start and stop settings.
    return 'stop' if value in {'stop', 'both'} else 'off'


def control(app, root, language, read_key, watch=None):
    ini = root / 'yac.ini'

    def describe(value):
        return chat_int.label(root, language, *LABELS[OPTIONS.index(value)])

    def apply(target):
        app._set_yac_value(ini, 'radio_power', target)
        return describe(target)

    setting_selector.control(root, language, OPTIONS, setting(app._read_settings(ini)),
                             describe, apply, read_key, watch, 'h079')


def _civ_power_off_packet(address):
    return bytes((0xFE, 0xFE, address, find_rad.CONTROLLER_ADDRESS, 0x18, 0x00, 0xFD))


def power_off(radio):
    if radio.is_dummy:
        return
    model_id = radio.model_id.casefold()
    if model_id in YAESU_USB_POWER and not radio.usb_identity.upper().startswith('10C4:EA70:'):
        return
    packet = CAT_POWER_OFF.get(model_id) if radio.protocol == 'CAT' else None
    if radio.protocol == 'CAT' and model_id == '020' and radio.model_name.startswith('QRP Labs'):
        version = re.fullmatch(r'(\d+)_(\d+)_(\d+)QMX(\+?)', getattr(radio, 'qmx_firmware', ''))
        if not version or tuple(map(int, version.groups()[:3])) < (1, 4, 0 if version[4] else 1):
            return
    if radio.protocol == 'CI-V' and model_id in CIV_POWER and radio.civ_address is not None:
        packet = _civ_power_off_packet(radio.civ_address)
    if packet is not None:
        LOG.info('Power-off requested model=%s port=%s', radio.model_name, radio.port)
        radio.serial.write(packet)
        radio.serial.flush()
