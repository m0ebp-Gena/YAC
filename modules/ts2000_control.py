"""TS-2000 main-receiver CAT context and documented tuning limits."""
from functools import lru_cache
import json
import re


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
