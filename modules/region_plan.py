"""Regional frequency envelopes for YAC-initiated RF, not receive tuning limits.

National permissions and the radio's firmware remain independent restrictions.
Plan files are deliberately separate from model definitions and UI resources.
"""
import json
import re


BAND_60M = (5_250_000, 5_450_000)


def on_60m(hz):
    """YAC's 60 m tuning envelope, not a national licence allocation."""
    return BAND_60M[0] <= hz < BAND_60M[1]


def selected(settings):
    value = settings.get('region', '1')
    if value not in {'1', '2', '3'}:
        raise ValueError('Invalid region')
    return int(value)


def load(root, region):
    if region not in (1, 2, 3):
        raise ValueError('Invalid region')
    data = json.loads((root / 'rad_cmds' / 'regions' / f'{region}.json').read_text(encoding='utf-8'))
    if data['region'] != region or not data['sources']:
        raise ValueError('Invalid regional plan')
    previous = 0
    for low, high in data['transmit_ranges_hz']:
        if type(low) is not int or type(high) is not int or not previous <= low < high:
            raise ValueError('Invalid regional ranges')
        previous = high
    return data


def contains(root, region, hz):
    # Upper edges are excluded: a carrier on the boundary has no band margin.
    return any(low <= hz < high for low, high in load(root, region)['transmit_ranges_hz'])


def transmit_frequency(yac, root, radio):
    """Read TX VFO frequency. Refuse contexts whose effective RF is uncertain.

    No setters, VFO swaps or cached receive frequencies are used here.
    """
    from modules import split_control
    if radio.protocol == 'CI-V' or radio.manufacturer_key == 'yaesu':
        rig = split_control.Radio(yac, root, radio).prepare()
        rig.fm = False  # Check both VFOs even when receive happens to be FM.
        rig.check_context()  # Reject memory/satellite contexts and active offsets.
        if rig.yaesu:
            side = rig.read('txside')
            if side not in {'0', '1'}:
                return None
            if rig.shift_blocks_transmission(int(side)):
                return None
            return rig.frequency('rx' if int(side) == rig.side else 'tx')
        # CI-V split readback also encodes FM repeater shift. Do not treat
        # a shifted frequency as the displayed base frequency.
        if rig.state not in {b'\x00', b'\x01'}:
            return None
        return rig.frequency('tx' if rig.on else 'rx')
    if radio.manufacturer_key == 'kenwood':
        if radio.model_id == '019':
            from modules import kenwood_split

            status = kenwood_split.status(yac, radio)
            rig = kenwood_split.Split(yac, radio)
            receive, transmit = rig.routing()
            if (any(status[index] != '0' for index in (3, 4, 6, 8))
                    or status[7] != str(int(receive != transmit))):
                return None
            return rig.frequency(transmit)
        if radio.model_id not in {'023', '020'}:
            return None
        if radio.model_id == '020':
            from modules import ts480_control
            if ts480_control.variant(yac, radio) is None:
                return None
        tx = re.fullmatch(r'FT([01]);', yac._cat_exchange(radio, 'FT;').strip())
        rx = re.fullmatch(r'FR([01]);', yac._cat_exchange(radio, 'FR;').strip())
        info = re.fullmatch(r'IF([^;]{35});', yac._cat_exchange(radio, 'IF;').strip())
        if not tx or not rx or not info:
            return None
        body = info[1]
        # IF: XIT, TX, scan and split flags; malformed/active states block RF.
        if body[22] != '0' or body[26] != '0' or body[29] != '0':
            return None
        prefix = 'FA' if tx[1] == '0' else 'FB'
        match = re.fullmatch(prefix + r'(\d{11});', yac._cat_exchange(radio, prefix + ';').strip())
        return int(match[1]) if match else None
    return None


def transmission_block(yac, root, radio, *, equipment_ranges=None):
    """Fail closed before a native tuning/carrier start; stopping stays possible."""
    from modules import split_control
    try:
        region = selected(yac._read_settings(root / 'yac.ini'))
        hz = transmit_frequency(yac, root, radio)
        if hz is None:
            return 'unverified'
        if equipment_ranges is not None and not any(low <= hz < high for low, high in equipment_ranges):
            return 'frequency'
        return None if contains(root, region, hz) else 'frequency'
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
            IndexError, ArithmeticError, split_control.Unavailable,
            split_control.CommandFileError):
        return 'unverified'


def permits_transmission(yac, root, radio, *, equipment_ranges=None):
    return transmission_block(yac, root, radio, equipment_ranges=equipment_ranges) is None
