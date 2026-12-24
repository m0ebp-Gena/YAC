"""FT-DX10 standing and temporary transmit audio routing."""
import logging

from modules import chat_int, help_int, hints, swr_radio

LOG = logging.getLogger('yac')
COMMANDS = {
    '1': ('EX010114', 'EX010113'),
    '2': ('EX010114', 'EX010113'),
    '8': ('EX010416', 'EX010415'),
    'C': ('EX010416', 'EX010415'),
}
LABELS = ('l581', 'l582', 'l583')


def supported(radio):
    return getattr(radio, 'model_id', None) == '0761' and not radio.is_dummy


class Routing:
    def __init__(self, rig, commands, root, language):
        self.rig, self.commands = rig, commands
        self.root, self.language = root, language
        self.original = []

    def read(self, command):
        return self.rig.cat(f'{command};', rf'{command}([01]);')

    def current(self):
        rear, source = map(self.read, self.commands)
        return (rear, source), (0 if source == '0' else 1 if rear == '1' else 2)

    def write(self, command, value):
        self.rig.yac._cat_exchange(self.rig.radio, f'{command}{value};')
        if self.read(command) != value:
            raise ValueError(f'{command} audio setting readback failed')

    def change(self, current, target):
        if self.rig.tx_state() is not False:
            raise ValueError('Radio receive not confirmed')
        rear, source = current
        requested = ((rear, '0'), ('1', '1'), ('0', '1'))[target]
        for command, old, new in zip(self.commands, (rear, source), requested):
            if old != new:
                self.original.append((command, old))
                self.write(command, new)

    def restore(self):
        if not self.original:
            return
        try:
            if self.rig.tx_state() is not False:
                raise ValueError('Radio receive not confirmed')
            pending = []
            for command, value in reversed(self.original):
                try:
                    self.write(command, value)
                except (OSError, RuntimeError, ValueError):
                    LOG.exception('Restoring audio route failed: %s', command)
                    pending.append((command, value))
            self.original = list(reversed(pending))
            if not self.original:
                LOG.info('FT-DX10 transmit audio restored')
                return
        except (OSError, RuntimeError, ValueError):
            LOG.exception('Audio routing restore unavailable')
        chat_int.show_response(chat_int.label(self.root, self.language, 'l373'))

    def prepare(self, read_key):
        current, selected = self.current()
        if selected != 0:
            return True
        settings = self.rig.yac._read_settings(self.root / 'yac.ini')
        target = 2 if settings.get('ftdx10_audio_route_' + self.commands[0]) == 'rear-data' else 1
        message, question = ('m170', 'l584') if target == 1 else ('m171', 'l585')
        chat_int.show_response(hints.get_hint(self.root, self.language, message))
        prompt = chat_int.label(self.root, self.language, question)
        chat_int.show_response(prompt)
        while True:
            key = read_key().casefold()
            if key == 'y':
                self.change(current, target)
                return True
            if key in {'n', 'b', ''}:
                return False
            if key == 'h':
                chat_int.show_response(help_int.get_help(self.root, self.language, 'h126'))
                chat_int.show_response(prompt)
            else:
                chat_int.show_invalid(self.root, self.language)


def control(yac, root, radio, language, read_key):
    mode = yac._current_mode_code(radio)
    if mode not in COMMANDS:
        chat_int.show_response(chat_int.label(root, language, 'l129'))
        return
    route = None
    try:
        route = Routing(swr_radio.Radio(yac, root, radio), COMMANDS[mode], root, language)
        current, position = route.current()
        while True:
            chat_int.show_response(chat_int.label(root, language, LABELS[position]))
            key = read_key().casefold()
            if key in {'b', ''}:
                return
            if key in {'\r', '\n'}:
                if yac._current_mode_code(radio) != mode or route.current()[0] != current:
                    raise ValueError('Audio routing changed during selection')
                route.change(current, position)
                if position:
                    yac._set_yac_value(root / 'yac.ini', 'ftdx10_audio_route_' + route.commands[0],
                                       'usb' if position == 1 else 'rear-data')
                chat_int.show_response(chat_int.label(root, language, LABELS[position]))
                return
            if key in {'.', 'up', ',', 'down'}:
                position = (position + (1 if key in {'.', 'up'} else -1)) % len(LABELS)
            elif key == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h126'))
            else:
                chat_int.show_invalid(root, language)
    except (OSError, RuntimeError, ValueError):
        LOG.exception('Audio routing control failed')
        if route is not None:
            route.restore()
        chat_int.show_response(hints.get_hint(root, language, 'm169'))
