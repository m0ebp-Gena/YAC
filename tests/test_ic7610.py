"""IC-7610 discovery and control using simulated CI-V frames."""
import unittest
import io
from contextlib import redirect_stdout
from pathlib import Path

import yac
from modules import find_rad, gain_control, setting_selector, verify_settings
from tests.test_icom_7300 import IcomSerial


ROOT = Path(__file__).resolve().parents[1]


class IC7610Serial(IcomSerial):
    attenuator = 0
    dualwatch = 0

    def __init__(self, address):
        super().__init__(address)
        self.gain = [40, 80]

    def write(self, packet):
        command, data = packet[4], packet[5:-1]
        af_gain = command == 0x14 and data[:1] == b'\x01'
        if not af_gain and command not in (0x07, 0x11, 0x25, 0x26, 0x29):
            return super().write(packet)
        self.writes.append(packet)
        if af_gain and len(data) == 1:
            reply = b'\x14\x01' + bytes.fromhex(f'{self.gain[self.vfo]:04d}')
        elif af_gain and len(data) == 3:
            self.gain[self.vfo] = int(data[1:].hex())
            reply = b'\xfb'
        elif command == 0x07 and data == b'\xd2':
            reply = bytes((0x07, 0xD2, self.vfo))
        elif command == 0x07 and data in (b'\xd0', b'\xd1'):
            self.vfo = data[0] - 0xD0
            reply = b'\xfb'
        elif command == 0x07 and data == b'\xc2':
            reply = bytes((0x07, 0xC2, self.dualwatch))
        elif command == 0x07 and data in (b'\xc2\x00', b'\xc2\x01'):
            self.dualwatch = data[1]
            reply = b'\xfb'
        elif command == 0x25 and data in (b'\x00', b'\x01'):
            reply = b'\x25' + data + yac._civ_frequency_bytes(self.frequencies[data[0]])
        elif command == 0x26 and data in (b'\x00', b'\x01'):
            reply = b'\x26' + data + bytes((self.modes[data[0]], 0, self.filters[data[0]]))
        elif command == 0x29 and data in (b'\x00\x15\x02', b'\x01\x15\x02'):
            meter = b'\x01\x20' if data[0] == 0 else b'\x00\x00'
            reply = b'\x29' + data + meter
        elif command == 0x29 and data[1:3] == b'\x14\x01':
            if len(data) == 3:
                reply = b'\x29' + data + bytes.fromhex(f'{self.gain[data[0]]:04d}')
            elif len(data) == 5:
                self.gain[data[0]] = int(data[3:].hex())
                reply = b'\xfb'
            else:
                raise AssertionError(packet.hex())
        elif command == 0x11 and not data:
            reply = bytes((0x11, self.attenuator))
        elif command == 0x11 and len(data) == 1:
            self.attenuator = data[0]
            reply = b'\xfb'
        else:
            raise AssertionError(packet.hex())
        self.buffer.extend(bytes((0xFE, 0xFE, 0xE0, self.address)) + reply + b'\xfd')
        return len(packet)


class IC7610Tests(unittest.TestCase):
    def setUp(self):
        self.serial = IC7610Serial(0x98)
        self.radio = find_rad.RadioConnection(self.serial, 'mock7610', 19200,
                                             'CI-V', 'IC-7610', 'IC-7610', civ_address=0x98)

    def test_discovery_and_main_sub_readback(self):
        result = find_rad._probe_civ(self.serial, [19200], [0x98])
        self.assertEqual(result[1:4:2], (0x98, '98'))
        self.assertEqual(find_rad.CI_V_MODELS[result[3]], 'IC-7610')
        self.assertEqual(yac._radio_status(ROOT, self.radio, 'en'), 'S 9 7.159123 LSB')
        self.assertEqual(yac._icom_active_vfo(self.radio), 0)
        self.assertTrue(yac._icom_select_vfo(ROOT, self.radio, 'en', selected=1).startswith('Sub '))
        self.assertEqual(yac._icom_active_vfo(self.radio), 1)
        self.assertEqual(yac._set_frequency(ROOT, self.radio, 'en', '18.118'), '18.118')
        self.assertEqual(self.serial.frequencies, [7159123, 18118000])

    def test_attenuator_covers_documented_range_and_wraps(self):
        self.serial.attenuator = 0x42
        self.assertEqual(verify_settings.cycle(yac, ROOT, self.radio, 'en', 'attenuator'), 'ATT 45 dB')
        self.assertEqual(self.serial.attenuator, 0x45)
        self.assertEqual(verify_settings.cycle(yac, ROOT, self.radio, 'en', 'attenuator'), 'ATT off')
        self.assertEqual(verify_settings.cycle(yac, ROOT, self.radio, 'en', 'attenuator'), 'ATT 3 dB')

    def test_dualwatch_is_confirmed_and_both_receivers_are_reported(self):
        self.serial.vfo = 1
        output = io.StringIO()
        with redirect_stdout(output):
            setting_selector.vfo(yac, ROOT, self.radio, 'en',
                                 iter(['h', 'd', 'h', 'up', '\r']).__next__, None)
        self.assertIn('Open Dualwatch', output.getvalue())
        self.assertIn('Dualwatch Off', output.getvalue())
        self.assertEqual(self.serial.dualwatch, 1)
        self.assertEqual(self.serial.vfo, 1)
        self.assertEqual(yac._radio_status(ROOT, self.radio, 'en').splitlines(), [
            'Control Sub', 'Main S 9 7.159123 LSB', 'Sub S 0 14.185 USB',
        ])
        commands = [frame[4:-1] for frame in self.serial.writes]
        self.assertEqual([c for c in commands if c.startswith(b'\x07\xc2') and len(c) > 2],
                         [b'\x07\xc2\x01'])
        self.assertNotIn(b'\x07\xd0', commands)
        self.assertNotIn(b'\x07\xd1', commands)
        gain_control.adjust(yac, ROOT, self.radio, 'en', 'a', direction=1)
        self.assertEqual(self.serial.gain[0], 40)
        self.assertGreater(self.serial.gain[1], 80)
        self.assertEqual(self.serial.vfo, 1)
        self.assertIn(b'\x29\x01\x14\x01\x00\x88', [frame[4:-1] for frame in self.serial.writes])

    def test_main_sub_shortcuts_select_without_enter(self):
        with redirect_stdout(io.StringIO()):
            for key, target in (('s', 1), ('m', 0), ('m', 0)):
                setting_selector.vfo(yac, ROOT, self.radio, 'en', iter([key]).__next__, None)
                self.assertEqual(self.serial.vfo, target)
        commands = [frame[4:-1] for frame in self.serial.writes]
        self.assertEqual([c for c in commands if c in (b'\x07\xd0', b'\x07\xd1')],
                         [b'\x07\xd1', b'\x07\xd0'])

    def test_dualwatch_back_discards_choice_and_is_absent_on_ic7300(self):
        with redirect_stdout(io.StringIO()):
            setting_selector.vfo(yac, ROOT, self.radio, 'en',
                                 iter(['d', 'up', 'b', '\r']).__next__, None)
        self.assertFalse(self.serial.dualwatch)
        self.assertNotIn(b'\x07\xc2\x01', [frame[4:-1] for frame in self.serial.writes])
        serial = IcomSerial(0x94)
        radio = find_rad.RadioConnection(serial, 'mock7300', 19200,
                                         'CI-V', 'IC-7300', 'IC-7300', civ_address=0x94)
        output = io.StringIO()
        with redirect_stdout(output):
            setting_selector.vfo(yac, ROOT, radio, 'en',
                                 iter(['h', 'd', '\r']).__next__, None)
        self.assertNotIn('Dualwatch', output.getvalue())
        self.assertIn('Invalid', output.getvalue())
