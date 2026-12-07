"""Piper integration without loading a model, opening audio or changing services."""
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import wave

from modules import piper_speech as piper


class PiperTests(unittest.TestCase):
    def test_speaker_back_uses_the_chooser_context(self):
        from modules import piper_levels

        root = Path(__file__).resolve().parents[1]
        for first_run, wrong, back in ((True, 'b', 'q'), (False, 'q', 'b')):
            with (
                self.subTest(first_run=first_run),
                patch('builtins.input', return_value=back),
                patch.object(piper_levels.chat_int, 'finish_response'),
                patch.object(piper_levels.chat_int, 'show_response') as say,
                patch('sys.stdout', new_callable=io.StringIO),
            ):
                keys = iter(['h', 'g', wrong, back])
                self.assertIsNone(piper_levels.choose_speaker(
                    root, 'en', keys.__next__, ['First', 'Second'], 1, None, first_run=first_run,
                ))
                self.assertEqual(list(keys), [])
                self.assertTrue(any(f'{back} goes back.' in call.args[0] for call in say.call_args_list))
                self.assertFalse(any(call.args[0] == 'Invalid' for call in say.call_args_list))

    def test_more_voices_b_leaves_list_or_download_prompt(self):
        from modules import piper_levels

        root = Path(__file__).resolve().parents[1]
        voice = SimpleNamespace(path='en_US-test-medium.onnx', locale='en_US',
                                short_name='Test Voice', size_mb=1)
        for commands in (['q', 'b'], ['\r', 'q', 'b'], ['\r', 'n', 'b']):
            with (
                self.subTest(commands=commands),
                patch.object(piper_levels.piper_catalog, 'CATALOG', {'en_US-test': voice}),
                patch.object(piper_levels.piper_catalog, 'install') as install,
                patch.object(piper_levels.chat_int, 'show_response'),
            ):
                keys = iter(commands)
                self.assertIsNone(piper_levels.download_voice(
                    root, 'en', keys.__next__, SimpleNamespace(lost=False), root, [],
                ))
                self.assertEqual(list(keys), [])
                install.assert_not_called()

    def test_voice_back_key_depends_on_first_run(self):
        from modules import piper_levels

        root = Path(__file__).resolve().parents[1]
        for first_run, watch, wrong, back in (
            (True, None, 'b', 'q'),
            (False, SimpleNamespace(lost=False), 'q', 'b'),
            (False, None, 'q', 'b'),
        ):
            with (
                self.subTest(first_run=first_run, watch=watch),
                tempfile.TemporaryDirectory() as home,
                patch.object(piper_levels.Path, 'home', return_value=Path(home)),
                patch.object(piper_levels.chat_int, 'show_response') as say,
                patch.object(piper_levels, 'save') as save,
            ):
                keys = iter(['h', wrong, back])
                output = SimpleNamespace(speech=SimpleNamespace(config=SimpleNamespace(model=None)))
                self.assertFalse(piper_levels.choose_voice(root, 'en', keys.__next__, output,
                                                           watch=watch, first_run=first_run))
                self.assertEqual(list(keys), [])
                self.assertTrue(any(f'{back} keeps the current voice.' in call.args[0]
                                    for call in say.call_args_list))
                save.assert_not_called()

    def test_interruptible_playback_delivers_all_audio_to_a_slow_player(self):
        size = 256 * 1024
        real_popen = subprocess.Popen

        def slow_player(command, *, stdin, stdout):
            self.assertNotEqual(stdin, subprocess.PIPE)
            return real_popen(
                [sys.executable, '-c',
                 'import sys, time; time.sleep(0.2); '
                 'raise SystemExit(sys.stdin.buffer.read() != b"x" * int(sys.argv[1]))',
                 str(size)],
                stdin=stdin, stdout=stdout)

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(piper.subprocess, 'Popen', side_effect=slow_player) as start:
            piper.play_audio('aplay', 'default', b'x' * size, Path(directory) / 'cancel')
            start.assert_called_once()

    def test_config_uses_explicit_existing_voice_and_keeps_options_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / 'python'
            model = root / 'chosen voice.onnx'
            for path in [python, model, Path(str(model) + '.json')]:
                path.write_text('test', encoding='utf-8')
            settings = {'piper_python': str(python), 'piper_model': str(model),
                        'piper_device': 'plughw:CARD=Speaker,DEV=0', 'piper_length_scale': '0.9'}
            with patch.object(piper.shutil, 'which', return_value='/usr/bin/aplay'):
                config = piper.Config.from_settings(settings)
                self.assertEqual(config.command()[3:], ['--worker', str(model.resolve()), '/usr/bin/aplay',
                                 'plughw:CARD=Speaker,DEV=0', '0.9', '1.0'])
                self.assertEqual(config.command()[0], str(python))
                for update in [{'piper_model': ''}, {'piper_length_scale': 'nan'},
                               {'piper_length_scale': '0'}, {'piper_volume': '2'},
                               {'piper_device': '-wrong'}]:
                    with self.subTest(update=update), self.assertRaises(ValueError):
                        piper.Config.from_settings({**settings, **update})

    def test_worker_loads_once_and_plays_valid_wav_for_each_message(self):
        chunk = SimpleNamespace(sample_channels=1, sample_width=2, sample_rate=16000,
                                audio_int16_bytes=b'\x00\x00' * 160)
        voice = Mock()
        voice.synthesize.side_effect = [[chunk, chunk], [chunk], []]
        load = Mock(return_value=voice)
        synthesis = Mock(return_value=object())
        messages = ['VFO A', '14.200 MHz', '?']
        requests = [{'text': text} for text in messages]
        requests[1].update(length_scale=0.8, volume=0.6, speaker_id=1)
        incoming = io.StringIO(''.join(json.dumps(request) + '\n' for request in requests))
        outgoing = io.StringIO()
        with patch.dict('sys.modules', {'piper': SimpleNamespace(PiperVoice=SimpleNamespace(load=load),
                                                               SynthesisConfig=synthesis)}), \
             patch.object(piper.sys, 'stdin', incoming), patch.object(piper.sys, 'stdout', outgoing), \
             patch.object(piper.subprocess, 'run') as play:
            piper.worker('/voices/chosen.onnx', '/usr/bin/aplay', 'default', '0.9', '0.7')
        load.assert_called_once_with('/voices/chosen.onnx')
        self.assertEqual(
            [call.kwargs for call in synthesis.call_args_list],
            [{'length_scale': 0.9, 'volume': 0.7},
             {'length_scale': 0.8, 'volume': 0.6, 'speaker_id': 1},
             {'length_scale': 0.9, 'volume': 0.7}],
        )
        self.assertEqual(voice.synthesize.call_count, 3)
        self.assertEqual(play.call_count, 2)  # Empty synthesis is harmless.
        for call in play.call_args_list:
            self.assertEqual(call.args[0], ['/usr/bin/aplay', '-q', '-D', 'default', '-t', 'wav'])
            self.assertNotIn('shell', call.kwargs)
            with wave.open(io.BytesIO(call.kwargs['input']), 'rb') as audio:
                self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (16000, 1, 2))
        replies = [json.loads(line) for line in outgoing.getvalue().splitlines()]
        self.assertEqual(replies, [{'ready': True}] + [{'done': True}] * 3)

    def test_terminal_and_braille_text_is_unchanged_and_redraws_are_not_spoken(self):
        terminal = io.StringIO()
        speech = SimpleNamespace(say=Mock(), error=None)
        output = piper.SpokenOutput(terminal, speech)
        self.assertEqual(output.write('Gain '), 5)
        output.write('50%')
        output.flush()
        output.write('\n')
        output.write('Line one\nLine two')
        output.write('\n')
        output.write('\r123\b')
        output.flush()
        self.assertEqual(terminal.getvalue(), 'Gain 50%\nLine one\nLine two\n\r123\b')
        self.assertEqual([c.args[0] for c in speech.say.call_args_list], ['Gain 50%', 'Line one\nLine two\n'])

    def test_async_failure_notice_is_only_reported_once(self):
        speech = SimpleNamespace(say=Mock(), error='playback failed')
        errors = io.StringIO()
        output = piper.SpokenOutput(io.StringIO(), speech, 'Speech unavailable')
        with patch.object(piper.sys, 'stderr', errors):
            output.write('Still visible')
            output.flush()
            output.flush()
        self.assertEqual(errors.getvalue(), 'Speech unavailable\n')

    def test_failed_piper_switches_to_espeak_once_and_reads_later_responses(self):
        from modules import chat_int, espeak_speech
        config = piper.Config(Path('/voice/python'), Path('/voice/model.onnx'), 'aplay', 'default')
        failed = SimpleNamespace(config=config, error='playback failed', close=Mock())
        replacement = SimpleNamespace(error=None, say=Mock(), wait_until_ready=Mock())
        terminal = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hints = root / 'lang/pl/hints'
            hints.mkdir(parents=True)
            (hints / 'm075').write_text('Działa eSpeak.', encoding='utf-8')
            output = piper.SpokenOutput(terminal, failed, root=root, language='pl')
            with patch.object(piper.sys, 'stdout', output), \
                 patch.object(Path, 'home', return_value=root), \
                 patch.object(espeak_speech.EspeakConfig, 'command'), \
                 patch.object(espeak_speech, 'EspeakSpeech', return_value=replacement) as start:
                chat_int.show_prompt('')
                output.check_speech()
                output.check_speech()
                chat_int.show_response('S 9 7.159 LSB')
                chat_int.show_prompt('')
        failed.close.assert_called_once()
        start.assert_called_once_with(espeak_speech.EspeakConfig('default'), root / 'logs/yac-espeak.log', 'pl')
        self.assertEqual([call.args[0] for call in replacement.say.call_args_list],
                         ['Działa eSpeak.', 'S 9 7.159 LSB'])
        self.assertEqual(terminal.getvalue(), 'Działa eSpeak.\nS 9 7.159 LSB')

    def test_disabled_and_other_platforms_do_not_start_piper(self):
        for platform in ['win32', 'darwin', 'linux']:
            with tempfile.TemporaryDirectory() as directory, \
                 patch.object(piper.sys, 'platform', platform), patch.object(piper, 'Speech') as speech:
                original = piper.sys.stdout
                with piper.output(Path(directory)):
                    self.assertIs(piper.sys.stdout, original)
                speech.assert_not_called()

    def test_enabled_context_restores_terminal_and_closes_even_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'yac.ini').write_text('[yac]\nspeech_backend=piper\n', encoding='utf-8')
            speech = SimpleNamespace(say=Mock(), close=Mock(), error=None)
            terminal, errors = io.StringIO(), io.StringIO()
            with patch.object(piper.sys, 'platform', 'linux'), \
                 patch.object(piper.sys, 'stdout', terminal), \
                 patch.object(piper.sys, 'stderr', errors), \
                 patch.object(piper.Config, 'from_settings', return_value=object()), \
                 patch.object(piper, 'Speech', return_value=speech):
                with self.assertRaisesRegex(ValueError, 'test error'):
                    with piper.output(root):
                        print('Hello', flush=True)
                        print('Radio Error', file=piper.sys.stderr, flush=True)
                        raise ValueError('test error')
                self.assertIs(piper.sys.stdout, terminal)
                self.assertIs(piper.sys.stderr, errors)
            self.assertEqual(terminal.getvalue(), 'Hello\n')
            self.assertEqual(errors.getvalue(), 'Radio Error\n')
            self.assertEqual([call.args[0] for call in speech.say.call_args_list],
                             ['Hello\n', 'Radio Error\n'])
            speech.close.assert_called_once()

    def test_queue_is_bounded_and_helper_is_reused_without_blocking_input(self):
        ready = threading.Event()
        allow = threading.Event()
        sent = []
        class Reader:
            initial = True
            def readline(self):
                if self.initial:
                    self.initial = False
                    ready.set()
                    if not allow.wait(3):
                        raise RuntimeError('Test startup gate timed out')
                    return '{"ready": true}\n'
                return '{"done": true}\n'
            def close(self): pass
        process = SimpleNamespace(stdin=SimpleNamespace(write=sent.append, flush=lambda: None, close=lambda: None),
                                  stdout=Reader(), poll=lambda: 0)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(piper.subprocess, 'Popen', return_value=process) as start:
            speech = piper.Speech(SimpleNamespace(command=lambda: ['python', 'worker']),
                                  Path(directory) / 'worker.log', capacity=2)
            try:
                self.assertTrue(ready.wait(3))
                for text in ['old', 'second', 'latest']:
                    speech.say(text)
                self.assertEqual(speech.dropped, 1)
            finally:
                allow.set()
                speech.close()
            start.assert_called_once()
            self.assertFalse(speech.thread.is_alive())
            self.assertIsNone(speech.error)
        self.assertEqual([json.loads(line)['text'] for line in sent], ['second', 'latest'])

    def test_bad_helper_reply_stops_speech_and_closes_process(self):
        process = SimpleNamespace(stdin=SimpleNamespace(close=Mock()),
                                  stdout=io.StringIO('not JSON\n'), poll=lambda: 0)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(piper.subprocess, 'Popen', return_value=process), \
             patch.object(piper.LOG, 'exception'):
            speech = piper.Speech(SimpleNamespace(command=lambda: ['worker']), Path(directory) / 'worker.log')
            speech.thread.join(timeout=3)
            speech.close()
        self.assertIsNotNone(speech.error)
        self.assertTrue(process.stdout.closed)
        process.stdin.close.assert_called_once()

    def test_wait_until_spoken_requires_the_playback_acknowledgement(self):
        playing = threading.Event()
        finish = threading.Event()

        class Reader(io.StringIO):
            def readline(self):
                ready = super().readline()
                if ready:
                    return ready
                playing.set()
                if not finish.wait(3):
                    raise RuntimeError('Playback gate timed out')
                return '{"done": true}\n'

        process = SimpleNamespace(stdin=io.StringIO(), stdout=Reader('{"ready": true}\n'),
                                  poll=lambda: 0)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(piper.subprocess, 'Popen', return_value=process):
            speech = piper.Speech(SimpleNamespace(command=lambda: ['worker']),
                                  Path(directory) / 'worker.log')
            try:
                speech.say('Please wait')
                self.assertTrue(playing.wait(3))
                with self.assertRaisesRegex(RuntimeError, 'did not complete'):
                    speech.wait_until_spoken(timeout=0)
                finish.set()
                speech.wait_until_spoken(timeout=3)
            finally:
                finish.set()
                speech.close()

    def test_movement_interrupts_playing_value_and_keeps_other_messages(self):
        playing = threading.Event()
        finish = threading.Event()
        requests = []

        class Reader(io.StringIO):
            def readline(self):
                ready = super().readline()
                if ready:
                    return ready
                if len(requests) == 1:
                    playing.set()
                    if not finish.wait(3):
                        raise RuntimeError('Playback gate timed out')
                return '{"done": true}\n'

        def receive(line):
            requests.append(json.loads(line))

        process = SimpleNamespace(
            stdin=SimpleNamespace(write=receive, flush=lambda: None, close=lambda: None),
            stdout=Reader('{"ready": true}\n'), poll=lambda: 0)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(piper.subprocess, 'Popen', return_value=process):
            speech = piper.Speech(SimpleNamespace(command=lambda: ['worker']),
                                  Path(directory) / 'worker.log')
            try:
                speech.say('A M', movement=True)
                self.assertTrue(playing.wait(3))
                marker = Path(requests[0]['cancel'])
                speech.say('Radio Error')
                speech.say('F M', movement=True)
                speech.say('USB', movement=True)
                self.assertTrue(marker.is_file())
                finish.set()
                speech.wait_until_spoken(timeout=3)
                self.assertFalse(marker.exists())
            finally:
                finish.set()
                speech.close()
        self.assertEqual([request['text'] for request in requests], ['A M', 'Radio Error', 'USB'])

    def test_helper_cleanup_failure_is_not_reported_as_clean_shutdown(self):
        process = SimpleNamespace(stdin=SimpleNamespace(close=Mock()),
                                  stdout=io.StringIO('not JSON\n'), poll=lambda: 0)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(piper.subprocess, 'Popen', return_value=process), \
             patch.object(piper.Speech, '_stop_process', side_effect=OSError('cleanup refused')), \
             patch.object(piper.LOG, 'exception'):
            speech = piper.Speech(SimpleNamespace(command=lambda: ['worker']), Path(directory) / 'worker.log')
            speech.thread.join(timeout=3)
            with self.assertRaisesRegex(RuntimeError, 'cleanup'):
                speech.close()

    def test_launcher_environment_enables_piper_without_rewriting_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ini = root / 'yac.ini'
            original = '[yac]\nspeech_backend=terminal\n'
            ini.write_text(original, encoding='utf-8')
            speech = SimpleNamespace(say=Mock(), close=Mock(), error=None)
            with patch.object(piper.sys, 'platform', 'linux'), \
                 patch.dict(piper.os.environ, {'YAC_SPEECH_BACKEND': 'piper', 'YAC_PIPER_MODEL': '/tested/voice.onnx'}), \
                 patch.object(piper.Config, 'from_settings', return_value=object()) as config, \
                 patch.object(piper, 'Speech', return_value=speech):
                with piper.output(root):
                    pass
            self.assertEqual(config.call_args.args[0]['speech_backend'], 'piper')
            self.assertEqual(config.call_args.args[0]['piper_model'], '/tested/voice.onnx')
            self.assertEqual(ini.read_text(encoding='utf-8'), original)



if __name__ == '__main__':
    unittest.main()
