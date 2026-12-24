"""Offline integration coverage for discovery fallback and IC-9700 controls."""
import io
import string
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yac
from modules import decoder_mode, lang_sel, find_rad, nexus_ft8
from modules.decoder_control import DecoderManager
from modules.ft_country import Countries
from modules.dummy_radio import create_dummy_radio
from tests.test_icom_7300 import IcomSerial

ROOT = Path(__file__).resolve().parents[1]


class DemoTests(unittest.TestCase):
    def test_digital_views_stay_closed_without_saved_audio(self):
        radio = create_dummy_radio()
        manager = DecoderManager(yac, ROOT, radio, 'en')
        available = ROOT / 'modules' / 'nexus_ft8.py'
        for settings in (
            {'ft_audio_output': 'Playback'},
            {'ft_audio_input': 'Capture'},
            {'ft_audio_input': 'Capture', 'ft_audio_output': 'Playback'},
        ):
            with self.subTest(settings=settings), \
                 patch.object(nexus_ft8, 'engine_target', return_value='linux-x86_64'), \
                 patch.object(nexus_ft8.sys, 'platform', 'linux'), \
                 patch.object(nexus_ft8, 'configured_engine', return_value=available), \
                 patch.object(nexus_ft8, 'wspr_engine', return_value=available), \
                 patch.object(nexus_ft8, 'require_device', side_effect=RuntimeError('Unavailable')), \
                 patch('modules.audio_setup.configure_radio_device', return_value=False) as configure, \
                 patch.object(yac, '_read_settings', return_value=settings), \
                 patch.object(yac, '_current_frequency') as frequency, \
                 patch.object(manager, 'start') as start, redirect_stdout(io.StringIO()) as output:
                keys = iter(['f', 'w', 'b'])
                manager.control(keys.__next__)
                self.assertEqual(list(keys), [])
                self.assertEqual(output.getvalue().splitlines().count(
                    'Select the radio receive device.'), 2)
                self.assertEqual([call.args[4] for call in configure.call_args_list],
                                 ['recording', 'recording'])
                frequency.assert_not_called()
                start.assert_not_called()

    def test_missing_nexus_offers_the_normal_updater_from_decoders_and_playback(self):
        missing = ROOT / 'missing-nexus-engine'
        for path in (('f',), ('w',), ('a', 'p')):
            for answer in ('n', 'y'):
                with self.subTest(path=path, answer=answer):
                    keys = iter(('d', *path, 'q', answer, 'q', 'y'))
                    radio = create_dummy_radio()
                    output = io.StringIO()
                    with patch.object(yac, 'connect_radio', return_value=radio), \
                         patch.object(yac, '_read_settings', return_value={'name': 'TEST', 'call': 'N0CALL', 'ft_grid': 'IO83', 'lang': 'en'}), \
                         patch.object(lang_sel, 'read_key', side_effect=lambda **_: next(keys)), \
                         patch.object(nexus_ft8, 'engine_target', return_value='windows-x86_64'), \
                         patch.object(nexus_ft8, 'configured_engine', return_value=missing), \
                         patch.object(nexus_ft8, 'wspr_engine', return_value=missing), \
                         patch('modules.audio_setup.configured_engine', return_value=missing), \
                         patch.object(yac.update_control, 'confirm', return_value=False) as update, \
                         redirect_stdout(output):
                        self.assertEqual(yac.main([]), 0)
                    self.assertEqual(update.call_count, int(answer == 'y'))
                    self.assertIn('Install Nexus bundle with s u.\nDecoders\nUpdate Now Y/N?\n'
                                  'Invalid\nTop Level', output.getvalue())
                    self.assertEqual(radio.serial.mode, '1')

    def test_civ_preset_mode_writes_and_verifies_data_flag(self):
        for model, address in (('IC-7300', 0x94), ('g90', 0x70), ('IC-7610', 0x98)):
            with self.subTest(model=model):
                radio = find_rad.RadioConnection(None, 'test', 19200, 'CI-V', model, model,
                                                 civ_address=address)
                side = int(model == 'IC-7610')
                prefix = bytes((0xfe, 0xfe, 0xe0, address))
                initial = prefix + bytes((0x26, side, 0, 0, 2, 0xfd))
                final = prefix + bytes((0x26, side, 1, 1, 2, 0xfd))
                with patch.object(yac, '_icom_active_vfo', return_value=side), \
                     patch.object(yac, '_civ_exchange', side_effect=[initial, final, final]) as read, \
                     patch.object(yac, '_civ_send', return_value=prefix + b'\xfb\xfd') as send:
                    self.assertTrue(decoder_mode.select(yac, radio))
                    self.assertTrue(decoder_mode.select(yac, radio))
                send.assert_called_once_with(radio, 0x26, bytes((side, 1, 1, 2)))
                self.assertEqual([call.args[1:] for call in read.call_args_list], [(0x26, side)] * 3)

    def test_preset_restores_frequency_when_mode_cannot_be_verified(self):
        radio = create_dummy_radio()
        manager = DecoderManager(yac, ROOT, radio, 'en')
        original = yac._current_frequency(ROOT, radio)
        with patch.object(decoder_mode, 'select', return_value=False):
            self.assertEqual(manager.ft_select_band('5'), 'Radio Error')
        self.assertEqual(yac._current_frequency(ROOT, radio), original)

    def test_wspr_bands_and_back_work_like_ft_navigation(self):
        radio = create_dummy_radio()
        radio._yac_connection_watch = SimpleNamespace(lost=False)
        manager = DecoderManager(yac, ROOT, radio, 'en')
        keys = iter(('w', 'g', 'b', '4', '3', 'q', 'b'))
        started = []

        def start(kind, *, clear=True):
            started.append((kind, clear, yac._current_mode(radio)))
            manager.kind = kind
            manager.session = SimpleNamespace(close=lambda: None)
            return 'Receiving'

        with patch.object(manager, 'digital_audio', return_value=(None, None)), \
             patch.object(manager, 'start', side_effect=start), redirect_stdout(io.StringIO()) as output:
            manager.control(keys.__next__)

        self.assertEqual(list(keys), [])
        self.assertEqual(started, [('w', True, 'LSB'), ('w', False, 'DATAU')])
        self.assertEqual(yac._current_frequency(ROOT, radio), '7.0386')
        self.assertEqual(yac._current_mode(radio), 'DATAU')
        self.assertIn('Band Select', output.getvalue())
        self.assertEqual(output.getvalue().split('Band Select', 1)[1].splitlines()[1], 'WSPR')
        self.assertEqual(output.getvalue().strip().splitlines()[-4:],
                         ['40M 7.0386 MHz', 'Not Supported', 'Invalid', 'Top Level'])
        self.assertIsNone(manager.session)

    def test_ft_digit_selects_60m_and_unsupported_band_keeps_tuning(self):
        radio = create_dummy_radio()
        manager = DecoderManager(yac, ROOT, radio, 'en')
        for mode in ('FT8', 'FT4'):
            manager.ft_mode = mode
            with self.subTest(mode=mode):
                self.assertTrue(yac._set_mode(radio, '1'))
                self.assertEqual(manager.ft_select_band('3'), '60M 5.357 MHz')
                self.assertEqual(yac._current_frequency(ROOT, radio), '5.357')
                self.assertEqual(yac._current_mode(radio), 'DATAU')
        self.assertTrue(yac._set_mode(radio, '1'))
        self.assertEqual(manager.ft_select_band('1'), manager.label('l129'))
        self.assertEqual(yac._current_frequency(ROOT, radio), '5.357')
        self.assertEqual(yac._current_mode(radio), 'LSB')

    def test_digital_band_movement_help_and_return_preserve_expected_settings(self):
        for kind, mode, start, expected, destination in (
            ('f', 'FT8', '7.074', '10.136', 'FT8/FT4'),
            ('f', 'FT4', '7.0475', '10.14', 'FT8/FT4'),
            ('w', 'WSPR', '7.0386', '10.1387', 'WSPR'),
        ):
            with self.subTest(mode=mode):
                for exit_key in ('\r', 'b'):
                    with self.subTest(exit_key=exit_key):
                        radio = create_dummy_radio()
                        yac._set_frequency(ROOT, radio, 'en', start)
                        manager = DecoderManager(yac, ROOT, radio, 'en')
                        manager.ft_mode = mode
                        keys = iter(['h', 'q', 'up', 'down', '.', ',', 'up', exit_key])
                        states = []

                        def read_key():
                            states.append((yac._current_frequency(ROOT, radio),
                                           yac._current_mode(radio)))
                            return next(keys)

                        with redirect_stdout(io.StringIO()) as output:
                            manager.ft_band_control(read_key, SimpleNamespace(lost=False), kind=kind)
                        self.assertEqual(states, [(start, 'LSB')] * 3 + [
                            (expected, 'DATAU'), (start, 'DATAU'),
                            (expected, 'DATAU'), (start, 'DATAU'), (expected, 'DATAU'),
                        ])
                        self.assertEqual(yac._current_frequency(ROOT, radio), expected)
                        self.assertEqual(yac._current_mode(radio), 'DATAU')
                        self.assertEqual(list(keys), [])
                        lines = output.getvalue().strip().splitlines()
                        self.assertIn('Digital Band help', lines)
                        self.assertIn('Invalid', lines)
                        self.assertEqual(lines[-1], destination)

    def test_ft_mode_follows_presets_and_review_keeps_the_dial(self):
        radio = create_dummy_radio()
        radio.is_dummy = False
        keys = iter(['d', 'f', 'd', '\r', 'd', 'up', 'b', 'd', 'up', 'q', '\r',
                     'w', 'v', 'down', 'up', 'w', 'd', 'down', '\r', 'e',
                     'd', '.', '\r', 'b', 'q', 'y'])
        output = io.StringIO()
        starts = []

        def start(manager, kind):
            starts.append((manager.ft_mode, yac._current_frequency(ROOT, radio)))
            manager.kind = kind
            manager.session = SimpleNamespace(close=lambda: None)
            manager.ft_buffer.extend([('CQ K1ABC', 'Older decode'),
                                      ('CQ N1ABC', 'Latest decode')])
            return 'Listening'

        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'name': 'TEST', 'call': 'N0CALL', 'ft_grid': 'IO83', 'lang': 'en'}), \
             patch.object(DecoderManager, 'digital_audio', return_value=(None, None)), \
             patch.object(DecoderManager, 'start', new=start), \
             patch.object(lang_sel, 'read_key', side_effect=lambda **kwargs: next(keys)), \
             patch('builtins.input', return_value='7.08'), redirect_stdout(output):
            self.assertEqual(yac.main([]), 0)
        self.assertEqual(starts, [
            ('FT8', '7.074'), ('FT4', '7.0475'),
            ('FT8', '7.074'), ('FT8', '7.08'), ('FT4', '7.0475'),
        ])
        self.assertIn('FT4. 7.0475 MHz\nBack\nS 9 7.0475 Data USB', output.getvalue())
        self.assertIn('FT4\nInvalid\nFT4. 7.0475 MHz', output.getvalue())
        self.assertIn('Latest decode\nOlder decode\nLatest decode\nS 9 7.0475 Data USB',
                      output.getvalue())

    def test_ft_presets_select_data_usb_and_decoder_has_no_manual_mode_key(self):
        radio = create_dummy_radio()
        radio.is_dummy = False
        keys = iter(['d', 'f', 'd', 'up', '\r', 'w', 'g', 'up', '\r', 'e', 'm', 'b',
                     'w', 'q', 'y'])
        output = io.StringIO()
        starts = []

        def start(manager, kind):
            starts.append((manager.ft_mode, yac._current_frequency(ROOT, radio),
                           yac._current_mode(radio)))
            manager.kind = kind
            manager.session = SimpleNamespace(close=lambda: None)
            return 'Listening'

        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'name': 'TEST', 'call': 'N0CALL', 'ft_grid': 'IO83', 'lang': 'en'}), \
             patch.object(DecoderManager, 'digital_audio', return_value=(None, None)), \
             patch.object(DecoderManager, 'start', new=start), \
             patch.object(lang_sel, 'read_key', side_effect=lambda **kwargs: next(keys)), \
             patch('builtins.input', return_value='14.08'), redirect_stdout(output):
            self.assertEqual(yac.main([]), 0)
        self.assertEqual(starts, [
            ('FT8', '7.074', 'DATAU'),
            ('FT4', '7.0475', 'DATAU'),
            ('FT4', '10.14', 'DATAU'),
            ('FT4', '14.08', 'DATAU'),
        ])
        self.assertIn('Invalid\nTop Level', output.getvalue())
        self.assertEqual(yac._current_mode(radio), 'DATAU')

    def test_demo_ft8_polls_live_decoder_before_review(self):
        radio = create_dummy_radio()
        keys = iter(['d', 'f', 'v', 'b', 'q', 'y'])
        output = io.StringIO()
        message = 'CQ K1ABC'

        def start(manager, kind):
            def poll():
                manager.ft_buffer.append((message, f'12:00:00 UTC. {message}. -5 dB.'))

            manager.kind = kind
            manager.session = SimpleNamespace(poll=poll, close=lambda: None, error=None)
            return 'Listening'

        def read_key(idle_callback=None):
            key = next(keys)
            if key == 'v' and idle_callback is not None:
                idle_callback()
            return key

        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'name': 'TEST', 'call': 'N0CALL', 'ft_grid': 'IO83', 'lang': 'en'}), \
             patch.object(DecoderManager, 'digital_audio', return_value=(None, None)), \
             patch.object(DecoderManager, 'start', new=start), \
             patch.object(lang_sel, 'read_key', side_effect=read_key), redirect_stdout(output):
            self.assertEqual(yac.main([]), 0)
        self.assertIn(f'12:00:00 UTC. {message}. -5 dB.', output.getvalue())
        self.assertIn('Keep the computer clock synchronized.\nFT8 On',
                      output.getvalue())

    def test_ft_full_review_keeps_the_selected_decode_and_its_frequency(self):
        radio = create_dummy_radio()
        radio.is_dummy = False
        manager = DecoderManager(yac, ROOT, radio, 'en')
        manager.ft_countries = Countries(ROOT / 'rad_cmds/ft-country/cty.dat')
        output = io.StringIO()
        keys = iter(('v', 't', 'up', 'b'))

        def read_key():
            key = next(keys)
            if key == 't':
                manager.ft_pending.append(('CQ GW4ABC IO81',
                    '12:34:15 UTC. CQ GW4ABC IO81. +3 dB.'))
                manager.capture_ft_results()
            return key

        with patch.object(yac, '_current_frequency', side_effect=('7.074', '14.074')), \
             patch.object(manager, 'digital_audio', return_value=(None, None)), \
             patch.object(manager, 'ft_tune_preset', return_value=('7.074', None)), \
             patch.object(yac, '_read_settings', return_value={'call': 'N0CALL', 'ft_grid': 'IO83'}), \
             patch.object(manager, 'start', return_value='Listening'), redirect_stdout(output):
            manager.ft_pending.append(('CQ GM4ABC IO75',
                '12:34:00 UTC. CQ GM4ABC IO75. -12 dB.'))
            manager.capture_ft_results()
            manager.decoder_view('f', read_key)

        self.assertIn(
            'CQ GM4ABC. GM -12 dB.\n'
            '12:34:00 UTC. FT8. CQ GM4ABC IO75. Scotland. -12 dB. 7.074 MHz.\n'
            'CQ GW4ABC. GW +3 dB.',
            output.getvalue(),
        )

    def test_startup_reports_position_before_input_without_changing_radio(self):
        for language in ('en', 'de', 'es', 'pl'):
            for simulated in (False, True):
                with self.subTest(language=language, simulated=simulated):
                    radio = create_dummy_radio()
                    radio.is_dummy = simulated
                    output = io.StringIO()
                    keys = iter(['q', 'y'])
                    def read_key(**kwargs):
                        if '7.159 LSB' not in output.getvalue():
                            self.fail('Position must be reported before reading a key')
                        return next(keys)
                    with patch.object(yac, 'connect_radio', return_value=radio), \
                         patch.object(yac, '_read_settings', return_value={'call':'TEST', 'lang':language}), \
                         patch.object(yac, '_cat_exchange', wraps=yac._cat_exchange) as exchange, \
                         patch.object(yac.time, 'sleep'), \
                         patch.object(lang_sel, 'read_key', side_effect=read_key), redirect_stdout(output):
                        self.assertEqual(yac.main([]), 0)
                    connection = yac._read_label(ROOT, language, 'l107' if simulated else 'l008', '')
                    if not simulated:
                        connection += ' ' + radio.model_name
                    self.assertTrue(output.getvalue().startswith(connection + '\nS 9 7.159 LSB'))
                    self.assertTrue(all(c.args[1] in {'SM0;', 'FA;', 'MD0;'}
                                        for c in exchange.call_args_list))
                    self.assertFalse(radio.serial.is_open)

    def test_band_entry_reads_current_band_without_changing_it(self):
        for language in ('en', 'de', 'es', 'pl'):
            with self.subTest(language=language):
                radio = create_dummy_radio()
                keys = iter(['b', 'q', '\r', 'q', 'y'])
                output = io.StringIO()
                with patch.object(yac, 'connect_radio', return_value=radio), \
                     patch.object(yac, '_read_settings', return_value={'call':'TEST', 'lang':language}), \
                     patch.object(yac, '_current_frequency', return_value='7.159') as read, \
                     patch.object(yac, '_band_change') as change, \
                     patch.object(yac.time, 'sleep'), \
                     patch.object(lang_sel, 'read_key', side_effect=lambda: next(keys)), redirect_stdout(output):
                    self.assertEqual(yac.main([]), 0)
                expected = yac._read_label(ROOT, language, 'l090', '').format(
                    band=yac._band_name(ROOT, language, '7.159'))
                self.assertIn(expected, output.getvalue())
                read.assert_called_once()
                change.assert_not_called()

    def test_startup_cancellation_uses_shared_abort_label(self):
        for language in ('en','de','es','pl'):
            with self.subTest(language=language),patch.object(yac,'_read_settings',return_value={'lang':language}), \
                 patch.object(yac,'_configure_debug'),patch.object(yac,'connect_radio',return_value=None), \
                 redirect_stdout(io.StringIO()) as output,redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(yac._main([]),1)
                self.assertEqual(errors.getvalue().strip(),yac._read_label(ROOT,language,'l355',''))
                self.assertEqual(output.getvalue(),'')

    def test_real_radio_connection_then_status_stays_under_cursor_until_first_command(self):
        radio = create_dummy_radio()
        radio.is_dummy = False
        radio.model_name = 'IC-705'
        output = io.StringIO()
        def first_command(**kwargs):
            if 'Quit' in output.getvalue():
                return 'y'
            self.assertTrue(output.getvalue().endswith('Radio Connected IC-705\nS 9 7.159 LSB'))
            return 'q'
        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'name': 'TEST', 'call': 'N0CALL', 'ft_grid': 'IO83', 'lang': 'en'}), \
             patch.object(lang_sel, 'read_key', side_effect=first_command), redirect_stdout(output):
            self.assertEqual(yac.main([]), 0)
        self.assertIn('Bye TEST', output.getvalue())

    def test_simulated_label_then_status_stays_under_cursor_until_first_command(self):
        radio = create_dummy_radio()
        output = io.StringIO()
        def first_command():
            if 'Quit' in output.getvalue():
                return 'y'
            self.assertTrue(output.getvalue().endswith('Demo Mode\nS 9 7.159 LSB'))
            return 'q'
        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'name': 'TEST', 'call': 'N0CALL', 'ft_grid': 'IO83', 'lang': 'en'}), \
             patch.object(lang_sel, 'read_key', side_effect=first_command), redirect_stdout(output):
            self.assertEqual(yac.main([]), 0)
        self.assertIn('Bye TEST', output.getvalue())
        self.assertEqual(output.getvalue().count('Demo Mode'), 1)

    def test_failed_discovery_enters_spanish_interface_without_saving_fake_radio(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'local_storage') as directory:
            ini = Path(directory) / 'yac.ini'
            ini.write_text(f'[yac]\nlang=es\ncall=EA3GZA\nname_prompt_declined=true\nplatform={yac.detect_platform()}\n')
            original = ini.read_bytes()
            output = io.StringIO()
            with patch.object(yac, 'find_radios', return_value=[]), redirect_stdout(output):
                radio = yac.connect_radio(ini)
            self.assertTrue(radio.is_dummy)
            self.assertEqual(ini.read_bytes(), original)
            self.assertNotIn('FT-DX10', output.getvalue())
            from modules import hints
            platform_hint = 'm141' if yac.detect_platform() == 'windows' else 'm142'
            self.assertIn(hints.get_hint(ROOT, 'es', platform_hint), output.getvalue())
            self.assertIn(hints.get_hint(ROOT, 'es', 'm143'), output.getvalue())
            keys = iter(['w', '.', ',', 'm', '.', '\r', 'b', 'up', 'q', 'down', '\r',
                         'o', '.', 'o', ',', 'o', '.', '\r', 'z', 'q', 'y'])
            with patch.object(yac, 'connect_radio', return_value=radio), \
                 patch.object(yac, '_read_settings', return_value={'call':'EA3GZA','lang':'es'}), \
                 patch.object(lang_sel, 'read_key', side_effect=lambda: next(keys)), redirect_stdout(output):
                self.assertEqual(yac.main([]), 0)
            self.assertEqual(output.getvalue().count('Modo Demo'), 1)
            self.assertIn(yac._read_label(ROOT, 'es', 'l207', 'Top Level'), output.getvalue())
            self.assertIn('Hasta luego EA3GZA', output.getvalue())
            self.assertNotIn('Falló', output.getvalue())
            self.assertFalse(radio.serial.is_open)

    def test_dummy_frequency_modes_offsets_and_tones(self):
        radio = create_dummy_radio()
        self.assertIn('S 9 7.159 LSB', yac._radio_status(ROOT, radio, 'en'))
        self.assertEqual(yac._set_frequency(ROOT, radio, 'en', '29.6'), '29.6')
        self.assertTrue(yac._set_mode(radio, '4'))
        self.assertIn('88.5', yac._set_tone(ROOT, radio, 'en', '88.5', 'Both'))
        yac._offset_action(ROOT, radio, 'en', 0, 1)
        self.assertEqual(yac._yaesu_offset_state(radio), (10, True, False))
        yac._offset_action(ROOT, radio, 'en', 2, 1)
        self.assertEqual(yac._yaesu_offset_state(radio), (0, False, False))

    def test_spanish_selection_and_complete_translations(self):
        with patch.object(lang_sel, 'read_key', side_effect=['4', 'y']), redirect_stdout(io.StringIO()):
            self.assertEqual(lang_sel.show_language_menu(ROOT), 'es')
        formatter = string.Formatter()
        for group in ['labels', 'help']:
            for english in (ROOT/'lang/en'/group).iterdir():
                spanish = ROOT/'lang/es'/group/english.name
                self.assertTrue(spanish.is_file(), spanish)
                fields = lambda text: {field for _, field, _, _ in formatter.parse(text) if field}
                self.assertEqual(fields(english.read_text(encoding='utf-8-sig')),
                                 fields(spanish.read_text(encoding='utf-8-sig')))

    def test_language_reselection_keeps_confirmation_under_cursor(self):
        output = io.StringIO()
        keys = iter(['2', 'n', '1', 'y'])
        expected = iter([None, 'de', None, 'en'])
        def read():
            language = next(expected)
            self.assertFalse(output.getvalue().endswith('\n'))
            if language:
                self.assertTrue(output.getvalue().endswith(
                    lang_sel.read_label(ROOT, language, 'l007')))
            return next(keys)
        with patch.object(lang_sel, 'read_key', side_effect=read), redirect_stdout(output):
            self.assertEqual(lang_sel.show_language_menu(ROOT), 'en')


class IC9700Tests(unittest.TestCase):
    def setUp(self):
        self.serial = IcomSerial(0xA2)
        self.serial.frequencies = [145500000, 433500000]
        self.serial.modes = [5, 1]
        self.radio = find_rad.RadioConnection(self.serial, 'test9700', 115200,
                                            'CI-V', 'IC-9700', 'IC-9700', civ_address=0xA2)
        yac._ICOM_BAND_SETTINGS.clear()
        yac._ICOM_VFO_SELECTION.clear()

    def test_status_frequency_ranges_and_bands(self):
        self.assertEqual(yac._radio_status(ROOT, self.radio, 'en'), 'S 9 145.5 F M')
        for value in ['7.2', '200', '500', '1301']:
            self.assertEqual('Invalid', yac._set_frequency(ROOT, self.radio, 'en', value))
        self.assertFalse(any(packet[4] == 5 for packet in self.serial.writes))
        self.assertEqual(yac._set_frequency(ROOT, self.radio, 'en', '145.525'), '145.525')
        self.assertTrue(yac._icom_band_change(self.radio, 1))
        self.assertEqual(self.serial.frequencies[0], 433000000)
        self.assertTrue(yac._icom_band_change(self.radio, 1))
        self.assertEqual(self.serial.frequencies[0], 1296500000)
        self.assertTrue(yac._icom_band_change(self.radio, -1))
        self.assertEqual(self.serial.frequencies[0], 433000000)

    def test_rit_without_unsupported_xit_commands(self):
        self.assertIn('Receive', yac._offset_action(ROOT, self.radio, 'en', 0, 1))
        self.assertIn('Not Supported', yac._offset_action(ROOT, self.radio, 'en', 1, 1))
        yac._offset_action(ROOT, self.radio, 'en', 2, 1)
        self.assertEqual((self.serial.offset, self.serial.rit), (0, False))
        self.assertEqual(yac._round_frequency_to_500_hz(ROOT, self.radio, 'en'), '145.5')
        self.assertFalse(any(packet[4:6] == b'\x21\x02' for packet in self.serial.writes))

    def test_vfo_modes_and_dd_restriction(self):
        self.assertTrue(yac._icom_select_vfo(ROOT, self.radio, 'en').startswith('VFO A'))
        self.assertTrue(yac._icom_select_vfo(ROOT, self.radio, 'en').startswith('VFO B'))
        self.assertTrue(yac._set_mode(self.radio, 0x17))
        self.assertFalse(yac._set_mode(self.radio, 0x22))
        self.serial.frequencies[1] = 1296500000
        for flag, expected in [(b'\x00', True), (b'\x01', False), (None, False)]:
            with patch.object(yac, '_civ_exchange', return_value=b'ignored'), \
                 patch.object(yac, '_civ_response_data', return_value=flag):
                # Only the satellite-state query is mocked; frequency is supplied separately.
                with patch.object(yac, '_current_frequency', return_value='1296.5'):
                    self.assertEqual(0x22 in dict(yac._available_modes(self.radio)), expected)

    def test_fm_tones_use_ic9700_address_and_verify_readback(self):
        self.assertEqual(yac._tone_radio_kind(self.radio), 'ic9700')
        for selection, value, target in [('CTCSS', '88.5', 'TX'),
                                         ('CTCSS', '88.5', 'Both'),
                                         ('DCS N', '023', 'Both'),
                                         ('DCS I', '023', 'Both')]:
            values = {(0x16, 0x5D): b'\x00', (0x1B, 2): b'\x00\x00\x23'}
            def send(radio, command, data):
                values[(command, data[0])] = data[1:]
                return bytes.fromhex('FEFEE0A2FBFD')
            def exchange(radio, command, sub):
                return bytes([0xFE, 0xFE, 0xE0, 0xA2, command, sub]) + values.get((command, sub), b'') + b'\xfd'
            with patch.object(yac, '_civ_send', side_effect=send), \
                 patch.object(yac, '_civ_exchange', side_effect=exchange):
                self.assertTrue(yac._tone_command(self.radio, 'ic9700', selection, value, target))
        self.assertTrue(yac._tone_band_supported('ic9700', '1296.5'))
        self.assertFalse(yac._tone_band_supported('ic9700', '50.5'))


if __name__ == '__main__':
    unittest.main()
