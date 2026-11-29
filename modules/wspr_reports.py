"""Look up and review stations that reported hearing a WSPR beacon."""
import json
import re
from typing import NamedTuple
from urllib.parse import urlencode
from urllib.request import urlopen

from modules import chat_int, help_int, hints, update_certificates


class Report(NamedTuple):
    short: str
    full: str


def fetch(callsign):
    if not re.fullmatch(r'[A-Z0-9]+(?:/[A-Z0-9]+)*', callsign) or len(callsign) > 16:
        raise ValueError('WSPR callsign')
    query = (
        "SELECT rx_sign, rx_loc, snr, distance, frequency, power, "
        "formatDateTime(time, '%H:%i:%S', 'UTC') AS utc FROM wspr.rx "
        'WHERE time >= now() - INTERVAL 1 HOUR AND code = 1 '
        f"AND tx_sign = '{callsign}' ORDER BY time DESC, id DESC LIMIT 30 FORMAT JSON"
    )
    url = 'https://db1.wspr.live/?' + urlencode({'query': query})
    with urlopen(url, timeout=8, context=update_certificates.context()) as response:
        spots = json.loads(response.read(65536))['data']
    reports = []
    for spot in spots:
        call = spot['rx_sign'].strip().upper()
        if not re.fullmatch(r'[A-Z0-9/]{1,16}', call):
            continue
        grid = spot['rx_loc'].strip().upper()
        if not re.fullmatch(r'[A-R]{2}[0-9]{2}(?:[A-X]{2})?', grid):
            grid = ''
        snr = int(spot['snr'])
        signal = f'{snr:+d}' if snr else '0'
        short = ' '.join(filter(None, (
            call, grid, f'{signal} dB', f"{int(spot['distance'])} km",
        )))
        frequency = int(spot['frequency']) / 1_000_000
        power = int(spot['power'])
        reports.append(Report(short, f"{spot['utc']} UTC. {short}. {frequency:.6f} MHz. {power} dBm."))
    return reports


def control(manager, read_key):
    root, language = manager.root, manager.language

    def say(token):
        chat_int.show_response(hints.get_hint(root, language, token))

    callsign = manager.yac._read_settings(root / 'yac.ini').get('call', '').strip().upper()
    if not re.fullmatch(r'[A-Z0-9]+(?:/[A-Z0-9]+)*', callsign) or len(callsign) > 16:
        say('m110')
        return
    say('m107')
    try:
        reports = fetch(callsign)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        say('m109')
        return
    if not reports:
        say('m108')
        return
    position = 0
    chat_int.show_response(reports[position].short)
    while True:
        key = read_key().casefold()
        if key in ('\r', '\n'):
            chat_int.show_response('WSPR')
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h093'))
        elif key in ('.', 'up', ',', 'down'):
            step = -1 if key in ('.', 'up') else 1
            position = min(len(reports) - 1, max(0, position + step))
            chat_int.show_response(reports[position].short)
        elif key == 't':
            chat_int.show_response(reports[position].full)
        elif key == 'v':
            chat_int.show_response(reports[position].short)
        elif key:
            chat_int.show_response(manager.label('l356'))
