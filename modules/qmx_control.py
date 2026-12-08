"""Band, RIT and split operations for positively identified QMX radios."""
import re


# Match the normal HF band-start frequencies used by YAC's other profiles.
BAND_STARTS_HZ = (
    1_900_000, 3_750_000, 5_357_000, 7_150_000, 10_125_000,
    14_175_000, 18_118_000, 21_225_000, 24_940_000, 28_850_000,
)


def band_limits(exchange, radio):
    def menu(field, index):
        answer = exchange(radio, f'MMBand config.|Frequency {field}.[{index}];').strip()
        match = re.fullmatch(r'MM(\d+);', answer)
        return int(match[1]) if match else None

    bands = []
    for index in range(16):
        low = menu('min', index)
        if not low:
            continue
        high = menu('max', index)
        if high is None or low >= high:
            return []
        bands.append((index, low, high))
    return bands


def change_band(exchange, radio, direction):
    if exchange(radio, 'TQ;').strip() != 'TQ0;':
        return False
    vfo = re.fullmatch(r'FR([01]);', exchange(radio, 'FR;').strip())
    if vfo is None:
        return False
    command = 'FB' if vfo[1] == '1' else 'FA'

    def frequency():
        reply = re.fullmatch(command + r'(\d{11});', exchange(radio, command + ';').strip())
        return int(reply[1]) if reply else None

    initial = frequency()
    if initial is None:
        return False
    bands = band_limits(exchange, radio)
    current = next((i for i, (_, low, high) in enumerate(bands) if low <= initial <= high), None)
    if current is None:
        return False
    target = max(0, min(len(bands) - 1, current + direction))
    if current == target:
        return True
    if (exchange(radio, 'TQ;').strip() != 'TQ0;'
            or exchange(radio, 'FR;').strip() != vfo[0] or frequency() != initial):
        return False
    # Key the memory by VFO and the current definition of the band slot.
    # Changing a custom band's limits cannot recall a stale frequency.
    remembered = getattr(radio, '_yac_qmx_band_frequencies', None)
    if remembered is None:
        remembered = radio._yac_qmx_band_frequencies = {}
    remembered[(command, bands[current])] = initial
    _, low, high = bands[target]
    target_hz = remembered.get((command, bands[target]))
    if target_hz is None:
        target_hz = next((hz for hz in BAND_STARTS_HZ if low <= hz <= high), (low + high) // 2)
    exchange(radio, f'{command}{target_hz:011d};')
    return frequency() == target_hz


def rit_state(exchange, radio):
    reply = exchange(radio, 'IF;').strip()
    state = re.fullmatch(r'IF\d{11} {5}([+-]\d{4})([01])0000([01]).[01]0[01]000 ;', reply)
    if state is None or state[3] != '0':
        return None
    return int(state[1]), state[2] == '1'


def adjust_rit(exchange, radio, selection, direction):
    current = rit_state(exchange, radio)
    if current is None:
        return None
    if selection == 2:
        if current != (0, False):
            exchange(radio, 'RC;')
            if rit_state(exchange, radio) == (0, True):
                exchange(radio, 'RT0;')
        return 0 if rit_state(exchange, radio) == (0, False) else None
    offset, enabled = current
    target = max(-9999, min(9999, (offset if enabled else 0) + direction * 10))
    if target == offset and enabled:
        return target
    mode = exchange(radio, 'MMSystem config|CAT RU and RD;').strip().casefold()
    if mode == 'mmrelative;':
        amount = target - offset
    elif mode == 'mmabsolute;':
        amount = target
    else:
        return None
    exchange(radio, f'{"RU" if amount >= 0 else "RD"}{abs(amount):03d};')
    after = rit_state(exchange, radio)
    if after is None or after[0] != target:
        return None
    if not after[1]:
        exchange(radio, 'RT1;')
    return target if rit_state(exchange, radio) == (target, True) else None

class SplitError(RuntimeError):
    """The radio's split state could not be verified."""


class Split:
    fm = False

    def __init__(self, yac, radio):
        self.exchange, self.radio = yac._cat_exchange, radio

    def cat(self, command):
        return self.exchange(self.radio, command).strip()

    def routing(self):
        state = self.cat('SP;'), self.cat('FR;'), self.cat('FT;')
        routes = {
            ('SP0;', 'FR0;', 'FT0;'): '0',
            ('SP0;', 'FR1;', 'FT1;'): '1',
            ('SP1;', 'FR0;', 'FT1;'): '2',
        }
        if state not in routes:
            raise SplitError
        return routes[state]

    def frequency(self, side):
        key = 'FA' if side == '0' else 'FB'
        reply = re.fullmatch(key + r'(\d{11});', self.cat(key + ';'))
        if reply is None or not int(reply[1]):
            raise SplitError
        return int(reply[1])

    def prepare(self, *, reporting=False):
        self.route = self.routing()
        self.on = self.route == '2'
        self.side = '0' if self.on else self.route
        self.rx = self.frequency(self.side)
        return self

    def check_context(self):
        if self.cat('TQ;') != 'TQ0;':
            raise SplitError

    def write_frequency(self, side, hz):
        self.check_context()
        key = 'FA' if side == '0' else 'FB'
        self.cat(f'{key}{hz:011d};')
        if self.frequency(side) != hz:
            raise SplitError

    def write_route(self, route):
        self.check_context()
        self.cat('SP1;' if route == '2' else f'FR{route};')
        if self.routing() != route:
            raise SplitError

    def off(self):
        self.check_context()
        # QMX suspends RIT during split. Confirm it will not alter the
        # receive frequency when reporting the return to simplex.
        offset = rit_state(self.exchange, self.radio)
        if offset is None or (offset[1] and offset[0]):
            raise SplitError
        if self.routing() != '2' or self.frequency('0') != self.rx:
            raise SplitError
        self.write_route('0')
        return self.frequency('0') == self.rx

    def enable(self, tx):
        bands = band_limits(self.exchange, self.radio)
        if not bands:
            raise SplitError
        if tx == self.rx or not any(low <= self.rx <= high and low <= tx <= high for _, low, high in bands):
            raise ValueError
        self.check_context()
        offset = rit_state(self.exchange, self.radio)
        if offset is None or (offset[1] and offset[0]):
            raise SplitError
        if self.routing() != self.route or self.on or self.frequency(self.side) != self.rx:
            raise SplitError
        saved_a, saved_b = self.frequency('0'), self.frequency('1')
        try:
            if self.side == '1':
                self.write_frequency('0', self.rx)
            self.write_frequency('1', tx)
            self.write_route('2')
            if self.frequency('0') != self.rx or self.frequency('1') != tx:
                raise SplitError
            return True, tx
        except (SplitError, OSError):
            self.restored = False
            try:
                # Leave split before restoring VFO values and original routing.
                self.write_route(self.route)
                if self.side == '1':
                    self.write_frequency('0', saved_a)
                self.write_frequency('1', saved_b)
                self.restored = (self.routing() == self.route
                                 and self.frequency('0') == saved_a
                                 and self.frequency('1') == saved_b)
            except (SplitError, OSError):
                pass
            return False, tx
