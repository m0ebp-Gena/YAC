"""Explicit native CW zero-in, with model commands kept in radio data."""
import json
import logging
import re
import time
from modules import cw_control, kenwood_split, mic_gain, split_control

LOG = logging.getLogger('yac')

class Unsupported(Exception):
    pass


def _kenwood_context(rig):
    state = kenwood_split.status(rig.yac, rig.radio)
    receive, transmit = rig.routing()
    for flag, name in ((state[2], 'rit'), (state[3], 'xit')):
        if flag == '1':
            raise split_control.ClarifierActive(name, receive)
    rig.check_context()
    if state[5] not in {'3', '7'} or receive != transmit or state[7] != '0':
        raise ValueError('Main simplex CW receive required')
    return receive


def _kenwood_ready(rig, spec):
    width = int(rig.cat('FW;', r'FW(\d{4});'))
    if not 0 < width < spec['width_limit_hz']:
        raise ValueError('CW filter too wide for Auto Tune')
    if rig.cat(spec['status'], spec['status_pattern']) != '0':
        raise ValueError('CW Auto Tune already running')


def _apply_kenwood(yac, radio, rig, spec, pitch):
    if _kenwood_context(rig) != rig.side:
        raise ValueError('Receive side changed')
    _kenwood_ready(rig, spec)
    stopped = False
    try:
        reply = yac._cat_exchange(radio, spec['start'] + spec['status']).strip()
        for poll in range(spec['poll_count']):
            if poll == 0:
                match = re.fullmatch(spec['status_pattern'], reply)
                if not match:
                    raise ValueError('CW Auto Tune start unconfirmed')
                state = match[1]
            else:
                time.sleep(spec['poll_interval_seconds'])
                state = rig.cat(spec['status'], spec['status_pattern'])
            if state == '0':
                stopped = True
                break
        if not stopped:
            raise ValueError('CW Auto Tune timed out')
    finally:
        if not stopped:
            try:
                reply = yac._cat_exchange(radio, spec['stop'] + spec['status']).strip()
                if reply != 'CA0;':
                    LOG.warning('CW Auto Tune stop unconfirmed: %r', reply)
            except (OSError, RuntimeError):
                LOG.exception('CW Auto Tune stop failed')
    if _kenwood_context(rig) != rig.side:
        raise ValueError('Receive side changed')
    frequency = rig.frequency(rig.side)
    LOG.info('CW Auto Tune readback side=%s pitch_hz=%s frequency_hz=%s', rig.side, pitch, frequency)
    return frequency


def prepare(yac, root, radio):
    path = root / radio.radio_id_path / 'cw-zero-in.json'
    if not path.is_file():
        raise Unsupported
    spec = json.loads(path.read_text(encoding='utf-8'))
    if spec['family'] == 'kenwood':
        rig = kenwood_split.Split(yac, radio)
        rig.side = _kenwood_context(rig)
        _kenwood_ready(rig, spec)
        pitch = int(cw_control.Settings(yac, root, radio, 'pitch').read())
        return rig, spec, pitch
    rig = split_control.Radio(yac, root, radio).prepare()
    rig.check_context()
    if rig.rxmode not in {'3', '7'}:
        raise ValueError('CW mode required')
    if mic_gain.tx_state(yac, radio, {'family': spec['family']}) is not False:
        raise ValueError('Receive state not confirmed')
    raw = int(rig.cat(spec['pitch_read'], spec['pitch_pattern']))
    if not spec['pitch_min'] <= raw <= spec['pitch_max']:
        raise ValueError('Invalid CW pitch')
    pitch = spec['pitch_base_hz'] + raw * spec['pitch_step_hz']
    return rig, spec, pitch

def apply(yac, radio, prepared):
    rig, spec, pitch = prepared
    if spec['family'] == 'kenwood':
        return _apply_kenwood(yac, radio, rig, spec, pitch)
    if rig.cat('VS;', r'VS([01]);') != str(rig.side):
        raise ValueError('Receive side changed')
    rig.check_context()
    if rig.read('rxmode') not in {'3', '7'} or mic_gain.tx_state(yac, radio, {'family': spec['family']}) is not False:
        raise ValueError('CW receive state changed')
    side = rig.side if spec['side'] == 'selected' else spec['side']
    answer = yac._cat_exchange(radio, spec['start'].format(side=side))
    if '?;' in answer:
        raise ValueError('Zero In rejected')
    # ZI has no completion/status reply. Announce frequency readback, not lock.
    time.sleep(spec['readback_delay_seconds'])
    if rig.cat('VS;', r'VS([01]);') != str(rig.side):
        raise ValueError('Receive side changed')
    frequency = rig.frequency('rx')
    LOG.info('CW Zero In requested model=%s side=%s pitch_hz=%s frequency_hz=%s',
             radio.model_id, rig.side, pitch, frequency)
    return frequency
