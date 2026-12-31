"""Receive-only JS8 integration and accessible keyboard navigation."""
import json
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from modules import js8_receive
from modules.decoder_control import DecoderManager


class JS8Tests(unittest.TestCase):
    def test_receive_only_switches(self):
        sent = []
        def command(line):
            sent.append(line)
            return b'OK js8\n' if line == 'CHAT_ENTER js8' else b'OK\n'
        js8_receive.enter(command)
        self.assertEqual(sent[0], 'CHAT_ENTER js8')
        self.assertEqual(len(sent), 8)
        self.assertTrue(all(line.startswith('CHAT_JS8 ARM ') and line.endswith(' 0') for line in sent[1:-1]))
        self.assertTrue(sent[-1].startswith('CHAT_JS8 SET '))
        settings = json.loads(sent[-1].split(' ', 2)[2])
        self.assertTrue(settings['filter_on'])
        self.assertEqual(settings['rx_speeds'], 31)
        centre = settings['filter_center']
        half = settings['filter_width'] // 2
        self.assertEqual((centre - half, centre + half), (100, 3000))
        with self.assertRaises(RuntimeError):
            js8_receive.enter(lambda line: b'ERR unsupported')

    def test_text_and_call(self):
        session = Mock()
        session.command.return_value = json.dumps(dict(mode='js8', sending=False, new=[
            {'from': 'K1ABC', 'text': 'K1ABC: CQ  '}, {'from': 'G3ABC', 'text': 'HELLO\nWORLD'}]))
        self.assertEqual(list(js8_receive.messages(session)), ['K1ABC: CQ', 'G3ABC: HELLO WORLD'])
        session.command.assert_called_once_with('CHAT_STATE')

    def test_listening_keys(self):
        watch = SimpleNamespace(lost=False)
        manager = Mock(radio=SimpleNamespace(_yac_connection_watch=watch))
        manager.ft_tune_preset.return_value = ('14.078', None)
        manager.label.side_effect = lambda token: token
        manager.start.side_effect = lambda kind: setattr(manager, 'session', Mock()) or 'Started'
        manager.stop.side_effect = lambda: setattr(manager, 'session', None)
        keys = iter(['h', ',', ',', '.', '\r', 'g', '4', 's', 's', 'b'])
        def read(idle):
            idle()
            return next(keys)
        with patch.object(js8_receive, 'messages', return_value=['One', 'Two']), \
             patch.object(js8_receive.chat_int, 'show_response') as show, \
             patch.object(js8_receive.help_int, 'get_help', return_value='Help'):
            js8_receive.control(manager, read)
        manager.ft_tune_preset.assert_called_once_with('JS8')
        manager.ft_band_control.assert_called_once_with(read, watch, kind='j')
        manager.ft_select_band.assert_called_once_with('4', kind='j')
        replies = [c.args[0] for c in show.call_args_list]
        self.assertEqual(replies[1:7], ['One', 'Two', 'Help', 'Two', 'One', 'Two'])
        self.assertIsNone(manager.session)

    def test_band_change_does_not_start_wspr(self):
        manager = Mock()
        manager.tune_decoder_preset.return_value = '7.078'
        DecoderManager.tune_decoder_band(manager, '7.078', 'j', '14.078')
        manager.stop.assert_called_once()
        manager.start.assert_called_once_with('j', clear=False)
