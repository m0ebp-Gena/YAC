import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modules import audio_routing, ft_reply, nexus_ft8, wspr_tx
from modules.find_rad import CI_V_MODELS

ROOT = Path(__file__).resolve().parents[1]


class FTReplyTests(unittest.TestCase):
    def test_wspr_native_civ_schedules_and_stops_without_hamlib(self):
        self.check_native_wspr('IC-705', 0xA4, 'COM6', cancel=True)

    def test_ic7110_native_wspr_finishes_automatically_without_hamlib(self):
        self.check_native_wspr('IC-7110', 0xBA, 'COM11', cancel=False)

    def check_native_wspr(self, model, address, port, *, cancel):
        engine_path = Path('missing-hamlib') / 'wspr.exe'
        radio = Mock(model_id=model, protocol='CI-V', civ_address=address,
                     port=port, baudrate=115200, is_dummy=False)
        watch = radio._yac_connection_watch
        watch.lost = False
        watch.reconnect.return_value = True
        receive = nexus_ft8.NexusReceive(Mock(), engine_path, 'Input', 'Output', 'M0EBP', 'IO83', 'WSPR')
        manager = Mock(root=ROOT, language='en', session=receive, radio=radio)
        manager.yac._icom_active_vfo.return_value = 0
        manager.yac._read_settings.return_value = {
            'ft_native_civ_test': 'true', 'ft_audio_output': 'Output',
            'ft_ic7110_bench_tx': 'true',
            'ft_test_drive_device': 'Output', 'ft_test_drive': '4',
        }
        rig = Mock(family='icom')
        rig.read.return_value = (1, 1)
        rig.tx_state.return_value = False
        station = dict(catOk=True, txAllowed=True, dialMhz=14.0956, clockOffsetMs=10)
        commands = []

        def start(engine):
            self.assertTrue(engine.native_civ)
            self.assertTrue(watch.serial_handed_off)
            expected_model = ft_reply.IC7110_NATIVE_MODEL if model == 'IC-7110' else ft_reply.MODELS[model.casefold()]
            self.assertEqual(engine.radio_args[:2], ['--rig-model', str(expected_model)])
            engine.control_port = 12345

        def command(_engine, request):
            commands.append(request)
            if request == 'SNAPSHOT':
                return json.dumps({'radio': dict(station, transmitting=commands.count(request) == 2)})
            return b'OK'

        def read_key(tick):
            tick()
            return 'x' if cancel else ''

        times = [0, 1, 125, 125, 125] if cancel else [0, 1, 125, 245, 245, 245]

        with self.assertLogs(ft_reply.LOG, level='DEBUG') as log, \
             patch.object(nexus_ft8.sys, 'platform', 'win32'), \
             patch.object(nexus_ft8, 'supports_native_civ', return_value=True), \
             patch.object(wspr_tx.power_control, 'prepare', return_value={'power': 5}), \
             patch.object(wspr_tx.verify_settings, 'read', return_value=5), \
             patch.object(wspr_tx.power_control, 'native_to_watts', return_value=5), \
             patch.object(wspr_tx.region_plan, 'transmit_frequency', return_value=14095600), \
             patch.object(wspr_tx.split_control, 'Radio') as split, \
             patch.object(wspr_tx.swr_radio, 'Radio', return_value=rig), \
             patch.object(audio_routing, 'supported', return_value=False), \
             patch.object(nexus_ft8.NexusReceive, 'start', start), \
             patch.object(nexus_ft8.NexusReceive, 'command', command), \
             patch.object(nexus_ft8.NexusReceive, 'poll'), \
             patch.object(nexus_ft8.NexusReceive, 'halt_tx') as halt, \
             patch.object(nexus_ft8.NexusReceive, 'shutdown_radio') as shutdown, \
             patch.object(nexus_ft8.NexusReceive, 'close'), \
             patch.object(wspr_tx.time, 'monotonic', side_effect=times), \
             patch.object(wspr_tx.time, 'time', return_value=1), \
             patch.object(wspr_tx.chat_int, 'show_response') as response:
            split.return_value.prepare.return_value.on = False
            self.assertFalse(wspr_tx.run(manager, read_key))

        self.assertIn('YAC_WSPR_ONCE 1 37', commands)
        self.assertTrue(any('WSPR Nexus reports transmit' in line for line in log.output))
        ending = 'WSPR stop requested key=X' if cancel else 'WSPR Nexus reports receive'
        self.assertTrue(any(ending in line for line in log.output))
        self.assertTrue(any('WSPR radio receive verified' in line for line in log.output))
        self.assertTrue(any('WSPR transmitting' in call.args[0] for call in response.call_args_list))
        halt.assert_called_once()
        shutdown.assert_called_once()
        watch.reconnect.assert_called_once_with(radio)
        manager.start.assert_called_once_with('w', clear=False)
        self.assertEqual(rig.tx_state.call_count, 2)

    def test_wspr_accepts_discovered_ids_through_transmit_preparation(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            folder = Path(directory)
            engine = folder / 'jimmy-engine-host'
            hamlib = folder / 'hamlib'
            hamlib.mkdir()
            (hamlib / 'rigctld.exe').touch()
            (hamlib / 'rigctld').touch()
            models = [(model, int(address, 16)) for address, model in CI_V_MODELS.items()
                      if model.casefold() in ft_reply.MODELS]
            self.assertEqual({model.casefold() for model, _ in models}, set(ft_reply.ICOM_ADDRESSES))
            for model, address in [*models, ('0761', None), ('0800', None), ('0840', None)]:
                with self.subTest(model=model):
                    radio = Mock(model_id=model, protocol='CI-V' if address else 'CAT',
                                 civ_address=address, is_dummy=False, port='COM4', baudrate=38400)
                    radio._yac_connection_watch.lost = False
                    current = nexus_ft8.NexusReceive(Mock(), engine, 'Input', 'Output', 'M0EBP', 'IO83', 'WSPR')
                    manager = Mock(root=folder, language='en', session=current, radio=radio)
                    manager.yac._read_settings.return_value = {
                        'ft_audio_output': 'Output', 'ft_test_drive_device': 'Output', 'ft_test_drive': '4',
                    }
                    manager.yac._current_mode_code.return_value = 'C'
                    rig = Mock(family='icom' if address else 'yaesu')
                    rig.read.return_value = (1, 1)
                    rig.tx_state.return_value = False
                    with patch.object(nexus_ft8, 'wspr_engine', return_value=engine), \
                         patch.object(wspr_tx.power_control, 'prepare', return_value={'power': 5}), \
                         patch.object(wspr_tx.verify_settings, 'read', return_value=5), \
                         patch.object(wspr_tx.power_control, 'native_to_watts', return_value=5), \
                         patch.object(wspr_tx.region_plan, 'transmit_frequency', return_value=14095600), \
                         patch.object(wspr_tx.region_plan, 'contains', return_value=True), \
                         patch.object(wspr_tx.split_control, 'Radio') as split, \
                         patch.object(wspr_tx.swr_radio, 'Radio', return_value=rig), \
                         patch.object(audio_routing, 'supported', return_value=True), \
                         patch.dict(audio_routing.COMMANDS, {(1, 1): {}}), \
                         patch.object(audio_routing, 'Routing') as routing:
                        split.return_value.prepare.return_value.on = False
                        routing.return_value.prepare.return_value = False
                        read_key = Mock()
                        self.assertFalse(wspr_tx.run(manager, read_key))
                        routing.return_value.prepare.assert_called_once_with(read_key)
                    radio.close.assert_not_called()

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
        self.assertEqual(reports[-1], 'GM0ABC saved. Sent -10, received -07 dB.')
        self.assertIn('<RST_RCVD:3>-07', log)
        self.assertIn('SET_TX_LEVEL 0.04', requests)

    def test_selected_cq_ignores_other_stations(self):
        _, reports, log = self.run_attempt(
            [{}, {'dxcall': 'EA3ABC', 'state': 'Done', 'rxReport': -7}],
            ['CQ EA3ABC JN01', None], [1, 2], target_call='EA3ABC', expected_call='EA3ABC',
        )
        self.assertIn('Waiting for CQ from EA3ABC.', reports)
        self.assertIn('Calling EA3ABC.', reports)
        self.assertNotIn('Calling GM0ABC.', reports)
        self.assertIn('<CALL:6>EA3ABC', log)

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
        self.assertEqual(reports[-1], 'GM0ABC saved. Sent -10, received -07 dB.')

    def test_only_valid_directed_messages_from_target_count_as_responses(self):
        for message in ('CQ DX GM0ABC IO87', 'M0EBP G0XYZ -12', '<...> GM0ABC -12'):
            self.assertIsNone(ft_reply.directed_answer(message, 'GM0ABC', 'M0EBP'))
        self.assertIs(ft_reply.directed_answer('<M0EBP> GM0ABC/P -12', 'GM0ABC', 'M0EBP'), True)

    def test_call_cq_stops_after_two_unanswered_transmissions(self):
        requests, reports, log = self.run_attempt(
            [{}] * 6, [None] * 6, [1, 15, 30, 33, 45, 64],
            calling_cq=True, transmitting=[True, False, True, True, False, False],
            cq_limit=None,
        )
        self.assertEqual(requests.count('CALL_CQ'), 1)
        self.assertEqual(requests.count('END_CQ'), 1)
        self.assertEqual(reports[-1], 'No reply to CQ.')
        self.assertIsNone(log)

    def test_nexus_repeats_without_second_request(self):
        requests, _, _ = self.run_attempt(
            [{}] * 6, [None] * 6, [1, 15, 30, 33, 45, 64],
            calling_cq=True, transmitting=[True, False, True, True, False, False],
            next_slot_cq=True,
        )
        self.assertEqual([r for r in requests if r.startswith('CALL_CQ')],
                         ['CALL_CQ_NEXT'])
        self.assertNotIn('END_CQ', requests)

    def test_first_cq_can_queue_while_current_slot_matches_original_parity(self):
        requests, _, _ = self.run_attempt(
            [], [], [14], calling_cq=True, stop=True, next_slot_cq=True,
            expected_first_cq=0, utc_start=32,
        )
        self.assertIn('CALL_CQ_NEXT', requests)

    def test_call_cq_hands_directed_answer_to_nexus(self):
        requests, reports, log = self.run_attempt(
            [{}, {}, {'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}],
            ['G0XYZ GM0ABC IO87', 'M0EBP GM0ABC IO87', None], [1, 14, 16],
            calling_cq=True, transmitting=[True, False, False], expect_reply=True,
        )
        self.assertEqual(requests.count('CALL_CQ'), 1)
        self.assertIn('Reply from GM0ABC.', reports)
        self.assertIn('<GRIDSQUARE:4>IO87', log)

    def test_snapshot_count_recovers_missed_cq_during_slow_poll(self):
        requests, reports, _ = self.run_attempt(
            [{'cqRunning': True, 'txCount': 1}, {'cqRunning': True, 'txCount': 2}, {}],
            [None] * 3, [15, 45, 64], calling_cq=True, next_slot_cq=True,
        )
        self.assertEqual(requests.count('CALL_CQ_NEXT'), 1)
        self.assertEqual(reports[-1], 'No reply to CQ.')

    def test_reply_after_automatic_second_cq(self):
        requests, reports, log = self.run_attempt(
            [{}, {}, {}, {}, {'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}],
            [None, None, None, 'M0EBP GM0ABC IO87', None], [1, 15, 30, 45, 60],
            calling_cq=True, transmitting=[True, False, True, False, False],
            next_slot_cq=True, expect_reply=True,
        )
        self.assertEqual(requests.count('CALL_CQ_NEXT'), 1)
        self.assertNotIn('CALL_CQ', requests)
        self.assertIn('Reply from GM0ABC.', reports)
        self.assertIn('<GRIDSQUARE:4>IO87', log)

    def test_cq_retry_waits_for_final_73_or_operator_stop(self):
        # Replay the repeated R-report after our RR73. Nexus alone schedules
        # the retry. A repeated report is not proof that the contact is done.
        waiting = dict(dxcall='GM0ABC', state='Confirming', rxReport=-16, txCount=1)
        repeat = dict(waiting, txNow='GM0ABC M0EBP RR73')
        sent = dict(waiting, txCount=2, txNow=None)
        for stop in (True, False):
            with self.subTest(stop=stop):
                states = [{}, {}, waiting, repeat, sent]
                if not stop:
                    states.append(dict(sent, state='Done'))
                requests, _, log = self.run_attempt(
                    states, [None, 'M0EBP GM0ABC IO87', 'M0EBP GM0ABC R-16',
                             'M0EBP GM0ABC R-16', None, 'M0EBP GM0ABC 73'],
                    [1, 15, 45, 58, 60, 90][:len(states)],
                    calling_cq=True, transmitting=[True, False, False, False, True, False][:len(states)],
                    next_slot_cq=True, expect_reply=True, stop='during' if stop else False,
                )
                self.assertEqual(requests.count('CALL_CQ_NEXT'), 1)
                self.assertNotIn('SET_TX_ENABLED 1', requests)
                if stop:
                    self.assertIsNone(log)
                else:
                    self.assertEqual(log.count('<EOR>'), 1)
                    self.assertIn('<RST_RCVD:3>-16', log)

    def test_stop_during_either_cq(self):
        for states in ([True], [True, False, True]):
            requests, reports, _ = self.run_attempt(
                [{}] * len(states), [None] * len(states), [1, 15, 30][:len(states)],
                calling_cq=True, transmitting=states, next_slot_cq=True, stop='during',
            )
            self.assertEqual(requests.count('CALL_CQ_NEXT'), 1)
            self.assertEqual(reports[-1], 'Reply stopped.')

    def test_call_cq_can_be_stopped_before_transmission(self):
        requests, reports, log = self.run_attempt([], [], [1], calling_cq=True, stop=True)
        self.assertEqual(requests.count('CALL_CQ'), 1)
        self.assertEqual(reports[-1], 'Reply stopped.')
        self.assertIsNone(log)

    def test_worked_filter_skips_a_cq_and_accepts_the_next_station(self):
        requests, _, log = self.run_attempt(
            [{}, {'dxcall': 'G4XYZ', 'state': 'Done', 'rxReport': -7}],
            ['CQ G4XYZ IO91', None], [1, 2],
            worked_filter='all', worked_band='30M', expected_call='G4XYZ',
        )
        self.assertEqual(sum(item.startswith('REPLY ') for item in requests), 1)
        self.assertIn('<CALL:5>G4XYZ', log)

    def test_worked_filter_skips_reply_to_our_cq_on_the_current_band(self):
        _, _, log = self.run_attempt(
            [{}, {}, {}, {'dxcall': 'G4XYZ', 'state': 'Done', 'rxReport': -7}],
            [None, 'M0EBP GM0ABC IO87', 'M0EBP G4XYZ IO91', None], [1, 14, 16, 17],
            calling_cq=True, transmitting=[True, False, False, False], expect_reply=True,
            worked_filter='band', worked_band='20M', expected_call='G4XYZ',
        )
        self.assertIn('<CALL:5>G4XYZ', log)

    def test_worked_band_filter_allows_a_contact_on_a_different_band(self):
        _, reports, _ = self.run_attempt(
            [{'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}], [None], [1],
            worked_filter='band', worked_band='30M',
        )
        self.assertEqual(reports[-1], 'GM0ABC saved. Sent -10, received -07 dB.')

    def test_discovered_ic7300_can_arm_and_stop_cq(self):
        requests, reports, _ = self.run_attempt(
            [], [], [1], calling_cq=True, stop=True, model_id='IC-7300',
        )
        self.assertIn('CALL_CQ', requests)
        self.assertEqual(reports[-1], 'Reply stopped.')

    def test_native_civ_can_arm_without_hamlib(self):
        requests, reports, _ = self.run_attempt(
            [], [], [1], calling_cq=True, stop=True, model_id='IC-7300', native_civ=True,
        )
        self.assertIn('CALL_CQ', requests)
        self.assertEqual(reports[-1], 'Reply stopped.')

    def test_ic7110_bench_arms_native_civ_on_main_only(self):
        requests, reports, _ = self.run_attempt(
            [], [], [1], calling_cq=True, stop=True, model_id='IC-7110', native_civ=True,
        )
        self.assertIn('CALL_CQ', requests)
        self.assertEqual(reports[-1], 'Reply stopped.')

        for receiver, enabled in ((1, True), (None, True), (0, False)):
            with self.subTest(receiver=receiver, enabled=enabled):
                requests, _, _ = self.run_attempt(
                    [], [], [], calling_cq=True, model_id='IC-7110', native_civ=True,
                    receiver=receiver, ic7110_tx=enabled, expect_block=True,
                )
                self.assertNotIn('CALL_CQ', requests)

    def test_first_attempt_with_unreachable_time_server_does_not_transmit(self):
        requests, reports, _ = self.run_attempt(
            [{}], [], [31], calling_cq=True, clock_offset=None,
        )
        self.assertNotIn('CALL_CQ', requests)
        self.assertEqual(reports[-1], 'Time Server Unreachable')

    def test_recent_clock_measurement_allows_reply_during_outage(self):
        requests, reports, _ = self.run_attempt(
            [{'dxcall': 'GM0ABC', 'state': 'Done', 'rxReport': -7}], [None], [1],
            clock_offset=None, clock_sample=(12, -45, -28),
        )
        self.assertTrue(any(request.startswith('REPLY ') for request in requests))
        self.assertIn('GM0ABC saved.', reports[-1])

    def test_clock_sample_expires_or_is_invalidated_by_wall_clock_step(self):
        for monotonic, utc in ((610, 1610), (30, 1031)):
            with self.subTest(monotonic=monotonic, utc=utc):
                manager = SimpleNamespace(ft_clock_sample=(12, 10, 1010))
                self.assertEqual(ft_reply.clock_readiness(manager, {}, monotonic, utc), (None, None))
                self.assertIsNone(manager.ft_clock_sample)

    def test_recent_sample_never_overrides_a_measured_clock_error(self):
        manager = SimpleNamespace(ft_clock_sample=None)
        self.assertEqual(ft_reply.clock_readiness(manager, {'clockOffsetMs': 12, 'clockAgeSecs': 3},
                                                 10, 1010), (12, None))
        self.assertEqual(manager.ft_clock_sample, (12, 7, 1007))
        self.assertEqual(ft_reply.clock_readiness(manager, {'clockOffsetMs': 1001}, 20, 1020),
                         (None, 'm059'))
        self.assertIsNone(manager.ft_clock_sample)

    def run_attempt(self, states, messages, elapsed_times, *, calling_cq=False,
                    transmitting=None, expect_reply=False, stop=False, cq_limit=2,
                    model_id='0761', worked_filter='off', worked_band=None, expected_call='GM0ABC',
                    clock_offset=10, clock_sample=None, native_civ=False,
                    receiver=0, ic7110_tx=True, expect_block=False,
                    next_slot_cq=False, expected_first_cq=None, utc_start=17, target_call=None):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            folder = Path(directory)
            binary = folder / 'engine.exe'
            (folder / 'hamlib').mkdir()
            if not native_civ:
                (folder / 'hamlib/rigctld.exe').touch()
            manager = Mock(root=ROOT, language='en', kind='f', ft_filter=0, ft_country_filter=None)
            manager.ft_clock_sample = clock_sample
            serial = Mock()
            manager.radio = serial
            icom = model_id in {'IC-7300', 'IC-7110'}
            serial.is_dummy, serial.protocol, serial.model_id = False, 'CI-V' if icom else 'CAT', model_id
            serial.civ_address = {'IC-7300': 0x94, 'IC-7110': 0xBA}.get(model_id)
            serial.port, serial.baudrate = 'COM9', 38400
            watch = serial._yac_connection_watch
            watch.lost = False
            watch.reconnect.return_value = True
            manager.yac._current_mode_code.return_value = 'C'
            manager.yac._icom_active_vfo.return_value = receiver
            manager.yac.AMATEUR_BANDS = [(14, 14.35, '', '20M')]
            manager.yac._read_settings.return_value = {
                'ft_audio_output': 'Radio', 'ft_test_drive_device': 'Radio', 'ft_test_drive': '4',
                'ft_worked_filter': worked_filter,
                'ft_native_civ_test': 'true' if native_civ else '',
                'ft_ic7110_bench_tx': 'true' if ic7110_tx else '',
            }
            if worked_band:
                ft_reply.save_contact(folder, {'CALL': 'GM0ABC/P', 'BAND': worked_band})
            manager.session = nexus_ft8.NexusReceive(
                Mock(), binary, 'Input', 'Radio', 'M0EBP', 'IO91', 'FT8',
            )
            rig = Mock(family='icom' if icom else 'yaesu')
            rig.read.return_value = (1, 1)
            rig.tx_state.return_value = False
            radio = dict(catOk=True, txAllowed=True, txEven=True, dialMhz=14.074,
                         clockOffsetMs=clock_offset, transmitting=False)
            if clock_offset is None:
                radio['clockOwnerNote'] = 'no time server reachable and this clock has never been checked'
            tx_states = [False] * len(states) if transmitting is None else transmitting
            status = iter([{'radio': radio, 'yacNextCqSlot': next_slot_cq}, *(
                {'radio': dict(radio, transmitting=tx), 'qso': state, 'yacNextCqSlot': next_slot_cq, 'yacCqLimit': cq_limit}
                for state, tx in zip(states, tx_states)
            )])
            decodes = iter(['CQ GM0ABC IO87', *messages])
            times = iter(elapsed_times)
            requests = []

            def command(_engine, request):
                requests.append(request)
                if request == 'SNAPSHOT':
                    return json.dumps(next(status)).encode()
                if request == 'CALL_CQ_NEXT':
                    if expected_first_cq is not None:
                        self.assertEqual(elapsed[0], expected_first_cq)
                    return b'OK 45000'
                return b'OK'

            def poll(engine):
                message = next(decodes)
                if message:
                    engine.output(message, f'00:00:00 UTC. {message}. - 10 dB.')

            def start(engine):
                self.assertTrue(watch.serial_handed_off)
                serial.close.assert_called_once()
                self.assertEqual(engine.native_civ, native_civ)
                if model_id == 'IC-7110':
                    self.assertEqual(engine.radio_args[:2], ['--rig-model', str(ft_reply.IC7110_NATIVE_MODEL)])
                engine.control_port = 12345

            elapsed = [0]

            def read_key(tick):
                if stop is True or (stop == 'during' and elapsed[0] == elapsed_times[-1]):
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
                 patch.object(ft_reply.time, 'time', side_effect=lambda: utc_start + elapsed[0]), \
                 patch.object(nexus_ft8.NexusReceive, 'start', start), \
                 patch.object(nexus_ft8, 'supports_native_civ', return_value=native_civ), \
                 patch.object(nexus_ft8.sys, 'platform', 'win32' if native_civ else nexus_ft8.sys.platform), \
                 patch.object(nexus_ft8.NexusReceive, 'close'), \
                 patch.object(nexus_ft8.NexusReceive, 'halt_tx') as halt, \
                 patch.object(nexus_ft8.NexusReceive, 'shutdown_radio') as shutdown, \
                 patch.object(nexus_ft8.NexusReceive, 'command', command), \
                 patch.object(nexus_ft8.NexusReceive, 'poll', poll), \
                 patch.object(ft_reply.socket, 'socket') as socket, \
                 patch.object(ft_reply.chat_int, 'show_response') as response:
                socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 10001)
                split.return_value.prepare.return_value.on = False
                ft_reply.run(manager, read_key, calling_cq=calling_cq, target_call=target_call)
            if expect_block:
                serial.close.assert_not_called()
                halt.assert_not_called()
                return requests, [item.args[0] for item in response.call_args_list], None
            replies = [item for item in requests if item.startswith('REPLY ')]
            if not calling_cq or expect_reply:
                self.assertEqual(len(replies), 1)
                self.assertEqual(json.loads(replies[0][6:])['dxcall'], expected_call)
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
