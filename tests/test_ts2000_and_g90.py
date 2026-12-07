from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules import find_rad
import yac

ROOT = Path(__file__).resolve().parents[1]


class EchoingG90:
    baudrate = 19200
    timeout = 0.12

    def __init__(self, respond=True):
        self.respond = respond
        self.freq = yac._civ_frequency_bytes(7_100_000)
        self.mode = 1
        self.pending = b''

    @property
    def in_waiting(self):
        return len(self.pending)

    def reset_input_buffer(self):
        self.pending = b''

    def flush(self):
        pass

    def write(self, frame):
        self.pending += frame
        if not self.respond or frame[:4] != b'\xfe\xfe\x70\xe0':
            return
        payload = frame[4:-1]
        if payload[:1] == b'\x05':
            self.freq = payload[1:]
            answer = b'\xfb'
        elif payload[:1] == b'\x06':
            self.mode = payload[1]
            answer = b'\xfb'
        else:
            answer = {
                b'\x03': b'\x03' + self.freq,
                b'\x04': bytes((4, self.mode)),
                b'\x15\x02': b'\x15\x02\x01\x20',
                b'\x1d\x19': b'\x1d\x19\x00\x90',
            }.get(payload, b'\xfa')
        self.pending += b'\xfe\xfe\xe0\x70' + answer + b'\xfd'

    def read(self, size):
        result, self.pending = self.pending[:size], self.pending[size:]
        return result


class NewRadioTests(unittest.TestCase):
    def test_g90_identification_and_core_controls_ignore_echo(self):
        serial = EchoingG90()
        self.assertEqual(find_rad._probe_civ(serial, [19200], [0x70])[-1], 'g90')
        radio = find_rad.RadioConnection(serial, 'COM9', 19200, 'CI-V', 'g90', 'Xiegu G90',
                                         civ_address=0x70)
        self.assertEqual(radio.manufacturer_key, 'xiegu')
        self.assertEqual(yac._dispatch(ROOT, radio, 'en', 'w', None), 'S 120 7.1 USB')
        self.assertEqual(yac._set_frequency(ROOT, radio, 'en', '14.2'), '14.2')
        self.assertTrue(yac._set_mode(radio, 3))
        self.assertEqual(yac._dispatch(ROOT, radio, 'en', 'w', None), 'S 120 14.2 CW')

    def test_echo_alone_cannot_identify_a_radio(self):
        self.assertIsNone(find_rad._probe_civ(EchoingG90(respond=False), [19200], [0x70]))

    def test_saved_g90_requires_its_id_again_on_reconnect(self):
        profile = {'model_id': 'g90', 'protocol': 'CI-V', 'baud_rate': '19200',
                   'civ_address': '0x70', 'port_hint': 'COM9'}
        port = SimpleNamespace(device='COM9')
        with patch.object(find_rad, '_open_serial', return_value=EchoingG90()):
            radios = find_rad._probe_saved_profiles([profile], [port], None)
        self.assertEqual([(radio.model_id, radio.model_name) for radio in radios],
                         [('g90', 'Xiegu G90')])

    def test_ts2000_uses_selected_main_vfo_and_ignores_subreceiver_for_writes(self):
        radio = find_rad.RadioConnection(None, 'COM8', 9600, 'CAT', '019', 'Kenwood TS-2000')
        frequency = '00007100000'
        control = 'DC00;'
        mode = '2'

        def exchange(_radio, command):
            nonlocal frequency, mode
            if command.startswith('FB') and command != 'FB;':
                frequency = command[2:-1]
                return ''
            if command.startswith('MD') and command != 'MD;':
                mode = command[2:-1]
                return ''
            return {'DC;': control, 'FR;': 'FR1;', 'FB;': f'FB{frequency};',
                    'MD;': f'MD{mode};', 'SM0;': 'SM00012;'}[command]

        with patch.object(yac, '_cat_exchange', side_effect=exchange) as cat:
            self.assertEqual(yac._dispatch(ROOT, radio, 'en', 'w', None), 'S 12 7.1 USB')
            self.assertEqual(yac._set_frequency(ROOT, radio, 'en', '145.5'), '145.5')
            self.assertTrue(yac._set_mode(radio, '4'))
            cat.assert_any_call(radio, 'FB00145500000;')
            control = 'DC01;'
            cat.reset_mock()
            self.assertFalse(yac._set_mode(radio, '2'))
            yac._set_frequency(ROOT, radio, 'en', '7.1', '145.5')
            self.assertTrue(all(call.args[1] == 'DC;' for call in cat.call_args_list))
