"""JS8 listening and message review. CAT tuning belongs to YAC alone."""
from collections import deque
import json
import logging
import time

from modules import chat_int, help_int
from modules.decoder_trace import read_command

LOG = logging.getLogger('yac')


def enter(command):
    if command('CHAT_ENTER js8').strip() != b'OK js8':
        raise RuntimeError('JS8 requires a newer Nexus engine')
    for switch in ('hb', 'cq', 'autoreply', 'relay', 'hback', 'hbnet'):
        if command(f'CHAT_JS8 ARM {switch} 0').strip() != b'OK':
            raise RuntimeError(f'Could not disable JS8 {switch}')
    # Nexus takes centre and total width in audio Hz. Listen from 100 to 3000 Hz.
    settings = dict(filter_on=True, filter_center=1550, filter_width=2900, rx_speeds=31)
    if command('CHAT_JS8 SET ' + json.dumps(settings)).strip() != b'OK':
        raise RuntimeError('Could not configure JS8 receive window')
    LOG.debug('JS8 receive 100-3000 Hz, all five speeds enabled')


def messages(session):
    state = json.loads(session.command('CHAT_STATE'))
    if state.get('mode') != 'js8' or state.get('sending') is not False or state.get('error'):
        raise RuntimeError('JS8 receive unavailable')
    for row in state['new']:
        line = ' '.join(row['text'].split())
        sender = row.get('from', '').strip()
        if line:
            if sender and not line.upper().startswith(sender.upper() + ':'):
                line = f'{sender}: {line}'
            yield line


def control(manager, read_key):
    from modules.decoder_control import FT_HF_BANDS

    history = deque(maxlen=250)
    position = None
    last_poll = 0
    watch = manager.radio._yac_connection_watch
    show = chat_int.show_response

    def poll():
        nonlocal last_poll, position
        now = time.monotonic()
        if now - last_poll < 1 or not manager.session or watch.lost:
            return
        last_poll = now
        try:
            for line in messages(manager.session):
                if position is not None and len(history) == history.maxlen:
                    position = max(0, position - 1)
                history.append(line)
                if position is None:
                    show(line)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            LOG.exception('JS8 receive failed')
            manager.stop()
            show(manager.label('l279'))

    def listen():
        show('JS8 ' + manager.start('j'))

    try:
        manager.stop()
        frequency, error = manager.ft_tune_preset('JS8')
        if error:
            show(error)
            return
        if frequency is None:
            show(manager.label('l129'))
        else:
            listen()
        while not watch.lost:
            key = read_command(lambda: read_key(poll), 'JS8')
            if watch.lost or key == 'b':
                return
            if key == 'h':
                show(help_int.get_help(manager.root, manager.language, 'h135'))
            elif key == 's':
                if manager.session:
                    manager.stop()
                    show('JS8 ' + manager.label('l277'))
                else:
                    listen()
            elif key == 'g' or key in FT_HF_BANDS:
                previous = manager.session
                if key == 'g':
                    manager.ft_band_control(read_key, watch, kind='j')
                else:
                    show(manager.ft_select_band(key, kind='j'))
                if previous is not manager.session:
                    history.clear()
                    position = None
                    if not manager.session:
                        show(manager.label('l279'))
            elif key in ('.', ',', 'up', 'down'):
                if not history:
                    show(manager.label('l621'))
                    continue
                if position is None:
                    position = len(history) - 1
                else:
                    step = 1 if key in ('.', 'up') else -1
                    position = min(len(history) - 1, max(0, position + step))
                show(history[position])
            elif key in ('\r', '\n'):
                position = None
                show('JS8' if manager.session else manager.label('l277'))
            elif key:
                show(manager.label('l356'))
    finally:
        manager.stop()
        show(manager.label('l272'))
