"""Verify the Pi password prompt without reading or changing credentials."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules import pi_password


class PasswordPromptTests(unittest.TestCase):
    def test_n_cancels_and_q_keeps_the_prompt_open(self):
        root = Path(__file__).resolve().parents[1]
        keys = iter(['q', 'n'])
        with (
            patch.object(pi_password, 'SSH_HELPER') as ssh,
            patch.object(pi_password.chat_int, 'show_response') as say,
            patch.object(pi_password.wifi_control, 'bridge') as bridge,
            patch.object(pi_password.wifi_control, 'field') as field,
            patch.object(pi_password, 'change_password') as change,
        ):
            ssh.is_file.return_value = False
            pi_password.control(root, 'en', keys.__next__, SimpleNamespace(lost=False))
        self.assertEqual([call.args[0] for call in say.call_args_list],
                         ['Change password? Y/N', 'Invalid', 'Change password? Y/N', 'Aborted'])
        self.assertEqual(list(keys), [])
        bridge.assert_not_called()
        field.assert_not_called()
        change.assert_not_called()
