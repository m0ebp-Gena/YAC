"""Verify the Pi password prompt without reading or changing credentials."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from modules import pi_password


ROOT = Path(__file__).resolve().parents[1]


class PasswordPromptTests(unittest.TestCase):
    def setUp(self):
        self.helper = self.enterContext(patch.object(pi_password, 'SSH_HELPER'))
        self.helper.is_file.return_value = True
        self.config = self.enterContext(patch.object(pi_password, 'SSH_CONFIG'))
        self.config.is_symlink.return_value = False
        self.config.read_bytes.return_value = b'PasswordAuthentication no\n'
        self.show = self.enterContext(patch.object(pi_password.chat_int, 'show_response'))
        self.bridge = self.enterContext(patch.object(pi_password.wifi_control, 'bridge'))
        self.field = self.enterContext(patch.object(pi_password.wifi_control, 'field'))
        self.change = self.enterContext(patch.object(pi_password, 'change_password'))
        self.run_helper = self.enterContext(patch.object(pi_password.subprocess, 'run'))

    def drive(self, keys, language='en'):
        pi_password.control(ROOT, language, iter(keys).__next__, SimpleNamespace(lost=False))
        return [item.args[0] for item in self.show.call_args_list]

    def test_both_menus_announce_keys_and_back_without_password(self):
        main = 'Change Settings\n1 System Password\n2 SSH Login\nB Back'
        self.assertEqual(self.drive('2Bb'), [main, 'Currently Off\nB Back\nC Change', main])
        self.bridge.assert_not_called()
        self.field.assert_not_called()
        self.run_helper.assert_not_called()
        self.change.assert_not_called()

    def test_legacy_image_omits_ssh_and_rejects_unavailable_keys(self):
        self.helper.is_file.return_value = False
        main = 'Change Settings\n1 System Password\nB Back'
        self.assertEqual(self.drive('2qb'), [main, 'Invalid', main, 'Invalid', main])
        self.config.read_bytes.assert_not_called()
        self.field.assert_not_called()
        self.run_helper.assert_not_called()

    def test_one_prompts_privately_for_the_system_password_only(self):
        self.field.side_effect = ['current', 'replacement', 'replacement']
        self.assertIn('Password changed.', self.drive('1'))
        self.change.assert_called_once_with('current', 'replacement')
        self.assertTrue(all(c.kwargs['secret'] for c in self.field.call_args_list))
        self.run_helper.assert_not_called()

    def test_change_only_after_c_and_announce_result(self):
        for before, after, current, changed in [('yes', 'off', 'On', 'Off'), ('no', 'on', 'Off', 'On')]:
            with self.subTest(before=before):
                self.config.read_bytes.return_value = f'PasswordAuthentication {before}\n'.encode()
                self.field.return_value = 'example'
                self.run_helper.return_value = SimpleNamespace(returncode=0, stdout=f'READY\n{after}\n'.encode())
                lines = self.drive('2C')
                self.assertEqual(lines[1].splitlines()[0], 'Currently ' + current)
                self.assertEqual(lines[-1], 'Currently ' + changed)
                self.assertNotIn('example', str(lines))
                self.assertEqual(self.bridge.call_args_list,
                                 [call({'action': 'private-start'}), call({'action': 'private-end'})])
                self.field.assert_called_once_with('Current password?', secret=True)
                self.run_helper.assert_called_once()
                self.assertEqual(self.run_helper.call_args.kwargs['input'], b'example\n')
                self.bridge.reset_mock()
                self.field.reset_mock()
                self.run_helper.reset_mock()
                self.show.reset_mock()
        self.change.assert_not_called()

    def test_cancel_blank_or_changed_state_never_toggles(self):
        self.field.return_value = ''
        self.assertEqual(self.drive('2c')[-1], 'Aborted')
        self.field.return_value = 'example'
        self.config.read_bytes.side_effect = [b'PasswordAuthentication no\n', b'PasswordAuthentication yes\n']
        self.drive('2c')
        self.run_helper.assert_not_called()

    def test_unknown_state_never_offers_change(self):
        self.config.read_bytes.side_effect = PermissionError()
        lines = self.drive('2b')
        self.assertNotIn('C Change', str(lines))
        self.field.assert_not_called()
        self.run_helper.assert_not_called()

    def test_available_help_and_labels_in_each_language(self):
        for language in ('en', 'de', 'es', 'pl'):
            with self.subTest(language=language):
                lines = self.drive('h2hbb', language)
                self.assertEqual(lines[0], lines[2])
                self.assertEqual(lines[3], lines[5])
                self.assertEqual(lines[0], lines[-1])
                self.assertIn('c)', lines[4])
                for index in range(641, 647):
                    label = pi_password.chat_int.label(ROOT, language, f'l{index}')
                    self.assertTrue(label)
                    self.assertLessEqual(len(label), 15)
                self.show.reset_mock()
        self.run_helper.assert_not_called()
