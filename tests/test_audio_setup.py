import json
from pathlib import Path
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock, patch

import yac
from modules import audio_setup

ROOT = Path(__file__).resolve().parents[1]


def device(name, channels=2):
    return dict(name=name, max_input_channels=channels, hostapi=0)


class AudioSetupTests(unittest.TestCase):
    def test_playback_check_and_cancel_do_not_save(self):
        engine = ROOT / 'modules/nexus_ft8.py'
        with patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'audio_devices', return_value=['Radio output', 'Speakers']), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en',
                                    iter(['down', ',', '\r', 'up', 'down', 'v', 'b', 'b']).__next__)
        self.assertEqual([c.args[0] for c in show.call_args_list[:3]],
                         ['Audio Setup', 'Receive', 'Playback'])
        self.assertEqual(show.call_args_list[-2].args, ('Audio Setup',))
        self.assertEqual(show.call_args_list[-1].args, ('Decoders',))
        names = [c.args[0] for c in show.call_args_list if c.args[0] in ('Radio output', 'Speakers')]
        self.assertEqual(names, ['Radio output', 'Speakers', 'Radio output'])
        show.assert_any_call(audio_setup.hints.get_hint(ROOT, 'en', 'm035'))
        save.assert_not_called()
        verify.assert_not_called()

    def test_back_stages_recording_and_enter_saves_both_after_validation(self):
        for valid in (True, False):
            with self.subTest(valid=valid):
                sd = self.backend()
                engine = ROOT / 'modules/nexus_ft8.py'
                with patch.object(audio_setup.sys, 'platform', 'win32'), \
                     patch.dict('sys.modules', {'sounddevice': sd}), \
                     patch.object(yac, '_read_settings', return_value={}), \
                     patch.object(yac, '_write_yac_value') as save, \
                     patch.object(audio_setup, 'configured_engine', return_value=engine), \
                     patch.object(audio_setup, 'audio_devices', return_value=['Speakers', 'Radio output']), \
                     patch.object(audio_setup, 'require_device') as verify, \
                     patch.object(audio_setup.LOG, 'exception'), \
                     patch('modules.chat_int.show_response') as say:
                    if not valid:
                        sd.check_input_settings.side_effect = ValueError('Recording input unavailable')

                    def keys():
                        yield from ('down', '\r', 'up', 'c', 'b')
                        save.assert_not_called()
                        sd.check_input_settings.assert_not_called()
                        yield from (',', '\r', 'up', '\r', 'y')
                        if not valid:
                            yield 'b'
                            yield 'b'

                    audio_setup.device_menu(yac, ROOT, 'en', keys().__next__)

                if valid:
                    save.assert_called_once()
                    self.assertEqual(save.call_args.args[1:], ('cw_audio_channel', '2'))
                    self.assertEqual(save.call_args.kwargs['ft_audio_output'], 'Radio output')
                    self.assertEqual(json.loads(save.call_args.kwargs['cw_audio_identity']),
                                     {'name': 'Radio', 'host': 'WASAPI'})
                    verify.assert_called_once_with(engine, '--list-output-devices', 'Radio output')
                    self.assertEqual([call.args[0] for call in say.call_args_list[-2:]],
                                     ['Audio Saved', 'Decoders'])
                else:
                    save.assert_not_called()
                    say.assert_any_call(yac._read_label(ROOT, 'en', 'l291', 'Audio unavailable'))

    def test_linux_one_choice_saves_ft_and_verified_alsa_cw_input(self):
        name = 'USB Radio: USB Audio (hw:2,0)'
        ft_input = 'plughw:CARD=Device,DEV=0'
        sd = self.backend([device(name)])
        sd.query_hostapis.return_value = [{'name': 'ALSA'}]
        with patch('modules.audio_setup.sys.platform', 'linux'), \
             patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(audio_setup, 'Path') as proc_path, \
             patch.object(audio_setup, 'configured_engine', return_value=ROOT / 'modules/nexus_ft8.py'), \
             patch.object(audio_setup, 'audio_devices', return_value=[ft_input]), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response'):
            proc_path.return_value.read_text.return_value = 'Device\n'
            audio_setup.control(yac, ROOT, 'en', iter(['.', 'c', '\r']).__next__)
        self.assertEqual(proc_path.call_args.args[0], '/proc/asound/card2/id')
        verify.assert_called_once_with(ROOT / 'modules/nexus_ft8.py', '--list-devices', ft_input)
        save.assert_called_once_with(ROOT / 'yac.ini', 'ft_audio_input', ft_input,
                                     cw_audio_channel='2',
                                     cw_audio_identity=json.dumps({'name': name, 'host': 'ALSA'}))
        sd.RawInputStream.assert_not_called()

    def test_native_ft_setup_can_save_without_portaudio(self):
        for platform, ft_input in (('linux', 'plughw:CARD=Device,DEV=0'), ('darwin', 'USB Audio Device')):
            with self.subTest(platform=platform), patch('modules.audio_setup.sys.platform', platform), \
                 patch.dict('sys.modules', {'sounddevice': None}), \
                 patch.object(audio_setup, 'configured_engine', return_value=ROOT / 'modules/nexus_ft8.py'), \
                 patch.object(audio_setup, 'audio_devices', return_value=[ft_input]), \
                 patch.object(audio_setup, 'require_device'), \
                 patch.object(yac, '_read_settings', return_value={}), \
                 patch.object(yac, '_write_yac_value') as save, \
                 patch('modules.chat_int.show_response') as say, \
                 patch('modules.chat_int.show_done'):
                audio_setup.control(yac, ROOT, 'en', iter(['.', 'b']).__next__)
                save.assert_not_called()
                audio_setup.control(yac, ROOT, 'en', iter(['.', '\r']).__next__)
            save.assert_called_once_with(ROOT / 'yac.ini', 'ft_audio_input', ft_input)
            self.assertEqual(say.call_args.args[0], 'FT Input Saved')

    def test_successful_enter_saves_and_returns_without_an_extra_key(self):
        for enter in ('\r', '\n'):
            sd = self.backend()
            with patch.dict('sys.modules', {'sounddevice': sd}), \
                 patch.object(yac, '_read_settings', return_value={}), \
                 patch.object(yac, '_write_yac_value') as save, \
                 patch('modules.chat_int.show_response') as say:
                audio_setup.control(yac, ROOT, 'en', iter(['.', enter]).__next__)
            save.assert_called_once()
            self.assertEqual(say.call_args.args[0], yac._read_label(ROOT, 'en', 'l290', ''))
            sd.RawInputStream.assert_not_called()

    def test_enter_returns_to_decoder_menu(self):
        from modules.decoder_control import DecoderManager
        sd = self.backend()
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response'), \
             patch('modules.chat_int.show_back') as back:
            manager.control(iter(['a', 'down', '\r', '.', '\r', 'y', 'b']).__next__)
        save.assert_called_once()
        back.assert_called_once_with(ROOT, 'en')
        sd.RawInputStream.assert_not_called()

    def test_drive_menu_wraps_and_uses_saved_playback_device(self):
        keys = iter(['down', ',', 'down', ',', 'up', '\r'])
        engine = ROOT / 'modules/nexus_ft8.py'
        test_output = Mock(return_value=(True, None))
        with patch.object(yac, '_read_settings', return_value={'ft_audio_output': 'Radio output'}), \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__, test_output=test_output)
        self.assertEqual([c.args[0] for c in show.call_args_list],
                         ['Audio Setup', 'Receive', 'Playback', 'Drive Set', 'Receive',
                          'Drive Set', 'Decoders'])
        verify.assert_called_once_with(engine, '--list-output-devices', 'Radio output')
        test_output.assert_called_once_with('Radio output', {})

    def test_drive_confirmation_closes_setup_but_leaves_decoders_open(self):
        from modules import ft_playback_test
        from modules.decoder_control import DecoderManager

        engine = ROOT / 'modules/nexus_ft8.py'
        radio = SimpleNamespace(is_dummy=False, manufacturer_key='yaesu')
        for answer in ('y', 'n'):
            with self.subTest(answer=answer):
                keys = iter(['a', 'd', 'c', 'up', '\r', answer, 'b'])
                manager = DecoderManager(yac, ROOT, radio, 'en')
                with patch.object(yac, '_read_settings', return_value={'ft_audio_output': 'Radio output'}), \
                     patch.object(yac, '_write_yac_value') as save, \
                     patch.object(audio_setup, 'configured_engine', return_value=engine), \
                     patch.object(audio_setup, 'require_device'), \
                     patch.object(ft_playback_test, 'transmit_once') as transmit, \
                     patch('modules.chat_int.show_response') as show:
                    manager.control(keys.__next__)
                messages = [call.args[0] for call in show.call_args_list]
                self.assertIn('Save Changes Y/N?', messages)
                self.assertEqual(messages[-2:], ['Decoders', 'Top Level'])
                self.assertEqual(save.call_count, int(answer == 'y'))
                transmit.assert_not_called()

    def test_shortcuts_open_each_audio_setup_item(self):
        keys = iter(['t', 'r', 'p', 'd', 'b'])
        with patch.object(audio_setup, 'control') as receive, \
             patch.object(audio_setup, 'select_ft_output') as playback, \
             patch.object(audio_setup, 'selected_playback_device', return_value='Radio'), \
             patch('modules.chat_int.show_response') as show:
            receive.return_value = playback.return_value = False
            drive = Mock(return_value=(False, None))
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__, test_output=drive)
        receive.assert_called_once()
        playback.assert_called_once()
        drive.assert_called_once_with('Radio', {})
        self.assertEqual([call.args[0] for call in show.call_args_list],
                         ['Audio Setup', 'Invalid', 'Receive', 'Audio Setup', 'Playback',
                          'Audio Setup', 'Drive Set', 'Audio Setup', 'Decoders'])

    def test_declining_save_discards_the_pending_choices_and_closes_audio_setup(self):
        keys = iter(['down', 'down', '\r', 'up', '\r', 'n'])
        engine = ROOT / 'modules/nexus_ft8.py'
        with patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'audio_devices', return_value=['Speakers', 'Radio output']), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__)
        self.assertEqual([c.args[0] for c in show.call_args_list[-2:]],
                         ['Save Changes Y/N?', 'Decoders'])
        save.assert_not_called()
        verify.assert_not_called()

    def test_failed_enter_stays_in_selection_without_saving(self):
        sd = self.backend()
        sd.check_input_settings.side_effect = ValueError('Unsupported format')
        keys = Mock(side_effect=['.', '\r', 'b'])
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response'), \
             patch('modules.audio_setup.LOG.exception'):
            audio_setup.control(yac, ROOT, 'en', keys)
        self.assertEqual(keys.call_count, 3)
        save.assert_not_called()

    def windows_backend(self):
        hosts = [{'name': n} for n in ['MME', 'Windows DirectSound', 'Windows WASAPI']]
        devices = []
        for host, names in enumerate([
                ['Microsoft Sound Mapper - Input', 'Laptop Microphone Array (Intel', 'Microphone (USB Audio CODEC)'],
                ['Primary Sound Capture Driver', 'Laptop Microphone Array (Intel Audio)', 'Microphone (USB Audio CODEC)'],
                ['Laptop Microphone Array (Intel Audio)', 'Microphone (USB Audio CODEC)']]):
            for name in names:
                devices.append(dict(name=name, max_input_channels=2, hostapi=host))
        return SimpleNamespace(query_devices=Mock(return_value=devices),
                               query_hostapis=Mock(return_value=hosts),
                               check_input_settings=Mock(), RawInputStream=MagicMock())

    def test_windows_plain_list_has_full_names_without_interface_duplicates(self):
        sd = self.windows_backend()
        with patch.object(audio_setup.sys, 'platform', 'win32'):
            chosen = audio_setup.normal_inputs(audio_setup.inputs(sd))
        self.assertEqual([d['name'] for d in chosen],
                         ['Laptop Microphone Array (Intel Audio)', 'Microphone (USB Audio CODEC)'])
        self.assertEqual([d['index'] for d in chosen], [6, 7])
        sd.RawInputStream.assert_not_called()

    def test_saved_old_interface_is_retained_without_duplicate_same_name(self):
        sd = self.windows_backend()
        identity = json.dumps({'name': 'Microphone (USB Audio CODEC)', 'host': 'MME'})
        with patch.object(audio_setup.sys, 'platform', 'win32'):
            saved = audio_setup.resolve(sd, identity)
            chosen = audio_setup.normal_inputs(audio_setup.inputs(sd), saved)
        self.assertEqual(len(chosen), 2)
        self.assertEqual(chosen[1]['host'], 'MME')
        self.assertEqual(chosen[1]['index'], 2)

    def test_unmatched_saved_name_is_not_guessed_or_lost(self):
        sd = self.windows_backend()
        identity = json.dumps({'name': 'Laptop Microphone Array (Intel', 'host': 'MME'})
        with patch.object(audio_setup.sys, 'platform', 'win32'):
            saved = audio_setup.resolve(sd, identity)
            chosen = audio_setup.normal_inputs(audio_setup.inputs(sd), saved)
        self.assertIn(saved, chosen)
        self.assertEqual(saved['name'], 'Laptop Microphone Array (Intel')

    def test_no_wasapi_uses_one_available_interface_without_default_alias(self):
        sd = self.windows_backend()
        sd.query_devices.return_value = sd.query_devices.return_value[:6]
        with patch.object(audio_setup.sys, 'platform', 'win32'):
            chosen = audio_setup.normal_inputs(audio_setup.inputs(sd))
        self.assertEqual(len(chosen), 2)
        self.assertTrue(all(d['host'] == 'Windows DirectSound' for d in chosen))
        self.assertNotIn('Primary Sound Capture Driver', [d['name'] for d in chosen])

    def test_saved_device_opens_plain_list_without_opening_or_saving_audio(self):
        sd = self.windows_backend()
        identity = json.dumps({'name': 'Microphone (USB Audio CODEC)', 'host': 'MME'})
        with patch.object(audio_setup.sys, 'platform', 'win32'), \
             patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value={'cw_audio_identity': identity, 'cw_audio_channel': '2'}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as say:
            audio_setup.control(yac, ROOT, 'en', iter(['b']).__next__)
        text = '\n'.join(c.args[0] for c in say.call_args_list)
        self.assertIn('Microphone (USB Audio CODEC)', text)
        self.assertIn('ch 2/2', text)
        for technical in ['MME', 'WASAPI', 'DirectSound', 'Advanced']:
            self.assertNotIn(technical, text)
        save.assert_not_called()
        sd.RawInputStream.assert_not_called()

    def test_non_windows_inputs_keep_their_order(self):
        sd = self.windows_backend()
        all_devices = audio_setup.inputs(sd)
        with patch.object(audio_setup.sys, 'platform', 'linux'):
            self.assertEqual(audio_setup.normal_inputs(all_devices), all_devices)

    def test_plain_windows_selection_saves_exact_device_without_starting_capture(self):
        sd = self.windows_backend()
        with patch.object(audio_setup.sys, 'platform', 'win32'), \
             patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response'):
            audio_setup.control(yac, ROOT, 'en', iter(['up', 'up', 'down', 'up', '\r', 'q']).__next__)
        sd.check_input_settings.assert_called_once_with(device=7, channels=1,
                                                       dtype='float32', samplerate=48000)
        identity = json.loads(save.call_args.kwargs['cw_audio_identity'])
        self.assertEqual(identity, {'name': 'Microphone (USB Audio CODEC)', 'host': 'Windows WASAPI'})
        sd.RawInputStream.assert_not_called()

    def test_recording_selection_and_level_use_endpoint_rate(self):
        sd = self.backend([dict(device('Radio'), default_samplerate=44100)])
        stream = sd.RawInputStream.return_value.__enter__.return_value
        stream.read.return_value = (struct.pack('<f', 0.25), False)
        with patch.object(audio_setup.sys, 'platform', 'win32'), \
             patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value'), \
             patch('modules.chat_int.show_response'):
            audio_setup.control(yac, ROOT, 'en', iter(['.', 'v', '\r']).__next__)
        self.assertEqual([call.kwargs['samplerate'] for call in sd.check_input_settings.call_args_list],
                         [44100, 44100])
        stream.read.assert_called_once_with(44100)

    def backend(self, devices=None):
        return SimpleNamespace(query_devices=Mock(return_value=devices or [device('Speakers',0),device('Radio')]),
                               query_hostapis=Mock(return_value=[{'name':'WASAPI'}]),
                               check_input_settings=Mock(), RawInputStream=MagicMock())

    def test_identity_survives_reordering_without_default_fallback(self):
        saved=json.dumps({'name':'Radio','host':'WASAPI'})
        sd=self.backend([device('Radio')])
        self.assertEqual(audio_setup.resolve(sd,saved)['index'],0)
        sd.query_devices.return_value=[device('Mic'),device('Radio')]
        self.assertEqual(audio_setup.resolve(sd,saved)['index'],1)
        for devices in ([device('Mic')],[device('Radio'),device('Radio')]):
            sd.query_devices.return_value=devices
            with self.assertRaises(ValueError): audio_setup.resolve(sd,saved)
        sd.RawInputStream.assert_not_called()

    def test_level_reads_only_requested_channel_and_closes(self):
        sd=self.backend()
        stream=sd.RawInputStream.return_value.__enter__.return_value
        stream.read.return_value=(struct.pack('<ffff',0,0.5,0,0.5),False)
        value,clipping=audio_setup.level(sd,1,2)
        self.assertEqual(value,50)
        self.assertFalse(clipping)
        sd.RawInputStream.assert_called_once_with(device=1,channels=2,dtype='float32',samplerate=48000,blocksize=960)
        sd.RawInputStream.return_value.__exit__.assert_called_once()

    def test_browse_cancel_never_opens_or_saves(self):
        sd=self.backend([device('Mic'),device('Radio')])
        with patch.dict('sys.modules',{'sounddevice':sd}), \
             patch.object(yac,'_read_settings',return_value={}), \
             patch.object(yac,'_write_yac_value') as save, \
             patch('modules.chat_int.show_response'),patch('modules.chat_int.show_back'):
            audio_setup.control(yac,ROOT,'en',iter(['.','c','b']).__next__)
        save.assert_not_called()
        sd.RawInputStream.assert_not_called()

    def test_explicit_save_uses_identity_and_format_check_without_capture(self):
        sd=self.backend()
        with patch.dict('sys.modules',{'sounddevice':sd}), \
             patch.object(yac,'_read_settings',return_value={}), \
             patch.object(yac,'_write_yac_value') as save, \
             patch('modules.chat_int.show_response'),patch('modules.chat_int.show_back'):
            audio_setup.control(yac,ROOT,'en',iter(['c','\r','q']).__next__)
        self.assertEqual(save.call_args.args[1:],('cw_audio_channel','2'))
        identity=save.call_args.kwargs['cw_audio_identity']
        self.assertEqual(json.loads(identity),{'name':'Radio','host':'WASAPI'})
        sd.RawInputStream.assert_not_called()
        sd.check_input_settings.assert_called_once()

    def test_unplug_before_save_preserves_configuration(self):
        sd=self.backend()
        sd.query_devices.side_effect=[[device('Radio')],[device('Mic')]]
        with patch.dict('sys.modules',{'sounddevice':sd}), \
             patch.object(yac,'_read_settings',return_value={}), \
             patch.object(yac,'_write_yac_value') as save, \
             patch('modules.chat_int.show_response'),patch('modules.chat_int.show_back'), \
             patch('modules.audio_setup.LOG.exception'):
            audio_setup.control(yac,ROOT,'en',iter(['\n','b']).__next__)
        save.assert_not_called()
        sd.RawInputStream.assert_not_called()

    def test_entry_announces_confirmation_and_echo_does_not_save(self):
        sd=self.backend()
        with patch.dict('sys.modules',{'sounddevice':sd}), \
             patch.object(yac,'_read_settings',return_value={}), \
             patch.object(yac,'_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as say:
            audio_setup.control(yac,ROOT,'en',iter(['q','b']).__next__)
        save.assert_not_called()
        texts=[call.args[0] for call in say.call_args_list]
        self.assertIn('Enter: Confirm', texts)
        self.assertIn('b: Back',texts)
        sd.RawInputStream.assert_not_called()
        for lang in ('en','de','es','pl'):
            for token in ('l398','l399'):
                label=yac._read_label(ROOT,lang,token,'')
                self.assertTrue(label)
                self.assertLessEqual(len(label),15)
