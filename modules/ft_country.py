"""Resolve transmitting callsigns against the bundled DXCC country file."""

import re

from modules.ft_decode_filter import CALL, GRID
from modules.iaru_regions import position_region


class Countries:
    def __init__(self, path=None):
        self.prefixes = {}
        self.exact = {}
        self.entities = set()
        self.regions = {}
        lines = path.read_text(encoding='utf-8').splitlines() if path is not None else ()
        for line in lines:
            if not line.strip():
                continue
            if not line[0].isspace():
                fields = line.split(':')
                entity = (fields[-2].strip().lstrip('*'), fields[0].strip())
                self.entities.add(entity)
                try:
                    # CTY.DAT longitudes are positive west of Greenwich.
                    region = position_region(float(fields[4]), -float(fields[5]))
                except (IndexError, ValueError):
                    continue
                if entity[0] in {'4J', '4L', 'EK', 'EX', 'EY', 'EZ', 'JT', 'TA', 'UA', 'UA2', 'UA9', 'UK', 'UN'}:
                    region = 1
                elif entity[0] == 'EP':
                    region = 3
                self.regions[entity] = region
                continue
            for entry in re.split('[,;]', line.strip()):
                key = re.split(r'[(\[<{~]', entry, maxsplit=1)[0].strip().upper()
                if key.startswith('='):
                    self.exact[key[1:]] = entity
                elif key:
                    self.prefixes[key] = entity
        self.lengths = sorted({len(key) for key in self.prefixes}, reverse=True)

    def lookup(self, callsign):
        if callsign in self.exact:
            return self.exact[callsign]
        base, _, suffix = callsign.rpartition('/')
        if suffix in {'P', 'M', 'R', 'QRP'} and base in self.exact:
            return self.exact[base]
        for length in self.lengths:
            if (entity := self.prefixes.get(callsign[:length])) is not None:
                return entity
        return '', ''


def review_message(message):
    """Return the customary short message and the transmitting callsign."""
    words = message.upper().split()
    if len(words) < 2:
        return message, ''
    if words[0] in {'CQ', 'QRZ', 'DE'}:
        # A directed CQ may include a qualifier before the callsign.
        index = 1 if CALL.fullmatch(words[1].strip('<>')) else 2
    else:
        index = 1
    if index >= len(words):
        return message, ''
    sender = words[index].strip('<>')
    if not CALL.fullmatch(sender):
        return message, ''
    if len(words) > index + 1 and words[-1] != 'RR73' and GRID.fullmatch(words[-1]):
        return ' '.join(message.split()[:index + 1]), sender
    return message, sender
