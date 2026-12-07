from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from modules import radio_power


class RadioPowerTests(unittest.TestCase):
    def test_existing_settings_keep_their_quit_preference(self):
        for stored, expected in (('off', 'off'), ('start', 'off'),
                                 ('stop', 'stop'), ('both', 'stop')):
            with self.subTest(stored=stored):
                self.assertEqual(radio_power.setting({'radio_power': stored}), expected)

    def test_quit_sends_model_specific_shutdown(self):
        for protocol, model, address, packet in (
            ('CI-V', 'IC-7300', 0x94, bytes.fromhex('FE FE 94 E0 18 00 FD')),
            ('CAT', '0840', None, b'PS0;'),
            ('CAT', 'kx2', None, b'PS0;'),
            ('CAT', '020', None, b'PS0;'),
            ('CAT', '023', None, b'PS9;'),
            ('CAT', '019', None, b'PS0;'),
            ('CAT', 'unknown', None, None),
        ):
            with self.subTest(model=model):
                radio = SimpleNamespace(
                    is_dummy=False, protocol=protocol, model_id=model, civ_address=address,
                    model_name=model, port='COM9', usb_identity='', serial=MagicMock(),
                )
                radio_power.power_off(radio)
                if packet:
                    radio.serial.write.assert_called_once_with(packet)
                else:
                    radio.serial.write.assert_not_called()

    def test_qmx_shutdown_requires_firmware_with_ps_support(self):
        for firmware, supported in (('1_03_002QMX', False), ('1_04_001QMX', True),
                                    ('1_04_000QMX+', True)):
            with self.subTest(firmware=firmware):
                radio = SimpleNamespace(
                    is_dummy=False, protocol='CAT', model_id='020', civ_address=None,
                    model_name='QRP Labs QMX', port='COM9', usb_identity='',
                    serial=MagicMock(), qmx_firmware=firmware,
                )
                radio_power.power_off(radio)
                self.assertEqual(radio.serial.write.call_count, int(supported))

if __name__ == '__main__':
    unittest.main()
