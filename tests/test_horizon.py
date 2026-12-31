"""Horizon operator tests. No network, audio device, or CAT connection required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modules import horizon, freedv_audio, freedv_macros, freedv_reporter, freedv_preview

ROOT = Path(__file__).resolve().parents[1]


class HorizonTests(unittest.TestCase):
    def setUp(self):
        yac = Mock()
        yac._frequency_ranges.return_value = [(1_800_000, 30_000_000)]
        yac._current_mode.return_value = 'USB'
        yac._current_frequency.return_value = '14.236'
        yac._read_settings.return_value = {}
        self.decoder = SimpleNamespace(yac=yac, root=ROOT, language='en', radio=Mock(),
                                       session=None, freedv_version=1)
        self.enterContext(patch.object(freedv_audio, 'Listening', side_effect=lambda *a, **k: Mock(active=True)))
        self.screen = self.enterContext(patch('modules.chat_int.show_response'))
        self.real_engines = horizon.engines
        self.engines = self.enterContext(patch.object(horizon, 'engines', return_value=['nora2', 'mondrian', 2]))

    def run_keys(self, keys):
        commands = iter(keys)
        horizon.control(self.decoder, lambda idle=None: next(commands))

    def test_publish_on_entry_only_when_enabled(self):
        self.decoder.radio.is_dummy = False
        self.decoder.yac._read_settings.return_value = dict(call='G1ABC', ft_grid='IO83', freedv_reporting='station_rx')
        with patch.object(freedv_reporter, 'Publisher') as publish:
            self.run_keys('sb')
        publish.assert_called_once()
        publish.return_value.set_state.assert_called_with(14236000, 'USB', 'nora2', False)
        publish.return_value.close.assert_called_once()

    def test_cycle_does_not_change_freedv_or_tune(self):
        self.run_keys('dddb')
        self.assertEqual(self.decoder.horizon_version, 'nora2')
        self.assertEqual(self.decoder.freedv_version, 1)
        self.decoder.yac._tune_dx_spot.assert_not_called()
        self.assertIn('Mondrian', str(self.screen.call_args_list))
        self.assertIn('RADE V2', str(self.screen.call_args_list))
        self.assertNotIn('V1', str(self.screen.call_args_list))

    def test_single_engine_and_missing(self):
        self.engines.return_value = [2]
        self.run_keys('db')
        self.assertEqual(self.decoder.horizon_version, 2)
        self.engines.return_value = []
        self.run_keys('')
        self.assertIn('No Horizon', str(self.screen.call_args_list))

    def test_hamdv_only_installed_modes(self):
        def row(mode):
            return dict(mode=mode, freq=14236000, call='G1ABC', grid='IO83', tx=True)
        rows = [row(s) for s in ('RADEV1', 'RADEV2', 'NORAV1', 'NORAV2', None, 'MONDRIAN')]
        rows.extend([None, {}, dict(row('NORAV2'), call='bad\nline'), dict(row('NORAV2'), freq=0)])
        with patch.object(horizon, 'urlopen', return_value=io.BytesIO(json.dumps({'stations':rows}).encode())):
            result = horizon.snapshot(['nora2', 2])
        self.assertEqual([row['mode'] for row in result], ['RADEV2', 'NORAV2'])

    def test_enter_selects_engine_on_confirmed_tune_and_stays_in_list(self):
        self.decoder.yac._current_frequency.return_value = '14.236'
        row = dict(mode='MONDRIAN', call='G1ABC', freq=14236000)
        with patch.object(horizon, 'snapshot', return_value=[row]) as feed:
            self.run_keys('j\rcbb')
        self.assertEqual(self.decoder.horizon_version, 'mondrian')
        self.assertGreaterEqual(feed.call_count, 3)
        self.decoder.yac._tune_dx_spot.assert_called_once_with(ROOT, self.decoder.radio,'en','14.236000','USB')

    def test_failed_tune_keeps_engine(self):
        row = dict(mode='MONDRIAN', call='G1ABC', freq=14235000)
        with patch.object(horizon, 'snapshot', return_value=[row]):
            self.run_keys('j\rbb')
        self.assertEqual(self.decoder.horizon_version, 'nora2')

    def test_listen_reopens_on_change(self):
        first, second = Mock(active=True), Mock(active=True)
        with patch.object(freedv_audio, 'Listening', side_effect=[first,second]) as listen, patch.object(
                freedv_audio,'capture_startup_diagnostics'):
            self.run_keys('dsb')
        self.assertEqual([c.args[2] for c in listen.call_args_list], ['nora2','mondrian'])
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_digits_and_preview_follow_selected_engine(self):
        with patch.object(freedv_macros,'control') as slot, patch.object(freedv_preview,'control') as preview:
            self.run_keys('1d0tb')
        self.assertEqual([c.args[4:6] for c in slot.call_args_list],[('nora2','1'),('mondrian','0')])
        self.assertEqual(preview.call_args.args[4],'mondrian')

    def test_no_v1_fallback_or_incomplete_model(self):
        with TemporaryDirectory() as directory, patch.object(freedv_audio, 'enabled', return_value=True), \
                patch.object(freedv_audio, 'load_engine', return_value=object()) as load:
            root = Path(directory)
            library, weights = horizon.paths(root, 'nora2')
            library.parent.mkdir()
            library.touch()
            self.assertEqual(self.real_engines(root), [])
            weights.touch()
            self.assertEqual(self.real_engines(root), ['nora2'])
            load.return_value = Mock()
            self.assertEqual(self.real_engines(root), ['nora2', 2])

    def test_metadata_for_horizon_and_original_freedv(self):
        publisher = object.__new__(freedv_reporter.Publisher)
        for engine, mode in [('nora2', 'NORAV2'), ('mondrian', 'MONDRIAN'), (2, 'RADEV2'), (1, 'RADEV1')]:
            publisher.set_state(14236000, 'USB', engine, True)
            self.assertEqual(publisher.state, (14236000, 'USB', mode, True))

    def test_help_and_repeat_engine_announcement(self):
        self.engines.return_value = ['nora2']
        with patch('modules.help_int.show_paged') as page:
            self.run_keys('hdb')
        self.assertIn('HamDV', page.call_args.args[2])
        self.assertEqual(sum(c.args == ('Nora V2',) for c in self.screen.call_args_list), 2)

    def test_all_languages(self):
        for language in ('en','de','es','pl'):
            folder=ROOT/'lang'/language
            self.assertIn('o) Horizon',(folder/'help/h013').read_text(encoding='utf8'))
            for number in range(633,640):
                label=(folder/'labels'/f'l{number}').read_text(encoding='utf8').strip()
                self.assertTrue(0<len(label)<=15)
            for number in range(138, 143):
                body=(folder/'help'/f'h{number}').read_text(encoding='utf8')
                self.assertIn('Horizon',body)
                self.assertNotIn(' V1',body)
