from types import SimpleNamespace
import unittest

from modules import qmx_control


class QmxBandTests(unittest.TestCase):
    def test_normal_band_defaults_and_last_frequency_per_vfo(self):
        radio = SimpleNamespace()
        frequencies = {'FA': 14_190_000, 'FB': 14_200_000}
        side = '0'
        commands = []
        bounds = {
            'Frequency min.[5]': 14_000_000, 'Frequency max.[5]': 14_350_000,
            'Frequency min.[6]': 18_068_000, 'Frequency max.[6]': 18_168_000,
        }

        def exchange(_radio, command):
            commands.append(command)
            if command == 'TQ;':
                return 'TQ0;'
            if command == 'FR;':
                return f'FR{side};'
            if command.startswith('MMBand config.|'):
                value = bounds.get(command.split('|')[1][:-1])
                return f'MM{value};' if value else '?;'
            name, argument = command[:2], command[2:-1]
            if argument:
                frequencies[name] = int(argument)
                return ''
            return f'{name}{frequencies[name]:011d};'

        self.assertTrue(qmx_control.change_band(exchange, radio, 1))
        self.assertEqual(frequencies['FA'], 18_118_000)
        frequencies['FA'] = 18_123_000  # User retuned after entering the band.
        self.assertTrue(qmx_control.change_band(exchange, radio, -1))
        self.assertEqual(frequencies['FA'], 14_190_000)
        side = '1'
        self.assertTrue(qmx_control.change_band(exchange, radio, 1))
        self.assertEqual(frequencies['FB'], 18_118_000)
        side = '0'
        self.assertTrue(qmx_control.change_band(exchange, radio, 1))
        self.assertEqual(frequencies['FA'], 18_123_000)
        self.assertFalse(any('Frequency center' in command or command.startswith('MD') for command in commands))

class QmxSplitTests(unittest.TestCase):
    def setUp(self):
        self.route = '1'
        self.freq = {'FA': 14_050_000, 'FB': 14_060_000}
        self.commands = []
        self.reject_split = False
        self.radio = SimpleNamespace(qmx_firmware='1_02_009QMX')
        self.api = SimpleNamespace(_cat_exchange=self.exchange)

    def exchange(self, _radio, command):
        self.commands.append(command)
        replies = {
            'SP;': 'SP1;' if self.route == '2' else 'SP0;',
            'FR;': 'FR1;' if self.route == '1' else 'FR0;',
            'FT;': 'FT0;' if self.route == '0' else 'FT1;',
            'TQ;': 'TQ0;',
            'MMBand config.|Frequency min.[5];': 'MM14000000;',
            'MMBand config.|Frequency max.[5];': 'MM14350000;',
        }
        if command in replies:
            return replies[command]
        if command.startswith('MM'):
            return '?;'
        if command == 'IF;':
            vfo = 'FB' if self.route == '1' else 'FA'
            return f"IF{self.freq[vfo]:011d}     +0000000000300{int(self.route == '2')}000 ;"
        if command == 'SP1;':
            if not self.reject_split:
                self.route = '2'
            return ''
        if command in ('FR0;', 'FR1;'):
            self.route = command[2]
            return ''
        key, digits = command[:2], command[2:-1]
        if digits:
            self.freq[key] = int(digits)
            return ''
        return f'{key}{self.freq[key]:011d};'

    def test_enabling_from_b_keeps_receive_frequency(self):
        split = qmx_control.Split(self.api, self.radio).prepare()
        self.assertEqual(self.commands, ['SP;', 'FR;', 'FT;', 'FB;'])
        self.assertEqual(split.enable(14_061_000), (True, 14_061_000))
        self.assertEqual((self.route, self.freq), ('2', {'FA': 14_060_000, 'FB': 14_061_000}))
        self.assertTrue(qmx_control.Split(self.api, self.radio).prepare().off())
        self.assertEqual(self.route, '0')
        self.assertEqual(self.freq['FA'], 14_060_000)

    def test_rejected_split_restores_both_vfos_and_routing(self):
        self.reject_split = True
        split = qmx_control.Split(self.api, self.radio).prepare()
        self.assertEqual(split.enable(14_061_000), (False, 14_061_000))
        self.assertTrue(split.restored)
        self.assertEqual((self.route, self.freq), ('1', {'FA': 14_050_000, 'FB': 14_060_000}))

    def test_cross_band_target_does_not_change_radio(self):
        split = qmx_control.Split(self.api, self.radio).prepare()
        with self.assertRaises(ValueError):
            split.enable(18_100_000)
        self.assertTrue(all(command.endswith(';') for command in self.commands))
        self.assertNotIn('SP1;', self.commands)
        self.assertEqual(self.freq, {'FA': 14_050_000, 'FB': 14_060_000})
