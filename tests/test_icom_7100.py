"""Receive-only IC-7100 hardware trial, including shared-address G90 replies."""
from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import unittest
from unittest.mock import patch, Mock

import yac
from modules import find_rad, icom_7100

ROOT = Path(__file__).resolve().parents[1]


class Port:
    port = 'COM18'
    baudrate = 19200
    timeout = 0.12

    def __init__(self, address=0x88):
        self.address = address
        self.sent = []
        self.pending = b''
        self.replies = {
            '03': '03 00 40 07 14 00', '04': '04 01 02', '19 00': '19 00 88',
            '15 02': '15 02 01 20', '0F': '0F 00', '11': '11 12',
            '16 02': '16 02 00', '16 22': '16 22 01', '16 40': '16 40 00',
        }

    def reset_input_buffer(self):
        self.pending = b''

    @property
    def in_waiting(self):
        return len(self.pending)

    def write(self, frame):
        assert frame[:4] == bytes((254, 254, self.address, 224)) and frame[-1] == 253
        query = frame[4:-1].hex(' ').upper()
        self.sent.append(query)
        self.pending = frame
        reply = self.replies.get(query, 'FA')
        if isinstance(reply, list):
            reply = reply.pop(0)
        if reply:
            self.pending += bytes((254, 254, 224, self.address)) + bytes.fromhex(reply + ' FD')

    def read(self, count):
        data, self.pending = self.pending[:count], self.pending[count:]
        return data

    def flush(self):
        pass

    def close(self):
        pass


class IC7100Tests(unittest.TestCase):
    def setUp(self):
        self.port = Port()
        self.rig = find_rad.RadioConnection(self.port, self.port.port, 19200, 'CI-V',
                                            'IC-7100', 'IC-7100', civ_address=0x88)

    def test_discovery_echo_and_second_g90_check(self):
        with self.assertLogs('yac', 'DEBUG') as log:
            self.assertEqual(find_rad._probe_civ(self.port, [19200], [0x88]),
                             (19200, 0x88, '', '88'))
        self.assertEqual(self.port.sent, ['03', '04', '19 00', '1D 19', '1D 19'])
        for item in ('COM18', '19200', 'address=88', 'id=88', 'try=2'):
            self.assertIn(item, str(log.output))

    def test_g90_wins_first_or_second_time_even_after_icom_reply(self):
        for replies in (['1D 19 00 90'], [None, '1D 19 00 90'], ['FA', '1D 19 00 90']):
            with self.subTest(replies=list(replies)):
                port = Port()
                port.replies['1D 19'] = replies
                self.assertEqual(find_rad._civ_transceiver_id(port, 0x88), 'g90')
                self.assertFalse(replies)

    def test_generic_description_cannot_supply_an_id(self):
        self.port.replies['19 00'] = None
        self.assertEqual(find_rad._civ_transceiver_id(self.port, 0x88), '')

    def test_saved_icom_rejects_delayed_g90_id(self):
        self.port.replies['1D 19'] = [None, '1D 19 00 90']
        saved = dict(model_id='IC-7100', port_hint='COM18', protocol='CI-V',
                     baud_rate='19200', civ_address='0x88')
        with patch.object(find_rad, '_open_serial', return_value=self.port):
            self.assertEqual(find_rad._probe_saved_profiles([saved], [SimpleNamespace(device='COM18')], None), [])
        self.assertEqual(self.port.sent.count('1D 19'), 2)

    def test_port_description_is_not_enough_and_only_responsive_port_is_used(self):
        from serial.tools import list_ports
        for identity in ('19 00 88', None, '19 00 88 99'):
            with self.subTest(identity=identity):
                ports = [SimpleNamespace(device=name, description='Icom IC-7100', hwid='USB')
                         for name in ('COM17', 'COM18')]
                self.port.replies['19 00'] = identity
                silent = Port()
                silent.port = 'COM17'
                silent.replies['03'] = None
                def connect(name, speed, serial):
                    return self.port if name == 'COM18' else silent
                with patch.object(list_ports, 'comports', return_value=ports), \
                     patch.object(find_rad, '_open_serial', side_effect=connect), \
                     patch.object(find_rad, '_probe_cat', return_value=None), \
                     patch.object(find_rad, '_baud_order', return_value=[19200]), \
                     patch.object(find_rad, '_address_order', return_value=[0x88]), \
                     patch.object(find_rad, '_radio_profiles', return_value=[]):
                    found = find_rad.find_radios(save_to_ini=False)
                self.assertEqual([r.port for r in found], ['COM18'])
                self.assertEqual(icom_7100.is_trial(found[0]), identity == '19 00 88')

    def test_saved_icom_rechecks_both_queries(self):
        saved = dict(model_id='IC-7100', port_hint='COM18', protocol='CI-V',
                     baud_rate='19200', civ_address='0x88')
        with patch.object(find_rad, '_open_serial', return_value=self.port):
            results = find_rad._probe_saved_profiles([saved], [SimpleNamespace(device='COM18')], None)
        self.assertEqual(len(results), 1)
        self.assertTrue(icom_7100.is_trial(results[0]))
        self.assertEqual(self.port.sent, ['19 00', '1D 19', '1D 19', '03', '04'])

    def test_other_speeds_and_unambiguous_addresses_not_delayed(self):
        port = Port(0x94)
        port.replies['19 00'] = '19 00 94'
        self.assertEqual(find_rad._civ_transceiver_id(port, 0x94), '94')
        self.assertEqual(port.sent, ['19 00'])

    def test_no_reply_from_either_model_does_not_match_saved_7100(self):
        self.port.replies['19 00'] = None
        self.port.replies['1D 19'] = [None, None]
        saved = dict(model_id='IC-7100', port_hint='COM18', protocol='CI-V',
                     baud_rate='19200', civ_address='0x88')
        with patch.object(find_rad, '_open_serial', return_value=self.port):
            self.assertEqual(find_rad._probe_saved_profiles([saved], [SimpleNamespace(device='COM18')], None), [])
        self.assertEqual(self.port.sent, ['19 00', '1D 19', '1D 19'])

    def test_nonstandard_address_and_other_baud(self):
        port = Port(0x49)
        port.baudrate = 9600
        self.assertEqual(find_rad._civ_transceiver_id(port, 0x49), '88')
        self.assertEqual(port.sent, ['19 00'])

    def test_status_tracks_the_receiver_and_verify_omits_missing_replies(self):
        for dial in ('14.074', '14.075'):
            self.port.replies['03'] = '03 ' + yac._civ_frequency_bytes(round(float(dial) * 1000000)).hex()
            status = yac._dispatch(ROOT, self.rig, 'en', 'w', None)
            self.assertIn(dial, status)
            self.assertIn('USB', status)
            self.assertIn('S9', status.replace(' ', ''))
        self.port.replies['16 40'] = 'FA'
        self.assertEqual(yac._dispatch(ROOT, self.rig, 'en', 'v', None),
                         'Simplex, ATT on, preamp off, NB On')
        self.port.replies['15 02'] = '15 02 FF FF'
        self.assertIn('S ?', yac._radio_status(ROOT, self.rig, 'en'))
        self.assertTrue(yac._current_mode(self.rig))

    def test_read_only_transport_denies_writes_and_queries_with_set_data(self):
        self.assertEqual(yac._civ_send(self.rig, 0x1C, bytes((0, 1))), b'')
        self.assertEqual(yac._civ_exchange(self.rig, 0x03, data=b'X'), b'')
        self.assertEqual(yac._civ_exchange(self.rig, 0x07, 0), b'')
        self.assertEqual(yac._dispatch(ROOT, self.rig, 'en', 't', None), 'Read Only')
        self.assertFalse(self.port.sent)

    def test_session_allows_diagnostics_and_never_keys_or_powers_off(self):
        from modules import chat_int, lang_sel, radio_power
        self.rig.serial = Mock()
        self.port.replies['03'] = '03 00 40 07 14 00'
        def answer(rig, command, subcommand=None):
            frame = bytes((254, 254, rig.civ_address, 224, command))
            self.port.write(frame + (bytes([subcommand]) if subcommand is not None else b'') + b'\xfd')
            return self.port.pending
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'release.json').write_text(json.dumps({'tag': 'v001-2026-12-25-r2', 'private_for': 'BB'}))
            (root / 'yac.ini').write_text('[yac]\nname=Tester\nlang=en\ndebug=false\n')
            with patch.object(yac, 'project_root', return_value=root), \
                 patch.object(yac, 'connect_radio', return_value=self.rig), \
                 patch.object(yac, '_civ_exchange', side_effect=answer) as exchange, \
                 patch.object(lang_sel, 'read_key', side_effect=list('wvgtedvvbbqy')), \
                 patch.object(chat_int, 'show_response') as show, patch.object(chat_int, 'show_request'), \
                 patch.object(chat_int, 'show_prompt'), patch.object(chat_int, 'show_goodbye'), \
                 patch.object(radio_power, 'setting', return_value='stop'), \
                 patch.object(radio_power, 'power_off') as power_off:
                with patch.object(icom_7100, 'load_profile', return_value=icom_7100.load_profile(ROOT, 'ic-7100')):
                    self.assertEqual(yac._main([]), 0)
                power_off.assert_not_called()
                self.rig.serial.write.assert_not_called()
                self.assertTrue(all((c.args[1], c.args[2]) in icom_7100.READS for c in exchange.call_args_list))
                self.assertTrue(any('Private 25 Dec 2026 BB' in c.args[0].splitlines() for c in show.call_args_list))
