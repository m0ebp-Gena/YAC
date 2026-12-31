from pathlib import Path
from queue import Queue
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from modules import freedv_tx


class FreeDVTransmitTests(unittest.TestCase):
    def test_operator_voice_only_on_sixty_metres(self):
        root = Path(__file__).resolve().parents[1]
        for hz in (5_363_000, 5_368_500, 5_403_500):
            self.assertTrue(freedv_tx.voice_frequency_allowed(root, 1, hz))
            self.assertFalse(freedv_tx.region_plan.contains(root, 1, hz))
        for hz in (0, 5_249_999, 5_447_001, 5_450_000, 6_000_000, 14_349_999):
            self.assertFalse(freedv_tx.voice_frequency_allowed(root, 1, hz))
        self.assertTrue(freedv_tx.voice_frequency_allowed(root, 1, 14_236_000))

    def test_power_uses_native_or_scaled_value_without_writing(self):
        rig = Mock(power={'encoding':'bcd', 'watts_at_full_scale':100})
        rig.read.return_value = '0255'
        self.assertEqual(freedv_tx.power_setting(rig), 100)
        rig.power = {'encoding':'bcd', 'watts_at_full_scale':200}
        self.assertGreater(freedv_tx.power_setting(rig), 100)
        rig.power = {}
        rig.read.return_value = '150'
        self.assertEqual(freedv_tx.power_setting(rig), 150)
        rig.write.assert_not_called()
        rig.tx.assert_not_called()

    def test_voice_sixty_keeps_usb_split_and_verified_dial_guards(self):
        from unittest.mock import patch
        root = Path(__file__).resolve().parents[1]
        app = Mock()
        app._current_mode_code.return_value = '2'
        radio = Mock()
        rig = Mock(family='yaesu')
        rig.tx_state.return_value = False
        with patch.object(freedv_tx.split_control, 'Radio') as split, \
             patch.object(freedv_tx.region_plan, 'transmit_frequency', return_value=5_403_500) as dial:
            split.return_value.prepare.return_value.on = False
            def check():
                return freedv_tx.check_radio(app, root, radio, rig, {'region':'1'})
            self.assertEqual(check(), ('2', 5_403_500))
            split.return_value.prepare.return_value.on = True
            self.assertRaises(ValueError, check)
            split.return_value.prepare.return_value.on = False
            dial.return_value = None
            self.assertRaises(ValueError, check)
            dial.return_value = 5_363_000
            app._current_mode_code.return_value = '1'
            self.assertRaises(ValueError, check)
            app._current_mode_code.return_value = '2'
            rig.tx_state.return_value = True
            self.assertRaises(ValueError, check)
            rig.tx.assert_not_called()

    def test_icom_usb_uses_ci_v_data_flag(self):
        app = Mock()
        rig = Mock(family='icom')
        rig.tx_state.return_value = False
        from unittest.mock import patch
        with patch.object(freedv_tx.split_control, 'Radio') as split, \
             patch.object(freedv_tx.region_plan, 'transmit_frequency', return_value=14236000), \
             patch.object(freedv_tx.region_plan, 'selected', return_value='1'), \
             patch.object(freedv_tx.region_plan, 'contains', return_value=True):
            split.return_value.prepare.return_value.on = False
            rig.read.return_value = bytes((1, 0, 2))
            self.assertEqual(freedv_tx.check_radio(app, None, Mock(), rig, {})[1], 14236000)
            for bad in (bytes((1, 1, 2)), bytes((0, 0, 2))):
                rig.read.return_value = bad
                with self.assertRaises(ValueError):
                    freedv_tx.check_radio(app, None, Mock(), rig, {})

    def test_radio_callback_drains_tail_without_blocking_encoder(self):
        stream = freedv_tx.Streaming.__new__(freedv_tx.Streaming)
        stream.up = freedv_tx.Resampler(8000, 8000)
        stream.drive, stream.channels = 1, 1
        stream.playback, stream.playing = Queue(maxsize=4), bytearray()
        stream.aborted, stream.done = Event(), Event()
        stream.primed = False
        stream.stop_callback = type('Stop', (Exception,), {})
        stream.output = Mock()
        stream.play([0.25])
        stream.play([0.5, 0.75])
        stream.output.write.assert_not_called()
        data = bytearray(8)
        stream.render(data, None, None, None)
        self.assertEqual(data.hex(), '0000803e0000003f')
        stream.done.set()
        with self.assertRaises(stream.stop_callback):
            stream.render(data, None, None, None)
        self.assertEqual(data.hex(), '0000403f00000000')

    def test_x_drains_the_end_of_over_before_unkeying(self):
        calls = []
        rig = Mock(radio=SimpleNamespace(_yac_connection_watch=SimpleNamespace(lost=False)))
        rig.tx.side_effect = calls.append
        stream = Mock(error=None)
        stream.done.is_set.return_value = False
        stream.start.side_effect = lambda: calls.append('audio started')
        stream.finish.side_effect = lambda: calls.append('audio drained')
        freedv_tx.over(rig, stream, lambda check: 'x', lambda: calls.append('announced'))
        self.assertEqual(calls, [True, 'audio started', 'announced', 'audio drained', False])

    def test_audio_failure_still_unkeys_the_radio(self):
        rig = Mock(radio=SimpleNamespace(_yac_connection_watch=SimpleNamespace(lost=False)))
        stream = Mock()
        stream.start.side_effect = RuntimeError('Audio device lost')
        with self.assertRaisesRegex(RuntimeError, 'Audio device lost'):
            freedv_tx.over(rig, stream, Mock(), Mock())
        self.assertEqual([call.args for call in rig.tx.call_args_list], [(True,), (False,)])
