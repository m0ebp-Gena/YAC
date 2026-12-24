"""Name/callsign help, review and Y/N confirmation without hardware."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yac
from modules import dx_spots, help_int, lang_sel, name_call_sel as names
from modules.decoder_control import DecoderManager
from modules.dummy_radio import create_dummy_radio

ROOT=Path(__file__).resolve().parents[1]


class NameEntryTests(unittest.TestCase):
    def test_upgrade_offers_name_once_and_preserves_station_identity(self):
        for answer in ('y', 'n', 'b'):
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as folder:
                ini = Path(folder) / 'yac.ini'
                ini.write_text(f'[yac]\nplatform={yac.detect_platform()}\nlang=en\n'
                               'call=M0EBP\nft_grid=IO83PS\n', encoding='utf-8')
                keys = [answer, 'y'] if answer == 'y' else [answer]
                with patch.object(yac, 'find_radios', return_value=[]), \
                     patch.object(yac.time, 'sleep'), patch.object(names.os, 'system'), \
                     patch.object(lang_sel, 'read_key', side_effect=keys) as read, \
                     patch.object(names, '_edit_line', return_value='Gena'), \
                     redirect_stdout(io.StringIO()) as output:
                    yac.connect_radio(ini)
                    yac.connect_radio(ini)
                settings = yac._read_settings(ini)
                self.assertEqual(output.getvalue().splitlines().count('Add Name Y/N?'), 1)
                self.assertEqual(read.call_count, len(keys))
                self.assertEqual(settings.get('name'), 'Gena' if answer == 'y' else None)
                self.assertEqual(settings['call'], 'M0EBP')
                self.assertEqual(settings['ft_grid'], 'IO83PS')

    def test_dx_spots_requests_callsign_and_uses_it_instead_of_name(self):
        settings = {'name': 'Gena', 'lang': 'en'}
        keys = iter(('j', 'y', 'q', 'y'))
        def save(_path, key, value):
            settings[key] = value
        with patch.object(yac, 'connect_radio', return_value=create_dummy_radio()), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_set_yac_value', side_effect=save), \
             patch.object(names, '_edit_line', return_value='N0CALL'), \
             patch.object(lang_sel, 'read_key', side_effect=lambda **kwargs: next(keys)), \
             patch.object(dx_spots, 'control') as spots, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(yac.main([]), 0)
        self.assertIn('No Callsign', output.getvalue())
        self.assertEqual(spots.call_args.args[2], 'N0CALL')
        self.assertNotIn('ft_grid', settings)

    def test_missing_locator_is_saved_and_requested_decoder_opens(self):
        settings = {'call': 'N0CALL'}
        app = Mock()
        app._read_settings.return_value = settings
        app._set_yac_value.side_effect = lambda _path, key, value: settings.update({key: value})
        app._read_label.side_effect = names._read_label
        decoder = DecoderManager(app, ROOT, SimpleNamespace(), 'en')
        with patch.object(decoder, 'digital_audio', side_effect=[
                 (None, 'm174'), (None, 'm175'), (None, None)]), \
             patch('modules.audio_setup.configure_radio_device', return_value=True) as audio, \
             patch.object(decoder, 'ft_tune_preset', return_value=('14.074', None)), \
             patch.object(decoder, 'start', return_value='Ready') as start, \
             patch.object(names, '_edit_line', return_value='io83ps'), \
             patch('modules.chat_int.show_response') as show:
            decoder.decoder_view('f', iter(('y', 'b')).__next__)
        self.assertEqual([call.args[4] for call in audio.call_args_list],
                         ['recording', 'playback'])
        show.assert_any_call('No Grid')
        self.assertEqual(settings['ft_grid'], 'IO83PS')
        start.assert_called_once_with('f')

    def test_locator_is_saved_only_after_confirming_the_revised_entry(self):
        ini = ROOT / 'yac.ini'
        save = Mock()
        keys = iter(['h', 'n', 'y'])

        def read_key():
            save.assert_not_called()
            return next(keys)

        with patch.object(names, '_edit_line', side_effect=['io83', 'io83ps']) as edit, \
             patch('modules.chat_int.show_response') as show:
            names.edit_station(Mock(_set_yac_value=save), ROOT, 'en', read_key, 'ft_grid')

        self.assertEqual([call.args[0] for call in edit.call_args_list], ['', 'IO83'])
        show.assert_any_call('Locator = IO83')
        show.assert_any_call('Locator = IO83PS')
        save.assert_called_once_with(ini, 'ft_grid', 'IO83PS')

    def test_language_selection_uses_shared_confirmation_and_y(self):
        for number,language in enumerate(lang_sel.LANGUAGE_CODES,1):
            with self.subTest(language=language),patch.object(lang_sel,'read_key',side_effect=[str(number),' ','Y']),redirect_stdout(io.StringIO()) as output:
                self.assertEqual(lang_sel.show_language_menu(ROOT),language)
                self.assertIn(names._read_label(ROOT,language,'l007',''),output.getvalue())

    def test_selected_language_help_and_y_confirm(self):
        for language in ('en','de','es','pl'):
            with self.subTest(language=language),patch.object(names,'_edit_line',return_value='Gena') as edit, \
                 patch.object(lang_sel,'read_key',return_value='Y'),patch.object(names,'_write_call') as save, \
                 patch.object(names.os,'system'),redirect_stdout(io.StringIO()) as output:
                self.assertEqual(names.collect_name(ROOT,ROOT/'yac.ini',language),'Gena')
                save.assert_called_once_with(ROOT/'yac.ini','Gena', key='name')
                edit.assert_called_once_with('')
                text=output.getvalue()
                self.assertTrue(text.startswith(names._read_label(ROOT,language,'l587','') + '\n'))
                self.assertNotIn(help_int.get_help(ROOT,language,'h028'),text)
                for token in ('l587','l588','l007'):
                    label=names._read_label(ROOT,language,token,'')
                    self.assertLessEqual(len(label),15)
                    self.assertIn(label,text)
                self.assertIn(names._read_label(ROOT,language,'l588','')+' Gena',text)

    def test_n_opens_blank_field_and_saves_only_revised_entry(self):
        with patch.object(names,'_edit_line',side_effect=['Gena','M0EBP']) as edit, \
             patch.object(lang_sel,'read_key',side_effect=['n','y']), \
             patch.object(names,'_write_call') as save,patch.object(names.os,'system'), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(names.collect_name(ROOT,ROOT/'yac.ini','en'),'M0EBP')
        self.assertEqual([c.args[0] for c in edit.call_args_list],['',''])
        save.assert_called_once_with(ROOT/'yac.ini','M0EBP', key='name')

    def test_space_and_e_do_not_confirm_or_edit_and_h_returns(self):
        with patch.object(names,'_edit_line',return_value='Gena') as edit, \
             patch.object(lang_sel,'read_key',side_effect=[' ','e','h','y']), \
             patch.object(names,'_write_call') as save,patch.object(names.os,'system'), \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(names.collect_name(ROOT,ROOT/'yac.ini','en'),'Gena')
        edit.assert_called_once_with('')
        save.assert_called_once_with(ROOT/'yac.ini','Gena', key='name')
        self.assertEqual(output.getvalue().splitlines().count('Continue Y/N?'),2)
        self.assertIn(help_int.get_help(ROOT,'en','h028'),output.getvalue())
