"""Complete RF transaction and rollback tests using native CAT/CI-V replies."""
import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import call, patch

import yac
from modules import swr_control as swr, swr_radio, region_plan
from tests.test_split_control import ROOT, Cat, Civ
from tests.test_ts480 import TS480
from modules.find_rad import RadioConnection


class Clock:
    def __init__(self):
        self.now = 0.0
    def time(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds


class CarrierCat(Cat):
    def __init__(self, model='0761', side=0):
        super().__init__(model, side)
        self.state.update({'TX': '0', 'VX': '1', 'MG': '057',
                           'PC': '2020' if model == '0840' else '020',
                           'EX010213': '3' if model == '0840' else '1',
                           'EX010214': '1000' if model == '0761' else '3'})
        self.raw = '065' if model == '0840' else '052'
        self.rf = '027'
        self.interrupt = False
        self.lose_swr = False
        self.stop_fail = False
        self.restore_fail = False
        self.tx_seen = False
        self.apply_but_reject_start = False

    def exchange(self, radio, command):
        if command in ('TX1;TX;', 'TX0;TX;'):
            return self.exchange(radio, command[:4]) + self.exchange(radio, 'TX;')
        if command == 'TX1;':
            self.tx_seen = True
            self.state['TX'] = '1'
            if self.apply_but_reject_start:
                self.reject = 'TX;'
        if command == 'TX0;' and self.stop_fail:
            self.commands.append(command)
            return '?;'
        if self.tx_seen and self.restore_fail and command.startswith('MD') and len(command) > 4:
            self.commands.append(command)
            return '?;'
        if command == 'RM6;':
            self.commands.append(command)
            if self.interrupt:
                raise KeyboardInterrupt
            return '?;' if self.lose_swr else 'RM6' + self.raw + '000;'
        if command == 'RM5;':
            self.commands.append(command)
            return 'RM5' + self.rf + '000;'
        return super().exchange(radio, command)


class CarrierCiv(Civ):
    def __init__(self, model='IC-7300'):
        super().__init__()
        self.radio.model_id = model
        self.state.update({(0x14, 0x0a): b'\x00\x51', (0x16, 0x46): b'\x01',
                           (0x1c, 0): b'\x00', (0x15, 0x11): b'\x01\x70',
                           (0x15, 0x12): b'\x00\x48', (0x1a, 0x0b): b'\x00'})
        self.state[(0x26, 0)] = b'\x01\x01\x03'  # USB, data On, filter 3
        if model == 'IC-9700':
            self.state[(0x25, 0)] = yac._civ_frequency_bytes(145500000)
        self.tx_history = []

    def exchange(self, radio, command, sub=None):
        if command in {0x03, 0x04}:
            data = self.state[(0x25, 0)] if command == 0x03 else self.state[(0x26, 0)][::2]
            return bytes((254, 254, 224, 164, command)) + data + b'\xfd'
        return super().exchange(radio, command, sub)

    def send(self, radio, command, payload):
        self.sent.append((command, payload))
        if (command, payload) == self.reject:
            return bytes.fromhex('FEFEE0A4FAFD')
        sub = payload[0] if command in {0x21, 0x25, 0x26, 0x14, 0x16, 0x1c} else None
        data = payload[1:] if sub is not None else payload
        self.state[(command, sub)] = data
        if command == 0x1c:
            self.tx_history.append(data)
        return bytes.fromhex('FEFEE0A4FBFD')


class CarrierKenwood(TS480):
    def __init__(self):
        super().__init__()
        self.radio = RadioConnection(None, 'test', 38400, 'CAT', '023', 'TS-590SG')
        self.values.update({'MG': '057', 'VX': '1', 'DA': '1'})
        self.mode = '2'
        self.powers = {'2': '020', '3': '015', '5': '025'}
        self.mics = {'2': '057', '3': '033', '5': '025'}
        self.data_modes = {'2': '1', '3': '0', '5': '1'}
        self.tx = False

    def exchange(self, radio, command):
        if command in ('TX0;IF;', 'RX;IF;'):
            return self.exchange(radio, command[:-3]) + self.exchange(radio, 'IF;')
        if command in ('TX0;', 'RX;'):
            self.commands.append(command)
            self.tx = command == 'TX0;'
            return ''
        if command == 'FT;': return 'FT0;'
        if command == 'RM;':
            self.commands.append(command)
            return f'RM1{getattr(self, "swr_dots", 8):04d};RM20000;RM30000;'
        if command == 'IF;':
            result = super().exchange(radio, command)
            return result[:28] + ('1' if self.tx else '0') + result[29:]
        if command.startswith('MD') and command != 'MD;':
            self.powers[self.mode] = self.values['PC']
            self.mics[self.mode] = self.values['MG']
            self.data_modes[self.mode] = self.values['DA']
            result = super().exchange(radio, command)
            self.values['PC'] = self.powers[self.mode]
            self.values['MG'] = self.mics[self.mode]
            self.values['DA'] = self.data_modes[self.mode]
            return result
        return super().exchange(radio, command)


class SWRTests(unittest.TestCase):
    def test_yaesu_offset_prompt_preserves_amount_and_other_offset(self):
        for model, side in (('0761', 0), ('0800', 0), ('0840', 1)):
            with self.subTest(model=model, side=side):
                rig = CarrierCat(model, side)
                rig.state.update({f'CF{side}00': '11000', f'CF{side}01': '+0120'})

                def exchange(radio, command):
                    reply = rig.exchange(radio, command)
                    if command == ('OI;' if side else 'IF;'):
                        return reply.replace('+000000', '+0120' + rig.state[f'CF{side}00'][:2])
                    return reply

                keys = iter(('g', 'y', 'b'))
                with patch.object(yac, '_yaesu_vfo_side', side), \
                     patch.object(yac, '_cat_exchange', side_effect=exchange), \
                     redirect_stdout(io.StringIO()) as output:
                    swr.control(yac, ROOT, rig.radio, 'en', lambda: next(keys))
                self.assertIn('RIT On', output.getvalue())
                self.assertEqual(rig.state[f'CF{side}00'], '01000')
                self.assertEqual(rig.state[f'CF{side}01'], '+0120')
                self.assertFalse(rig.tx_seen)

    def test_kenwood_offset_prompt_preserves_amount_and_other_offset(self):
        for model in ('020', '023'):
            with self.subTest(model=model):
                rig = CarrierKenwood()
                rig.radio.model_id = model
                rig.offset, rig.rit, rig.xit = 120, '1', '1'
                keys = iter(('g', 'y', 'b'))
                with patch.object(yac, '_cat_exchange', side_effect=rig.exchange), \
                     redirect_stdout(io.StringIO()) as output:
                    swr.control(yac, ROOT, rig.radio, 'en', lambda: next(keys))
                self.assertIn('RIT On', output.getvalue())
                self.assertEqual((rig.offset, rig.rit, rig.xit), (120, '0', '1'))
                self.assertFalse(rig.tx)
                self.assertNotIn('TX0;', rig.commands)

    def test_ts2000_offset_prompt_uses_main_simplex_status(self):
        radio = RadioConnection(None, 'test', 9600, 'CAT', '019', 'TS-2000')
        replies = {'DC;': 'DC00;', 'SA;': 'SA0000000;', 'FR;': 'FR0;', 'FT;': 'FT0;',
                   'MD;': 'MD2;', 'FA;': 'FA00014195000;', 'PC;': 'PC035;'}
        rit = '1'
        writes = []

        def exchange(_radio, command):
            nonlocal rit
            if command == 'IF;':
                return f'IF000141950000010+00120{rit}1000020000000;'
            if command in replies:
                return replies[command]
            writes.append(command)
            if command == 'RT0;':
                rit = '0'
            return ''

        keys = iter(('g', 'y', 'b'))
        with patch.object(yac, '_cat_exchange', side_effect=exchange), \
             redirect_stdout(io.StringIO()) as output:
            swr.control(yac, ROOT, radio, 'en', lambda: next(keys))
        self.assertIn('RIT On', output.getvalue())
        self.assertEqual(writes, ['RT0;'])

    def test_icom_offset_prompt_changes_only_confirmed_offset_without_transmitting(self):
        for sub, name in ((1, 'RIT'), (2, 'XIT')):
            for answer in ('y', 'n', 'b'):
                with self.subTest(offset=name, answer=answer):
                    rig = CarrierCiv('IC-7300')
                    rig.state[(0x21, sub)] = b'\x01'
                    keys = iter(('g', answer, 'b'))
                    with patch.object(yac, '_civ_exchange', side_effect=rig.exchange), \
                         patch.object(yac, '_civ_send', side_effect=rig.send), \
                         redirect_stdout(io.StringIO()) as output:
                        swr.control(yac, ROOT, rig.radio, 'en', lambda: next(keys))
                    self.assertIn(f'{name} On', output.getvalue())
                    self.assertIn('Turn Off Y/N?', output.getvalue())
                    expected = [(0x21, bytes((sub, 0)))] if answer == 'y' else []
                    self.assertEqual(rig.sent, expected)

    def test_opening_announces_hf_limit_only_for_restricted_profiles(self):
        for protocol, model, limited in [('CAT', '019', True),
                                         ('CI-V', 'IC-705', False),
                                         ('CI-V', 'IC-9700', False)]:
            radio = RadioConnection(None, 'test', 9600, protocol, model, model)
            for language in ('en', 'de', 'es', 'pl'):
                with self.subTest(model=model, language=language), \
                     patch.object(swr.chat_int, 'show_response') as show, \
                     patch.object(yac, '_cat_exchange') as cat, \
                     patch.object(yac, '_civ_exchange') as civ:
                    swr.control(yac, ROOT, radio, language, lambda: 'b')
                    hint = swr.hints.get_hint(ROOT, language, 'm140')
                    self.assertTrue(hint)
                    self.assertEqual(any(call.args == (hint,) for call in show.call_args_list), limited)
                    cat.assert_not_called()
                    civ.assert_not_called()

    def test_ts2000_swr_calibration_and_restoration(self):
        radio = RadioConnection(None, 'test', 9600, 'CAT', '019', 'TS-2000')
        state = {'MD': '2', 'PC': '035', 'RM': '3', 'FA': '00014195000', 'VX': '1'}
        original = dict(state)
        transmitting = False
        rf_dots = 4
        control = 'DC00;'
        writes = []
        fragment = False
        reject_tx = False

        def exchange(_radio, command):
            nonlocal transmitting, fragment
            if command in ('TX;', 'RX;'):
                writes.append(command)
                if command == 'TX;' and reject_tx:
                    return '?;'
                transmitting = command == 'TX;'
                if transmitting:
                    self.assertEqual(state, {**original, 'MD': '3', 'PC': '005', 'RM': '1', 'VX': '0'})
                else:
                    fragment = True
                return ''
            if command == 'IF;':
                if fragment:
                    fragment = False
                    return '?;IF00014195'
                return f'IF{state["FA"]}0010+0000000000{int(transmitting)}{state["MD"]}0000000;'
            if command == 'RM;':
                return f'RM{state["RM"]}0006;'
            if command == 'SM0;':
                return f'SM0{rf_dots:04d};'
            replies = {'DC;': control, 'SA;': 'SA0000000;', 'FR;': 'FR0;', 'FT;': 'FT0;'}
            if command in replies:
                return replies[command]
            register, value = command[:2], command[2:-1]
            if value:
                self.assertFalse(transmitting)
                writes.append(command)
                state[register] = value
            return register + state[register] + ';'

        clock = Clock()
        with patch.object(yac, '_cat_exchange', side_effect=exchange), redirect_stdout(io.StringIO()):
            def measure():
                return swr.measure(yac, ROOT, radio, 'en', clock=clock.time, sleep=clock.sleep)

            self.assertEqual(measure(), 'SWR about 1.8')
            self.assertEqual(state, original)
            self.assertFalse(transmitting)
            self.assertLess(writes.index('RX;'), writes.index('PC035;'))
            self.assertLess(writes.index('VX0;'), writes.index('TX;'))
            self.assertLess(writes.index('MD2;'), writes.index('VX1;'))
            rf_dots = 0
            with self.assertLogs('yac', level='ERROR'):
                self.assertEqual(measure(), 'SWR unavailable')
            self.assertEqual(state, original)
            self.assertFalse(transmitting)
            reject_tx = True
            with self.assertLogs('yac', level='ERROR'):
                self.assertEqual(measure(), 'Radio refused TX.')
            self.assertEqual(state, original)
            self.assertIsNone(radio._swr_pending)
            control = 'DC10;'
            writes.clear()
            self.assertEqual(measure(), 'Check VFO, split and offsets.')
            self.assertEqual(writes, [])

    def test_near_unity_uses_label_and_good_match_hint(self):
        for model, raw in [('0840', '000'), ('0840', '001'), ('0840', '012'), ('0761', '000')]:
            rig = CarrierCat(model)
            rig.raw = raw
            self.assertEqual(self.measure_cat(rig), 'Near 1 to 1. Good match')
        for raw, expected in [('020', 'SWR about 1.1. Good match'),
                              ('065', 'SWR about 1.5. Good match'),
                              ('070', 'SWR about 1.6')]:
            rig = CarrierCat('0840')
            rig.raw = raw
            self.assertEqual(self.measure_cat(rig), expected)
        for language in ('en', 'de', 'es', 'pl'):
            text = yac._read_label(ROOT, language, 'l397', '')
            self.assertTrue(text)
            self.assertLessEqual(len(text), 15)
            self.assertTrue(swr.hints.get_hint(ROOT, language, 'm003'))

    def test_high_swr_hint_matches_announced_threshold_and_restores(self):
        for raw, high in [('104', False), ('107', True), ('108', True), ('126', True), ('255', True)]:
            rig = CarrierCat()
            rig.raw = raw
            before = dict(rig.state)
            result = self.measure_cat(rig)
            self.assertEqual('High SWR' in result, high, result)
            self.assertEqual(rig.state, before)
            self.assertEqual(rig.state['TX'], '0')
        for language in ('en', 'de', 'es', 'pl'):
            hint = swr.hints.get_hint(ROOT, language, 'm002')
            self.assertTrue(hint)
            self.assertLessEqual(len(hint), 50)

    def test_ftx_usb_retained_ars_measures_and_restores_without_shift_writes(self):
        for hz in ('028020000', '014213000'):
            rig = CarrierCat('0840')
            rig.state.update({'FA': hz, 'OS0': '3', 'PC': '2005'})
            before = dict(rig.state)
            self.assertEqual(self.measure_cat(rig), 'SWR about 1.5. Good match')
            self.assertTrue(rig.tx_seen)
            self.assertIn('RM6;', rig.commands)
            self.assertEqual(rig.state, before)
            self.assertFalse(any(c.startswith('OS') for c in rig.commands))

    def test_ftx_fm_shift_blocks_swr_before_transmission(self):
        for shift in ('1', '2', '3'):
            rig = CarrierCat('0840')
            rig.state.update({'MD0': '4', 'OS0': shift})
            before = dict(rig.state)
            self.assertEqual(self.measure_cat(rig), 'Check VFO, split and offsets.')
            self.assertFalse(rig.tx_seen)
            self.assertEqual(rig.state, before)

    def setUp(self):
        config = patch.object(yac, '_read_settings', return_value={'region': '1'})
        config.start(); self.addCleanup(config.stop)
        side = patch.object(yac, '_yaesu_vfo_side', 0)
        side.start(); self.addCleanup(side.stop)

    def measure_cat(self, rig, **options):
        clock = Clock()
        with patch.object(yac, '_cat_exchange', side_effect=rig.exchange), redirect_stdout(io.StringIO()):
            result = swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep, **options)
        return result

    def test_each_yaesu_restores_usb_lsb_power_mic_vox_and_source(self):
        for model in ('0761', '0800', '0840'):
            for mode in ('1', '2'):
                rig = CarrierCat(model)
                rig.state['MD0'] = mode
                before = dict(rig.state)
                self.assertEqual(self.measure_cat(rig), 'SWR about 1.5. Good match')
                self.assertEqual(rig.state, before)
                self.assertIsNone(rig.radio._swr_pending)
                commands = rig.commands
                start, stop = commands.index('TX1;'), commands.index('TX0;')
                self.assertLess(commands.index('MD03;'), start)
                self.assertLess(start, stop)
                self.assertGreater(commands.index('MD0' + mode + ';'), stop)
                self.assertFalse(any(c.startswith(('MG', 'VX', 'EX010213', 'EX010214')) for c in commands))
                if model != '0840':
                    self.assertLess(commands.index('PC005;'), start)
                self.assertFalse(any(c.startswith('AC') for c in commands))

    def test_cw_models_sample_and_release_after_two_and_a_half_seconds(self):
        for rig in (CarrierCat(), CarrierCat('0800'), CarrierCat('0840'), CarrierKenwood()):
            with self.subTest(model=rig.radio.model_id):
                yaesu = isinstance(rig, CarrierCat)
                before = dict(rig.state if yaesu else rig.values)
                clock = Clock()
                edges = []
                def exchange(radio, command):
                    if command.startswith(('TX1;', 'TX0;', 'RX;')):
                        edges.append((command, clock.time()))
                    answer = rig.exchange(radio, command)
                    clock.sleep(0.05 if answer else 0.85)
                    return answer
                with patch.object(yac, '_cat_exchange', side_effect=exchange), redirect_stdout(io.StringIO()):
                    result = swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep)
                self.assertEqual(result, 'SWR about 1.5. Good match' if yaesu else 'SWR about 2.0')
                expected = ['TX1;TX;', 'TX0;TX;'] if yaesu else ['TX0;IF;', 'RX;IF;']
                self.assertEqual([edge[0] for edge in edges], expected)
                self.assertAlmostEqual(edges[1][1] - edges[0][1], 2.5)
                self.assertGreaterEqual(rig.commands.count('RM6;' if yaesu else 'RM;'), 2)
                self.assertEqual(rig.state if yaesu else rig.values, before)

    def test_ftx_sub_preserves_main_and_selects_low_power_head(self):
        rig = CarrierCat('0840', side=1)
        rig.state['PC'] = '1006'
        before = dict(rig.state)
        with patch.object(yac, '_yaesu_vfo_side', 1):
            self.assertEqual(self.measure_cat(rig), 'SWR about 1.5. Good match')
        self.assertEqual(rig.state, before)
        self.assertIn('PC1001;', rig.commands)
        self.assertNotIn('MD05;', rig.commands)

    def test_receive_transition_waits_before_restoring_and_reports_swr(self):
        rig = CarrierCat()
        before = dict(rig.state)
        clock = Clock()
        stopped = None
        checks = []

        def exchange(radio, command):
            nonlocal stopped
            answer = rig.exchange(radio, command)
            if command == 'TX0;TX;':
                stopped = clock.time()
                return 'TX2;'
            if command == 'TX;' and stopped is not None:
                checks.append(clock.time() - stopped)
                return 'TX2;' if clock.time() - stopped < 0.4 else answer
            if stopped is not None and command.startswith(('PC0', 'MD0')) and command not in ('PC;', 'MD0;'):
                self.assertGreaterEqual(clock.time() - stopped, 0.4)
            return answer

        with patch.object(yac, '_cat_exchange', side_effect=exchange), \
             patch.object(swr_radio.time, 'sleep', side_effect=clock.sleep), redirect_stdout(io.StringIO()):
            result = swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep)
        self.assertEqual(result, 'SWR about 1.5. Good match')
        self.assertAlmostEqual(checks[0], 0.15)
        self.assertEqual(rig.commands.count('TX0;'), 1)
        self.assertEqual(rig.state, before)
        self.assertIsNone(rig.radio._swr_pending)

    def test_icom_models_use_rtty_and_restore_full_mode_data_filter(self):
        for model, watts in [('IC-7300', 35), ('IC-7300MK2', 35), ('IC-7600', 35),
                              ('IC-705', 6), ('IC-9700', 30)]:
            rig = CarrierCiv(model)
            before = dict(rig.state)
            clock = Clock()
            with patch.object(yac, '_civ_exchange', side_effect=rig.exchange), \
                 patch.object(yac, '_civ_send', side_effect=rig.send), redirect_stdout(io.StringIO()):
                self.assertEqual(swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep),
                                 'SWR about 1.5. Good match')
            self.assertEqual(rig.state, before)
            self.assertEqual(rig.tx_history, [b'\x01', b'\x00'])
            self.assertIn((0x26, b'\x00\x04\x00\x02'), rig.sent)
            scale = 10 if model == 'IC-705' else 100
            power = bytes.fromhex(f'{round(watts * 255 / scale):04d}')
            self.assertIn((0x14, b'\x0a' + power), rig.sent)
            self.assertNotIn((0x1c, b'\x01\x02'), rig.sent)

    def ic7110(self):
        rig = CarrierCiv('IC-7110')
        rig.state[(0x25, 0)] = yac._civ_frequency_bytes(7100000)
        rig.state[(0x14, 0x0a)] = bytes.fromhex('0013')
        rig.state[(0x15, 0x11)] = bytes.fromhex('0017')
        return rig

    def run_7110(self, rig, timer, **options):
        before = dict(rig.state)
        with patch.object(yac, '_civ_exchange', side_effect=rig.exchange) as queries, \
             patch.object(yac, '_civ_send', side_effect=rig.send), \
             patch.object(yac, '_icom_active_vfo', return_value=0), \
             patch.object(swr.chat_int, 'show_response') as show:
            result = swr.measure(yac, ROOT, rig.radio, 'en', clock=timer.time, sleep=timer.sleep, **options)
        self.assertEqual(rig.state, before)
        power_writes = [data for cmd, data in rig.sent if cmd == 0x14]
        self.assertIn(power_writes, ([], [bytes([10]) + before[(0x14, 0x0a)]]))
        self.assertFalse(any(c.args[1:] == (0x1c, 1) for c in queries.call_args_list))
        self.assertIsNone(getattr(rig.radio, '_swr_pending', None))
        return result, show

    def test_7110_sixty_metre_spot_and_manual_tune(self):
        for hz in (5_363_000, 5_367_500, 5_403_500):
            for tune in (False, True):
                with self.subTest(hz=hz, tune=tune):
                    rig = self.ic7110()
                    rig.state[(0x25, 0)] = yac._civ_frequency_bytes(hz)
                    timer = Clock()
                    result, show = self.run_7110(rig, timer, tune=tune, read_key=lambda poll: 'x')
                    self.assertEqual(rig.tx_history, [bytes([1]), bytes([0])])
                    self.assertTrue(result.startswith('SWR'), result)
                    self.assertIn('100 W', str(show.call_args_list))
                    self.assertLessEqual(timer.now, 2.5)
                    self.assertFalse(region_plan.contains(ROOT, 1, hz))

    def test_7110_blocks_outside_plan_without_sending_tx(self):
        for tune, purpose in [(True, 'tune'), (False, 'SWR')]:
            for hz in (5_250_000, 5_449_000, 6_000_000):
                with self.subTest(tune=tune, hz=hz):
                    rig = self.ic7110()
                    rig.state[(0x25, 0)] = yac._civ_frequency_bytes(hz)
                    result, _ = self.run_7110(rig, Clock(), tune=tune, read_key=lambda poll: 'x')
                    self.assertEqual(result, f'YAC blocks {purpose} here: band limit.')
                    self.assertEqual(rig.tx_history, [])

    def test_7110_sixty_metre_deadline_and_power_are_preserved(self):
        rig = self.ic7110()
        rig.state[(0x25, 0)] = yac._civ_frequency_bytes(5_363_000)
        timer = Clock()

        def wait_for_cutoff(poll):
            while timer.now < 31:
                timer.sleep(.1)
                poll()
            self.fail('Carrier outlasted timeout')

        result, _ = self.run_7110(rig, timer, tune=True, read_key=wait_for_cutoff)
        self.assertAlmostEqual(timer.now, 30, delta=.11)
        self.assertEqual(rig.tx_history, [bytes([1]), bytes([0])])
        self.assertTrue(result.startswith('SWR'), result)

    def test_7110_distinguishes_nak_from_no_ack_and_requests_receive(self):
        for refused, expected in [(False, 'TX unconfirmed.'), (True, 'Radio refused TX.')]:
            rig = self.ic7110()
            send = rig.send

            def reply(radio, command, payload):
                result = send(radio, command, payload)
                if command == 0x1c and payload == bytes([0, 1]):
                    return bytes((254, 254, 224, radio.civ_address, 250, 253)) if refused else b''
                return result
            with patch.object(rig, 'send', side_effect=reply), self.assertLogs('yac', level='ERROR'):
                result, _ = self.run_7110(rig, Clock())
            self.assertEqual(result, expected)
            self.assertEqual(rig.tx_history, [bytes([1]), bytes([0])])

    def test_7110_spot_retains_selected_power_without_tuner_status(self):
        rig = self.ic7110()
        timer = Clock()
        result, _ = self.run_7110(rig, timer)
        self.assertTrue(result.startswith('SWR about 1.5'), result)
        self.assertIn('provisional', result)
        self.assertEqual(rig.tx_history, [b'\x01', b'\x00'])
        self.assertIn((0x26, bytes.fromhex('00 04 00 02')), rig.sent)
        self.assertIn((0x26, bytes.fromhex('00 01 01 03')), rig.sent)
        self.assertLessEqual(timer.now, 2.5)

    def test_7110_tuning_uses_final_match_and_returns_to_receive(self):
        rig = self.ic7110()
        timer = Clock()
        def keys(poll):
            while True:
                timer.sleep(.1)
                if timer.now < 26:
                    rig.state[(0x15, 0x12)] = bytes.fromhex('0120')
                else:
                    rig.state[(0x15, 0x12)] = bytes.fromhex('0048')
                poll()
        result, show = self.run_7110(rig, timer, tune=True, read_key=keys)
        self.assertTrue(result.startswith('SWR about 1.5'), result)
        self.assertAlmostEqual(timer.now, 30, delta=.11)
        self.assertEqual(rig.tx_history, [b'\x01', b'\x00'])
        self.assertEqual(show.call_args_list[-1].args, ('Receive',))

    def test_7110_tuning_x_and_back_unkey_without_waiting(self):
        for key in ('x', 'b'):
            rig = self.ic7110()
            timer = Clock()
            self.run_7110(rig, timer, tune=True, read_key=lambda poll: key)
            self.assertEqual(timer.now, 0)
            self.assertEqual(rig.tx_history, [b'\x01', b'\x00'])

    def test_7110_rejects_tune_outside_hf_or_with_changed_power(self):
        for hz, power in [(50150000, 13), (7100000, 51)]:
            rig = self.ic7110()
            rig.state[(0x25, 0)] = yac._civ_frequency_bytes(hz)
            self.run_7110(rig, Clock(), tune=True, read_key=lambda poll: 'x', expected_power=power)
            self.assertFalse(rig.sent)

    def test_7110_menu_selects_tune_only_after_explicit_request(self):
        rig = self.ic7110()
        with patch.object(yac, '_civ_exchange', side_effect=rig.exchange), \
             patch.object(yac, '_civ_send', side_effect=rig.send), \
             patch.object(swr, 'measure', return_value='ok') as measure, \
             patch.object(swr.chat_int, 'show_response') as show:
            swr.control(yac, ROOT, rig.radio, 'en', iter('b').__next__)
            measure.assert_not_called()
            self.assertIn(call('Power 5 W'), show.call_args_list)
            show.reset_mock()
            swr.control(yac, ROOT, rig.radio, 'en', iter('tgb').__next__)
            self.assertEqual([item.kwargs['tune'] for item in measure.call_args_list], [True, False])
            self.assertEqual([item.kwargs['expected_power'] for item in measure.call_args_list], [13, 13])
            self.assertEqual(show.call_args_list.count(call('G SWR T Tune B')), 3)
        self.assertFalse(rig.sent)

    def test_7110_unstable_and_interrupted_tuning(self):
        for action in ('unstable', 'lost', 'timeout', 'power'):
            rig = self.ic7110()
            timer = Clock()
            def keys(poll):
                for v in ('0048', '0120', '0048'):
                    timer.sleep(.6)
                    rig.state[(0x15, 0x12)] = bytes.fromhex(v)
                    if action == 'timeout':
                        raise TimeoutError('CAT timeout')
                    if action == 'lost':
                        raise KeyboardInterrupt
                    if action == 'power':
                        rig.state[(0x14, 0x0a)] = bytes.fromhex('0020')
                    poll()
                return 'x'
            with patch.object(swr.LOG, 'exception'):
                result, _ = self.run_7110(rig, timer, tune=True, read_key=keys)
            self.assertEqual(rig.tx_history, [b'\x01', b'\x00'])
            self.assertEqual(result, {'unstable':'SWR unstable','lost':'Aborted',
                                      'timeout':'SWR unavailable','power':'Test stopped. Radio settings changed.'}[action])

    def test_705_battery_does_not_silently_substitute_lower_power(self):
        rig = CarrierCiv('IC-705')
        rig.state[(0x1a, 0x0b)] = b'\x01'
        before = dict(rig.state)
        clock = Clock()
        with patch.object(yac, '_civ_exchange', side_effect=rig.exchange), \
             patch.object(yac, '_civ_send', side_effect=rig.send), redirect_stdout(io.StringIO()), \
             self.assertLogs('yac', level='ERROR'):
            self.assertEqual(swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep),
                             'SWR unavailable')
        self.assertEqual(rig.state, before)
        self.assertEqual(rig.tx_history, [])

    def test_receive_only_frequencies_and_edges_never_write(self):
        for hz in (121500000, 156800000, 2182000, 7200000, 54000000):
            rig = CarrierCat()
            rig.state['FA'] = f'{hz:09d}'
            before = dict(rig.state)
            self.assertEqual(self.measure_cat(rig), 'YAC blocks SWR here: band limit.')
            self.assertEqual(rig.state, before)
            self.assertNotIn('TX1;', rig.commands)
            self.assertFalse(any(c.startswith('MD') and len(c) > 4 for c in rig.commands))

    def test_590_preserves_both_mode_power_and_mic_slots(self):
        rig = CarrierKenwood()
        before = dict(rig.values)
        self.assertEqual(self.measure_cat(rig), 'SWR about 2.0')
        self.assertEqual(rig.values, before)
        self.assertEqual(rig.powers['3'], '015')
        self.assertEqual(rig.powers['5'], '025')
        self.assertEqual(rig.mics['5'], '025')
        self.assertEqual(rig.mics['3'], '033')
        self.assertIn('MD3;', rig.commands)
        self.assertNotIn('MD5;', rig.commands)
        self.assertFalse(any(c.startswith(('MG', 'VX')) for c in rig.commands))
        self.assertEqual(rig.data_modes['5'], '1')
        self.assertEqual(rig.values['DA'], '1')
        self.assertFalse(rig.tx)
        self.assertLess(rig.commands.index('RX;'), rig.commands.index('MD2;'))

    def test_ts480_reports_dots_and_restores_receive_settings(self):
        for dots, expected in ((0, '0 SWR dots'), (10, '10 SWR dots'), (11, 'SWR unavailable')):
            with self.subTest(dots=dots):
                rig = CarrierKenwood()
                rig.radio = RadioConnection(None, 'test', 38400, 'CAT', '020', 'ID020')
                rig.swr_dots = dots
                before = dict(rig.values)
                self.assertEqual(self.measure_cat(rig), expected)
                self.assertEqual(rig.values, before)
                self.assertIn('TX0;', rig.commands)
                self.assertFalse(rig.tx)

    def test_qmx_and_unverified_480_do_not_issue_transmit_or_setters(self):
        from tests.test_ts480 import TS480Tests
        for variant, qmx in (('9', None), ('1', '1_03_000')):
            rig = TS480(variant)
            rig.radio = TS480Tests().radio()
            rig.radio.qmx_firmware = qmx
            self.assertEqual(self.measure_cat(rig), 'Not Supported')
            self.assertEqual(rig.commands, [] if qmx else ['TY;'])

    def test_missing_rf_or_swr_does_not_announce_one_to_one(self):
        for failure in ('rf', 'swr'):
            rig = CarrierCat()
            if failure == 'rf': rig.rf = '000'
            else: rig.lose_swr = True
            before = dict(rig.state)
            with self.assertLogs('yac', level='ERROR'):
                self.assertEqual(self.measure_cat(rig), 'SWR unavailable')
            self.assertEqual(rig.state, before)

    def test_ic7300_consistent_swr_at_29_w_is_provisional(self):
        rig = CarrierCiv()
        rig.state[(0x15, 0x11)] = b'\x01\x03'  # About 29 W.
        before = dict(rig.state)
        clock = Clock()
        with patch.object(yac, '_civ_exchange', side_effect=rig.exchange), \
             patch.object(yac, '_civ_send', side_effect=rig.send), redirect_stdout(io.StringIO()):
            self.assertEqual(swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep),
                             'SWR about 1.5. RF about 29.0 W, below target. SWR provisional.')
        self.assertEqual(rig.state, before)

    def test_language_resources_have_short_labels_and_complete_help(self):
        for language, ending in [('en', 'End of help'), ('de', 'Ende der Hilfe'),
                                  ('es', 'Fin de la ayuda'), ('pl', 'Koniec pomocy')]:
            for token in range(370, 378):
                text = yac._read_label(ROOT, language, f'l{token}', '')
                self.assertTrue(text)
                self.assertLessEqual(len(text.replace('{value}', '').strip()), 15)
            help_text = (ROOT/'lang'/language/'help/h035').read_text(encoding='utf-8')
            self.assertTrue(help_text.rstrip().endswith('***\n' + ending + '\n***'))

    def test_interrupt_restores_and_stops_before_speaking(self):
        rig = CarrierCat()
        rig.interrupt = True
        before = dict(rig.state)
        self.assertEqual(self.measure_cat(rig), 'Aborted')
        self.assertEqual(rig.state, before)
        self.assertIn('TX0;', rig.commands)

    def test_rx_failure_does_not_restore_high_power_and_remains_retryable(self):
        rig = CarrierCat()
        rig.stop_fail = True
        before = dict(rig.state)
        with self.assertLogs('yac', level='ERROR'):
            self.assertEqual(self.measure_cat(rig), 'RX unconfirmed')
        self.assertEqual(rig.state['PC'], '005')
        self.assertIsNotNone(rig.radio._swr_pending)
        rig.stop_fail = False
        with patch.object(yac, '_cat_exchange', side_effect=rig.exchange):
            self.assertIsNone(swr.recover(rig.radio))
        self.assertEqual(rig.state, before)

    def test_failed_mode_restoration_remains_pending_and_can_be_retried(self):
        rig = CarrierCat()
        rig.restore_fail = True
        before = dict(rig.state)
        with self.assertLogs('yac', level='ERROR'):
            self.assertEqual(self.measure_cat(rig), 'Restore failed')
        self.assertEqual(rig.state['TX'], '0')
        self.assertIsNotNone(rig.radio._swr_pending)
        rig.restore_fail = False
        with patch.object(yac, '_cat_exchange', side_effect=rig.exchange):
            self.assertIsNone(swr.recover(rig.radio))
        self.assertEqual(rig.state, before)

    def test_failed_tx_readback_still_requests_rx(self):
        rig = CarrierCat()
        rig.apply_but_reject_start = True
        with self.assertLogs('yac', level='ERROR'):
            self.assertEqual(self.measure_cat(rig), 'RX unconfirmed')
        self.assertEqual(rig.commands.count('TX0;'), 2)
        self.assertEqual(rig.state['TX'], '0')
        # No confirmed RX means no restoration to a higher configured power.
        self.assertEqual(rig.state['PC'], '005')

    def test_rejected_preparation_never_keys_and_restores_previous_changes(self):
        rig = CarrierCat()
        rig.reject = 'PC005;'
        before = dict(rig.state)
        with self.assertLogs('yac', level='ERROR'):
            self.assertEqual(self.measure_cat(rig), 'SWR unavailable')
        self.assertEqual(rig.state, before)
        self.assertNotIn('TX1;', rig.commands)

    def test_deadline_does_not_extend_rf_to_chase_more_samples(self):
        rig = CarrierCat()
        before = dict(rig.state)
        clock = Clock()
        sample = swr_radio.Radio.sample
        def slow_sample(backend):
            value = sample(backend)
            clock.now += 2.5
            return value
        with patch.object(yac, '_cat_exchange', side_effect=rig.exchange), \
             patch.object(swr_radio.Radio, 'sample', slow_sample), redirect_stdout(io.StringIO()):
            self.assertEqual(swr.measure(yac, ROOT, rig.radio, 'en', clock=clock.time, sleep=clock.sleep),
                             'SWR unavailable')
        self.assertEqual(rig.commands.count('RM6;'), 1)
        self.assertEqual(rig.state, before)

    def test_keyboard_routes_g_help_and_b_back_without_transmitting(self):
        from modules import lang_sel
        from modules.dummy_radio import create_dummy_radio
        radio = create_dummy_radio()
        keys = iter(['g', 'h', 'q', '\r', 'b', 'q', 'y'])
        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'call': 'Test', 'lang': 'en'}), \
             patch.object(lang_sel, 'read_key', side_effect=lambda: next(keys)), \
             patch.object(swr, 'measure') as measure, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(yac.main([]), 0)
        self.assertIn('Get SWR', out.getvalue())
        self.assertIn('Ensure an antenna is connected!', out.getvalue())
        self.assertIn('Check you may transmit on this frequency.\nG or B', out.getvalue())
        self.assertIn('Invalid\nInvalid\nTop Level', out.getvalue())
        measure.assert_not_called()

    def test_measurement_stays_in_get_swr_until_back(self):
        from modules import lang_sel
        from modules.dummy_radio import create_dummy_radio
        radio = create_dummy_radio()
        keys = iter(['g', 'g', 'b', 's', 'b', 'q', 'y'])
        with patch.object(yac, 'connect_radio', return_value=radio), \
             patch.object(yac, '_read_settings', return_value={'call': 'Test', 'lang': 'en'}), \
             patch.object(lang_sel, 'read_key', side_effect=lambda: next(keys)), \
             patch.object(swr, 'measure', return_value='SWR about 1.1') as measure, \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(yac.main([]), 0)
        measure.assert_called_once()
        self.assertIn('SWR about 1.1\nG or B', out.getvalue())
        self.assertIn('Top Level', out.getvalue())
        self.assertIn('Settings', out.getvalue())

    def test_entry_help_and_back_do_not_transmit(self):
        rig = CarrierCat()
        keys = iter(['h', 'b'])
        with patch.object(yac, '_cat_exchange', side_effect=rig.exchange), redirect_stdout(io.StringIO()) as out:
            swr.control(yac, ROOT, rig.radio, 'en', lambda: next(keys))
        self.assertEqual(rig.commands, [])
        self.assertIn('Ensure an antenna is connected!', out.getvalue())
        self.assertTrue(out.getvalue().endswith('Top Level'))

    def test_conversion_endpoints_and_manufacturer_590_bins(self):
        import json
        curve = json.loads((ROOT/'rad_cmds/yaesu/CAT/models/0761/swr.json').read_text())
        self.assertEqual(swr_radio.calibration(curve, 52), (1.5, False))
        self.assertEqual(swr_radio.calibration(curve, 255), (25, True))
        bins = json.loads((ROOT/'rad_cmds/kenwood/CAT/models/023/swr.json').read_text())
        for raw, value, over in [(1,1,False), (2,1.5,False), (7,2,False), (12,3,False),
                                  (17,5,False), (24,5,False), (25,5,True)]:
            self.assertEqual(swr_radio.calibration(bins, raw), (value, over))
