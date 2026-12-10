"""Kenwood two-VFO split over FR/FT, with readback and recovery."""
import re


class Unavailable(ValueError):
    pass


def status(yac, radio):
    if radio.model_id == '019':
        # FR follows CTRL and FT follows the TX band on the TS-2000.
        if yac._cat_exchange(radio, 'DC;').strip() != 'DC00;':
            raise Unavailable
        satellite = yac._cat_exchange(radio, 'SA;').strip()
        if not re.fullmatch(r'SA0\d[01]{5}[^;]*;', satellite):
            raise Unavailable
        pattern = (r'IF\d{11}\d{4}([+-]\d{5})([01])([01]).{3}([01])'
                   r'([12345679])[0-3]([0-9])([01])[0-3]\d{2}([0-3]);')
    else:
        pattern = (r'IF\d{11} {5}([+-]\d{4})([01])([01]).{3}([01])'
                   r'([12345679])[012]([0-9])([01])[0-3]\d{2}[ 0];')
    reply = yac._cat_exchange(radio, 'IF;').strip()
    match = re.fullmatch(pattern, reply)
    if match is None and radio.model_id == '019':
        # On the physical TS-2000, the step field can be blank and a
        # zero offset can appear as five unsigned digits.
        match = re.fullmatch(
            r'IF\d{11} {5}(00000|[+-]\d{4})([01])([01]).{3}([01])'
            r'([12345679])[0-3]([0-9])([01])[0-3]\d{2}([0-3]);', reply,
        )
    if match is None:
        raise Unavailable
    return match


class Split:
    def __init__(self, yac, radio):
        self.yac, self.radio = yac, radio

    def cat(self, command, pattern):
        reply = self.yac._cat_exchange(self.radio, command).strip()
        match = re.fullmatch(pattern, reply)
        if match is None:
            raise Unavailable
        return match[1]

    def write(self, key, value, pattern):
        if self.radio.model_id == '019' and self.cat('DC;', r'DC([01]{2});') != '00':
            raise Unavailable
        self.yac._cat_exchange(self.radio, f'{key}{value};')
        if self.cat(f'{key};', pattern) != value:
            raise Unavailable

    def routing(self):
        return tuple(self.cat(key + ';', key + r'([01]);') for key in ('FR', 'FT'))

    def frequency(self, side):
        key = 'F' + 'AB'[int(side)]
        return int(self.cat(key + ';', key + r'(\d{11});'))

    def prepare(self, *, reporting=False):
        state = status(self.yac, self.radio)
        self.side, self.txside = self.routing()
        self.other = str(1 - int(self.side))
        self.rxmode = state[5]
        self.rx = self.frequency(self.side)
        self.fm = self.rxmode == '4'
        self.on = self.side != self.txside
        if state[7] != str(int(self.on)):
            raise Unavailable
        return self

    def check_context(self):
        current = status(self.yac, self.radio)
        if current[2] != '0' or current[3] != '0' or current[4] != '0' or current[6] != '0':
            raise Unavailable
        if self.radio.model_id == '019' and current[8] != '0':
            raise Unavailable

    def off(self):
        self.check_context()
        if self.routing() != (self.side, self.txside):
            raise Unavailable
        try:
            self.write('FT', self.side, r'FT([01]);')
            return self.routing() == (self.side, self.side)
        except (Unavailable, OSError, RuntimeError):
            return False

    def mode(self):
        mode = self.cat('MD;', r'MD([12345679]);')
        data = self.cat('DA;', r'DA([01]);') if self.radio.model_id == '023' and mode in {'1', '2'} else None
        return mode, data

    def set_mode(self, mode, data):
        self.write('MD', mode, r'MD([12345679]);')
        if data is not None:
            self.write('DA', data, r'DA([01]);')

    def enable(self, value):
        from modules.split_control import band

        tx = self.rx + value if self.fm else value
        ranges = [(1_800_000, 54_000_000)]
        fm_bands = {'10m', '6m'}
        if self.radio.model_id == '019':
            ranges.extend([(144_000_000, 146_000_000), (430_000_000, 440_000_000)])
            fm_bands.update({'2m', '70cm'})
        if not any(low <= tx <= high for low, high in ranges) or tx == self.rx:
            raise ValueError
        if self.fm and (band(self.rx) not in fm_bands or band(self.rx) != band(tx)):
            raise ValueError
        self.check_context()
        if self.routing() != (self.side, self.side) or self.frequency(self.side) != self.rx:
            raise Unavailable
        wanted_mode = self.mode()
        if wanted_mode[0] != self.rxmode:
            raise Unavailable
        key = 'F' + 'AB'[int(self.other)]
        old_frequency = self.frequency(self.other)
        old_mode = None
        try:
            self.write('FR', self.other, r'FR([01]);')
            self.check_context()
            old_mode = self.mode()
            self.write(key, f'{tx:011d}', key + r'(\d{11});')
            if old_mode != wanted_mode:
                self.set_mode(*wanted_mode)
            self.write('FR', self.side, r'FR([01]);')
            if self.mode() != wanted_mode or self.frequency(self.side) != self.rx:
                raise Unavailable
            self.write('FT', self.other, r'FT([01]);')
            if self.routing() != (self.side, self.other) or self.frequency(self.other) != tx:
                raise Unavailable
            return True, tx
        except (Unavailable, OSError, RuntimeError):
            self.restored = False
            try:
                self.check_context()
                if old_mode is not None:
                    try:
                        self.write('FR', self.other, r'FR([01]);')
                        self.write(key, f'{old_frequency:011d}', key + r'(\d{11});')
                        self.set_mode(*old_mode)
                    finally:
                        self.write('FR', self.side, r'FR([01]);')
                else:
                    self.write('FR', self.side, r'FR([01]);')
                self.write('FT', self.side, r'FT([01]);')
                self.restored = self.routing() == (self.side, self.side)
            except (Unavailable, OSError, RuntimeError):
                pass
            return False, tx
