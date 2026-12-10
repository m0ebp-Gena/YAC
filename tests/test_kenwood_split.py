from pathlib import Path
from types import SimpleNamespace
import unittest

from modules import offset_control, split_control
import yac


ROOT = Path(__file__).resolve().parents[1]


class Kenwood:
    def __init__(self, model):
        self.model_id = model
        self.protocol = 'CAT'
        self.radio_id_path = Path('rad_cmds/kenwood/CAT/models') / model
        self._ts480_variant = '1'
        self.values = dict(FR='0', FT='0', FA='00007100000', FB='00014000000', RT='0', XT='0')
        self.modes = ['1', '2']
        self.offset = 0
        self.scan = '0'
        self.dc = '00'
        self.satellite = '0'
        self.commands = []
        self.reject = None

    def exchange(self, radio, command):
        self.commands.append(command)
        key, value = command[:2], command[2:-1]
        side = int(self.values['FR'])
        if key == 'DC':
            return f'DC{self.dc};'
        if key == 'SA':
            return f'SA{self.satellite}000000;'
        if key == 'IF':
            v = self.values
            step_and_offset = f'0010{self.offset:+06d}' if self.model_id == '019' else f'     {self.offset:+05d}'
            return (f"IF{v['FA' if side == 0 else 'FB']}{step_and_offset}{v['RT']}{v['XT']}"
                    f"0000{self.modes[side]}0{self.scan}{int(v['FR'] != v['FT'])}0000;")
        if key == 'DA':
            return 'DA0;' if not value else ''
        if key == 'MD':
            if value:
                self.modes[side] = value
            return f'MD{self.modes[side]};'
        if key in {'RU', 'RD', 'RC'}:
            self.offset = 0 if key == 'RC' else self.offset + int(value) * (1 if key == 'RU' else -1)
            return ''
        if command == self.reject:
            return '?;'
        if value:
            self.values[key] = value
            if key == 'FR':
                self.values['FT'] = value
        return key + self.values[key] + ';'


class KenwoodSplitTests(unittest.TestCase):
    def backend(self, radio):
        return SimpleNamespace(_cat_exchange=radio.exchange, _read_label=yac._read_label,
                               _radio_error=yac._radio_error, _offset_label=yac._offset_label)

    def test_split_on_and_off_in_both_models(self):
        for model in ('019', '020', '023'):
            with self.subTest(model=model):
                radio = Kenwood(model)
                api = self.backend(radio)
                backend = split_control._backend(api, ROOT, radio).prepare()
                self.assertFalse(backend.on)
                self.assertTrue(all(len(c) == 3 for c in radio.commands))
                self.assertEqual(backend.enable(7_105_000), (True, 7_105_000))
                self.assertEqual(radio.modes, ['1', '1'])
                self.assertEqual(radio.values['FA'], '00007100000')
                self.assertEqual(split_control.report(api, ROOT, radio, 'en'), 'Split On, RX 7.1 MHz, TX 7.105 MHz')
                self.assertTrue(split_control._backend(api, ROOT, radio).prepare().off())
                self.assertEqual(radio.values['FT'], '0')

    def test_rejected_split_recovers_other_frequency_and_mode(self):
        radio = Kenwood('023')
        radio.reject = 'FT1;'
        backend = split_control._backend(self.backend(radio), ROOT, radio).prepare()
        self.assertEqual(backend.enable(7_105_000), (False, 7_105_000))
        self.assertTrue(backend.restored)
        self.assertEqual(radio.values['FB'], '00014000000')
        self.assertEqual(radio.values['FR'], radio.values['FT'])
        self.assertEqual(radio.modes, ['1', '2'])

    def test_offset_read_move_clear_and_scan_guard(self):
        radio = Kenwood('023')
        api = self.backend(radio)
        self.assertIn('0', offset_control.verify(api, ROOT, radio, 'en'))
        self.assertEqual(radio.commands, ['IF;'])
        self.assertIn('10', offset_control.kenwood_adjust(api, ROOT, radio, 'en', 1, 1))
        self.assertEqual((radio.values['RT'], radio.values['XT'], radio.offset), ('0', '1', 10))
        radio.values['XT'] = '0'
        offset_control.kenwood_adjust(api, ROOT, radio, 'en', 2, 1)
        self.assertEqual((radio.values['RT'], radio.values['XT'], radio.offset), ('0', '0', 0))
        radio.scan = '1'
        radio.commands.clear()
        self.assertEqual(offset_control.kenwood_adjust(api, ROOT, radio, 'en', 1, 1), 'Radio Error')
        self.assertEqual(radio.commands, ['IF;'])

    def test_ts2000_vhf_fm_split_and_five_digit_offset(self):
        radio = Kenwood('019')
        radio.values['FA'] = '00145600000'
        radio.modes[0] = '4'
        api = self.backend(radio)
        backend = split_control._backend(api, ROOT, radio).prepare()
        self.assertEqual(backend.enable(-600_000), (True, 145_000_000))
        self.assertTrue(split_control._backend(api, ROOT, radio).prepare().off())
        radio.offset = -12_340
        self.assertIn('12350', offset_control.kenwood_adjust(api, ROOT, radio, 'en', 0, -1))
        self.assertEqual(radio.offset, -12_350)

    def test_ts2000_refuses_sub_transmit_and_satellite_without_writes(self):
        radio = Kenwood('019')
        api = self.backend(radio)
        for control, satellite, expected in [('10', '0', ['DC;']), ('00', '1', ['DC;', 'SA;'])]:
            with self.subTest(control=control, satellite=satellite):
                radio.dc, radio.satellite = control, satellite
                radio.commands.clear()
                self.assertEqual(split_control.report(api, ROOT, radio, 'en'), 'Radio Error')
                self.assertEqual(radio.commands, expected)
                radio.commands.clear()
                self.assertEqual(offset_control.kenwood_adjust(api, ROOT, radio, 'en', 0, 1), 'Radio Error')
                self.assertEqual(radio.commands, expected)


if __name__ == '__main__':
    unittest.main()
