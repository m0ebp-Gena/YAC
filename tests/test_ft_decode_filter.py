from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from modules.nexus_ft8 import NexusReceive
from modules.decoder_control import DecoderManager
from modules.ft_decode_filter import distance_settings, grid_center, message_distance
import yac


ROOT = Path(__file__).resolve().parents[1]


class FTDecodeFilterTests(unittest.TestCase):
    def test_distance_uses_the_grid_and_excludes_acknowledgements(self):
        origin = grid_center('io83ps')
        self.assertEqual(grid_center('IO83PS'), origin)
        self.assertIsNone(grid_center('IO83ZZ'))
        self.assertAlmostEqual(message_distance('CQ DX W1AW FN31', origin), 5211, delta=10)
        self.assertAlmostEqual(message_distance('CQ W1AW JJ01', grid_center('JJ00')), 111.195, places=3)
        self.assertLess(message_distance('M0AAA G4BBB R IO91', origin), 400)
        self.assertIsNone(message_distance('M0AAA W1AW RR73', origin))
        self.assertIsNone(message_distance('CQ W1AW', origin))

    def test_selector_filters_the_same_history_in_kilometres_or_miles(self):
        manager = DecoderManager(yac, ROOT, None, 'en')
        manager.ft_origin = grid_center('IO83PS')
        manager.ft_buffer.extend([
            ('CQ DX W1AW FN31', 'far CQ'),
            ('CQ G4BBB IO91', 'near CQ'),
            ('CQ G4BBB', 'CQ without locator'),
            ('M0AAA JA1ABC PM95', 'far reply'),
            ('M0AAA W1AW RR73', 'acknowledgement'),
        ])
        self.assertEqual(manager.review(kind='f')[0], 'acknowledgement')
        self.assertEqual(manager.review(0, kind='f')[0], 'far CQ 5211 km.')
        with patch.object(yac, '_read_settings', return_value={'ft_distance': '4000', 'ft_distance_unit': 'miles'}), \
             patch.object(yac, '_set_yac_value'), \
             patch('modules.chat_int.show_response') as show, patch('modules.chat_int.show_done'):
            manager.ft_filter_control(iter(['up', 'b']).__next__)
            self.assertEqual(manager.ft_lines(), ['far CQ 3238 miles.', 'near CQ 172 miles.',
                                                  'CQ without locator'])
            manager.ft_filter_control(iter(['.', 'b']).__next__)
            show.assert_any_call('Over 4000 miles')
            self.assertEqual(manager.ft_lines(), ['far reply 5859 miles.'])
            self.assertEqual(manager.review(kind='f')[0], 'far reply 5859 miles.')
            manager.ft_filter_control(iter(['.', 'b']).__next__)
        self.assertEqual(manager.ft_lines(), ['far CQ 3238 miles.', 'near CQ 172 miles.',
                                              'CQ without locator', 'far reply 5859 miles.',
                                              'acknowledgement'])

    def test_distance_setting_defaults_and_validation(self):
        self.assertEqual(distance_settings({}), (2000, 'km'))
        for unit in ('mi', 'miles', 'MILES'):
            self.assertEqual(distance_settings({'ft_distance_unit': unit}), (2000, 'mi'))
        for settings in ({'ft_distance': 'nan'}, {'ft_distance': '0'}, {'ft_distance_unit': 'yards'}):
            with self.assertRaises(ValueError):
                distance_settings(settings)

    def test_country_filter_combines_with_cq_and_preserves_the_previous_choice(self):
        manager = DecoderManager(yac, ROOT, None, 'en')
        manager.ft_buffer.extend([
            ('CQ GW4ABC IO81', 'Welsh CQ'),
            ('CQ GM4ABC IO75', 'Scottish CQ'),
            ('CQ W1AW FN31', 'US CQ'),
            ('CQ N1ABC FN31', 'Another US CQ'),
            ('GW4ABC K1ABC RR73', 'US sign-off to Wales'),
            ('W1AW GM4ABC RR73', 'Scottish sign-off'),
        ])
        with patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_set_yac_value'), \
             patch('modules.chat_int.show_response') as show, \
             patch('modules.chat_int.show_done'), \
             patch('modules.ft_country_filter._edit_line', side_effect=['scot', 'no such place', 'K']):
            manager.ft_filter_control(iter(('.', 'c', 'e', '\r', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['Scottish CQ'])
            manager.ft_filter_control(iter(('c', 'e', '.', 'b', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['Scottish CQ'])
            self.assertTrue(any(call.args == ('No country matches',) for call in show.call_args_list))
            manager.ft_filter_control(iter(('c', 'e', '\r', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['US CQ', 'Another US CQ'])
            manager.ft_filter_control(iter(('down', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['US CQ', 'Another US CQ', 'US sign-off to Wales'])
            manager.ft_filter_control(iter(('c', 'a', 'b')).__next__)
            self.assertIsNone(manager.ft_country_filter)
            self.assertEqual(len(manager.ft_lines()), 6)
            show.assert_any_call('Country filter. United States.')
            show.assert_any_call('Filters. All countries.')
            self.assertEqual(show.call_args.args, ('Back',))

    def test_region_filter_uses_grid_then_country_and_cancels_cleanly(self):
        manager = DecoderManager(yac, ROOT, None, 'en')
        manager.ft_buffer.extend([
            ('CQ W8ABC EN82', 'US grid'),
            ('CQ ND0ABC', 'US callsign'),
            ('CQ G4BBB', 'UK callsign'),
            ('CQ W8XYZ IO91', 'US call with UK grid'),
            ('CQ VK1ABC QF44', 'Australian grid'),
            ('CQ QQ0QQQ', 'Unknown'),
        ])
        with patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_set_yac_value'), patch('modules.chat_int.show_response'):
            manager.ft_filter_control(iter(('r', '.', '\r', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['UK callsign', 'US call with UK grid'])
            manager.ft_filter_control(iter(('r', 'up', 'b', 'b')).__next__)
            self.assertEqual(manager.ft_region, 1)
            manager.ft_filter_control(iter(('r', 'up', '\r', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['US grid', 'US callsign'])
            manager.ft_filter_control(iter(('r', '.', '\r', 'b')).__next__)
            self.assertEqual(manager.ft_lines(), ['Australian grid'])
            manager.ft_filter_control(iter(('r', 'up', '\r', 'b')).__next__)
            self.assertEqual(len(manager.ft_lines()), 6)

    def test_filter_choices_survive_a_new_decoder_manager(self):
        settings = {}
        def save(_path, key, value, **values):
            settings.update({key: value, **values})

        manager = DecoderManager(yac, ROOT, None, 'en')
        with patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_set_yac_value', side_effect=save), \
             patch('modules.chat_int.show_response'), \
             patch('modules.ft_country_filter._edit_line', return_value='scot'):
            manager.ft_filter_control(iter(('.', 'c', 'e', '\r', 'r', '.', '\r', 'b')).__next__)

        reopened = DecoderManager(yac, ROOT, None, 'en')
        reopened.restore_ft_filters(settings)
        self.assertEqual(reopened.ft_filter, 1)
        self.assertEqual(reopened.ft_region, 1)
        self.assertEqual(reopened.ft_country_filter, ('GM', 'Scotland'))

    def test_capture_labels_follow_the_selected_mode(self):
        manager = DecoderManager(yac, ROOT, None, 'en')
        for mode in ('FT8', 'FT4'):
            manager.ft_mode = mode
            self.assertEqual(manager.ft_status(True), mode + ' On')
            self.assertEqual(manager.ft_status(False), mode + ' Off')

    def test_worked_selector_saves_on_enter_and_keeps_saved_value_on_back(self):
        settings = {}
        def save(_path, key, value):
            settings[key] = value

        with patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_set_yac_value', side_effect=save), \
             patch('modules.chat_int.show_response') as show:
            manager = DecoderManager(yac, ROOT, None, 'en')
            manager.ft_filter_control(iter(('w', 'up', 'up', '\r', 'b')).__next__)
            self.assertEqual(settings['ft_worked_filter'], 'band')
            show.reset_mock()
            reopened = DecoderManager(yac, ROOT, None, 'en')
            reopened.ft_filter_control(iter(('w', 'up', 'b', 'b')).__next__)
            show.assert_any_call('Skip This Band')
            self.assertEqual(settings['ft_worked_filter'], 'band')

    def test_nexus_poll_preserves_message_for_filtering(self):
        def field(text):
            return struct.pack('>I', len(text)) + text

        packet = (bytes.fromhex('adbccbda0000000300000002') + field(b'Tempo')
                  + struct.pack('>BIidI', 1, 45_240_000, -12, .2, 1210)
                  + field(b'FT8') + field(b'CQ DX W1AW FN31') + b'\0\0')
        manager = DecoderManager(yac, ROOT, None, 'en')
        manager.ft_filter = 1
        manager.ft_origin = grid_center('IO83PS')
        receiver = NexusReceive(lambda message, line: manager.ft_buffer.append((message, line)),
                                ROOT / 'host.exe', 'radio', 'speakers', 'N0CALL', 'IO91')
        with patch.object(receiver, 'listener') as listener, patch.object(receiver, 'process') as process:
            process.poll.return_value = None
            listener.recv.side_effect = [packet, BlockingIOError()]
            receiver.poll()
        self.assertEqual(manager.ft_lines(), ['12:34:00 UTC. CQ DX W1AW FN31. -12 dB. 5211 km.'])


if __name__ == '__main__':
    unittest.main()
