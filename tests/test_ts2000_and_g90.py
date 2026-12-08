from pathlib import Path
from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules import chat_int, cw_control, find_rad, setting_selector, verify_settings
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
    def test_ts2000_selects_sub_without_moving_tx_and_tunes_sub_vfo(self):
        radio = find_rad.RadioConnection(None, 'test', 9600, 'CAT', '019', 'TS-2000')
        state = {'DC': '00', 'SB': '0', 'FR': '0', 'FT': '0', 'FC': '00145500000'}
        writes = []

        def exchange(_radio, command):
            key, value = command[:2], command[2:-1]
            if key in {'IF', 'OI'}:
                sub = (state['DC'][1] == '1') == (key == 'IF')
                frequency, mode = (state['FC'], '4') if sub else ('00007100000', '2')
                return f'{key}{frequency}0010+00000000000{mode}0000000;'
            replies = {'SA;': 'SA0000000;', 'MD;': 'MD4;', 'SM1;': 'SM10005;'}
            if command in replies:
                return replies[command]
            if value:
                state[key] = value
                writes.append(command)
                return ''
            return key + state[key] + ';'

        keys = iter(['down', 'h', '\r'])

        def read_key():
            self.assertEqual(writes, [])
            return next(keys)

        output = io.StringIO()
        with patch.object(yac, '_cat_exchange', side_effect=exchange), redirect_stdout(output):
            setting_selector.vfo(yac, ROOT, radio, 'en', read_key, SimpleNamespace(lost=False))
            self.assertEqual(writes, ['SB1;', 'DC01;'])
            self.assertEqual(yac._dispatch(ROOT, radio, 'en', 'w', None), 'Sub S 5 145.5 F M, TX Main')
            with patch('builtins.input', return_value='433.5'):
                self.assertEqual(yac._frequency_entry(ROOT, radio, 'en'), '433.5')
            self.assertEqual(yac._current_frequency(ROOT, radio, allow_sub=True), '433.5')
            with patch('builtins.input', return_value='7.1'):
                self.assertEqual(yac._frequency_entry(ROOT, radio, 'en'), 'Invalid')
            def change_receiver_before_enter():
                state['DC'] = '00'
                return '145.9'

            with patch('builtins.input', side_effect=change_receiver_before_enter):
                self.assertEqual(yac._frequency_entry(ROOT, radio, 'en'), 'Radio Error')
            state['DC'] = '01'
            self.assertEqual(writes, ['SB1;', 'DC01;', 'FC00433500000;'])
            keys = iter(['up', 'up', '\r'])
            setting_selector.vfo(yac, ROOT, radio, 'en', lambda: next(keys), SimpleNamespace(lost=False))
        self.assertIn('Receiver Selection help', output.getvalue())
        self.assertEqual(writes[-3:], ['DC00;', 'FT1;', 'FR1;'])

    def test_ts2000_attenuator_toggles_without_opening_a_selector(self):
        radio = find_rad.RadioConnection(None, 'COM8', 9600, 'CAT', '019', 'Kenwood TS-2000')
        with (
            patch.object(yac, '_cat_exchange',
                         side_effect=['RA0000;', '', 'RA0700;', 'RA0700;',
                                      'RA0700;', '', 'RA0000;', 'RA0000;']) as cat,
            patch.object(chat_int, 'show_response') as show,
        ):
            for message in ('Attenuator On', 'Attenuator Off'):
                verify_settings.select(yac, ROOT, radio, 'en', 'attenuator', None, None, 'h072')
                show.assert_called_with(message)
        writes = [call.args[1] for call in cat.call_args_list if call.args[1] != 'RA;']
        self.assertEqual(writes, ['RA01;', 'RA00;'])

    def test_ts2000_band_uses_native_steps_and_reports_radio_readback(self):
        radio = find_rad.RadioConnection(None, 'COM8', 9600, 'CAT', '019', 'Kenwood TS-2000')
        frequency, mode = 7_100_000, '1'
        control = 'DC00;'

        def exchange(_radio, command):
            nonlocal frequency, mode
            if command in {'BU;', 'BD;'}:
                frequency, mode = (14_210_000, '2') if command == 'BU;' else (7_100_000, '1')
                return ''
            return {'DC;': control, 'SA;': 'SA0000000;', 'FR;': 'FR1;',
                    'IF;': f'IF{frequency:011d}0010+00000000000{mode}0000000;',
                    'FB;': f'FB{frequency:011d};', 'MD;': f'MD{mode};'}[command]

        with patch.object(yac, '_cat_exchange', side_effect=exchange) as cat:
            self.assertIn('14.21 USB', yac._band_change(ROOT, radio, 'en', 1))
            self.assertIn('7.1 LSB', yac._band_change(ROOT, radio, 'en', -1))
            cat.assert_any_call(radio, 'BU;')
            cat.assert_any_call(radio, 'BD;')
            control = 'DC01;'
            cat.reset_mock()
            self.assertEqual(yac._band_change(ROOT, radio, 'en', 1), 'Band Error')
            cat.assert_called_once_with(radio, 'DC;')

    def test_shared_cat_id_keeps_ts480_and_qmx_controls_distinct(self):
        qmx = find_rad.RadioConnection(None, 'COM7', 9600, 'CAT', '020', 'QMX+')
        qmx.qmx_firmware = '1_03_000QMX+'
        ts480 = find_rad.RadioConnection(None, 'COM8', 9600, 'CAT', '020', 'TS-480SAT')
        ts480._ts480_variant = '1'
        self.assertEqual(verify_settings.catalog(ROOT, qmx, yac)['rf_gain']['maximum'], 99)
        self.assertIsNone(cw_control.Settings(yac, ROOT, qmx, 'speed').spec)
        self.assertEqual(verify_settings.catalog(ROOT, ts480, yac)['rf_gain']['maximum'], 100)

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
                    'IF;': f'IF{frequency}0010+00000000000{mode}1000000;',
                    'MD;': f'MD{mode};', 'SM0;': 'SM00012;'}[command]

        with patch.object(yac, '_cat_exchange', side_effect=exchange) as cat:
            self.assertEqual(yac._dispatch(ROOT, radio, 'en', 'w', None), 'Main B S 12 7.1 USB, TX Main')
            self.assertEqual(yac._set_frequency(ROOT, radio, 'en', '145.5'), '145.5')
            self.assertTrue(yac._set_mode(radio, '4'))
            cat.assert_any_call(radio, 'FB00145500000;')
            control = 'DC01;'
            cat.reset_mock()
            self.assertFalse(yac._set_mode(radio, '2'))
            yac._set_frequency(ROOT, radio, 'en', '7.1', '145.5')
            self.assertTrue(all(call.args[1] == 'DC;' for call in cat.call_args_list))
