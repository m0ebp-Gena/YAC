import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modules import ft_reply, nexus_ft8

ROOT = Path(__file__).resolve().parents[1]


class FTReplyTests(unittest.TestCase):
    def test_country_restricts_eligible_cq(self):
        manager = Mock(ft_country_filter=('GM', 'Scotland'), ft_filter=0)
        manager.country_database.return_value.lookup.side_effect = [
            ('G', 'England'), ('GM', 'Scotland'),
        ]
        self.assertIsNone(ft_reply.eligible(manager, 'CQ G0ABC IO91', 'M0EBP'))
        self.assertEqual(ft_reply.eligible(manager, 'CQ GM0ABC IO87', 'M0EBP'),
                         ('GM0ABC', 'IO87'))

    def test_pending_contact_survives_missing_existing_log(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            folder = Path(directory)
            ft_reply.save_contact(folder, {'CALL': 'GM0ABC'})
            archive = folder / 'archive.adi'
            (folder / 'YAC.adi').rename(archive)
            with self.assertRaises(OSError):
                ft_reply.save_contact(folder, {'CALL': 'GM0XYZ'})
            self.assertIn('GM0XYZ', (folder / 'pending.adi').read_text())
            archive.rename(folder / 'YAC.adi')
            ft_reply.flush_pending(folder)
            self.assertEqual((folder / 'YAC.adi').read_text().count('<EOR>'), 2)

    def test_releases_serial_replies_logs_and_reclaims_serial(self):
        requests, reports, log = self.run_attempt(
            [{'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}],
            [None], [1],
        )
        self.assertIn('Reply from GM0ABC.', reports)
        self.assertEqual(reports[-1], 'QSO saved.')
        self.assertIn('<RST_RCVD:3>-07', log)
        self.assertIn('SET_TX_LEVEL 0.04', requests)

    def test_stops_when_target_answers_someone_else(self):
        _, reports, log = self.run_attempt(
            [{'dxcall': 'GM0ABC', 'txCount': 1}],
            ['G0XYZ GM0ABC -08'], [1],
        )
        self.assertEqual(reports[-1], 'GM0ABC is working another station.')
        self.assertIsNone(log)

    def test_two_calls_pause_then_wait_for_the_last_receive_slot(self):
        state = {'dxcall': 'GM0ABC', 'txCount': 2}
        requests, reports, log = self.run_attempt([state] * 3, [None] * 3, [1, 17, 20])
        self.assertEqual(requests.count('SET_TX_ENABLED 0'), 1)
        self.assertNotIn('SET_TX_ENABLED 1', requests)
        self.assertEqual(reports[-1], 'No reply from GM0ABC.')
        self.assertIsNone(log)

    def test_answer_in_last_receive_slot_resumes_the_contact(self):
        state = {'dxcall': 'GM0ABC', 'txCount': 2}
        requests, reports, _ = self.run_attempt(
            [state, state, {'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}],
            [None, 'M0EBP GM0ABC -07', 'M0EBP GM0ABC RR73'], [1, 17, 20],
        )
        self.assertLess(requests.index('SET_TX_ENABLED 0'), requests.index('SET_TX_ENABLED 1'))
        self.assertEqual(reports.count('Reply from GM0ABC.'), 1)
        self.assertEqual(reports[-1], 'QSO saved.')

    def test_only_valid_directed_messages_from_target_count_as_responses(self):
        for message in ('CQ DX GM0ABC IO87', 'M0EBP G0XYZ -12', '<...> GM0ABC -12'):
            self.assertIsNone(ft_reply.directed_answer(message, 'GM0ABC', 'M0EBP'))
        self.assertIs(ft_reply.directed_answer('<M0EBP> GM0ABC/P -12', 'GM0ABC', 'M0EBP'), True)

    def test_call_cq_stops_after_two_unanswered_transmissions(self):
        requests, reports, log = self.run_attempt(
            [{}] * 7, [None] * 7, [14, 28, 46, 60, 74, 88, 107],
            calling_cq=True, transmitting=[True, False, False, False, True, False, False],
            expected_retry=60,
        )
        self.assertEqual(requests.count('CALL_CQ'), 2)
        self.assertEqual(reports[-1], 'No reply to CQ.')
        self.assertIsNone(log)

    def test_call_cq_hands_directed_answer_to_nexus(self):
        requests, reports, log = self.run_attempt(
            [{}, {}, {'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}],
            ['G0XYZ GM0ABC IO87', 'M0EBP GM0ABC IO87', None], [1, 14, 16],
            calling_cq=True, transmitting=[True, False, False], expect_reply=True,
        )
        self.assertEqual(requests.count('CALL_CQ'), 1)
        self.assertIn('Reply from GM0ABC.', reports)
        self.assertIn('<GRIDSQUARE:4>IO87', log)

    def test_call_cq_can_be_stopped_before_transmission(self):
        requests, reports, log = self.run_attempt([], [], [1], calling_cq=True, stop=True)
        self.assertEqual(requests.count('CALL_CQ'), 1)
        self.assertEqual(reports[-1], 'Reply stopped.')
        self.assertIsNone(log)

    def test_discovered_ic7300_can_arm_and_stop_cq(self):
        requests, reports, _ = self.run_attempt(
            [], [], [1], calling_cq=True, stop=True, model_id='IC-7300',
        )
        self.assertIn('CALL_CQ', requests)
        self.assertEqual(reports[-1], 'Reply stopped.')

    def run_attempt(self, states, messages, elapsed_times, *, calling_cq=False,
                    transmitting=None, expect_reply=False, stop=False, expected_retry=None,
                    model_id='0761'):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            folder = Path(directory)
            binary = folder / 'engine.exe'
            (folder / 'hamlib').mkdir()
            (folder / 'hamlib/rigctld.exe').touch()
            manager = Mock(root=ROOT, language='en', kind='f', ft_filter=0, ft_country_filter=None)
            serial = Mock()
            manager.radio = serial
            icom = model_id == 'IC-7300'
            serial.is_dummy, serial.protocol, serial.model_id = False, 'CI-V' if icom else 'CAT', model_id
            serial.civ_address = 0x94 if icom else None
            serial.port, serial.baudrate = 'COM9', 38400
            watch = serial._yac_connection_watch
            watch.lost = False
            watch.reconnect.return_value = True
            manager.yac._current_mode_code.return_value = 'C'
            manager.yac.AMATEUR_BANDS = [(14, 14.35, '', '20M')]
            manager.yac._read_settings.return_value = {
                'ft_audio_output': 'Radio', 'ft_test_drive_device': 'Radio', 'ft_test_drive': '4',
            }
            manager.session = nexus_ft8.NexusReceive(
                Mock(), binary, 'Input', 'Radio', 'M0EBP', 'IO91', 'FT8',
            )
            rig = Mock(family='icom' if icom else 'yaesu')
            rig.read.return_value = (1, 1)
            rig.tx_state.return_value = False
            radio = dict(catOk=True, txAllowed=True, txEven=True, dialMhz=14.074,
                         clockOffsetMs=10, transmitting=False)
            tx_states = [False] * len(states) if transmitting is None else transmitting
            status = iter([{'radio': radio}, *(
                {'radio': dict(radio, transmitting=tx), 'qso': state}
                for state, tx in zip(states, tx_states)
            )])
            decodes = iter(['CQ GM0ABC IO87', *messages])
            times = iter(elapsed_times)
            requests = []

            def command(_engine, request):
                requests.append(request)
                if expected_retry is not None and request == 'CALL_CQ' and requests.count(request) == 2:
                    self.assertEqual(elapsed[0], expected_retry)
                if request == 'SNAPSHOT':
                    return json.dumps(next(status)).encode()
                return b'OK'

            def poll(engine):
                message = next(decodes)
                if message:
                    engine.output(message, f'00:00:00 UTC. {message}. - 10 dB.')

            def start(engine):
                self.assertTrue(watch.serial_handed_off)
                serial.close.assert_called_once()
                engine.control_port = 12345

            elapsed = [0]

            def read_key(tick):
                if stop:
                    return 'x'
                elapsed[0] = next(times)
                tick()
                return ''

            with patch.object(ft_reply, 'log_directory', return_value=folder), \
                 patch.object(ft_reply.region_plan, 'transmit_frequency', return_value=14074000), \
                 patch.object(ft_reply.split_control, 'Radio') as split, \
                 patch.object(ft_reply.swr_radio, 'Radio', return_value=rig), \
                 patch.object(ft_reply.mic_gain, 'tx_state', return_value=False), \
                 patch.object(ft_reply.time, 'monotonic', side_effect=lambda: elapsed[0]), \
                 patch.object(ft_reply.time, 'time', side_effect=lambda: 17 + elapsed[0]), \
                 patch.object(nexus_ft8.NexusReceive, 'start', start), \
                 patch.object(nexus_ft8.NexusReceive, 'close'), \
                 patch.object(nexus_ft8.NexusReceive, 'halt_tx') as halt, \
                 patch.object(nexus_ft8.NexusReceive, 'shutdown_radio') as shutdown, \
                 patch.object(nexus_ft8.NexusReceive, 'command', command), \
                 patch.object(nexus_ft8.NexusReceive, 'poll', poll), \
                 patch.object(ft_reply.socket, 'socket') as socket, \
                 patch.object(ft_reply.chat_int, 'show_response') as response:
                socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 10001)
                split.return_value.prepare.return_value.on = False
                ft_reply.run(manager, read_key, calling_cq=calling_cq)
            replies = [item for item in requests if item.startswith('REPLY ')]
            if not calling_cq or expect_reply:
                self.assertEqual(len(replies), 1)
                self.assertEqual(json.loads(replies[0][6:])['dxcall'], 'GM0ABC')
            else:
                self.assertFalse(replies)
            serial.close.assert_called_once()
            halt.assert_called_once()
            shutdown.assert_called_once()
            watch.reconnect.assert_called_once_with(serial)
            manager.start.assert_called_once_with('f', clear=False)
            log = folder / 'YAC.adi'
            return requests, [item.args[0] for item in response.call_args_list], (
                log.read_text() if log.exists() else None
            )
