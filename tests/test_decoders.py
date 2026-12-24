"""Decoder text integrity, timing, serial interleaving and lifecycle checks."""
import math
import io
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yac
from modules.cw_audio import MorseTiming, ToneDecoder, MORSE
from modules.decoder_text import TextBuffer
from modules.decoder_cat import CATStream
from modules.cw_decode import KenwoodCW
from modules.rtty_decode import companion, IcomRTTY
from modules.decoder_control import DecoderManager
from modules.decoder_trace import read_command
from modules import build_info

ROOT = Path(__file__).resolve().parents[1]


class DecoderTests(unittest.TestCase):
    def test_ft_cq_station_selection_browses_only_cqs(self):
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        manager.ft_buffer.extend([
            ('CQ GM0ABC IO87', 'First CQ'),
            ('GM0ABC M0XYZ -08', 'Other message'),
            ('CQ EA3ABC JN01', 'Latest CQ'),
        ])
        with patch('modules.chat_int.show_response') as show:
            self.assertEqual(manager.ft_select_cq(iter(('down', '\r')).__next__), 'GM0ABC')
        self.assertEqual([call.args[0] for call in show.call_args_list],
                         ['CQ Stations', 'Latest CQ', 'First CQ'])

    def test_decoder_verify_reports_installation_and_builds(self):
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            nexus = folder / 'jimmy-engine-host'
            nexus.touch()
            build_info.record_bundle_release(folder, {'browser_download_url':
                'https://github.com/m0ebp-Gena/YAC/releases/download/v001-2026-12-25-r1/nexus.zip'})
            with patch.object(yac, '_read_settings', return_value={'call': 'M0EBP'}), \
                 patch('modules.nexus_ft8.configured_engine', return_value=nexus), \
                 patch('modules.freedv_audio.engine_path', return_value=folder / 'missing'), \
                 patch.object(build_info, 'yac_version', return_value='001 2026-12-25 r1'), \
                 patch('modules.chat_int.show_response') as show:
                manager.control(iter(('v', 'h', 'v', 'b', 'b')).__next__)
            show.assert_any_call('Call Yes\nGrid No\nNexus Yes\nFreeDV No')
            show.assert_any_call('YAC 001 2026-12-25 r1\nNexus 2026-12-25 r1')
            self.assertTrue(any('Help for Decoder Verify' in call.args[0] for call in show.call_args_list))

    def test_build_date_comes_from_build_tag(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(build_info.yac_version(root, '001'), '001')
            (root / 'release.json').write_text('{"tag":"v001-2026-12-25-r2","published_at":"2026-12-26"}')
            self.assertEqual(build_info.yac_version(root, '001'), '001 2026-12-25 r2')

    def test_d_opens_freedv_from_decoders(self):
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        keys = iter(('d',))
        with patch('modules.decoder_control.freedv_audio.enabled', return_value=True), \
             patch('modules.decoder_control.freedv_control.control') as freedv, \
             patch('modules.chat_int.show_response'):
            manager.control(keys.__next__)
        self.assertIsNone(next(keys, None))
        freedv.assert_called_once_with(manager, keys.__next__)

    def test_command_trace_records_context_and_omits_unexpected_text(self):
        keys = iter(('F', 'Up', '\r', 'private test string'))
        with self.assertLogs('yac', level='DEBUG') as trace:
            self.assertEqual(read_command(keys.__next__, 'Decoders'), 'f')
            self.assertEqual(read_command(keys.__next__, 'FT8'), 'up')
            self.assertEqual(read_command(keys.__next__, 'FT8'), '\r')
            read_command(keys.__next__, 'FT8')
        self.assertEqual(trace.output, ['DEBUG:yac:* Decoders: F', 'DEBUG:yac:* FT8: Up Arrow',
                                        'DEBUG:yac:* FT8: Enter', 'DEBUG:yac:* FT8: Other key'])

    def test_sparse_cw_and_word_batches_append_without_newlines(self):
        from modules import chat_int
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        manager.kind = 'c'
        manager.view = True
        manager.last_output = 0
        output = io.StringIO()
        with patch.object(chat_int, '_response_open', False), \
             patch.object(chat_int, '_stream_open', False), redirect_stdout(output), \
             patch('modules.decoder_control.time.monotonic', side_effect=[3, 6, 9, 12, 15]):
            for batch in ['T', 'E', 'S', ' CQ ', 'TEST ']:
                manager.buffer.append(batch)
                manager.tick()
        self.assertEqual(output.getvalue(), 'TES CQ TEST ')
        self.assertEqual(manager.buffer.snapshot(), 'TES CQ TEST ')

    def test_cw_controls_stay_separate_from_live_text(self):
        from modules import chat_int
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        manager.kind = 'c'
        manager.view = True
        manager.last_output = 0
        output = io.StringIO()
        with patch.object(chat_int, '_response_open', False), \
             patch.object(chat_int, '_stream_open', False), redirect_stdout(output), \
             patch('modules.decoder_control.time.monotonic', side_effect=[3, 6]):
            chat_int.show_response('CW')
            manager.buffer.append('CQ ')
            manager.tick()
            chat_int.show_response('Help')
            manager.buffer.append('TEST ')
            manager.tick()
            chat_int.show_done(ROOT, 'en')
        self.assertEqual(output.getvalue(), 'CW\nCQ \nHelp\nTEST \nDone')

    def test_rtty_keeps_existing_line_output_and_background_cw_is_quiet(self):
        from modules import chat_int
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        manager.kind = 'r'
        manager.view = True
        manager.last_output = 0
        output = io.StringIO()
        with patch.object(chat_int, '_response_open', False), \
             patch.object(chat_int, '_stream_open', False), redirect_stdout(output), \
             patch('modules.decoder_control.time.monotonic', side_effect=[3, 6, 9]):
            for batch in ['CQ ', 'TEST ']:
                manager.buffer.append(batch)
                manager.tick()
            manager.kind = 'c'
            manager.view = False
            manager.buffer.append('QUIET ')
            manager.tick()
        self.assertEqual(output.getvalue(), 'CQ \nTEST ')
        self.assertEqual(manager.pending, 'QUIET ')

    def test_s_toggles_cw_and_rtty_while_e_does_not(self):
        for kind in ('c', 'r'):
            manager=DecoderManager(yac,ROOT,SimpleNamespace(),'en')
            session=SimpleNamespace(close=lambda:None,error=None)
            manager.session=session;manager.kind=kind
            with patch.object(session,'close') as close, \
                 patch.object(manager,'start',return_value=manager.label('l276')) as start, \
                 patch('modules.chat_int.show_response') as say:
                manager.decoder_view(kind,iter(['e','s','s','b']).__next__)
            close.assert_called_once()
            start.assert_called_once_with(kind)
            self.assertIn(manager.label('l356'),
                          [c.args[0] for c in say.call_args_list])

    def test_rtty_arrows_review_text_and_back_keeps_capture_running(self):
        manager = DecoderManager(yac, ROOT, SimpleNamespace(), 'en')
        session = SimpleNamespace(close=lambda: None)
        manager.session, manager.kind = session, 'r'
        manager.buffer.append('A' * 60 + 'Latest')
        keys = iter(['v', 'down', 'up', 'q', 'b'])
        with patch.object(session, 'close') as close, patch('modules.chat_int.show_response') as say:
            manager.decoder_view('r', keys.__next__)
        self.assertEqual([call.args[0] for call in say.call_args_list][-5:],
                         ['Latest', 'A' * 60, 'Latest', 'Invalid', 'Top Level'])
        self.assertIs(manager.session, session)
        close.assert_not_called()

    def test_missing_audio_input_has_specific_hint_without_opening_capture(self):
        radio = SimpleNamespace(protocol='CAT', model_id='0840')
        for language in ('en', 'de', 'es', 'pl'):
            manager = DecoderManager(yac, ROOT, radio, language)
            with patch.object(yac, '_read_settings', return_value={}), \
                 patch.object(yac, '_current_mode_code', return_value='3'), \
                 patch('modules.mic_gain.profile', return_value={}), \
                 patch.object(DecoderManager, 'radio_pitch', return_value=600), \
             patch('modules.cw_audio.AudioCW') as audio:
                result = manager.start('c')
            hint = (ROOT / 'lang' / language / 'hints/m004').read_text(encoding='utf-8').strip()
            self.assertIn(hint, result)
            self.assertLessEqual(len(hint), 50)
            audio.assert_not_called()
            self.assertIsNone(manager.session)

    def test_configured_audio_starts_and_other_failures_keep_generic_response(self):
        radio = SimpleNamespace(protocol='CAT', model_id='0840')
        for settings in ({'cw_audio_identity': 'saved identity'}, {'cw_audio_device': '0'}):
            for fails in (False, True):
                manager = DecoderManager(yac, ROOT, radio, 'en')
                with patch.object(yac, '_read_settings', return_value=settings), \
                     patch.object(yac, '_current_mode_code', return_value='3'), \
                     patch('modules.mic_gain.profile', return_value={}), \
                     patch.object(DecoderManager, 'radio_pitch', return_value=600), \
             patch('modules.cw_audio.AudioCW') as audio:
                    if fails:
                        audio.return_value.start.side_effect = ValueError('Other audio error')
                    result = manager.start('c')
                    audio.return_value.start.assert_called_once()
                    self.assertEqual(result, manager.label('l279' if fails else 'l276'))

    def test_fragmented_unsolicited_cw_survives_cat_queries(self):
        text = TextBuffer()
        class Serial:
            data = bytearray(b'CD2C;CD')
            @property
            def in_waiting(self): return len(self.data)
            def read(self, count):
                value = bytes(self.data[:count]); del self.data[:count]; return value
            def write(self, data):
                self.data.extend(b'2Q;FA00014060000;CD2 ;CD2D;')
            def flush(self): pass
            def reset_input_buffer(self): raise AssertionError('Decoded text must not be discarded')
        radio = SimpleNamespace(serial=Serial())
        stream = CATStream(radio, text)
        radio._decoder_cat = stream
        self.assertEqual(yac._cat_exchange(radio, 'FA;'), 'FA00014060000;')
        self.assertEqual(text.snapshot(), 'CQ D')
        self.assertEqual(stream.partial, b'')

    def test_text_bounded_and_terminal_controls_not_executed(self):
        text = TextBuffer(limit=8)
        text.append('AB\x1b\x00CD\nEFGH')
        self.assertEqual(text.snapshot(), 'BCD\nEFGH')
        self.assertEqual(text.take(), 'BCD\nEFGH')
        self.assertEqual(text.take(), '')

    def test_morse_cq_with_auto_timing(self):
        timing = MorseTiming()
        output = ''
        for character in '-.-. --.-'.split():
            for symbol in character:
                timing.mark(0.06 if symbol == '.' else 0.18)
                output += timing.space(0.06)
            output += timing.space(0.18)
        self.assertEqual(output, 'CQ')
        self.assertAlmostEqual(timing.unit, 0.06)
        self.assertEqual(timing.space(0.6), ' ')
        self.assertEqual(timing.space(0.7), '')

    def test_speed_tracking_from_default_estimate(self):
        for speed in (12, 15, 25, 30, 35):
            timing = MorseTiming()
            output = ''
            for character in ('-.-.', '--.-', '-..', '.'):
                for symbol in character:
                    timing.mark(1.2/speed*(1 if symbol == '.' else 3))
                    output += timing.space(1.2/speed)
                output += timing.space(3*1.2/speed)
            self.assertEqual(output, 'CQDE')
            self.assertAlmostEqual(1.2/timing.unit, speed)

    def test_audio_cq_at_multiple_speeds_and_silence(self):
        for wpm in (12, 20, 30):
            text = TextBuffer()
            decoder = ToneDecoder(text, wpm=wpm)
            position = 0
            def audio(duration, on):
                nonlocal position
                count = round(duration*8000)
                samples = [0.2*math.sin(2*math.pi*600*(position+i)/8000) if on else 0 for i in range(count)]
                position += count
                # Deliberately unrelated chunk boundaries.
                for i in range(0, len(samples), 137): decoder.feed(samples[i:i+137])
            unit = 1.2/wpm
            audio(0.5, False)
            for symbols in ('-.-.', '--.-'):
                for symbol in symbols:
                    audio(unit*(3 if symbol == '-' else 1), True)
                    audio(unit, False)
                audio(unit*2, False)
            audio(unit*8, False)
            self.assertEqual(text.snapshot().strip(), 'CQ', wpm)

    def test_wrong_pitch_does_not_decode(self):
        text = TextBuffer()
        decoder = ToneDecoder(text)
        decoder.feed([0.2*math.sin(2*math.pi*1400*i/8000) for i in range(8000)])
        decoder.feed([0]*8000)
        self.assertEqual(text.snapshot(), '')

    def test_companion_never_uses_unrelated_radio(self):
        def port(device, serial):
            return SimpleNamespace(device=device, vid=1, pid=2, serial_number=serial, location=None)
        radio = SimpleNamespace(port='A')
        ports = [port('A','705'), port('B','705'), port('C','other')]
        self.assertEqual(companion(radio, ports), 'B')
        with self.assertRaises(ValueError): companion(radio, ports, 'C')
        with self.assertRaises(ValueError): companion(radio, ports+[port('D','705')])

    def test_native_cw_preserves_existing_ai_and_decoder(self):
        from modules.find_rad import RadioConnection
        class Serial:
            def __init__(self):
                self.data = bytearray()
                self.values = {'AI':'4', 'CD0':'0'}
                self.commands = []
            @property
            def in_waiting(self): return len(self.data)
            def read(self, count):
                value=bytes(self.data[:count]);del self.data[:count];return value
            def write(self, data):
                command=data.decode();self.commands.append(command)
                prefix = command[:3] if command.startswith('CD') else command[:2]
                value=command[len(prefix):-1]
                if value: self.values[prefix]=value
                self.data.extend((prefix+self.values[prefix]+';').encode())
            def flush(self): pass
            def reset_input_buffer(self): self.data.clear()
        serial=Serial()
        radio=RadioConnection(serial,'test',115200,'CAT','023','TS-590SG')
        receiver=KenwoodCW(yac,radio,TextBuffer())
        with patch.object(yac,'_current_mode_code',return_value='3'):
            receiver.start()
        self.assertEqual(serial.values, {'AI':'4','CD0':'1'})
        receiver.close()
        self.assertEqual(serial.values, {'AI':'4','CD0':'0'})
        self.assertNotIn('AI2;', serial.commands)
        self.assertIsNone(radio._decoder_cat)

    def test_icom_settings_read_write_and_reject(self):
        radio = SimpleNamespace(civ_address=0xA4)
        values = {bytes.fromhex('050133'): 0}
        def exchange(radio, command, data):
            prefix=bytes.fromhex('FEFEE0A4')
            key=data[:3]
            if len(data)==4:
                values[key]=data[3]
                return prefix+b'\xfb\xfd'
            return prefix+b'\x1a'+key+bytes([values[key],253])
        receiver=IcomRTTY(yac,radio,TextBuffer(),{})
        with patch.object(yac,'_civ_send',side_effect=exchange):
            self.assertEqual(receiver.setting('0133'),0)
            self.assertEqual(receiver.setting('0133',1),1)
            receiver.previous=0
            receiver.restore_needed=True
            receiver.close()
            self.assertEqual(values[bytes.fromhex('050133')],0)
        with patch.object(yac,'_civ_send',return_value=bytes.fromhex('FEFEE0A4FAFD')):
            with self.assertRaises(ValueError): receiver.setting('0133',1)

    def test_icom_keying_assignments_block_port_open(self):
        from modules.find_rad import RadioConnection
        import serial.tools.list_ports
        radio=RadioConnection(None,'A',115200,'CI-V','IC-705','IC-705',civ_address=0xA4)
        ports=[SimpleNamespace(device=name,vid=1,pid=2,serial_number='705',location=None) for name in ('A','B')]
        for blocked in ('0125','0126','0127'):
            receiver=IcomRTTY(yac,radio,TextBuffer(),{})
            with patch.object(yac,'_current_mode_code',return_value=4), \
                 patch.object(serial.tools.list_ports,'comports',return_value=ports), \
                 patch.object(receiver,'setting',side_effect=lambda n: 3 if n==blocked else 0), \
                 patch('modules.find_rad._open_serial') as opened:
                with self.assertRaises(ValueError): receiver.start()
                opened.assert_not_called()

    def test_native_decoder_failed_restore_detaches_serial_reader(self):
        from modules.decoder_text import RestoreError
        radio=SimpleNamespace(protocol='CAT',model_id='023')
        receiver=KenwoodCW(yac,radio,TextBuffer())
        radio._decoder_cat=receiver.stream
        receiver.previous=('0','0')
        with patch.object(yac,'_cat_exchange',return_value='?;'):
            with self.assertRaises(RestoreError): receiver.close()
        self.assertIsNone(radio._decoder_cat)

    def test_audio_pauses_for_tx_and_unknown_state(self):
        from modules.find_rad import RadioConnection
        radio=RadioConnection(None,'test',115200,'CAT','0840','FTX-1')
        manager=DecoderManager(yac,ROOT,radio,'en')
        manager.session=SimpleNamespace(paused=True,error=None)
        with patch.object(yac,'_current_mode_code',return_value='3'), \
             patch('modules.mic_gain.tx_state',return_value=False):
            manager.tick()
            self.assertFalse(manager.session.paused)
        for state in (True,None):
            manager.last_audio_check=0
            with patch.object(yac,'_current_mode_code',return_value='3'), \
                 patch('modules.mic_gain.tx_state',return_value=state):
                manager.tick()
                self.assertTrue(manager.session.paused)

    def test_leaving_cw_stops_capture_and_retains_history(self):
        session=SimpleNamespace(close=lambda: None,error=None)
        manager=DecoderManager(yac,ROOT,SimpleNamespace(),'en')
        manager.session=session;manager.kind='c'
        manager.buffer.append('CQ TEST')
        with patch.object(session, 'close') as close, patch('modules.chat_int.show_response'):
            manager.decoder_view('c', iter(['b']).__next__)
            close.assert_called_once()
        self.assertIsNone(manager.session)
        self.assertEqual(manager.buffer.snapshot(), 'CQ TEST')



if __name__ == '__main__':
    unittest.main()
