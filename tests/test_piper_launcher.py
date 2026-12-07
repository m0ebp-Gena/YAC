"""Piper-only Pi launch configuration without boot or service changes."""
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from modules.piper_speech import Config
from modules.pi_audio_output import playback_devices

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('piper_launcher', ROOT / 'pi/piper-launcher.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class PiperLauncherTests(unittest.TestCase):
    def test_uses_existing_voice_and_user_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertEqual(launcher.settings(home)['piper_length_scale'], '0.8')
            folder = home / '.config/yac'
            folder.mkdir(parents=True)
            (folder / 'piper.ini').write_text('[piper]\nmodel=/tested/voice.onnx\nlength_scale=1.1\n', encoding='utf-8')
            chosen = launcher.settings(home)
        self.assertEqual(chosen['piper_model'], '/tested/voice.onnx')
        self.assertEqual(chosen['piper_length_scale'], '1.1')

    def test_explicit_launch_keeps_preferences_and_excludes_old_image_helpers(self):
        class ReplacedProcess(Exception): pass
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / '.local/yac'
            root.mkdir(parents=True)
            command = root / 'run-yac'
            command.write_text('test', encoding='utf-8')
            with patch.object(launcher.sys, 'platform', 'linux'), \
                 patch.object(launcher.sys, 'path', launcher.sys.path.copy()), \
                 patch.object(launcher.Path, 'home', return_value=home), \
                 patch.object(launcher.os, 'access', return_value=True), \
                 patch.dict(launcher.os.environ, {'YAC_PI_IMAGE': '1', 'KEEP_THIS': 'yes'}), \
                 patch.object(Config, 'from_settings', return_value=object()), \
                 patch('modules.pi_audio_output.select', return_value='plughw:CARD=Speaker,DEV=0'), \
                 patch.object(launcher, 'wait_for_boot') as wait_boot, \
                 patch.object(launcher.os, 'chdir') as chdir, \
                 patch.object(launcher.os, 'execve', side_effect=ReplacedProcess) as execute:
                with self.assertRaises(ReplacedProcess):
                    launcher.main([])
            args = execute.call_args.args
            self.assertEqual(args[:2], (command, [str(command)]))
            self.assertEqual(args[2]['YAC_SPEECH_BACKEND'], 'piper')
            self.assertEqual(args[2]['YAC_PIPER_DEVICE'], 'plughw:CARD=Speaker,DEV=0')
            self.assertNotIn('YAC_PI_IMAGE', args[2])
            self.assertEqual(args[2]['KEEP_THIS'], 'yes')
            chdir.assert_called_once_with(root)
            wait_boot.assert_called_once()

    def test_automatic_audio_prefers_usb_and_excludes_hdmi(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for index, card in enumerate(('vc4hdmi0', 'Headphones', 'USBspeaker')):
                path = base / f'card{index}'
                path.mkdir()
                (path / 'id').write_text(card)
                (path / 'pcm0p').mkdir()
                if card == 'USBspeaker':
                    (path / 'usbid').touch()
            self.assertEqual(playback_devices(base), ['plughw:CARD=USBspeaker,DEV=0',
                                                       'plughw:CARD=Headphones,DEV=0'])

    def test_configuration_check_does_not_start_yac_or_speech(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / '.local/yac'
            root.mkdir(parents=True)
            (root / 'run-yac').write_text('test', encoding='utf-8')
            checked = SimpleNamespace(model=Path('/tested/voice.onnx'), length_scale=0.9, device='default')
            with patch.object(launcher.sys, 'platform', 'linux'), \
                 patch.object(launcher.sys, 'path', launcher.sys.path.copy()), \
                 patch.object(launcher.sys, 'stdout', io.StringIO()), \
                 patch.object(launcher.Path, 'home', return_value=home), \
                 patch.object(launcher.os, 'access', return_value=True), \
                 patch.object(Config, 'from_settings', return_value=checked), \
                 patch.object(launcher, 'wait_for_boot') as wait_boot, \
                 patch.object(launcher.os, 'execve') as execute:
                self.assertEqual(launcher.main(['--check']), 0)
            execute.assert_not_called()
            wait_boot.assert_not_called()

    def test_boot_wait_accepts_degraded_but_rejects_unfinished_boot(self):
        for state in ['running', 'degraded']:
            with patch.object(launcher.subprocess, 'run', return_value=SimpleNamespace(stdout=state)):
                launcher.wait_for_boot()
        with patch.object(launcher.subprocess, 'run', return_value=SimpleNamespace(stdout='starting')):
            with self.assertRaises(RuntimeError):
                launcher.wait_for_boot()

    def test_shutdown_confirmation(self):
        for inputs, expected in [(['Y'], True), (['?', 'n'], False), ([EOFError], False)]:
            with self.subTest(inputs=inputs), \
                 patch('builtins.input', side_effect=inputs), \
                 patch.object(launcher.sys, 'stdout', io.StringIO()):
                speech = Mock()
                self.assertIs(launcher.confirm_shutdown(speech), expected)
                self.assertEqual(speech.say.call_count, len(inputs))
                speech.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
