"""Read station snapshots and publish opted-in FreeDV reception reports."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from math import degrees
from queue import Empty, Full, Queue
import re
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from modules import chat_int, ft_decode_filter, help_int, hints, update_certificates
from modules.iaru_regions import station_region

ENDPOINT = 'https://qso.freedv.org/socket.io/'
MAX_PACKET = 2_000_000
LOG = logging.getLogger('yac')
HF_BANDS = (
    (160, 1800, 2000), (80, 3500, 4000), (60, 5250, 5450), (40, 7000, 7300),
    (30, 10100, 10150), (20, 14000, 14350), (17, 18068, 18168), (15, 21000, 21450),
    (12, 24890, 24990), (10, 28000, 29700),
)


def hf_band(hz):
    return next((band for band, low, high in HF_BANDS if low * 1000 <= hz <= high * 1000), None)


def in_europe(locator):
    if not isinstance(locator, str) or not (center := ft_decode_filter.grid_center(locator.strip())):
        return False
    lat, lon = map(degrees, center)
    # Approximate region from the station's grid-square centre. The southern
    # edge follows the Mediterranean and the eastern edge the Urals.
    return (-26 <= lon < -12 and 62 <= lat <= 67
            or -12 <= lon < 0 and 36 <= lat <= 72
            or 0 <= lon < 30 and 37 <= lat <= 72
            or 30 <= lon <= 60 and 42 <= lat <= 72)


def exchange(sid=None, body=None, *, timeout=5, tls=None):
    params = {'EIO': 4, 'transport': 'polling'}
    if sid is not None:
        params['sid'] = sid
    request = Request(ENDPOINT + '?' + urlencode(params), data=body)
    if body is not None:
        request.add_header('Content-Type', 'text/plain;charset=UTF-8')
    options = {'context': tls} if tls is not None else {}
    with urlopen(request, timeout=timeout, **options) as response:
        packet = response.read(MAX_PACKET + 1)
    if len(packet) > MAX_PACKET:
        raise ValueError('Reporter response too large')
    return packet.decode('utf-8')


def snapshot():
    opening = exchange()
    if not opening.startswith('0'):
        raise ValueError('Unexpected Reporter handshake')
    sid = json.loads(opening[1:])['sid']
    stations = {}
    empty_batch = False
    try:
        exchange(sid, b'40{"role":"view","protocol_version":2}')
        for _ in range(3):
            try:
                packets = exchange(sid).split('\x1e')
            except TimeoutError:
                if empty_batch:
                    break
                raise
            for packet in packets:
                if packet == '2':
                    exchange(sid, b'3')
                elif packet.startswith('42'):
                    message = json.loads(packet[2:])
                    if not isinstance(message, list) or len(message) < 2:
                        continue
                    name, data, *_ = message
                    if name == 'bulk_update' and isinstance(data, list):
                        # The server can send chat and an empty batch before the stations.
                        empty_batch |= not data
                        station_snapshot = False
                        for entry in data:
                            if not isinstance(entry, list) or len(entry) < 2:
                                continue
                            event, payload, *_ = entry
                            station_snapshot |= event == 'new_connection'
                            update(stations, event, payload)
                        if station_snapshot:
                            return list(stations.values())
                    else:
                        update(stations, name, data)
                elif packet.startswith('44'):
                    raise ValueError('Reporter rejected the connection')
    finally:
        try:
            exchange(sid, b'1')
        except (OSError, ValueError):
            pass
    if empty_batch:
        return list(stations.values())
    raise ValueError('Reporter did not send a station snapshot')


class Publisher:
    """Keep one opted-in write-only Reporter connection off the audio thread."""

    def __init__(self, call, grid, *, report_rx, rx_only):
        self.call = call.upper()
        self.report_rx = report_rx
        self.auth = {'role': 'report_wo', 'protocol_version': 2, 'callsign': self.call,
                     'grid_square': grid.upper(), 'version': 'YAC', 'rx_only': rx_only}
        self.state = None
        self.stopped = Event()
        self.heard = Queue(maxsize=16)
        self.seen = {}
        self.worker = Thread(target=self.run, name='FreeDV Reporter', daemon=True)
        self.worker.start()

    def set_state(self, hz, sideband, version, transmitting=False):
        if isinstance(version, str):
            from modules.horizon import MODE_NAMES
            mode = MODE_NAMES[version]
        else:
            mode = f'RADEV{version}'
        self.state = (hz, sideband, mode, transmitting)

    def received(self, call, snr):
        state = self.state
        if (not self.report_rx or self.stopped.is_set() or not state or state[3]
                or not (call := call.strip().upper()) or call == self.call
                or len(call) > 20 or not ft_decode_filter.CALL.fullmatch(call) or not all(call.split('/'))
                or not -128 <= snr <= 127):
            return
        try:
            self.heard.put_nowait((monotonic(), state, call, snr))
        except Full:
            pass

    def close(self):
        self.stopped.set()

    def run(self):
        try:
            tls = update_certificates.context()
        except OSError:
            LOG.exception('FreeDV Reporter TLS setup failed')
            return
        while not self.stopped.is_set():
            try:
                self.connected(tls)
            except (OSError, ValueError, KeyError, TypeError):
                if not self.stopped.is_set():
                    LOG.debug('FreeDV Reporter publishing connection failed', exc_info=True)
            self.stopped.wait(15)

    def connected(self, tls):
        opening = exchange(tls=tls)
        if not opening.startswith('0'):
            raise ValueError('Unexpected Reporter handshake')
        sid = json.loads(opening[1:])['sid']
        ready = Event()
        ended = Event()
        pings = Queue()

        def post(packet):
            exchange(sid, packet, tls=tls)

        def event(name, data):
            post(('42' + json.dumps([name, data], separators=(',', ':'))).encode('ascii'))

        def receive():
            try:
                while not self.stopped.is_set() and not ended.is_set():
                    for packet in exchange(sid, timeout=35, tls=tls).split('\x1e'):
                        if packet.startswith('2'):
                            pings.put(('3' + packet[1:]).encode('ascii'))
                        elif packet == '1' or packet.startswith(('41', '44')):
                            return
                        elif packet.startswith('42'):
                            values = json.loads(packet[2:])
                            if isinstance(values, list) and values[:1] == ['connection_successful']:
                                ready.set()
            except (OSError, ValueError):
                pass
            finally:
                ended.set()

        try:
            if self.stopped.is_set():
                return
            post(('40' + json.dumps(self.auth, separators=(',', ':'))).encode('ascii'))
            Thread(target=receive, name='FreeDV Reporter poll', daemon=True).start()
            last_state = None
            deadline = monotonic() + 10
            while not (self.stopped.is_set() or ended.is_set()):
                while not pings.empty():
                    post(pings.get_nowait())
                if not ready.is_set():
                    if monotonic() >= deadline:
                        raise TimeoutError('Reporter did not accept the station')
                    self.stopped.wait(.1)
                    continue
                state = self.state
                if state and state != last_state:
                    hz, sideband, mode, transmitting = state
                    if last_state is None or state[:2] != last_state[:2]:
                        event('freq_change', {'freq': hz, 'sideband': sideband})
                    if last_state is None or state[2:] != last_state[2:]:
                        event('tx_report', {'mode': mode, 'transmitting': transmitting})
                    last_state = state
                try:
                    stamp, reception, call, snr = self.heard.get(timeout=.1)
                except Empty:
                    continue
                now = monotonic()
                if (self.stopped.is_set() or ended.is_set() or reception != last_state
                        or reception != self.state or now - stamp > 10):
                    continue
                key = reception[:3] + (call,)
                self.seen = {item: expiry for item, expiry in self.seen.items() if expiry > now}
                if key not in self.seen:
                    event('rx_report', {'callsign': call, 'mode': reception[2], 'snr': snr})
                    self.seen[key] = now + 60
        finally:
            ended.set()
            try:
                post(b'1')
            except (OSError, ValueError):
                pass


def update(stations, event, data):
    if not isinstance(data, dict) or not isinstance(data.get('sid'), str):
        return
    sid = data['sid']
    if event == 'new_connection':
        call = data.get('callsign', '')
        if isinstance(call, str) and re.fullmatch(r'[A-Z0-9/]{1,20}', call, re.ASCII | re.I):
            stations[sid] = {'call': call.upper(), 'grid': data.get('grid_square')}
    elif event == 'remove_connection':
        stations.pop(sid, None)
    elif sid in stations and event == 'freq_change':
        freq = data.get('freq')
        if type(freq) is int and 100_000 <= freq <= 30_000_000:
            stations[sid]['freq'] = freq
            stations[sid]['sideband'] = data.get('sideband')
        else:
            stations[sid].pop('freq', None)
    elif sid in stations and event == 'tx_report':
        station = stations[sid]
        station['tx'] = data.get('transmitting') is True
        mode = data.get('mode')
        if isinstance(mode, str) and re.fullmatch(r'[A-Z0-9 ._-]{1,16}', mode, re.ASCII | re.I):
            station['mode'] = mode
        try:
            stamp = datetime.fromisoformat(data.get('last_tx') or '')
            if stamp.tzinfo is not None:
                station['last'] = stamp.timestamp()
        except (TypeError, ValueError, OverflowError):
            pass


@dataclass
class Filters:
    tuned_band_only: bool = True
    region: int | None = None

    @classmethod
    def from_settings(cls, settings):
        region = settings.get('freedv_region_filter')
        return cls(settings.get('freedv_band_filter') != 'all',
                   int(region) if region in ('1', '2', '3') else None)


def rade_version(mode):
    name = str(mode).upper().replace(' ', '').replace('-', '')
    if name in {'RADE', 'RADE1', 'RADEV1'}:
        return 1
    if name in {'RADE2', 'RADEV2'}:
        return 2
    return None


def control(root, language, read_key, tune, dial=None, *, live_frequency=None, selection=None,
            country_region=None, select_version=None, where_am_i=None, save_filters=None, horizon_engines=None):
    from modules import horizon

    if horizon_engines is not None:
        reporter_token = 'l639'
    else:
        reporter_token = 'l546' if live_frequency else 'l535'

    def say(token, **values):
        chat_int.show_response(hints.get_hint(root, language, token, **values))

    reporter_label = chat_int.label(root, language, reporter_token)
    chat_int.show_response(reporter_label)
    index = 0
    stations = []
    rows = []
    try:
        current_band = hf_band(round(float(dial) * 1_000_000))
    except (TypeError, ValueError, OverflowError):
        current_band = None
    band = current_band
    europe = False
    selection = Filters() if selection is None else selection

    def filters():
        band_label = (hints.get_hint(root, language, 'm160', band=band) if band
                      else chat_int.label(root, language, 'l539', 'All Bands'))
        area_label = chat_int.label(root, language, 'l540' if europe else 'l541')
        chat_int.show_response(f'{band_label}. {area_label}.')

    def announce():
        station = stations[index]
        frequency = f"{station['freq'] / 1_000_000:.6f}".rstrip('0').rstrip('.')
        parts = [station['call'], frequency.replace('.', ',') if language != 'en' else frequency]
        if station.get('mode'):
            parts.append(station['mode'])
        if station.get('tx'):
            parts.append(hints.get_hint(root, language, 'm157'))
        elif station.get('last'):
            age = max(0, int(datetime.now(timezone.utc).timestamp() - station['last']))
            parts.append(hints.get_hint(root, language, 'm158', minutes=age // 60))
        chat_int.show_response(' '.join(parts))

    def apply_filters():
        nonlocal stations, index
        active_band = (current_band if selection.tuned_band_only else None) if live_frequency else band
        stations = sorted((row for row in rows if 'freq' in row
                           and (active_band is None or hf_band(row['freq']) == active_band)
                           and (not europe or in_europe(row.get('grid')))
                           and (selection.region is None or row_region(row) == selection.region)),
                          key=lambda row: (not row.get('tx', False), -row.get('last', 0), row['call']))
        index = 0
        if stations:
            announce()
        else:
            say('m156')

    def row_region(row):
        region = station_region(row.get('grid'))
        if region is None and country_region is not None:
            return country_region(row['call'])
        return region

    def refresh():
        nonlocal rows, stations, index, current_band
        if live_frequency:
            try:
                current_band = hf_band(round(float(live_frequency()) * 1_000_000))
            except (TypeError, ValueError, OverflowError):
                current_band = None
        try:
            rows = horizon.snapshot(horizon_engines) if horizon_engines is not None else snapshot()
        except (OSError, ValueError, KeyError, TypeError):
            rows = stations = []
            index = 0
            say('m155')
            return
        apply_filters()

    def flat_filters():
        scopes = (True, False) if current_band is not None else (False,)
        choices = [(scope, area) for scope in scopes for area in (None, 1, 2, 3)]
        active = (selection.tuned_band_only and current_band is not None, selection.region)
        position = choices.index(active)
        chat_int.show_response(chat_int.label(root, language, 'l065'))
        while True:
            scope, area = choices[position]
            token = ('l547' if area is None else 'l548') if scope else (
                'l549' if area is None else 'l550')
            label = chat_int.label(root, language, token).format(band=current_band, region=area)
            chat_int.show_response(label)
            while True:
                key = read_key().casefold()
                if key in {'b', ''}:
                    return False
                if key in {'\r', '\n'}:
                    if save_filters is not None:
                        save_filters(scope, area)
                    selection.tuned_band_only, selection.region = scope, area
                    return True
                if key == 'h':
                    help_int.show_paged(root, language, help_int.get_help(root, language, 'h119'), read_key)
                elif key in {'.', ',', 'up', 'down'}:
                    position = (position + (1 if key in {'.', 'up'} else -1)) % len(choices)
                    break
                else:
                    chat_int.show_invalid(root, language)

    def filter_menu():
        nonlocal band, europe
        chat_int.show_response(chat_int.label(root, language, 'l065'))
        filters()
        while True:
            key = read_key().casefold()
            if key in {'b', '', '\r', '\n'}:
                return
            if key == 'h':
                chat_int.show_response(help_int.get_help(root, language, 'h115'))
            elif key == 'c':
                europe = not europe
                filters()
            elif key in {'.', ',', 'up', 'down'} and current_band is not None:
                band = None if band is not None else current_band
                filters()
            else:
                chat_int.show_invalid(root, language)

    if not live_frequency:
        filters()
    refresh()
    while True:
        key = read_key().casefold()
        if key in {'b', ''}:
            return
        if key == 'h':
            if live_frequency:
                help_int.show_paged(root, language, help_int.get_help(root, language, 'h139' if horizon_engines is not None else 'h117'), read_key)
            else:
                chat_int.show_response(help_int.get_help(root, language, 'h115'))
        elif key == 'w' and where_am_i is not None:
            where_am_i()
        elif key == 'c':
            chat_int.show_response(chat_int.label(root, language, 'l551'))
            refresh()
        elif key == 'f':
            changed = (flat_filters if live_frequency else filter_menu)()
            chat_int.show_response(reporter_label)
            if not live_frequency or changed:
                apply_filters()
            elif stations:
                announce()
        elif stations and key in {'.', ',', 'up', 'down'}:
            step = 1 if key in {'.', 'up'} else -1
            index = (index + step) % len(stations)
            announce()
        elif stations and key in {'\r', '\n'}:
            station = stations[index]
            version = (horizon.MODES.get(station.get('mode')) if horizon_engines is not None
                       else rade_version(station.get('mode')))
            sideband = 'USB'
            target = f"{station['freq'] / 1_000_000:.6f}"
            chat_int.show_response(tune(target, sideband))
            if version is not None and select_version is not None:
                select_version(version, station['freq'], sideband)
            if live_frequency:
                refresh()
                continue
            return
        else:
            chat_int.show_invalid(root, language)
