from array import array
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
    def test_missing_saved_mic_guides_selection_without_replacing_it_on_back(self):
        settings = {'freedv_mic_identity': 'old'}
        with patch.dict('sys.modules', {'sounddevice': Mock()}), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch('modules.chat_int.show_response') as show:
            pending = {}
            audio_setup.select_user_device(yac, ROOT, 'en', iter(('b',)).__next__, pending,
                                           'microphone', 'freedv_mic_identity',
                                           lambda sd: {'new': ('Headset', 1, 48000)}, 'input', 'h121')
        self.assertEqual([c.args[0] for c in show.call_args_list],
                         [audio_setup.chat_int.label(ROOT, 'en', 'l619'),
                          audio_setup.hints.get_hint(ROOT, 'en', 'm199')])
        self.assertEqual(pending, {})

    def test_routing_opens_from_audio_setup_and_returns_there(self):
        for keys in (('o', 'b'), ('down', 'down', 'down', '\r', 'b')):
            with self.subTest(keys=keys), patch('modules.chat_int.show_response') as show:
                routing = Mock()
                audio_setup.device_menu(yac, ROOT, 'en', iter(keys).__next__, routing=routing)
                routing.assert_called_once_with()
                self.assertEqual([call.args[0] for call in show.call_args_list[-2:]],
                                 ['Routing', 'Decoders'])

    def test_linux_picker_keeps_hdmi_and_saved_or_fallback_plugin(self):
        generic = ['pipewire', 'pulse', 'default']
        endpoints = ['hdmi', 'plughw:CARD=CODEC,DEV=0']
        with patch.object(audio_setup.sys, 'platform', 'linux'):
            self.assertEqual(audio_setup.linux_picker_choices(generic + endpoints, str), endpoints)
            self.assertEqual(audio_setup.linux_picker_choices(generic + endpoints, str, saved=('pulse',)),
                             ['pulse', *endpoints])
            fallback = [*generic, 'sysdefault']
            self.assertEqual(audio_setup.linux_picker_choices(fallback, str), fallback)

    def test_final_back_saves_clear_for_disconnected_radio_input(self):
        sd = self.backend([])
        sd.query_devices.return_value = []
        settings = {'cw_audio_identity': 'old radio', 'cw_audio_channel': '2',
                    'freedv_mic_identity': 'headset'}
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response'):
            audio_setup.device_menu(yac, ROOT, 'en', iter(('r', 'x', 'b')).__next__)
        save.assert_called_once_with(ROOT / 'yac.ini', 'cw_audio_identity', '',
                                     cw_audio_device='', cw_audio_channel='1', ft_audio_input='')

    def test_clear_playback_also_clears_drive(self):
        settings = {'ft_audio_output': 'Radio output', 'ft_test_drive': '5',
                    'ft_test_drive_device': 'Radio output'}
        with patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=ROOT / 'modules/nexus_ft8.py'), \
             patch.object(audio_setup, 'audio_devices', return_value=[]), \
             patch('modules.chat_int.show_response'):
            audio_setup.device_menu(yac, ROOT, 'en', iter(('p', 'x', 'b', 'y')).__next__)
        save.assert_called_once_with(ROOT / 'yac.ini', 'ft_audio_output', '',
                                     ft_test_drive='', ft_test_drive_device='')

    def test_radio_receive_hides_assigned_headset_on_another_windows_interface(self):
        headset = 'Microphone (2- USB PnP Audio Device)'
        sd = self.backend([device(headset), device('Radio USB Audio')])
        sd.query_hostapis.return_value = [{'name': 'Windows WASAPI'}]
        settings = {'freedv_mic_identity': json.dumps({'name': headset[:31], 'host': 'MME'})}
        with patch.object(audio_setup.sys, 'platform', 'win32'), \
             patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', iter(('r', '.', '\r', 'b', 'y')).__next__)
        self.assertEqual(json.loads(save.call_args.kwargs['cw_audio_identity'])['name'], 'Radio USB Audio')
        self.assertFalse(any(headset in entry.args[0] for entry in show.call_args_list))

    def test_user_microphone_excludes_radio_receive_across_windows_interfaces(self):
        sd = Mock()
        sd.query_hostapis.return_value = [{'name': name} for name in ('Windows WASAPI', 'MME', 'Windows WDM-KS')]
        radio = 'Microphone (Radio USB Audio CODEC)'
        sd.query_devices.return_value = [
            dict(device(radio), hostapi=0),
            dict(device(radio[:31]), hostapi=1),
            dict(device(radio), hostapi=2),
            dict(device('Headset Microphone'), hostapi=0),
        ]
        with patch.object(audio_setup.sys, 'platform', 'win32'):
            self.assertEqual(len(audio_setup.user_microphones(sd, {})), 4)
            for name, host in ((radio, 'Windows WASAPI'), (radio[:31], 'MME')):
                selected = {'cw_audio_identity': json.dumps({'name': name, 'host': host})}
                self.assertEqual([device[0] for device in audio_setup.user_microphones(sd, selected).values()],
                                 ['Headset Microphone'])

    def test_windows_user_audio_lists_omit_default_mappers(self):
        sd = Mock()
        sd.query_hostapis.return_value = [{'name': 'MME'}]
        sd.query_devices.return_value = [
            dict(device(name), max_output_channels=2)
            for name in ('Microsoft Sound Mapper - Input', 'Microsoft Sound Mapper - Output',
                         'Primary Sound Capture Driver', 'Primary Sound Driver', 'Headset')
        ]
        with patch.object(audio_setup.sys, 'platform', 'win32'):
            self.assertEqual([entry[0] for entry in audio_setup.user_microphones(sd, {}).values()], ['Headset'])
            self.assertEqual([entry[0] for entry in audio_setup.listen_outputs(sd).values()], ['Headset'])

    def test_user_microphone_saves_separately_from_radio_audio(self):
        sd = Mock()
        sd.query_hostapis.return_value = [{'name': 'Windows WASAPI'}]
        sd.query_devices.return_value = [device('Radio USB Audio'), device('Headset Microphone')]
        settings = {'cw_audio_identity': 'radio input', 'freedv_listen_identity': 'headphones'}
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as show:
            keys = iter(('u', 'm', 'up', '.', '\r', 'b', 'b', 'y'))
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__)
        show.assert_any_call('Microphone')
        show.assert_any_call('Headset Microphone')
        sd.check_input_settings.assert_called_once_with(
            device=1, channels=1, dtype='float32', samplerate=48000)
        _, name, value = save.call_args.args
        self.assertEqual(name, 'freedv_mic_identity')
        self.assertEqual(json.loads(value), {'name': 'Headset Microphone', 'host': 'Windows WASAPI'})
        self.assertEqual(save.call_args.kwargs, {'freedv_mic_gain_db': '0'})

    def test_user_audio_test_opens_microphone_without_a_saved_input(self):
        sd = Mock()
        sd.query_hostapis.return_value = [{'name': 'Windows WASAPI'}]
        sd.query_devices.return_value = [device('Headset Microphone')]
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', iter(('u', 't', 'up', 'b', 'b', 'b')).__next__)
        save.assert_called_once()
        show.assert_any_call('Microphone')
        show.assert_any_call('Headset Microphone')
        sd.RawInputStream.assert_not_called()

    def test_microphone_gain_recording_and_local_playback(self):
        sd = MagicMock()
        sd.CallbackStop = type('CallbackStop', (Exception,), {})
        sd.query_hostapis.return_value = [{'name': 'Windows WDM-KS'}]
        sd.query_devices.return_value = [
            dict(device('Headset Mic'), default_samplerate=8000, max_output_channels=0),
            {'name': 'Headphones', 'hostapi': 0, 'default_samplerate': 8000,
             'max_input_channels': 0, 'max_output_channels': 2},
        ]
        captured = array('f', [0.1] * 20_001).tobytes()
        rendered = []

        def input_stream(**opts):
            with self.assertRaises(sd.CallbackStop):
                for _ in range(2):
                    opts['callback'](captured, 20_001, None, SimpleNamespace(input_overflow=False))
            opts['finished_callback']()
            return MagicMock()

        def output_stream(**opts):
            with self.assertRaises(sd.CallbackStop):
                for _ in range(2):
                    chunk = bytearray(20_001 * 4)
                    rendered.append(chunk)
                    opts['callback'](chunk, 20_001, None, None)
            opts['finished_callback']()
            return MagicMock()

        sd.RawInputStream.side_effect = input_stream
        sd.RawOutputStream.side_effect = output_stream
        settings = {
            'freedv_mic_identity': json.dumps({'name': 'Headset Mic', 'host': 'Windows WDM-KS'}),
            'freedv_mic_gain_db': '2',
            'freedv_listen_identity': json.dumps({'name': 'Headphones', 'host': 'Windows WDM-KS'}),
        }
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as show:
            keys = iter(('u', 'm', 'g', 'up', 'b', 'g', '.', '\r', '\r', 't', 'p', 'b', 'b', 'y'))
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__)
        self.assertEqual(sd.RawInputStream.call_args.kwargs['device'], 0)
        self.assertEqual(sd.RawOutputStream.call_args.kwargs['device'], 1)
        played = array('f', b''.join(rendered))
        self.assertEqual(len(played), 40_002)
        self.assertAlmostEqual(played[0], 0.1 * 10 ** (4 / 20), places=6)
        self.assertAlmostEqual(played[39_999], played[0], places=6)
        self.assertEqual(list(played[-2:]), [0, 0])
        self.assertEqual(save.call_args.kwargs['freedv_mic_gain_db'], '4')
        show.assert_any_call('Mic OK')

    def test_pi_listen_recovers_empty_first_scan_and_waits_before_validation(self):
        events = []
        speech = Mock()
        speech.wait_until_spoken.side_effect = lambda timeout: events.append('quiet')
        sd = Mock()
        sd.query_devices.return_value = []
        sd._terminate.side_effect = lambda: events.append('stop')
        sd._initialize.side_effect = lambda: events.append('start')
        sd.check_output_settings.side_effect = lambda **kw: events.append('check')
        devices = {}

        def scan(api):
            events.append('scan')
            if api._initialize.called:
                return {'usb': ('USB speaker', 0, 48000)}
            return {}

        with patch('sys.platform', 'linux'), patch('sys.stdout', SimpleNamespace(speech=speech)), \
                patch.dict('sys.modules', {'sounddevice': sd}), \
                patch.object(audio_setup, 'listen_outputs', side_effect=scan), \
                patch.object(yac, '_read_settings', return_value={}), patch('modules.chat_int.show_response'):
            audio_setup.select_listen_output(yac, ROOT, 'en', iter(('up', '\r')).__next__, devices)
            devices['listen'].validate()
        self.assertEqual(events, ['quiet', 'scan', 'stop', 'start', 'scan', 'quiet', 'scan', 'check'])

    def test_pi_listen_does_not_reset_portaudio_with_an_input_present(self):
        sd = Mock()
        sd.query_devices.return_value = [device('Microphone')]
        with patch('sys.platform', 'linux'), patch('sys.stdout', SimpleNamespace(speech=Mock())), \
                patch.dict('sys.modules', {'sounddevice': sd}), \
                patch.object(audio_setup, 'listen_outputs', return_value={}), \
                patch('modules.chat_int.show_response'):
            audio_setup.select_listen_output(yac, ROOT, 'en', iter(('b',)).__next__, {})
        sd._terminate.assert_not_called()
        sd._initialize.assert_not_called()

    def test_user_listen_output_saves_separately_from_radio_playback(self):
        sd = Mock()
        sd.query_hostapis.return_value = [{'name': 'ALSA'}]
        sd.query_devices.return_value = [
            {'name': name, 'hostapi': 0, 'max_output_channels': 2}
            for name in ('Radio output', 'Headset')
        ]
        settings = {'ft_audio_output': 'Radio output', 'ft_test_drive': '5'}
        with patch.dict('sys.modules', {'sounddevice': sd}), \
             patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch('modules.chat_int.show_response') as show:
            keys = iter(('u', 'l', 'up', 'up', '\r', 'b', 'b', 'y'))
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__)
        show.assert_any_call('User Audio')
        show.assert_any_call('Headset')
        sd.check_output_settings.assert_called_once_with(
            device=1, channels=1, dtype='float32', samplerate=48000)
        _, name, value = save.call_args.args
        self.assertEqual(name, 'freedv_listen_identity')
        self.assertEqual(json.loads(value), {'name': 'Headset', 'host': 'ALSA'})
        self.assertEqual(save.call_args.kwargs, {})

    def test_playback_check_keeps_selection_when_backing_out(self):
        engine = ROOT / 'modules/nexus_ft8.py'
        with patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'audio_devices', return_value=['Radio output', 'Speakers']), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en',
                                    iter(['down', '\r', 'down', ',', '\r', 'up', 'down', 'v', 'b', 'b', 'b']).__next__)
        self.assertEqual([c.args[0] for c in show.call_args_list[:4]],
                         ['Audio Setup', 'Radio Audio', 'Receive', 'Playback'])
        self.assertEqual(show.call_args_list[-2].args, ('Audio Saved',))
        self.assertEqual(show.call_args_list[-1].args, ('Decoders',))
        names = [c.args[0] for c in show.call_args_list if c.args[0] in ('Radio output', 'Speakers')]
        self.assertEqual(names, ['Radio output', 'Speakers', 'Radio output'])
        show.assert_any_call(audio_setup.hints.get_hint(ROOT, 'en', 'm035'))
        save.assert_called_once_with(ROOT / 'yac.ini', 'ft_audio_output', 'Radio output',
                                     ft_test_drive='', ft_test_drive_device='')
        verify.assert_called_once_with(engine, '--list-output-devices', 'Radio output')

    def test_back_saves_devices_and_drive_together(self):
        from modules import ft_playback_test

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
                     patch.object(ft_playback_test, 'transmit_once', return_value='RF 1'), \
                     patch.object(audio_setup.LOG, 'exception'), \
                    patch('modules.chat_int.show_response') as say:
                    if not valid:
                        sd.check_input_settings.side_effect = ValueError('Recording input unavailable')

                    def keys():
                        yield from ('a', 'down', '\r', 'up', 'c', 'b')
                        save.assert_not_called()
                        sd.check_input_settings.assert_not_called()
                        yield from (',', '\r', 'up', 'b', 'd', '\r', 'c', 'up', 't', 'b')
                        save.assert_not_called()
                        yield from ('b', 'b')
                        if not valid:
                            save.assert_not_called()
                            sd.check_input_settings.side_effect = None
                            yield 'b'

                    read = keys().__next__
                    radio = SimpleNamespace(is_dummy=False, manufacturer_key='yaesu')

                    def drive(output, pending):
                        return ft_playback_test.run(yac, ROOT, radio, 'en', output, read, read,
                                                    pending=pending)

                    audio_setup.device_menu(yac, ROOT, 'en', read, test_output=drive)
                    say.assert_any_call(audio_setup.hints.get_hint(ROOT, 'en', 'm148'))

                if not valid:
                    say.assert_any_call(yac._read_label(ROOT, 'en', 'l291', 'Audio unavailable'))
                save.assert_called_once()
                self.assertEqual(save.call_args.args[1:], ('cw_audio_channel', '2'))
                self.assertEqual(save.call_args.kwargs['ft_audio_output'], 'Radio output')
                self.assertEqual(save.call_args.kwargs['ft_test_drive'], '2')
                self.assertEqual(save.call_args.kwargs['ft_test_drive_device'], 'Radio output')
                self.assertEqual(json.loads(save.call_args.kwargs['cw_audio_identity']),
                                 {'name': 'Radio', 'host': 'WASAPI'})
                self.assertEqual(verify.call_count, 2)
                verify.assert_called_with(engine, '--list-output-devices', 'Radio output')
                self.assertEqual([call.args[0] for call in say.call_args_list[-2:]],
                                 ['Audio Saved', 'Decoders'])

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
            manager.control(iter(['a', 'r', '.', '\r', 'b', 'b']).__next__)
        save.assert_called_once()
        back.assert_called_once_with(ROOT, 'en')
        sd.RawInputStream.assert_not_called()

    def test_drive_menu_wraps_and_uses_saved_playback_device(self):
        keys = iter(['a', 'down', ',', 'down', ',', 'up', '\r', 'b', 'b'])
        engine = ROOT / 'modules/nexus_ft8.py'
        test_output = Mock(return_value=(True, None))
        with patch.object(yac, '_read_settings', return_value={'ft_audio_output': 'Radio output'}), \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__, test_output=test_output)
        self.assertEqual([c.args[0] for c in show.call_args_list],
                         ['Audio Setup', 'Radio Audio', 'Receive', 'Playback', 'Drive Set', 'Receive',
                          'Drive Set', 'Drive Set', 'Radio Audio', 'Decoders'])
        verify.assert_called_once_with(engine, '--list-output-devices', 'Radio output')
        test_output.assert_called_once_with('Radio output', {})

    def test_final_back_saves_drive_and_leaves_decoders_open(self):
        from modules import ft_playback_test
        from modules.decoder_control import DecoderManager

        engine = ROOT / 'modules/nexus_ft8.py'
        radio = SimpleNamespace(is_dummy=False, manufacturer_key='yaesu')
        keys = iter(['a', 'd', 'c', 'up', 'b', 'b', 'b', 'b'])
        manager = DecoderManager(yac, ROOT, radio, 'en')
        with patch.object(yac, '_read_settings', return_value={'ft_audio_output': 'Radio output'}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'require_device'), \
             patch.object(ft_playback_test, 'transmit_once') as transmit, \
             patch('modules.chat_int.show_response') as show:
            manager.control(keys.__next__)
        messages = [call.args[0] for call in show.call_args_list]
        self.assertNotIn('Save Changes Y/N?', messages)
        self.assertEqual(messages[-2:], ['Decoders', 'Top Level'])
        save.assert_called_once()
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
                     ['Audio Setup', 'Invalid', 'Receive', 'Radio Audio', 'Playback',
                      'Radio Audio', 'Drive Set', 'Radio Audio', 'Decoders'])

    def test_final_back_saves_playback_and_closes_audio_setup(self):
        keys = iter(['p', 'up', 'b', 'b'])
        engine = ROOT / 'modules/nexus_ft8.py'
        with patch.object(yac, '_read_settings', return_value={}), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'audio_devices', return_value=['Speakers', 'Radio output']), \
             patch.object(audio_setup, 'require_device') as verify, \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', keys.__next__)
        self.assertEqual([c.args[0] for c in show.call_args_list[-2:]],
                         ['Audio Saved', 'Decoders'])
        save.assert_called_once_with(ROOT / 'yac.ini', 'ft_audio_output', 'Radio output',
                                     ft_test_drive='', ft_test_drive_device='')
        verify.assert_called_once_with(engine, '--list-output-devices', 'Radio output')

    def test_playback_change_clears_old_drive_and_unchanged_choice_skips_save(self):
        engine = ROOT / 'modules/nexus_ft8.py'
        settings = {'ft_audio_output': 'Radio', 'ft_test_drive_device': 'Radio',
                    'ft_test_drive': '6'}
        with patch.object(yac, '_read_settings', return_value=settings), \
             patch.object(yac, '_write_yac_value') as save, \
             patch.object(audio_setup, 'configured_engine', return_value=engine), \
             patch.object(audio_setup, 'audio_devices', return_value=['Radio', 'New Radio']), \
             patch.object(audio_setup, 'require_device'), \
             patch('modules.chat_int.show_response') as show:
            audio_setup.device_menu(yac, ROOT, 'en', iter(['p', '\r', 'b']).__next__)
            save.assert_not_called()
            self.assertNotIn('Save Changes Y/N?', [call.args[0] for call in show.call_args_list])
            audio_setup.device_menu(yac, ROOT, 'en', iter(['p', 'up', '\r', 'b', 'y']).__next__)
        save.assert_called_once_with(ROOT / 'yac.ini', 'ft_audio_output', 'New Radio',
                                     ft_test_drive='', ft_test_drive_device='')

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
