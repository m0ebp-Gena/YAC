"""TS-2000 main-receiver CAT context and documented tuning limits."""
from functools import lru_cache
import json
import re

from modules import kenwood_split


# Includes the documented receive ranges for the wider K-type Sub receiver.
# Narrower variants can reject frequencies, so all writes require readback.
SUB_FREQUENCY_RANGES = ((118_000_000, 174_000_000), (220_000_000, 512_000_000))
SUB_MODES = frozenset({'4', '5'})  # FM and AM


@lru_cache(maxsize=2)
def frequency_ranges(root):
    path = root / 'rad_cmds/kenwood/CAT/models/019/profile.json'
    return tuple(tuple(bounds) for bounds in json.loads(path.read_text(encoding='utf-8'))['frequency_ranges_hz'])


def vfo(exchange, radio):
    """Identify the main receiver's selected VFO without changing CTRL."""
    if not re.search(r'DC[01]0;', exchange(radio, 'DC;')):
        return None
    result = re.search(r'FR([01]);', exchange(radio, 'FR;'))
    return result[1] if result else None


class Receiver:
    def __init__(self, yac, radio):
        self.yac, self.radio = yac, radio

    def exchange(self, command):
        return self.yac._cat_exchange(self.radio, command).strip()

    def read(self, key, pattern):
        match = re.fullmatch(key + '(' + pattern + ');', self.exchange(key + ';'))
        if not match:
            raise kenwood_split.Unavailable(key)
        return match[1]

    def write(self, key, value, pattern):
        self.exchange(f'{key}{value};')
        if self.read(key, pattern) != value:
            raise kenwood_split.Unavailable(key)

    def routing(self):
        return self.read('DC', '[01]{2}')

    def selection(self, routing):
        return 'sub' if routing[1] == '1' else {'0': 'a', '1': 'b'}.get(self.read('FR', '[0-3]'))

    def receiving(self, routing):
        self.read('SA', r'0\d[01]{5}[^;]*')
        # IF follows CTRL. OI reports the other receiver when TX and CTRL differ.
        control_info = self.read('IF', r'\d{11}[^;]{24}')
        tx_info = control_info if routing[0] == routing[1] else self.read('OI', r'\d{11}[^;]{24}')
        if tx_info[26] != '0' or control_info[29] != '0' or self.routing() != routing:
            raise kenwood_split.Unavailable('TX or scan active')

    def select(self, routing, current, target):
        if self.routing() != routing or self.selection(routing) != current:
            raise kenwood_split.Unavailable('Receiver changed')
        self.receiving(routing)
        wanted = routing[0] + ('1' if target == 'sub' else '0')
        changed = []

        def change(key, before, value, pattern):
            if before != value:
                changed.append((key, before, pattern))
                self.write(key, value, pattern)

        try:
            if target == 'sub':
                change('SB', self.read('SB', '[01]'), '1', '[01]')
            change('DC', routing, wanted, '[01]{2}')
            if target != 'sub':
                receive = self.read('FR', '[0-3]')
                side = '0' if target == 'a' else '1'
                if receive != side:
                    if wanted[0] == '0':
                        transmit = self.read('FT', '[0-3]')
                        if transmit != receive or receive not in '01':
                            raise kenwood_split.Unavailable('Main is split or in memory mode')
                        change('FT', transmit, side, '[0-3]')
                    change('FR', receive, side, '[0-3]')
            if self.routing() != wanted or self.selection(wanted) != target:
                raise kenwood_split.Unavailable('Receiver did not change')
        except (kenwood_split.Unavailable, OSError, RuntimeError):
            for key, before, pattern in reversed(changed):
                try:
                    if key in {'FR', 'FT'} and self.routing() != wanted:
                        raise kenwood_split.Unavailable('Receiver changed during restoration')
                    self.write(key, before, pattern)
                except (kenwood_split.Unavailable, OSError, RuntimeError):
                    self.yac.DEBUG_LOG.exception('TS-2000 could not restore %s', key)
            raise

    def frequency_target(self):
        routing = self.routing()
        vfo = self.read('FR', '[0-3]')
        if vfo not in '01':
            raise kenwood_split.Unavailable('Receiver is not in VFO mode')
        if routing[1] == '1' and self.read('SB', '[01]') != '1':
            raise kenwood_split.Unavailable('Sub is off')
        prefix = 'FC' if routing[1] == '1' else 'FA' if vfo == '0' else 'FB'
        return routing, prefix

    def frequency(self, prefix):
        return self.read(prefix, r'\d{11}')

    def set_frequency(self, target, hz):
        if self.frequency_target() != target:
            raise kenwood_split.Unavailable('Receiver changed')
        routing, prefix = target
        self.receiving(routing)
        previous = self.frequency(prefix)
        try:
            self.exchange(f'{prefix}{hz:011d};')
            actual = self.frequency(prefix)
            if abs(int(actual) - hz) <= 10:
                return actual
        except (kenwood_split.Unavailable, OSError, RuntimeError):
            self.yac.DEBUG_LOG.exception('TS-2000 frequency write failed')
        self.write(prefix, previous, r'\d{11}')
        return None


def change_band(yac, radio, direction):
    """Step in the radio's native band order from regular Main VFO receive."""
    try:
        state = kenwood_split.status(yac, radio)
    except kenwood_split.Unavailable:
        return False
    if state[4] != '0' or state[6] != '0' or vfo(yac._cat_exchange, radio) is None:
        return False
    reply = yac._cat_exchange(radio, 'BU;' if direction > 0 else 'BD;').strip()
    return not any(error in reply for error in ('?;', 'E;', 'O;'))


def tone_value(yac, radio, command, digits):
    reply = yac._cat_exchange(radio, command + ';').strip()
    match = re.fullmatch(command + rf'([0-9]{{{digits}}});', reply)
    return match[1] if match else None


def tone_state(yac, radio):
    values = {key: tone_value(yac, radio, key, 1) for key in ('TO', 'CT', 'DQ')}
    return values if all(value in {'0', '1'} for value in values.values()) else None


def set_tone(yac, radio, register, enabled, number):
    def ready():
        state = kenwood_split.status(yac, radio)
        return state[4] == '0' and state[5] == '4' and state[6] == '0'

    def write(key, value):
        if not ready():
            return False
        yac._cat_exchange(radio, f'{key}{value};')
        return tone_value(yac, radio, key, len(value)) == value

    try:
        if not ready():
            return False
        before = tone_state(yac, radio)
        old_number = tone_value(yac, radio, register, len(number))
    except kenwood_split.Unavailable:
        return False
    if before is None or old_number is None:
        return False
    wanted = dict.fromkeys(before, '0')
    wanted[enabled] = '1'
    try:
        for key, value in before.items():
            if key != enabled and value == '1' and not write(key, '0'):
                raise kenwood_split.Unavailable
        if (old_number != number and not write(register, number)
                or before[enabled] != '1' and not write(enabled, '1')):
            raise kenwood_split.Unavailable
        if tone_state(yac, radio) == wanted and tone_value(yac, radio, register, len(number)) == number:
            return True
    except (kenwood_split.Unavailable, OSError, RuntimeError):
        pass
    try:
        write(enabled, '0')
        write(register, old_number)
        for key, value in before.items():
            write(key, value)
    except (kenwood_split.Unavailable, OSError, RuntimeError):
        pass
    return False
