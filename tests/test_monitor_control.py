from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yac
from modules import monitor_control

ROOT = Path(__file__).resolve().parents[1]


class MonitorControlTests(unittest.TestCase):
    def test_yaesu_reads_off_then_toggles_and_adjusts_with_readback(self):
        radio = SimpleNamespace(manufacturer_key='yaesu', model_id='0761')
        state = {'switch': 0, 'level': 32}
        writes = []

        def exchange(_radio, command):
            if command == 'ML0;':
                return f"ML0{state['switch']:03d};"
            if command == 'ML1;':
                return f"ML1{state['level']:03d};"
            writes.append(command)
            state['switch' if command[2] == '0' else 'level'] = int(command[3:-1])
            return ''

        with patch.object(yac, '_cat_exchange', side_effect=exchange), \
             patch.object(monitor_control.chat_int, 'show_response') as show:
            monitor_control.control(yac, ROOT, radio, 'en', iter(['n', '.', ',', 'n', '\r']).__next__,
                                    SimpleNamespace(lost=False))
        self.assertEqual(writes, ['ML0001;', 'ML1033;', 'ML1032;', 'ML0000;'])
        self.assertEqual([call.args[0] for call in show.call_args_list],
                         ['Monitor Off', 'Monitor On 32', 'Monitor On 33', 'Monitor On 32', 'Monitor Off'])

    def test_monitor_off_adjustment_does_not_change_radio(self):
        radio = SimpleNamespace(manufacturer_key='yaesu', model_id='0840')
        with patch.object(yac, '_cat_exchange', return_value='ML0000;') as exchange, \
             patch.object(monitor_control.chat_int, 'show_response'):
            monitor_control.control(yac, ROOT, radio, 'en', iter(['.', '\r']).__next__,
                                    SimpleNamespace(lost=False))
        self.assertEqual([call.args[1] for call in exchange.call_args_list], ['ML0;', 'ML0;'])

    def test_icom_uses_separate_switch_and_bcd_level(self):
        radio = SimpleNamespace(manufacturer_key='icom', model_id='ic-7300mk2')
        switch, level = monitor_control.profile(yac, radio)
        self.assertEqual(switch['set'], '16 45')
        self.assertEqual((level['set'], level['encoding']), ('14 15', 'bcd'))

    def test_kenwood_zero_level_toggle_remembers_last_setting(self):
        radio = SimpleNamespace(manufacturer_key='kenwood', model_id='023')
        read = Mock(side_effect=['010', '010', '000', '000', '010'])
        with patch.object(monitor_control.verify_settings, 'read', read), \
             patch.object(monitor_control.verify_settings, '_write', return_value=True) as write, \
             patch.object(monitor_control.chat_int, 'show_response'):
            monitor_control.control(yac, ROOT, radio, 'en', iter(['n', 'n', '\r']).__next__,
                                    SimpleNamespace(lost=False))
        self.assertEqual([call.args[3] for call in write.call_args_list], ['000', '010'])
