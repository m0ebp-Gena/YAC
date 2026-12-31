"""Pi audio repair through Settings Update. No package manager or sudo is run."""
import io
from pathlib import Path
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from modules import pi_audio_update as audio, update_control

ROOT = Path(__file__).resolve().parents[1]


class PiAudioUpdateTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(patch.object(audio.wifi_control, 'enabled', return_value=True))
        self.enterContext(patch.object(audio.os, 'geteuid', return_value=1000, create=True))
        self.enterContext(patch.object(Path, 'is_file', return_value=True))
        self.bridge = self.enterContext(patch.object(audio.wifi_control, 'bridge'))
        self.field = self.enterContext(patch.object(audio.wifi_control, 'field', return_value='mock-private'))
        self.run_command = self.enterContext(patch.object(audio.subprocess, 'run'))
        self.addCleanup(setattr, update_control, '_pending', None)

    def results(self, *codes):
        self.run_command.side_effect = [subprocess.CompletedProcess([], n) for n in codes]

    def check(self, keys, release=None):
        with patch.object(update_control, 'supported', return_value=True), \
             patch.object(update_control, '_lookup_while_cancellable', return_value=(True, release)):
            return update_control.confirm(ROOT, 'en', iter(keys).__next__)

    def test_no_update_repairs_system_and_venv_in_order(self):
        self.results(1, 1, 0, 0, 0, 1, 0, 0)
        self.assertFalse(self.check('y'))
        self.assertIsNone(update_control._pending)
        calls = self.run_command.call_args_list
        self.assertEqual([c.args[0][0] for c in calls if c.args[0][0].endswith('sudo')],
                         ['/usr/bin/sudo'] * 2)
        self.assertIn('libportaudio2', calls[3].args[0])
        self.assertIn('--no-remove', calls[3].args[0])
        self.assertEqual(calls[2].kwargs['input'], b'mock-private\n')
        self.assertEqual(calls[3].kwargs['input'], b'mock-private\n')
        self.assertEqual(calls[6].args[0][0], str(ROOT / '.venv/bin/python'))
        self.assertIn('pip', calls[6].args[0])
        self.assertNotIn('input', calls[6].kwargs)
        self.assertTrue(self.field.call_args.kwargs['secret'])
        self.assertEqual([c.args[0]['action'] for c in self.bridge.call_args_list],
                         ['private-start', 'private-end'])
        self.assertNotIn('mock-private', self.output.getvalue())
        self.assertNotIn('mock-private', str([c.args for c in calls]))
        self.assertIn('D A U L', self.output.getvalue())

    def test_only_python_missing_needs_no_password_or_sudo(self):
        self.results(1, 0, 1, 0, 0)
        self.check('hy')
        self.assertIn('D A U L', self.output.getvalue())
        self.assertIn('PortAudio', self.output.getvalue())
        self.field.assert_not_called()
        self.assertFalse(any('sudo' in str(c.args) for c in self.run_command.call_args_list))

    def test_working_audio_is_silent_and_never_changes_packages(self):
        self.results(0)
        self.assertFalse(self.check(''))
        self.run_command.assert_called_once()
        self.field.assert_not_called()
        self.assertNotIn('Pi audio', self.output.getvalue())

    def test_skip_and_cancel_do_not_request_credentials(self):
        for key in ('n', 'b', '', '\x03', '\x04'):
            self.results(1, 1)
            self.assertEqual(audio.offer(ROOT, 'en', lambda: key), key == 'n')
            self.field.assert_not_called()

    def test_no_password_or_no_privacy_prevents_installation(self):
        for answer in ('', 'bad\ninput', audio.wifi_control.WifiError('privacy'), EOFError()):
            self.run_command.reset_mock()
            self.results(1, 1)
            self.field.side_effect = [answer]
            self.check('y')
            self.assertEqual(self.run_command.call_count, 2)
            self.assertEqual(self.bridge.call_args.args[0], {'action': 'private-end'})

    def test_partial_repair_is_retryable_and_only_success_is_announced(self):
        for codes in [(1, 1, 1), (1, 1, 0, 100), (1, 1, 0, 0, 1),
                      (1, 0, 1, 1), (1, 0, 1, 0, 1)]:
            self.results(*codes)
            self.check('y')
            self.assertNotIn('D A U L', self.output.getvalue())
        self.results(1, 0, 1, 0, 0)
        self.check('y')
        self.assertIn('D A U L', self.output.getvalue())

    def test_no_probe_on_other_platforms_or_when_not_installed(self):
        with patch.object(audio.wifi_control, 'enabled', return_value=False):
            self.check('')
        with patch.object(Path, 'is_file', return_value=False):
            self.check('')
        with patch.object(audio.os, 'geteuid', return_value=0):
            self.check('')
        self.run_command.assert_not_called()

    def test_cancel_at_pi_question_does_not_start_selected_update(self):
        from tests.test_update_yac import release
        self.results(1, 1)
        with patch('update_yac.release_is_newer', return_value=True), \
             patch.object(update_control.ft_engine_update, 'offer', return_value=None), \
             patch.object(update_control.freedv_update, 'offer', return_value=None):
            self.assertFalse(self.check('nyb', release()))
        self.assertIsNone(update_control._pending)
        self.field.assert_not_called()

    def test_package_choice_is_independent_of_audio(self):
        from tests.test_update_yac import release
        self.results(1, 1)
        with patch('update_yac.release_is_newer', return_value=False), \
             patch.object(update_control.ft_engine_update, 'offer', return_value=None), \
             patch.object(update_control.freedv_update, 'offer', return_value=('linux-arm64', ())), \
             patch.object(update_control, 'install_freedv') as install:
            self.assertFalse(self.check('2n', release()))
        install.assert_called_once()
        self.field.assert_not_called()

    def test_prompts_and_help_in_all_languages(self):
        for language in ('en', 'de', 'es', 'pl'):
            for number in range(204, 211):
                msg = audio.hints.get_hint(ROOT, language, f'm{number}')
                self.assertTrue(msg)
                self.assertLessEqual(len(msg), 50)
            self.assertIn('PortAudio', audio.help_int.get_help(ROOT, language, 'h027'))
