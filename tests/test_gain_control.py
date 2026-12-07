from pathlib import Path
from unittest.mock import patch
import unittest
import yac
from modules import gain_control as gain, lang_sel
from modules.dummy_radio import create_dummy_radio
from modules.find_rad import RadioConnection
from tests.test_verify_settings import SettingsSerial
ROOT=Path(__file__).resolve().parents[1]

class GainTests(unittest.TestCase):
    def test_live_demo_limits_and_mode(self):
        r=create_dummy_radio()
        self.assertEqual(gain.adjust(yac,ROOT,r,'en','a'),'AF Gain 50%')
        self.assertEqual(r.serial.gains['AG0'],128)
        self.assertEqual(gain.adjust(yac,ROOT,r,'en','a',1),'AF Gain 53%')
        r.serial.gains['AG0']=1
        self.assertEqual(gain.adjust(yac,ROOT,r,'en','a',-1),'AF Gain 0%')
        self.assertEqual(gain.adjust(yac,ROOT,r,'en','r',1),'RF Gain 100%')
        r.serial.mode='4'
        self.assertEqual(gain.adjust(yac,ROOT,r,'en','r',1),'Squelch 3%')
        self.assertEqual(r.serial.gains['RG0'],255)

    def test_every_icom_bcd_ack_and_bad_data(self):
        for model,address in [('IC-705',0xA4),('IC-7300',0x94),('IC-7300MK2',0xB6),('IC-7600',0x7A),('IC-9700',0xA2)]:
            with self.subTest(model=model):
                serial=SettingsSerial(address)
                serial.settings.update({b'\x14\x01':b'\x01\x28',b'\x14\x02':b'\x02\x55',b'\x14\x03':b'\x00\x00'})
                r=RadioConnection(serial,'test',115200,'CI-V',model,model,civ_address=address)
                self.assertEqual(gain.adjust(yac,ROOT,r,'en','a',1),'AF Gain 53%')
                self.assertEqual(serial.settings[b'\x14\x01'],b'\x01\x36')
                with patch.object(yac,'_current_mode_code',return_value=5):
                    self.assertEqual(gain.adjust(yac,ROOT,r,'en','r',1),'Squelch 3%')
                serial.reject_setting=True
                self.assertEqual(gain.adjust(yac,ROOT,r,'en','a',1),'Radio Error')
                serial.settings[b'\x14\x01']=b'\x0a\x00'
                self.assertEqual(gain.adjust(yac,ROOT,r,'en','a',1),'Gain unknown')

    def test_cat_models_wire_formats_and_selected_side(self):
        for model,prefix,maxsql in [('0761','0',100),('0800','0',100),('0840','1',255),('023','0',255)]:
            r=RadioConnection(None,'test',38400,'CAT',model,model)
            values={'AG':128,'RG':128,'SQ':0}
            commands=[]
            def exchange(radio,cmd):
                commands.append(cmd)
                control=cmd[:2]
                side='' if model=='023' and control=='RG' else prefix
                base=control+side
                self.assertTrue(cmd.startswith(base))
                payload=cmd[len(base):-1]
                if payload: values[control]=int(payload)
                return f'{base}{values[control]:03d};'
            with patch.object(yac,'_cat_exchange',side_effect=exchange),patch.object(yac,'_current_mode_code',return_value='4'),patch.object(yac,'_yaesu_vfo_side',1):
                self.assertEqual(gain.adjust(yac,ROOT,r,'en','a',1),'AF Gain 53%')
                self.assertEqual(gain.adjust(yac,ROOT,r,'en','r',1),'Squelch 3%')
                self.assertEqual(values['SQ'],3 if maxsql==100 else 8)
                with patch.object(yac,'_current_mode_code',return_value='2'):
                    self.assertEqual(gain.adjust(yac,ROOT,r,'en','r',-1),'RF Gain 47%')
                with patch.object(yac,'_current_mode_code',return_value=None):
                    before=len(commands)
                    self.assertEqual(gain.adjust(yac,ROOT,r,'en','r',1),'Gain unknown')
                    self.assertEqual(len(commands),before)

    def test_keyboard_exits_and_forwards(self):
        import io
        from contextlib import redirect_stdout
        for increase, decrease in (('.', ','), ('up', 'down')):
            with self.subTest(increase=increase, decrease=decrease):
                radio = create_dummy_radio()

                def key_sequence():
                    yield from ('a', 'q', increase, '\r', 'r', decrease, 'q', '\n', 'w')
                    self.assertEqual(radio.serial.gains['AG0'], 143)
                    self.assertEqual(radio.serial.gains['RG0'], 242)
                    radio.serial.mode = '4'
                    yield from ('r', increase)
                    self.assertGreater(radio.serial.gains['SQ0'], 0)
                    yield from (decrease, '\r', 'q', 'y')

                keys = key_sequence()
                with patch.object(yac, 'connect_radio', return_value=radio), \
                     patch.object(yac, '_read_settings', return_value={'call': 'test', 'lang': 'en'}), \
                     patch.object(lang_sel, 'read_key', side_effect=keys.__next__), \
                     redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(yac.main([]), 0)
                self.assertEqual(output.getvalue().splitlines().count('Top Level'), 3)
                self.assertNotIn('Done', output.getvalue().splitlines())
                self.assertEqual(radio.serial.gains['SQ0'], 0)

    def test_edit_step_applies_inside_rf_control_and_saves_separately(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        radio = create_dummy_radio()
        keys = iter(['s', ',', 's', ',', '\r'])
        output = StringIO()
        steps = iter([('Step 5? ', '10'), ('Step 10? ', '0')])

        def read_step():
            prompt, value = next(steps)
            self.assertTrue(output.getvalue().endswith(prompt))
            return value

        with patch.object(yac, '_read_settings', return_value={'af_gain_step': '20'}), \
             patch.object(yac, '_set_yac_value') as save, \
             patch('builtins.input', side_effect=read_step) as entry, redirect_stdout(output), \
             patch.object(gain.chat_int, 'show_response') as response:
            gain.control(yac, ROOT, radio, 'en', 'r', 'Test', keys.__next__,
                         SimpleNamespace(lost=False))
        save.assert_called_once_with(ROOT / 'yac.ini', 'rf_gain_step', '10')
        self.assertEqual(entry.call_count, 2)
        self.assertEqual([call.args[0] for call in response.call_args_list],
                         ['RF Gain 100%', 'Step 10', 'RF Gain 90%', 'Invalid', 'RF Gain 80%',
                          'Top Level'])

    def test_step_blank_enter_aborts_but_q_is_invalid(self):
        from types import SimpleNamespace

        for key, opening in (('a', 'AF Gain 50%'), ('r', 'RF Gain 100%')):
            with (
                self.subTest(key=key),
                patch.object(yac, '_read_settings', return_value={}),
                patch.object(yac, '_set_yac_value') as save,
                patch('builtins.input', side_effect=['', 'q']),
                patch('builtins.print'),
                patch.object(gain.chat_int, 'show_response') as say,
            ):
                keys = iter(['s', 's', '\r'])
                gain.control(yac, ROOT, create_dummy_radio(), 'en', key, 'Test', keys.__next__,
                             SimpleNamespace(lost=False))
                self.assertEqual([call.args[0] for call in say.call_args_list],
                                 [opening, 'Aborted', 'Invalid', 'Top Level'])
                save.assert_not_called()
