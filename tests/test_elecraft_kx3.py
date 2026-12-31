"""Receive-only KX3 bench checks. Never open a physical serial port."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import tempfile
import json

import yac
from modules import elecraft_kx3, find_rad

ROOT = Path(__file__).resolve().parents[1]


class KX3Tests(TestCase):
    def test_session_stays_read_only_through_quit_and_reports_private_build(self):
        from modules import chat_int, lang_sel, radio_power
        self.radio.serial = Mock()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'release.json').write_text(json.dumps({'tag': 'v001-2026-12-25-r2', 'private_for': 'BB'}))
            (root / 'yac.ini').write_text('[yac]\nname=Tester\nlang=en\ndebug=false\n')
            with patch.object(yac, 'project_root', return_value=root), \
                 patch.object(yac, 'connect_radio', return_value=self.radio), \
                 patch.object(yac, '_cat_exchange', side_effect=lambda r, cmd: self.answers[cmd]), \
                 patch.object(lang_sel, 'read_key', side_effect=list('wvgtedvvbbqy')), \
                 patch.object(chat_int, 'show_response') as show, patch.object(chat_int, 'show_request'), \
                 patch.object(chat_int, 'show_prompt'), patch.object(chat_int, 'show_goodbye'), \
                 patch.object(radio_power, 'setting', return_value='stop'), \
                 patch.object(radio_power, 'power_off') as power_off:
                self.assertEqual(yac._main([]), 0)
                results = [item.args[0] for item in show.call_args_list]
                self.assertTrue(any('Private 25 Dec 2026 BB' in line.splitlines() for line in results))
                self.assertTrue(any('14.236' in line for line in results))
                self.assertTrue(any('03.02' in line for line in results))
                power_off.assert_not_called()
                self.radio.serial.write.assert_not_called()

    def setUp(self):
        self.radio = find_rad.RadioConnection(None, 'COM9', 38400, 'CAT', 'kx3', 'Elecraft KX3')
        self.answers = {'FA;': 'FA00014236000;', 'MD;': 'MD2;', 'SM;': 'SM0009;', 'SB;': 'SB1;',
                        'RVM;': 'RVM03.02;', 'PA;': 'PA1;', 'RA;': 'RA00;', 'FT;': 'FT1;', 'LK;': 'LK0;'}

    def test_identify_and_recheck(self):
        port = SimpleNamespace(port='COM9', baudrate=38400)
        with patch.object(find_rad, '_exchange', side_effect=[b'FA00014236000;', b'ID017;',
                          b'OM A-F-------02;', b'ID017;', b'OM A---------01;']), self.assertLogs('yac', 'DEBUG') as log:
            self.assertEqual(find_rad._probe_cat(port, [38400]), (38400, 'kx3', '00014236000'))
            self.assertEqual(find_rad._cat_model_id(port), 'kx2')
        for text in ('COM9', '38400', 'ID017;', 'OM A-F-------02;'):
            self.assertIn(text, log.output[0])
        self.assertEqual(find_rad._cat_model_name('kx3', port), 'Elecraft KX3')
        self.assertEqual(self.radio.manufacturer_key, 'elecraft')
        self.assertFalse(elecraft_kx3.is_trial(find_rad.RadioConnection(None, 'COM9', 38400, 'CAT', 'kx2', 'Elecraft KX2')))

    def test_live_readback_and_block_changes(self):
        def reply(radio, command):
            self.assertIs(radio, self.radio)
            self.assertIn(command, elecraft_kx3.READS)
            return self.answers[command]

        def press(key):
            return elecraft_kx3.control(yac, ROOT, self.radio, 'en', key, Mock(), Mock(), Mock())

        with patch.object(yac, '_cat_exchange', side_effect=reply) as exchange:
            status = press('w')
            for part in ('VFO A', '14.236', 'USB', 'S 9', 'Dualwatch On'):
                self.assertIn(part, status)
            self.answers.update({'FA;': 'FA00007030000;', 'MD;': 'MD3;', 'SB;': 'SB0;', 'SM;': '?;'})
            self.assertIn('7.03 CW', press('w'))
            self.assertNotIn('Dualwatch On', press('w'))
            state = press('v')
            for part in ('03.02', 'preamp on', 'ATT off', 'Split On', 'Lock Off'):
                self.assertIn(part, state)
            self.answers['PA;'] = '?;'
            self.assertNotIn('preamp', press('v'))
            self.answers['FA;'] = '?;'
            self.assertIn('Radio Error', press('w'))
            exchange.reset_mock()
            for key in ('e', 'm', 't', 'g', 'p', 'up', '.', 'k', 'x', 'a'):
                self.assertEqual(press(key), 'Read Only')
                self.assertEqual(yac._dispatch(ROOT, self.radio, 'en', key, None), 'Read Only')
            exchange.assert_not_called()

    def test_cat_rejects_setters_even_if_called_directly(self):
        self.radio.serial = Mock()
        for command in ('TX;', 'FA00014236000;', 'FA;TX;', 'PS0;', 'K31;', 'MD2;', 'LK1;', 'SWT01;'):
            self.assertEqual(yac._cat_exchange(self.radio, command), '')
        self.radio.serial.write.assert_not_called()

    def test_diagnostic_shortcuts(self):
        decoders = Mock()
        with patch.object(yac, '_debug_control') as debug, patch('modules.chat_int.show_response'):
            for key, subkey in [('s', 'j'), ('d', 'v'), ('d', 'f'), ('s', 'u')]:
                elecraft_kx3.control(yac, ROOT, self.radio, 'en', key, iter([subkey]).__next__, Mock(), decoders)
            debug.assert_called_once()
            decoders.verify_decoders.assert_called_once()
            decoders.control.assert_not_called()
