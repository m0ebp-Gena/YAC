"""IC-7100 receive-only trial. No VFO selection, writes, tuning or PTT."""
from modules import radio_trial
from modules.icom_profile import load_profile
from modules.signal_report import format_s_meter


READS = frozenset({(0x03, None), (0x04, None), (0x15, 0x02), (0x0F, None),
                   (0x11, None), (0x16, 0x02), (0x16, 0x22), (0x16, 0x40)})


def is_trial(radio):
    return (getattr(radio, 'protocol', '') == 'CI-V'
            and (getattr(radio, 'model_id', '') or '').casefold() == 'ic-7100')


def read(app, root, radio, field):
    request = load_profile(root, 'ic-7100')['commands']['read'][field]
    if len(request) not in (1, 2):
        raise ValueError('Invalid IC-7100 read command')
    command, sub = request[0], request[1] if len(request) == 2 else None
    reply = app._civ_exchange(radio, command, sub)
    return app._civ_response_data(reply, radio.civ_address, command, sub)


def frequency(app, root, radio):
    return app._civ_bcd_frequency(read(app, root, radio, 'frequency'))


def mode(app, root, radio):
    value = read(app, root, radio, 'mode')
    if value and len(value) in (1, 2):
        return load_profile(root, 'ic-7100')['modes'].get(value[0])
    return None


def read_status(app, root, radio, language):
    dial = frequency(app, root, radio)
    current = mode(app, root, radio)
    if not dial or not current:
        return app._radio_error(root, radio, language)
    meter = read(app, root, radio, 'signal')
    raw = app._civ_bcd_value(meter) if meter and len(meter) == 2 else None
    signal = format_s_meter(int(raw), radio.model_id) if raw and int(raw) <= 255 else 'S ?'
    # 03 and 04 report the selected receiver, without naming A or B.
    receiver = app._read_label(root, language, 'l248', 'RX')
    return f"{receiver} {signal} {dial} {app._spoken_mode(current, root, language)}"


def verify(app, root, radio, language):
    fields = []
    for field, labels in (
        ('split', {0: 'l251', 1: 'l250'}),
        ('attenuator', {0: 'l111', 0x12: 'l112'}),
        ('preamp', {0: 'l116', 1: 'l136', 2: 'l118'}),
        ('nb', {0: 'l154', 1: 'l153'}),
        ('nr', {0: 'l161', 1: 'l160'}),
    ):
        data = read(app, root, radio, field)
        if data and len(data) == 1 and data[0] in labels:
            fields.append(app._read_label(root, language, labels[data[0]], ''))
    return ', '.join(fields) or app._radio_error(root, radio, language)


def control(app, root, radio, language, key, read_key, watch, decoders):
    return radio_trial.control(app, root, radio, language, key, read_key, watch, decoders, topic='h136')
