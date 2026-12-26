from queue import Queue
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from modules import freedv_tx


class FreeDVTransmitTests(unittest.TestCase):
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
