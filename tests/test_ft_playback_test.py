from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from modules import ft_playback_test

ROOT = Path(__file__).resolve().parents[1]


class PlaybackTest(unittest.TestCase):
    def test_missing_drive_opens_setup_and_consumes_transmit_request(self):
        app = Mock()
        app._read_settings.return_value = {'ft_audio_output': 'Radio'}
        radio = SimpleNamespace(model_id='0761', is_dummy=False, manufacturer_key='yaesu',
                                _yac_connection_watch=SimpleNamespace(lost=False))
        manager = SimpleNamespace(yac=app, root=ROOT, radio=radio, language='en',
                                  kind='f', ft_mode='FT8')
        read_key = Mock()
        with patch.object(ft_playback_test, 'run') as setup, \
             patch.object(ft_playback_test.chat_int, 'show_response') as show:
            self.assertTrue(ft_playback_test.offer_drive(manager, read_key))
            setup.assert_called_once_with(app, ROOT, radio, 'en', 'Radio', read_key, read_key)
            self.assertEqual(show.call_args.args, ('FT8',))
            app._read_settings.return_value.update(ft_test_drive='3', ft_test_drive_device='Radio')
            self.assertFalse(ft_playback_test.offer_drive(manager, read_key))
            self.assertEqual(setup.call_count, 1)

    def test_ft_routing_requires_consent_and_restores_original_input(self):
        app = Mock()
        app._read_settings.return_value = {}
        app._current_frequency.return_value = '14.100'
        app._current_mode_code.return_value = 'C'
        radio = SimpleNamespace(model_id='0761', is_dummy=False,
                                _yac_connection_watch=SimpleNamespace(lost=False))
        rig = Mock(family='yaesu', yac=app, radio=radio)
        rig.tx_state.return_value = False
        route = {'EX010415': '0', 'EX010416': '0'}
        rig.cat.side_effect = lambda query, pattern: route[query[:-1]]
        app._cat_exchange.side_effect = lambda radio, command: route.update(
            {command[:-2]: command[-2]})
        device = {'name': 'Radio', 'max_output_channels': 2, 'default_samplerate': 8000}
        audio = MagicMock()
        stop = Mock(return_value='x')
        with patch.dict('sys.modules', {'sounddevice': audio}), \
             patch.object(ft_playback_test.swr_radio, 'Radio', return_value=rig), \
             patch.object(ft_playback_test.split_control, 'Radio') as split, \
             patch.object(ft_playback_test.region_plan, 'transmit_frequency', return_value=14100000), \
             patch.object(ft_playback_test.chat_int, 'show_response') as response:
            split.return_value.prepare.return_value.on = False
            audio.query_devices.side_effect = [[device], device, [device], device]
            ft_playback_test.transmit_once(app, ROOT, radio, 'en', 'Radio', 50, stop,
                                           read_key=lambda: 'n')
            rig.tx.assert_not_called()
            app._cat_exchange.assert_not_called()
            ft_playback_test.transmit_once(app, ROOT, radio, 'en', 'Radio', 50, stop,
                                           read_key=lambda: 'y')
            response.assert_any_call('USB Audio? Y/N')
            self.assertEqual([call.args for call in rig.tx.call_args_list], [(True,), (False,)])
            self.assertEqual([call.args[1] for call in app._cat_exchange.call_args_list],
                             ['EX0104161;', 'EX0104151;', 'EX0104150;', 'EX0104160;'])
            self.assertEqual(route, {'EX010415': '0', 'EX010416': '0'})

    def test_icom_rit_prompt_returns_before_opening_audio_or_transmitting(self):
        app = Mock()
        app._read_settings.return_value = {}
        app._read_label.side_effect = lambda root, language, token, fallback: fallback
        app._icom_clarifier_enabled.side_effect = [True, False]
        radio = SimpleNamespace(protocol='CI-V', _yac_connection_watch=SimpleNamespace(lost=False))
        rig = Mock()
        rig.tx_state.return_value = False
        audio = Mock()
        blocker = ft_playback_test.split_control.ClarifierActive('rit', None)
        with patch.dict('sys.modules', {'sounddevice': audio}), \
             patch.object(ft_playback_test.swr_radio, 'Radio', return_value=rig), \
             patch.object(ft_playback_test.split_control, 'Radio') as split, \
             patch.object(ft_playback_test.region_plan, 'transmit_frequency', side_effect=blocker), \
             patch.object(ft_playback_test.chat_int, 'show_response') as response:
            split.return_value.prepare.return_value.on = False
            result = ft_playback_test.transmit_once(
                app, ROOT, radio, 'en', 'Radio', 4, Mock(), read_key=lambda: 'y')
        self.assertIsNone(result)
        app._set_icom_clarifier_enabled.assert_called_once_with(radio, 1, False)
        audio.query_devices.assert_not_called()
        rig.tx.assert_not_called()
        response.assert_any_call('RIT On')
        response.assert_any_call('Press T to test.')

    def test_icom_reports_meter_after_delayed_receive_confirmation(self):
        for data in (0, 1):
            with self.subTest(data=data):
                self.check_icom_reading(data)

    def check_icom_reading(self, data):
        app = Mock()
        app._read_settings.return_value = {}
        app._current_frequency.return_value = '14.100'
        app._civ_send.return_value = bytes.fromhex('FE FE E0 94 FB FD')
        radio = SimpleNamespace(is_dummy=False, manufacturer_key='icom', civ_address=0x94,
                                _yac_connection_watch=SimpleNamespace(lost=False))
        rig = ft_playback_test.swr_radio.Radio.__new__(ft_playback_test.swr_radio.Radio)
        rig.yac, rig.radio, rig.family = app, radio, 'icom'
        rig.read = Mock(side_effect=lambda field: bytes((1, data, 2)) if field == 'mode' else 25)
        rig.tx_state = Mock(side_effect=[False, False, True, True, False])
        device = {'name': 'Radio', 'max_output_channels': 2, 'default_samplerate': 48000}
        audio = MagicMock()
        audio.query_devices.side_effect = [[device], device]
        now = 0

        def timed_key(check):
            nonlocal now
            now = 1
            check()
            now = 5.0
            check()

        with patch.dict('sys.modules', {'sounddevice': audio}), \
             patch.object(ft_playback_test.swr_radio, 'Radio', return_value=rig), \
             patch.object(ft_playback_test.split_control, 'Radio') as split, \
             patch.object(ft_playback_test.region_plan, 'transmit_frequency', return_value=14100000), \
             patch.object(ft_playback_test.mic_gain, 'alc', return_value=3), \
             patch.object(ft_playback_test.time, 'monotonic', side_effect=lambda: now), \
             patch.object(ft_playback_test.swr_radio.time, 'sleep') as wait, \
             patch.object(ft_playback_test.chat_int, 'show_response') as response:
            split.return_value.prepare.return_value.on = False
            result = ft_playback_test.transmit_once(app, ROOT, radio, 'en', 'Radio', 4, timed_key)
        wait.assert_called_once_with(0.15)
        self.assertEqual([call.args[2] for call in app._civ_send.call_args_list],
                         [b'\x00\x01', b'\x00\x00'])
        self.assertEqual(result, 'Drive 4%. RF 25, ALC 3 raw.')
        self.assertEqual([call.args[0] for call in response.call_args_list][-2:],
                         ['Receive confirmed.', result])

    def run_control(self, timed_key, *, transmit_error=None, mode='C', expected=None,
                    frequency=14100000, clock=None, expected_reading=None):
        app = Mock()
        app._read_settings.return_value = {}
        app._current_frequency.return_value = '14.100'
        if isinstance(mode, tuple):
            app._current_mode_code.side_effect = mode
        else:
            app._current_mode_code.return_value = mode
        radio = SimpleNamespace(is_dummy=False, manufacturer_key='yaesu',
                                _yac_connection_watch=SimpleNamespace(lost=False))
        rig = Mock(family='yaesu')
        rig.tx_state.return_value = False
        rig.tx.side_effect = [transmit_error, None]
        rig.read.return_value = 25
        device = {'name': 'Radio', 'max_output_channels': 2, 'default_samplerate': 48000}
        audio = MagicMock()
        audio.query_devices.side_effect = [[device], device]
        with patch.dict('sys.modules', {'sounddevice': audio}), \
             patch.object(ft_playback_test.swr_radio, 'Radio', return_value=rig), \
             patch.object(ft_playback_test.split_control, 'Radio') as split, \
             patch.object(ft_playback_test.region_plan, 'transmit_frequency', return_value=frequency), \
             patch.object(ft_playback_test.mic_gain, 'alc', return_value=0), \
             patch.object(ft_playback_test.time, 'monotonic', side_effect=clock or (lambda: 0)), \
             patch.object(ft_playback_test.chat_int, 'show_response') as response:
            split.return_value.prepare.return_value.on = False
            reading = ft_playback_test.transmit_once(app, ROOT, radio, 'en', 'Radio', 1, timed_key)
            if expected is not None:
                response.assert_called_once_with(expected)
            self.assertEqual(reading, expected_reading)
            if expected_reading is not None:
                response.assert_any_call(expected_reading)
        return [call.args[0] for call in rig.tx.call_args_list]

    def test_adjustments_in_receive_test_twice_and_save(self):
        app = Mock()
        app._read_settings.return_value = {'ft_test_drive_device': 'Radio', 'ft_test_drive': '6'}
        radio = SimpleNamespace(is_dummy=False, manufacturer_key='yaesu')
        keys = iter(['c', 'up', 'down', 'down', 't', 'c', ',', 't', '\r', 'y'])
        timed_key = Mock()
        with patch.object(ft_playback_test, 'transmit_once', side_effect=['First', 'Second']) as tx, \
             patch.object(ft_playback_test.chat_int, 'show_response') as response:
            finished, reading = ft_playback_test.run(app, ROOT, radio, 'en', 'Radio',
                                                    keys.__next__, timed_key)
        self.assertEqual([call.args[-2] for call in tx.call_args_list], [5, 4])
        self.assertEqual(reading, 'Second')
        self.assertTrue(finished)
        response.assert_any_call('Drive 6%.')
        response.assert_any_call('Save Changes Y/N?')
        app._write_yac_value.assert_called_once_with(ROOT / 'yac.ini', 'ft_test_drive', '4',
                                                    ft_test_drive_device='Radio')

    def test_save_without_transmitting(self):
        app = Mock()
        app._read_settings.return_value = {}
        radio = SimpleNamespace(is_dummy=False, manufacturer_key='yaesu')
        for answer in ('y', 'n'):
            with self.subTest(answer=answer):
                app._write_yac_value.reset_mock()
                keys = iter(['c', '.', '\r', answer])
                with patch.object(ft_playback_test, 'transmit_once') as tx, \
                     patch.object(ft_playback_test.chat_int, 'show_response'):
                    finished, _ = ft_playback_test.run(app, ROOT, radio, 'en', 'Radio',
                                                       keys.__next__, Mock())
                self.assertTrue(finished)
                self.assertEqual(app._write_yac_value.call_count, int(answer == 'y'))
                tx.assert_not_called()

    def test_usb_prompt_never_transmits_and_keeps_drive_setup(self):
        for answer in ('y', 'n', 'b'):
            app = Mock()
            app._current_frequency.return_value = '10.125'
            app._mode_name.return_value = 'LSB'
            app._read_settings.return_value = {'ft_test_drive_device': 'Radio', 'ft_test_drive': '9'}
            radio = SimpleNamespace(is_dummy=False, manufacturer_key='icom',
                                    _yac_connection_watch=SimpleNamespace(lost=False))
            rig = Mock(family='icom')
            rig.tx_state.return_value = False
            rig.context.return_value = 10125000
            rig.read.return_value = bytes((0, 0, 2))
            keys = iter(['t', answer, 'v', 'b'])
            with self.subTest(answer=answer), patch.dict('sys.modules', {'sounddevice': MagicMock()}), \
                 patch.object(ft_playback_test.swr_radio, 'Radio', return_value=rig), \
                 patch.object(ft_playback_test.split_control, 'Radio') as split, \
                 patch.object(ft_playback_test.region_plan, 'transmit_frequency', return_value=10125000), \
                 patch.object(ft_playback_test.chat_int, 'show_response') as response:
                split.return_value.prepare.return_value.on = False
                ft_playback_test.run(app, ROOT, radio, 'en', 'Radio', keys.__next__, Mock())
                rig.tx.assert_not_called()
                if answer == 'y':
                    rig.write.assert_called_once_with('mode', bytes((1, 0, 2)))
                else:
                    rig.write.assert_not_called()
                self.assertEqual([c.args[0] for c in response.call_args_list][-4:],
                                 ['USB mode Y/N?', 'USB', 'Press T to test.', 'Drive 9%.']
                                 if answer == 'y' else
                                 ['Radio in LSB', 'USB mode Y/N?', 'Press T to test.', 'Drive 9%.'])

    def test_usb_prompt_refuses_changed_frequency_or_transmit(self):
        for tx, hz in [(True, 10125000), (False, 10126000)]:
            app = Mock()
            app._mode_name.return_value = 'LSB'
            rig = Mock(family='icom')
            rig.tx_state.return_value = tx
            rig.context.return_value = hz
            with patch.object(ft_playback_test.chat_int, 'show_response'):
                ft_playback_test.offer_usb(app, ROOT, Mock(), 'en', rig, bytes((0, 0, 2)),
                                          10125000, SimpleNamespace(lost=False), lambda: 'y')
                rig.write.assert_not_called()
                rig.tx.assert_not_called()
                app._radio_error.assert_called_once()

    def test_yaesu_usb_selection_checks_readback_in_receive(self):
        app = Mock()
        app._mode_name.return_value = 'CW'
        app._current_mode_code.return_value = '2'
        radio = Mock()
        rig = Mock(family='yaesu')
        rig.tx_state.return_value = False
        rig.context.return_value = 14100000
        rig.read.return_value = '3'
        with patch.object(ft_playback_test.chat_int, 'show_response'):
            ft_playback_test.offer_usb(app, ROOT, radio, 'en', rig, '3', 14100000,
                                      SimpleNamespace(lost=False), lambda: 'y')
        app._set_mode.assert_called_once_with(radio, '2')
        app._current_mode_code.assert_called_once_with(radio)
        rig.tx.assert_not_called()

    def test_cw_mode_reports_required_usb_without_keying(self):
        self.assertEqual(self.run_control(Mock(), mode='3',
                                          expected='Select USB before testing.'), [])

    def test_out_of_band_and_unconfirmed_frequencies_have_distinct_messages(self):
        for frequency, expected in ((14760700, 'Test frequency outside band.'),
                                    (None, 'Transmit frequency unconfirmed.')):
            with self.subTest(frequency=frequency):
                self.assertEqual(self.run_control(Mock(), frequency=frequency,
                                                  expected=expected), [])

    def test_drive_modes_across_radio_profiles(self):
        profiles = sorted((ROOT / 'rad_cmds').glob('*/*/models/*'))
        self.assertTrue(profiles)
        for path in profiles:
            if not path.is_dir():
                continue
            radio = SimpleNamespace(model_id=path.name, is_dummy=False,
                                    radio_id_path=path.relative_to(ROOT))
            with self.subTest(model=path.name):
                routed = ft_playback_test.audio_routing.supported(radio)
                try:
                    family = ft_playback_test.swr_radio.profile(ROOT, radio)['family']
                except ft_playback_test.swr_radio.Unsupported:
                    continue
                accepts = ft_playback_test.drive_mode_supported
                if family == 'icom':
                    for data in (0, 1):
                        self.assertTrue(accepts(family, bytes((1, data, 2)), routed))
                    for invalid in (None, b'', bytes((1, 0)), bytes((1, 2, 1)), bytes((0, 0, 1))):
                        self.assertFalse(accepts(family, invalid, routed))
                else:
                    for mode in ('2', 'C'):
                        self.assertEqual(accepts(family, mode, routed), family == 'yaesu')
                    self.assertEqual(accepts(family, '1', routed), routed)
                    self.assertFalse(accepts(family, '3', routed))

    def test_usb_drive_without_automatic_routing(self):
        self.assertEqual(self.run_control(Mock(return_value='x'), mode='2'), [True, False])

    def test_usb_to_data_usb_change_blocks_keying(self):
        self.assertEqual(self.run_control(Mock(), mode=('2', 'C'),
                                          expected='Transmit frequency unconfirmed.'), [])

    def test_only_x_stops_the_test_and_releases_ptt(self):
        keys = iter(['q', 'x'])
        self.assertEqual(self.run_control(lambda _check: next(keys)), [True, False])
        self.assertEqual(list(keys), [])

    def test_timeout_releases_ptt(self):
        elapsed = [0]

        def wait_for_key(check):
            elapsed[0] = 4.99
            check()
            elapsed[0] = 5.0
            check()
            self.fail('PTT was still active at the 5-second deadline')

        self.assertEqual(self.run_control(wait_for_key, clock=lambda: elapsed[0],
                                          expected_reading='Drive 1%. RF 25, ALC 0 raw.'),
                         [True, False])

    def test_meter_reading_is_retained_without_pressing_v(self):
        elapsed = [0]

        def wait_for_key(check):
            elapsed[0] = 1
            check()
            return 'x'

        self.assertEqual(self.run_control(wait_for_key, clock=lambda: elapsed[0],
                                          expected_reading='Drive 1%. RF 25, ALC 0 raw.'),
                         [True, False])

    def test_start_error_still_releases_ptt(self):
        with self.assertLogs('yac', level='ERROR'):
            calls = self.run_control(Mock(), transmit_error=OSError('No TX readback'))
        self.assertEqual(calls, [True, False])
