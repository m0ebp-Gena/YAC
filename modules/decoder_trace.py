"""Trace decoder menu commands without recording text entry."""
import logging
import string

LOG = logging.getLogger('yac')
KEY_NAMES = {'\r': 'Enter', '\n': 'Enter', ' ': 'Space', 'up': 'Up Arrow',
             'down': 'Down Arrow', 'left': 'Left Arrow', 'right': 'Right Arrow',
             '\x03': 'Interrupt', '\x04': 'EOF', '': 'No key'}


def read_command(read_key, menu):
    """Use only at menu prompts. Leave line editors on the original reader."""
    key = read_key().casefold()
    name = KEY_NAMES.get(key)
    if name is None:
        name = key.upper() if len(key) == 1 and key in string.ascii_lowercase + string.digits + '.,' else 'Other key'
    LOG.debug('* %s: %s', menu, name)
    return key
