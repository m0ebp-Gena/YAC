"""Local take, storage and radio checks with no real sound card or PTT."""
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from modules import freedv_macros as slots, freedv_tx as tx, user_microphone

ROOT = Path(__file__).resolve().parents[1]


class RecordingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'freedv-macros' / '1.wav'
        self.yac = Mock()
        self.yac._read_settings.return_value = dict(freedv_mic_identity='mic', freedv_listen_identity='phones')
        self.send = Mock()
        self.pause = Mock(return_value=True)
        self.resume = Mock()

    def slot(self, keys, version=1, digit='1'):
        with patch.object(slots.chat_int, 'show_response') as say, \
             patch.object(slots.chat_int, 'label', side_effect=lambda root, lang, token: token):
            slots.control(self.yac, self.root, 'en', iter(keys).__next__, version, digit,
                          self.send, self.pause, self.resume)
            return say

    def test_no_mic_or_radio_on_empty_slot(self):
        for digit in '1234567890':
            self.slot('ptb', digit=digit)
        self.send.assert_not_called()
        self.pause.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_maximum_and_atomic_replacement(self):
        original = array('h', [170, -180] * (slots.SPEECH_RATE * 30))
        slots.save(self.path, original)
        self.assertEqual(slots.load(self.path), original)
        with self.assertRaises(ValueError):
            slots.save(self.path, original + array('h', [2]))
        with patch.object(Path, 'replace', side_effect=OSError), self.assertRaises(OSError):
            slots.save(self.path, array('h', [3]))
        self.assertEqual(slots.load(self.path), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_record_keep_reject_cancel_preview_and_send(self):
        with patch.dict('sys.modules', {'sounddevice': Mock()}), \
             patch.object(slots.audio_setup, 'listen_outputs', return_value={'phones': (1, 2, 48000)}), \
             patch.object(slots.audio_setup, 'user_microphones', return_value={'mic': (2, 1, 48000)}), \
             patch.object(slots, 'MicrophoneCheck') as check, \
             patch.object(slots.freedv_preview, 'preview_sample', return_value=[.5]) as preview:
            mic = check.return_value
            mic.capture.side_effect = [(slots.SPEECH_RATE, array('f', [v]*320)) for v in (.25, .5)]
            self.slot('r y')
            mic.capture.assert_called_once()
            self.assertEqual(mic.capture.call_args.args, ('mic', 60))
            self.assertEqual(slots.load(self.path), array('h', [8192]*320))
            self.slot('r nrbb')
            self.slot('pb', 2)
            self.assertEqual(preview.call_args.args[1], 2)
            self.assertEqual(preview.call_args.args[3][0], .25)
            self.assertEqual(mic.play_samples.call_count, 3)
            self.assertEqual(self.resume.call_count, 4)
            self.send.assert_not_called()
            self.slot('tb')
            self.send.assert_called_once_with(array('h', [8192]*320))

    def test_auto_stop_and_keyboard(self):
        done = Event()
        def end(poll):
            done.set()
            poll()
        self.assertTrue(user_microphone.wait_audio(done, 1, end))
        for cmd in [' ', 'b', 'x']:
            self.assertFalse(user_microphone.wait_audio(Event(), 1, lambda tick: cmd))
        self.assertTrue(tx.cancel_pending(lambda tick: 'x'))
        self.assertFalse(tx.cancel_pending(lambda tick: tick()))

    def test_over_always_unkeys(self):
        for key in ('x', ' ', 'b', 'end', 'failure', 'lost'):
            rig = Mock()
            rig.radio._yac_connection_watch.lost = key == 'lost'
            stream = SimpleNamespace(start=Mock(), duration=1, done=Event(), data=b'123', offset=0, error=None)

            def reader(check):
                if key == 'end':
                    stream.offset = 3
                    stream.done.set()
                if key == 'failure':
                    stream.error = 'underflow'
                check()
                return key

            if key in ('failure', 'lost'):
                with self.assertRaises(RuntimeError):
                    tx.play_once(rig, stream, reader, Mock())
            else:
                tx.play_once(rig, stream, reader, Mock())
            self.assertEqual(rig.tx.call_args_list, [call(True), call(False)])

    def test_capture_limit_manual_stop_and_local_playback(self):
        class Stop(Exception):
            pass

        sd = MagicMock(CallbackStop=Stop, PortAudioError=RuntimeError)
        mic = slots.MicrophoneCheck(ROOT, 'en', Mock(), sd, lambda api: {'mic': ('USB', 1, 16000)},
                                    lambda api: {'phones': ('Speaker', 3, 16000)},
                                    {'freedv_listen_identity': 'phones'}, {})
        status = SimpleNamespace(input_overflow=False)
        source = array('f', [.125] * (60 * 16000 + 1)).tobytes()

        def input_stream(**options):
            handle = Mock()
            def enter():
                try:
                    options['callback'](source, len(source)//4, None, status)
                except Stop:
                    options['finished_callback']()
                return handle
            handle.__enter__ = Mock(side_effect=enter)
            handle.__exit__ = Mock(return_value=False)
            return handle

        sd.RawInputStream.side_effect = input_stream
        with patch.object(mic, 'say'):
            rate, audio = mic.capture('mic', 60, stop_key=Mock(side_effect=AssertionError))
            self.assertEqual(len(audio), 60 * rate)
            source = source[:800]
            rate, audio = mic.capture('mic', 60, stop_key=lambda idle: ' ')
            self.assertEqual(len(audio), 200)
            self.assertIsNone(mic.capture('mic', 60, stop_key=lambda idle: 'b'))
            self.assertTrue(mic.play_samples(rate, audio, stop_key=lambda idle: ' '))
            sd.RawOutputStream.return_value.__enter__.return_value.abort.assert_called_once()
            self.assertEqual(sd.RawOutputStream.call_args.kwargs['device'], 3)

    def test_prepared_over_routes_only_to_radio_and_pads_last_block(self):
        import sys
        class Stop(Exception):
            pass
        sd = Mock(CallbackStop=Stop, CallbackAbort=RuntimeError)
        sd.query_devices.return_value = [dict(default_samplerate=tx.MODEM_RATE, max_output_channels=2)]
        settings = dict(ft_audio_output='radio', ft_test_drive_device='radio', ft_test_drive=50)
        with patch.dict(sys.modules, {'sounddevice': sd}), \
             patch.object(tx.audio_setup, 'radio_output_index', return_value=0), \
             patch.object(tx, 'Encoder') as encoder:
            encoder.return_value.encode.return_value = [.25, -.25]
            encoder.return_value.finish.return_value = [.5]
            stream = tx.Prepared(ROOT, settings, 2, array('h', [123]))
            encoder.return_value.close.assert_called_once()
            sd.RawInputStream.assert_not_called()
            self.assertEqual(sd.RawOutputStream.call_args.kwargs['device'], 0)
            out = bytearray(32)
            with self.assertRaises(Stop):
                stream.render(out, 4, None, SimpleNamespace(output_underflow=False))
            self.assertEqual(array('f', out), array('f', [.125, .125, -.125, -.125, .25, .25, 0, 0]))
            with self.assertRaises(RuntimeError):
                stream.render(out, 4, None, SimpleNamespace(output_underflow=True))
            self.assertTrue(stream.error)
            stream.close()
            with self.assertRaises(ValueError):
                tx.Prepared(ROOT, dict(settings, ft_test_drive_device='other'), 2, array('h', [123]))

    def test_reopening_a_slot_cannot_tune_and_b_preserves_a_saved_take(self):
        pcm = array('h', [15] * 160)
        slots.save(self.path, pcm)
        with patch.dict('sys.modules', {'sounddevice': Mock()}), \
             patch.object(slots.audio_setup, 'listen_outputs', return_value={'phones': ('Speaker', 3, 48000)}), \
             patch.object(slots.audio_setup, 'user_microphones', return_value={'mic': ('USB', 1, 48000)}), \
             patch.object(slots, 'MicrophoneCheck') as mic:
            mic.return_value.capture.return_value = None
            self.slot('r b')
            self.assertEqual(slots.load(self.path), pcm)
            self.send.assert_not_called()
            self.resume.assert_called_once()
            mic.return_value.play_samples.assert_not_called()

    def test_localized_menu_and_help(self):
        for language in ('en', 'de', 'es', 'pl'):
            folder = ROOT / 'lang' / language
            for i in range(622,629):
                self.assertTrue(0 < len((folder / 'labels' / f'l{i}').read_text(encoding='utf8').strip()) <= 15)
            helptext = slots.help_int.get_help(ROOT, language, 'h137')
            self.assertIn('60', str(helptext))
            self.assertIn('***', str(helptext))

    def test_confirmed_delete_returns_to_freedv_without_another_key(self):
        pcm = array('h', [500] * 320)
        other = self.path.with_name('2.wav')
        slots.save(self.path, pcm)
        slots.save(other, pcm)
        for key in ('n', 'b'):
            self.slot('d' + key + 'b')
            self.assertEqual(slots.load(self.path), pcm)
        said = self.slot('dy')
        self.assertIn(call('1 l622'), said.call_args_list[1:])
        self.assertIsNone(slots.load(self.path))
        self.assertEqual(slots.load(other), pcm)
        self.send.assert_not_called()

    def test_failed_delete_keeps_saved_audio(self):
        pcm = array('h', [45] * 320)
        slots.save(self.path, pcm)
        with patch.object(Path, 'unlink', side_effect=PermissionError), self.assertLogs(slots.LOG):
            self.slot('dyb')
        self.assertEqual(slots.load(self.path), pcm)
