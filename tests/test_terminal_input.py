"""Queued adjustment keys must survive entry into raw terminal mode."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from modules import lang_sel

class TerminalInputTests(unittest.TestCase):
    def test_fast_adjustment_keys_are_not_flushed_between_reads(self):
        queued = list(b'..,,q')
        restored = []
        settings = [0, 1, 0, 0, 0, 0, []]
        terminal = SimpleNamespace(
            TCSANOW=0, TCSAFLUSH=2, TCSADRAIN=1,
            tcgetattr=lambda fd: settings[:],
            tcsetattr=lambda *args: restored.append(args),
        )
        def setraw(fd, when=terminal.TCSAFLUSH):
            if when == terminal.TCSAFLUSH:
                queued.clear()
        stream = SimpleNamespace(fileno=lambda: 10, isatty=lambda: True,
                                 encoding='utf-8')
        with patch.object(lang_sel.os, 'name', 'posix'), \
             patch.object(lang_sel.sys, 'stdin', stream), \
             patch.object(lang_sel.os, 'read', side_effect=lambda fd, count: bytes([queued.pop(0)])), \
             patch.dict('sys.modules', {'termios': terminal, 'tty': SimpleNamespace(setraw=setraw)}):
            self.assertEqual([lang_sel.read_key() for _ in range(5)], list('..,,q'))
        self.assertEqual(len(restored), 5)
        self.assertTrue(all(call[1] == terminal.TCSADRAIN for call in restored))

    def test_windows_extended_arrow_keys_and_enter(self):
        console = SimpleNamespace(getwch=iter(['\xe0', 'H', '\xe0', 'P', '\r']).__next__)
        with patch.object(lang_sel.os, 'name', 'nt'), patch.dict('sys.modules', {'msvcrt': console}):
            self.assertEqual([lang_sel.read_key() for _ in range(3)], ['up', 'down', '\r'])

    def test_posix_arrow_sequences_and_enter(self):
        queued = iter([b'\x1b', b'[', b'A', b'\x1b', b'O', b'B', b'\r'])
        stream = SimpleNamespace(fileno=lambda: 10, isatty=lambda: True, encoding='utf-8')
        terminal = SimpleNamespace(TCSANOW=0, TCSADRAIN=1, tcgetattr=lambda fd: [],
                                   tcsetattr=lambda *args: None)
        with patch.object(lang_sel.os, 'name', 'posix'), \
             patch.object(lang_sel.sys, 'stdin', stream), \
             patch.object(lang_sel.os, 'read', side_effect=lambda fd, count: next(queued)), \
             patch.dict('sys.modules', {'termios': terminal, 'tty': SimpleNamespace(setraw=lambda *args: None),
                                       'select': SimpleNamespace(select=lambda *args: ([10], [], []))}):
            self.assertEqual([lang_sel.read_key() for _ in range(3)], ['up', 'down', '\r'])


if __name__ == '__main__':
    unittest.main()
