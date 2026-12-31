"""Elecraft KX3 hardware trial. Only use the GET forms of CAT commands."""
import re


READS = frozenset({'ID;', 'OM;', 'FA;', 'MD;', 'SM;', 'SB;', 'FT;', 'PA;', 'RA;', 'LK;', 'RVM;'})


def is_trial(radio):
    return getattr(radio, 'protocol', '') == 'CAT' and (getattr(radio, 'model_id', '') or '').casefold() == 'kx3'


def read_status(app, root, radio, language):
    from modules import elecraft_kx2
    frequency = app._current_frequency(root, radio)
    mode = app._current_mode(radio)
    if not frequency or not mode:
        return app._radio_error(root, radio, language)
    signal = elecraft_kx2.signal(app._cat_exchange, radio)
    status = f"VFO A {signal} {frequency} {app._spoken_mode(mode, root, language)}"
    dual = app._cat_exchange(radio, 'SB;').strip()
    if dual == 'SB1;':
        status += ' ' + app._read_label(root, language, 'l511', '')
    return status


def verify(app, root, radio, language):
    def label(token):
        return app._read_label(root, language, token, '')

    fields = []
    firmware = re.fullmatch(r'RVM(\d{2}\.\d{2});', app._cat_exchange(radio, 'RVM;').strip())
    if firmware:
        fields.append(f"{label('l394')} {firmware[1]}")
    for query, states in (
        ('PA;', {'PA0;': 'l116', 'PA1;': 'l136'}),
        ('RA;', {'RA00;': 'l111', 'RA01;': 'l112'}),
        ('FT;', {'FT0;': 'l251', 'FT1;': 'l250'}),
        ('LK;', {'LK0;': 'l404', 'LK1;': 'l405'}),
    ):
        token = states.get(app._cat_exchange(radio, query).strip())
        if token:
            fields.append(label(token))
    return ', '.join(fields) or app._radio_error(root, radio, language)


def control(app, root, radio, language, key, read_key, watch, decoders):
    from modules import radio_trial
    return radio_trial.control(app, root, radio, language, key, read_key, watch, decoders, topic='h134')
