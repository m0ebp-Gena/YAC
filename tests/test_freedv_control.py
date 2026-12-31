"""Regression tests for the Windows FreeDV receive and Reporter flows."""
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from modules import freedv_control, freedv_reporter
from modules.freedv_audio import DeviceError

ROOT = Path(__file__).resolve().parents[1]


class FreeDVTests(unittest.TestCase):
    def test_reporter_waits_for_stations_after_chat_and_empty_batches(self):
        def event(name, *payload):
            return '42' + json.dumps([name, *payload])

        responses = [
            '0{"sid":"test"}', 'ok',
            '\x1e'.join(('40', event('bulk_update', [['chat_message', {}]]),
                         event('bulk_update', []))),
            '\x1e'.join((event('connection_successful'), event('bulk_update', [
                ['new_connection', {'sid': 'a', 'callsign': 'DL2BHM', 'grid_square': 'JO62'}],
                ['freq_change', {'sid': 'a', 'freq': 14_236_000}],
            ]))),
            'ok',
        ]
        with patch.object(freedv_reporter, 'urlopen',
                          side_effect=[BytesIO(packet.encode()) for packet in responses]) as request:
            rows = freedv_reporter.snapshot()
        self.assertEqual([(row['call'], row['freq']) for row in rows], [('DL2BHM', 14_236_000)])
        self.assertEqual(request.call_args.args[0].data, b'1')

    def test_reporter_returns_empty_if_no_stations_follow_an_empty_batch(self):
        with patch.object(freedv_reporter, 'urlopen', side_effect=[
            BytesIO(b'0{"sid":"test"}'), BytesIO(b'ok'),
            BytesIO(b'42["bulk_update",[]]'), TimeoutError(), BytesIO(b'ok'),
        ]):
            self.assertEqual(freedv_reporter.snapshot(), [])

    def setUp(self):
        self.enterContext(patch.object(freedv_control.freedv_audio, 'Listening',
                                       side_effect=lambda *args, **kwargs: Mock(active=True)))

    def decoder(self):
        app = Mock()
        app._frequency_ranges.return_value = [(1_800_000, 30_000_000)]
        app._current_mode.return_value = 'USB'
        return SimpleNamespace(yac=app, root=ROOT, language='en', radio=Mock(), session=None,
                               freedv_version=1)

    def test_auto_listen_stops_and_restarts_without_retuning(self):
        decoder = self.decoder()
        decoder.yac._read_settings.return_value = {}
        initial, resumed = Mock(active=True), Mock(active=True)
        with patch.object(freedv_control.freedv_audio, 'Listening', side_effect=[initial, resumed]), \
             patch.object(freedv_reporter, 'Publisher') as publish, \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(decoder, iter('ssb').__next__)
        initial.close.assert_called_once()
        resumed.close.assert_called_once()
        publish.assert_not_called()
        decoder.yac._tune_dx_spot.assert_not_called()
        self.assertEqual([c.args[0] for c in show.call_args_list],
                         ['Free D V', 'RADE V1', 'Free D V On', 'Free D V Off', 'Free D V On', 'Top Level'])

    def test_voice_power_reminder_only_once_per_band_visit(self):
        decoder = self.decoder()
        decoder.yac._read_settings.return_value = {}
        decoder.yac._tune_dx_spot.return_value = 'USB'
        decoder.yac._current_frequency.side_effect = ['5.4035', '5.4035', '5.363', '5.363',
                                                      '7.177', '7.177', '5.4035', '5.4035']
        rig = Mock(power={})
        rig.read.side_effect = ['150', '100']
        with patch('modules.swr_radio.Radio', return_value=rig), \
             patch.object(freedv_control, 'transmit_supported', return_value=True), \
             patch('modules.chat_int.show_response') as display:
            freedv_control.control(decoder, iter('g343bb').__next__)
        lines = [entry.args[0] for entry in display.call_args_list]
        self.assertEqual(sum('PEP' in line for line in lines), 2)
        self.assertEqual(sum('150 W' in line for line in lines), 1)
        rig.tx.assert_not_called()
        rig.write.assert_not_called()

    def test_version_switch_restarts_live_decode_without_retuning(self):
        decoder = self.decoder()
        v1, v2 = Mock(active=True), Mock(active=True)
        with patch.object(freedv_control.freedv_audio, 'Listening', side_effect=[v1, v2]) as start, \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(decoder, iter(('d', 'b')).__next__)
        self.assertEqual([entry.args[-1] for entry in start.call_args_list], [1, 2])
        self.assertEqual(decoder.freedv_version, 2)
        v1.close.assert_called_once_with()
        v2.close.assert_called_once_with()
        show.assert_any_call('RADE V2')
        decoder.yac._tune_dx_spot.assert_not_called()

    def test_reporter_selects_reported_rade_version_after_verified_tune(self):
        decoder = self.decoder()
        decoder.yac._current_frequency.return_value = '7.177'
        decoder.yac._current_mode.return_value = 'USB'
        decoder.yac._tune_dx_spot.return_value = '7.177 USB'
        row = dict(call='VK1TEST', freq=7_177_000, mode='RADE V2', sideband='LSB')
        with patch.object(freedv_reporter, 'snapshot', return_value=[row]), \
             patch('modules.chat_int.show_response'):
            freedv_control.control(decoder, iter(('j', '\r', 'b', 'b')).__next__)
        self.assertEqual(decoder.freedv_version, 2)
        decoder.yac._tune_dx_spot.assert_called_once_with(ROOT, decoder.radio, 'en', '7.177000', 'USB')

    def test_where_reads_live_radio_without_interrupting_listening_or_reporter(self):
        decoder = self.decoder()
        decoder.yac._current_frequency.return_value = '7.177'
        decoder.yac._dispatch.return_value = '7.177 USB'
        live = Mock(active=True)
        rows = [dict(call='DL2BHM', freq=7_177_000), dict(call='GW3UZS', freq=7_180_000)]
        with patch.object(freedv_reporter, 'snapshot', return_value=rows), \
             patch.object(freedv_control.freedv_audio, 'Listening', return_value=live) as listen, \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(decoder, iter(('w', 'j', '.', 'w', '\r', 'b', 'b')).__next__)
        status_read = call(ROOT, decoder.radio, 'en', 'w', None)
        self.assertEqual(decoder.yac._dispatch.call_args_list, [status_read, status_read])
        self.assertEqual(show.call_args_list.count(call('7.177 USB')), 2)
        decoder.yac._tune_dx_spot.assert_called_once_with(ROOT, decoder.radio, 'en', '7.180000', 'USB')
        listen.assert_called_once()
        live.close.assert_called_once_with()

    def test_v1_preset_and_listening_use_usb(self):
        decoder = self.decoder()
        decoder.yac._current_mode.side_effect = ['LSB', 'USB']
        decoder.yac._available_modes.return_value = [('2', 'USB')]
        with patch.object(freedv_control.freedv_audio, 'Listening', return_value=Mock(active=True)) as listen, \
             patch('modules.chat_int.show_response'):
            freedv_control.control(decoder, iter(('g', '4', 'b', 'b')).__next__)
        decoder.yac._tune_dx_spot.assert_called_once_with(ROOT, decoder.radio, 'en', '7.177', 'USB')
        decoder.yac._set_mode.assert_called_once_with(decoder.radio, '2')
        listen.assert_called_once()

    def test_guides_both_devices_and_stops_at_top_level(self):
        decoder = self.decoder()
        live = Mock(active=True)
        with patch.object(freedv_control.freedv_audio, 'Listening',
                          side_effect=[DeviceError('recording'), DeviceError('listen'), live]) as start, \
             patch.object(freedv_control.audio_setup, 'configure_freedv_device', return_value=True) as setup, \
             self.assertLogs(freedv_control.LOG, level='DEBUG') as diagnostics, \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(decoder, iter(('b',)).__next__)
        self.assertEqual(show.call_args_list[:2], [call('Free D V'), call('RADE V1')])
        self.assertEqual(show.call_args_list[-2:], [call('Free D V On'), call('Top Level')])
        self.assertEqual([entry.args[-1] for entry in setup.call_args_list], ['recording', 'listen'])
        self.assertEqual([record.getMessage() for record in diagnostics.records], [
            'FreeDV needs recording audio setup',
            'FreeDV needs listen audio setup', '* FreeDV: B',
        ])
        self.assertTrue(all(record.exc_info is None for record in diagnostics.records))
        self.assertEqual(start.call_count, 3)
        live.close.assert_called_once_with()

    def test_cancel_keeps_listening_off(self):
        with patch.object(freedv_control.freedv_audio, 'Listening', side_effect=DeviceError('listen')) as start, \
             patch.object(freedv_control.audio_setup, 'configure_freedv_device', return_value=False), \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(self.decoder(), iter(('b',)).__next__)
        self.assertNotIn(call('Free D V On'), show.call_args_list)
        self.assertEqual(show.call_args_list[-2:], [call('Free D V'), call('Top Level')])
        start.assert_called_once()


    def test_slots_do_not_retune_or_transmit_during_preparation_cancel(self):
        decoder = self.decoder()
        decoder.radio = SimpleNamespace(model_id='0840', protocol='CAT', civ_address=None, is_dummy=False)
        decoder.yac._read_settings.return_value = {'ft_audio_output': 'Radio'}
        rig = Mock()
        rig.tx_state.return_value = False
        keys = iter('1tyxbb')
        with patch('modules.swr_radio.Radio', return_value=rig), \
             patch('modules.freedv_tx.check_radio', return_value=('2', 14236000)), \
             patch('modules.freedv_macros.load', return_value=[250]*160), \
             patch('modules.freedv_tx.Prepared') as prepared, \
             patch('modules.freedv_tx.Streaming') as live, \
             patch('modules.chat_int.show_response'):
            freedv_control.control(decoder, lambda idle=None: next(keys))
        decoder.yac._tune_dx_spot.assert_not_called()
        prepared.return_value.close.assert_called_once()
        live.assert_not_called()
        rig.tx.assert_not_called()

    def test_slot_send_once_rechecks_radio_and_resumes(self):
        decoder = self.decoder()
        decoder.radio = SimpleNamespace(model_id='0840', protocol='CAT', civ_address=None, is_dummy=False)
        decoder.yac._read_settings.return_value = {'ft_audio_output': 'Radio'}
        rig = Mock()
        rig.tx_state.return_value = False
        keys = iter('0tybb')
        def next_key(idle=None):
            if idle:
                idle()
            return next(keys)
        with patch('modules.swr_radio.Radio', return_value=rig), \
             patch('modules.freedv_tx.check_radio', return_value=('2', 14236000)) as check, \
             patch('modules.freedv_macros.load', return_value=[250]*160), \
             patch('modules.freedv_tx.Prepared') as prepared, \
             patch('modules.freedv_tx.play_once') as play, \
             patch.object(freedv_control.freedv_audio, 'Listening', return_value=Mock(active=True)) as listen, \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(decoder, next_key)
        self.assertEqual(check.call_count, 2)
        play.assert_called_once()
        prepared.return_value.close.assert_called_once()
        self.assertEqual(listen.call_count, 2)
        self.assertIn(call('Receive'), show.call_args_list)

    def test_manual_radio_input_confirmed_before_free_dv_ptt(self):
        for model, protocol, address in [('0840', 'CAT', None), ('0800', 'CAT', None),
                                         ('ic-7300', 'CI-V', 0x94)]:
            for answer in ('y', 'n', 'b'):
                with self.subTest(model=model, answer=answer):
                    decoder = self.decoder()
                    decoder.radio = SimpleNamespace(model_id=model, protocol=protocol,
                                                    civ_address=address, is_dummy=False)
                    decoder.yac._read_settings.return_value = {'ft_audio_output': 'Radio'}
                    rig = Mock()
                    rig.tx_state.return_value = False
                    with patch('modules.swr_radio.Radio', return_value=rig), \
                         patch('modules.freedv_tx.check_radio', return_value=('2', 14236000)) as check, \
                         patch('modules.freedv_tx.Streaming') as stream, \
                         patch('modules.freedv_tx.over') as over, \
                         patch('modules.audio_routing.Routing') as routing, \
                         patch.object(freedv_control.freedv_audio, 'Listening', return_value=Mock(active=True)), \
                         patch('modules.chat_int.show_response'):
                        freedv_control.control(decoder, iter(('k', answer, 'b')).__next__)
                    routing.assert_not_called()
                    self.assertEqual(check.call_count, 2 if answer == 'y' else 1)
                    self.assertEqual(stream.call_count, int(answer == 'y'))
                    self.assertEqual(over.call_count, int(answer == 'y'))

    def test_production_transmit_profiles_and_dummy_guard(self):
        from modules import ft_reply
        for model in ft_reply.MODELS:
            radio = SimpleNamespace(model_id=model.upper(), is_dummy=False)
            self.assertTrue(freedv_control.transmit_supported(radio))
            radio.is_dummy = True
            self.assertFalse(freedv_control.transmit_supported(radio))
        for model in ('ic-7110', '019', 'kx2', 'g90', 'unknown'):
            self.assertFalse(freedv_control.transmit_supported(SimpleNamespace(model_id=model, is_dummy=False)))

    def test_interrupted_over_announces_receive_after_radio_confirms(self):
        decoder = self.decoder()
        decoder.radio.model_id, decoder.radio.is_dummy = '0761', False
        radio = Mock()
        radio.tx_state.return_value = False
        with patch('modules.swr_radio.Radio', return_value=radio), \
             patch('modules.freedv_tx.check_radio', return_value=('2', 7110500)), \
             patch('modules.freedv_tx.Streaming') as stream, \
             patch('modules.freedv_tx.over', side_effect=RuntimeError('Microphone overrun')), \
             patch('modules.audio_routing.Routing'), \
             patch.object(freedv_control.freedv_audio, 'Listening', return_value=Mock(active=True)) as listen, \
             self.assertLogs(freedv_control.LOG, level='ERROR'), \
             patch('modules.chat_int.show_response') as show:
            freedv_control.control(decoder, iter(('k', 'b')).__next__)
        self.assertIn(call('Receive'), show.call_args_list)
        stream.return_value.close.assert_called_once_with()
        self.assertEqual(listen.call_count, 2)

    def test_report_options_defaults_to_off_and_saves_only_on_enter(self):
        decoder = self.decoder()
        with patch('modules.chat_int.show_response') as show, \
             patch.object(freedv_reporter, 'snapshot') as network:
            decoder.yac._read_settings.return_value = {}
            freedv_control.control(decoder, iter(('p', 'up', 'b', 'b')).__next__)
            show.assert_any_call('Reporting Off')
            show.assert_any_call('Station Only')
            decoder.yac._write_yac_value.assert_not_called()

            freedv_control.control(decoder, iter(('p', 'down', '\r', 'b')).__next__)
            decoder.yac._write_yac_value.assert_called_once_with(
                ROOT / 'yac.ini', 'freedv_reporting', 'station_rx')
            show.assert_any_call('Station + RX')
            self.assertEqual(show.call_args_list[-2:], [call('Free D V'), call('Top Level')])
        network.assert_not_called()

    def test_reporter_filter_and_tune_keeps_reporter_open(self):
        rows = [
            dict(call='G1TEST', freq=14_236_000, grid='IO91', mode='RADE V1'),
            dict(call='VK1TEST', freq=7_177_000, grid='QF44', sideband='USB', mode='RADE V2'),
        ]
        tune = Mock(return_value='Tuned')
        keys = iter(('f', '.', 'up', '.', 'up', '.', 'up', '.', '\r', '.', '\r', 'c', 'b'))
        with patch.object(freedv_reporter, 'snapshot', return_value=rows) as snapshot, \
             patch('modules.chat_int.show_response') as show:
            freedv_reporter.control(ROOT, 'en', keys.__next__, tune, '14.236',
                                    live_frequency=lambda: '14.236')
        tune.assert_called_once_with('7.177000', 'USB')
        self.assertEqual(snapshot.call_count, 3)
        show.assert_any_call('All Stations')
        show.assert_any_call('VK1TEST 7.177 RADE V2')
        self.assertEqual(show.call_args_list[-2:], [
            call(freedv_reporter.chat_int.label(ROOT, 'en', 'l551')),
            call('VK1TEST 7.177 RADE V2'),
        ])

    def test_reporter_filter_survives_restart_and_back(self):
        import tempfile
        import yac

        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as folder, \
             patch.object(freedv_reporter, 'snapshot', return_value=[]), \
             patch('modules.chat_int.show_response') as show:
            root = Path(folder)
            label = freedv_control.chat_int.label
            labels = patch.object(freedv_control.chat_int, 'label',
                                  side_effect=lambda _, *args: label(ROOT, *args))
            ini = root / 'yac.ini'
            for dial, keys in [('14.236', ('j', 'f', '.', '\r', 'b', 'b')),
                               ('7.177', ('j', 'f', '.', 'b', 'b', 'b'))]:
                decoder = self.decoder()
                decoder.root = root
                decoder.yac._read_settings = yac._read_settings
                decoder.yac._set_yac_value = yac._set_yac_value
                decoder.yac._current_frequency.return_value = dial
                with labels:
                    freedv_control.control(decoder, iter(keys).__next__)
                self.assertEqual(freedv_reporter.Filters.from_settings(yac._read_settings(ini)),
                                 freedv_reporter.Filters(True, 1))
            show.assert_any_call(label(ROOT, 'en', 'l548').format(band=40, region=1))

    def test_reporter_keeps_region_when_reopened(self):
        rows = [
            dict(call='G1TEST', freq=14_236_000, grid='IO91'),
            dict(call='W8TEST', freq=14_236_000, grid='EN82'),
            dict(call='ND0TEST', freq=14_236_000, grid=None),
        ]
        selection = freedv_reporter.Filters()
        with patch.object(freedv_reporter, 'snapshot', return_value=rows), \
             patch('modules.chat_int.show_response') as show:
            for keys in (('f', '.', '\r', '.', 'b'), ('c', 'up', 'b')):
                freedv_reporter.control(ROOT, 'en', iter(keys).__next__, Mock(), '14.236',
                                        live_frequency=lambda: '14.236', selection=selection,
                                        country_region=lambda call: 2)
                self.assertEqual(selection.region, 1)
                self.assertEqual(show.call_args_list[-2:], [call('G1TEST 14.236')] * 2)
                show.reset_mock()


if __name__ == '__main__':
    unittest.main()
