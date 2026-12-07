import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from modules import memories


ROOT = Path(__file__).resolve().parents[1]


class MemoryNavigationTests(unittest.TestCase):
    def test_back_returns_directly_to_top_level(self):
        for language in ('en', 'de', 'es', 'pl'):
            with self.subTest(language=language):
                keys = iter(('q', '.', 'down', 'up', ',', 'h', 'q', 'b'))
                app = SimpleNamespace(_read_settings=Mock(return_value={}))
                with patch.object(memories.chat_int, 'show_response') as response, \
                     patch.object(memories.chat_int, 'show_invalid') as invalid, \
                     patch.object(memories.chat_int, 'show_back') as back:
                    def read_key():
                        key = next(keys)
                        if key == 'b' and invalid.called:
                            back.assert_not_called()
                        return key

                    memories.control(app, ROOT, None, language, read_key, None)

                invalid.assert_called_once_with(ROOT, language)
                back.assert_called_once_with(ROOT, language)
                title = memories.chat_int.label(ROOT, language, 'l500')
                self.assertEqual(response.call_args_list[0].args, (title,))
                self.assertEqual(sum(call.args == (title,) for call in response.call_args_list), 1)
                self.assertEqual(list(keys), [])

    def test_recall_keeps_list_open_for_another_bookmark(self):
        keys = iter(('q', '\r', 'up', '\r', 'b'))
        app = SimpleNamespace(
            _read_settings=Mock(return_value={memories.KEY: '[["5.45", "USB"], ["3.775", "LSB"]]'}),
            _spoken_mode=lambda mode, *_: mode,
            _dispatch=Mock(side_effect=['First live status', 'Second live status']),
        )
        radio = object()
        watch = SimpleNamespace(lost=False)
        with patch.object(memories, '_recall', side_effect=[('5.45', True), ('3.775', True)]) as recall, \
             patch.object(memories.chat_int, 'show_response') as response, \
             patch.object(memories.chat_int, 'show_back') as back:
            memories.control(app, ROOT, radio, 'en', lambda: next(keys), watch)

        self.assertEqual([call.args[-2:] for call in recall.call_args_list], [('5.45', 'USB'), ('3.775', 'LSB')])
        self.assertEqual([call.args for call in app._dispatch.call_args_list], [(ROOT, radio, 'en', 'w', None)] * 2)
        response.assert_called_with('Second live status')
        back.assert_called_once_with(ROOT, 'en')
        self.assertEqual(list(keys), [])

    def test_delete_confirmation_only_changes_the_selected_bookmark(self):
        stored = [['5.45', 'USB'], ['3.775', 'LSB']]
        for confirmation in ('b', '\r'):
            with self.subTest(confirmation=confirmation):
                keys = iter(('up', 'd', 'h', confirmation, 'b'))
                app = SimpleNamespace(
                    _read_settings=Mock(return_value={memories.KEY: json.dumps(stored)}),
                    _spoken_mode=lambda mode, *_: mode,
                    _write_yac_value=Mock(),
                )
                with patch.object(memories, '_recall') as recall, \
                     patch.object(memories.chat_int, 'show_response') as response:
                    self.assertTrue(memories.quick_bookmarks(app, ROOT, None, 'en', lambda: next(keys), None))

                self.assertEqual(list(keys), [])
                recall.assert_not_called()
                if confirmation == 'b':
                    app._write_yac_value.assert_not_called()
                    response.assert_called_with('3.775 MHz, LSB')
                else:
                    app._write_yac_value.assert_called_once_with(
                        ROOT / 'yac.ini', memories.KEY, json.dumps(stored[:1]))
                    response.assert_called_with('5.45 MHz, USB')
