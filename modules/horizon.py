"""Horizon digital voice. Use the FreeDV operator controls and HamDV station list."""
from array import array
import ctypes as c
import json
import logging
import math
import re
import sys
from contextlib import closing
from urllib.request import Request, urlopen

from modules import chat_int, freedv_audio, freedv_reporter, hints

MODES = {'NORAV2': 'nora2', 'MONDRIAN': 'mondrian', 'RADEV2': 2}
MODE_NAMES = {engine: mode for mode, engine in MODES.items()}
LABELS = {'nora2': 'l637', 'mondrian': 'l638', 2: 'l575'}
FEED = 'https://hamdv.rfcake.com/api/state'


def paths(root, engine):
    suffix = {'win32': '.dll', 'darwin': '.dylib'}.get(sys.platform, '.so')
    # Keep both sets of engines in one directory for atomic voice updates.
    folder = root.resolve() / 'freedv' / 'horizon'
    if not folder.exists():
        folder = root.resolve() / 'horizon'  # Standalone trial installations.
    return folder / (engine + suffix), folder / (engine + '.bin')


def engines(root):
    available = [name for name in ('nora2', 'mondrian') if all(p.is_file() for p in paths(root, name))]
    if freedv_audio.enabled(root):
        try:
            library = freedv_audio.load_engine(freedv_audio.engine_path(root).resolve())
            try:
                if hasattr(library, 'yac_rade_open_mode'):
                    available.append(2)
            finally:
                if sys.platform == 'win32' and isinstance(library, c.CDLL):
                    import _ctypes
                    _ctypes.FreeLibrary(library._handle)
        except OSError:
            # A broken FreeDV package must not block the independent engines.
            logging.getLogger('yac').debug('Horizon cannot load RADE V2', exc_info=True)
    return available


def control(decoder, read_key):
    from modules import freedv_control

    choices = engines(decoder.root)
    if not choices:
        chat_int.show_response(hints.get_hint(decoder.root, decoder.language, 'm211'))
        return
    if getattr(decoder, 'horizon_version', None) not in choices:
        decoder.horizon_version = choices[0]
    freedv_control.control(decoder, read_key, horizon_engines=choices)


def snapshot(available):
    request = Request(FEED, headers={'Accept': 'application/json', 'User-Agent': 'YAC Horizon'})
    with urlopen(request, timeout=6) as response:
        packet = response.read(freedv_reporter.MAX_PACKET + 1)
    if len(packet) > freedv_reporter.MAX_PACKET:
        raise ValueError('HamDV response too large')
    data = json.loads(packet)
    if not isinstance(data, dict) or not isinstance(data.get('stations'), list):
        raise ValueError('Missing HamDV stations')
    rows = []
    for item in data['stations']:
        if not isinstance(item, dict):
            continue
        mode, call, hz = item.get('mode'), item.get('call'), item.get('freq')
        if (not isinstance(mode, str) or MODES.get(mode.upper()) not in available
                or not isinstance(call, str) or not re.fullmatch('[A-Za-z0-9/]{1,20}', call)
                or type(hz) is not int or not 100_000 <= hz <= 30_000_000):
            continue
        row = {'call': call.upper(), 'freq': hz, 'mode': mode.upper(), 'tx': item.get('tx') is True}
        grid = item.get('grid')
        if isinstance(grid, str) and re.fullmatch(r'[A-Ra-r]{2}[0-9]{2}(?:[A-Xa-x]{2})?', grid):
            row['grid'] = grid
        last = item.get('lastTx')
        if type(last) is int and 0 < last < 10**14:
            row['last'] = last / 1000
        rows.append(row)
    return rows


class Status(c.Structure):
    _fields_ = [('sync', c.c_int), ('snr', c.c_float), ('offset', c.c_float),
                ('call', c.c_char * 12), ('grid', c.c_char * 8)]


class Codec:
    """Nora V2 and Mondrian share a float PCM API, with separate model files."""

    def __init__(self, root, engine, *, on_heard=None, runtime=None):
        if engine not in ('nora2', 'mondrian'):
            raise ValueError('Unknown Horizon engine')
        library, weights = paths(root, engine)
        self.dll = runtime if runtime is not None else freedv_audio.load_engine(library)
        handle, samples = c.c_void_p, c.POINTER(c.c_float)
        for suffix, result, args in (
                ('open', handle, [c.c_char_p]), ('close', None, [handle]),
                ('rx', c.c_int, [handle, samples, c.c_int, samples]),
                ('rx_status', None, [handle, c.POINTER(Status)]),
                ('tx_set_id', c.c_int, [handle, c.c_char_p, c.c_char_p]),
                ('tx_reset', None, [handle]), ('tx', c.c_int, [handle, samples, c.c_int, samples]),
                ('tx_end', c.c_int, [handle, samples])):
            fn = getattr(self.dll, engine + '_' + suffix)
            fn.restype, fn.argtypes = result, args
            setattr(self, '_' + suffix, fn)
        self.status = Status()
        self.on_heard = on_heard
        self.previous = b''
        # Native RX can release buffered speech at lock. Allocate Nora's
        # larger documented maximum before passing the buffer to either DLL.
        self.audio = (c.c_float * (49152 + 2 * 160))()
        self.handle = self._open(str(weights).encode('mbcs' if sys.platform == 'win32' else 'utf8'))
        if not self.handle:
            raise RuntimeError('Cannot open Horizon model')
        self._tx_reset(self.handle)

    def identify(self, settings):
        from modules import name_call_sel
        call = settings.get('call', '')
        grid = settings.get('ft_grid', '')
        if not call or not name_call_sel.valid_station_value('call', call):
            return
        if not name_call_sel.valid_station_value('ft_grid', grid):
            grid = ''
        if self._tx_set_id(self.handle, call.upper().encode('ascii'), grid[:4].upper().encode('ascii')):
            raise ValueError('Invalid station ID')
        self._tx_reset(self.handle)

    def _output(self, count):
        if not 0 <= count <= len(self.audio):
            raise RuntimeError('Invalid Horizon frame length')
        return self.audio[:count]

    def decode(self, samples):
        speech = array('f')
        for offset in range(0, len(samples), 160):
            block = samples[offset:offset + 160]
            data = (c.c_float * len(block)).from_buffer_copy(block)
            speech.extend(self._output(self._rx(self.handle, data, len(block), self.audio)))
            self._rx_status(self.handle, c.byref(self.status))
            call = self.status.call if self.status.sync else b''
            if (self.on_heard and call and call != self.previous
                    and re.fullmatch(b'[A-Z0-9/]+', call) and math.isfinite(self.status.snr)):
                self.on_heard(call.decode('ascii'), round(self.status.snr))
            self.previous = call
        return speech

    def encode(self, pcm):
        if len(pcm) > 320:
            raise ValueError('Horizon speech frame too large')
        block = (c.c_float * len(pcm))(*(v / 32768 for v in pcm))
        return self._output(self._tx(self.handle, block, len(block), self.audio))

    def finish(self):
        return self._output(self._tx_end(self.handle, self.audio))

    def close(self):
        if self.handle:
            self._close(self.handle)
            self.handle = None


def preview(root, engine, pcm):
    from modules.freedv_tx import FRAME

    with closing(Codec(root, engine)) as tx, closing(Codec(root, engine)) as rx:
        speech = array('f')
        for offset in range(0, len(pcm), FRAME):
            speech.extend(rx.decode(array('f', tx.encode(pcm[offset:offset + FRAME]))))
        speech.extend(rx.decode(array('f', tx.finish())))
        speech.extend(rx.decode(array('f', [0]) * 8000))
        if not speech:
            raise ValueError('Horizon preview produced no speech')
        return speech
