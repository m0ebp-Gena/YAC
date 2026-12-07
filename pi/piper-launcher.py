#!/usr/bin/env python3
"""Start YAC with speech and offer shutdown on the local Pi console."""
import argparse
import configparser
import json
import os
from pathlib import Path
import subprocess
import sys


def settings(home):
    config = configparser.ConfigParser(interpolation=None)
    config.read(home / '.config/yac/piper.ini', encoding='utf-8')
    section = config['piper'] if config.has_section('piper') else {}
    return {
        'speech_backend': section.get('backend', 'piper').casefold(),
        'piper_python': section.get('python', str(home / '.local/piper-venv/bin/python')),
        'piper_model': section.get('model', str(home / '.local/share/piper/en_GB-southern_english_female-low.onnx')),
        'piper_device': section.get('device', 'default'),
        'piper_length_scale': section.get('length_scale', '0.8'),
        'piper_volume': section.get('volume', '1'),
        'piper_speaker_id': section.get('speaker_id', ''),
    }


def wait_for_boot():
    """Let boot jobs, including the existing Morse ready cue, finish first."""
    result = subprocess.run(['systemctl', 'is-system-running', '--wait'],
                            capture_output=True, text=True, timeout=90)
    if result.stdout.strip() not in {'running', 'degraded'}:
        raise RuntimeError('Boot did not finish; returning to the console')


def on_local_console():
    return (not os.environ.get('SSH_CONNECTION') and sys.stdin.isatty()
            and sys.stdout.isatty() and os.ttyname(sys.stdin.fileno()) == '/dev/tty1')


def confirm_shutdown(speech):
    prompt = 'Shut down the Pi? Y/N'
    try:
        while True:
            if speech is not None:
                speech.say(prompt)
            answer = input(prompt + ' ').strip().casefold()
            if answer in {'y', 'n'}:
                return answer == 'y'
    except (EOFError, KeyboardInterrupt):
        print('\nReturning to the console.')
        return False
    finally:
        if speech is not None:
            speech.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Check configuration without speaking or starting YAC')
    args = parser.parse_args(argv)
    if sys.platform != 'linux':
        print('This launcher requires Linux.', file=sys.stderr)
        return 1
    home = Path.home()
    root = home / '.local/yac'
    command = root / 'run-yac'
    try:
        if not command.is_file() or not os.access(command, os.X_OK):
            raise ValueError('Installed YAC launcher is missing or not executable')
        sys.path.insert(0, str(root))
        from modules.piper_speech import Config, Speech
        from modules.espeak_speech import EspeakConfig, EspeakSpeech
        selected = settings(home)
        espeak = selected['speech_backend'] == 'espeak'
        if espeak:
            config = EspeakConfig.from_preferences(selected['piper_device'])
            config.command()
        else:
            config = Config.from_settings(selected)
        if args.check:
            checked = {'yac': str(command), 'backend': selected['speech_backend'],
                       'device': config.device, 'check_only': True}
            if not espeak:
                checked.update(model=str(config.model), length_scale=config.length_scale)
            print(json.dumps(checked, indent=2))
            return 0
        wait_for_boot()
        from modules.pi_audio_output import playback_devices, select
        local_console = on_local_console()
        preferred = selected['piper_device']
        if local_console and preferred not in playback_devices():
            from modules import ini_settings, pi_speech_output
            language = ini_settings.read_settings(root / 'yac.ini').get('lang', 'en') or 'en'
            device = pi_speech_output.choose(root, language)
            if device is not None:
                pi_speech_output.save(device, home)
        else:
            device = select(preferred)
        if device is None:
            print('No usable non-HDMI audio output. Starting YAC with terminal output.')
            selected['speech_backend'] = 'terminal'
        else:
            selected['piper_device'] = device
        environment = dict(os.environ)
        environment.pop('YAC_PI_IMAGE', None)
        # These values affect only this explicit invocation. Neither the normal
        # YAC settings nor any system service or audio default is changed.
        environment.update({'YAC_' + key.upper(): value for key, value in selected.items()})
        if device is not None:
            environment['YAC_GENERAL_VOLUME'] = '1'
        environment['YAC_PI_WIFI'] = '1'
        if not local_console:
            os.chdir(root)
            os.execve(command, [str(command)], environment)
        from modules import general_volume
        if device is not None:
            try:
                general_volume.restore(device, home)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print('Could not restore saved speaker volume: ' + str(error), file=sys.stderr)
        result = subprocess.run([str(command)], cwd=root, env=environment)
        if result.returncode:
            return result.returncode
        selected = settings(home)
        if selected['piper_device'] != preferred:
            device = selected['piper_device']
        if device is None:
            speech = None
        elif selected['speech_backend'] == 'espeak':
            speech = EspeakSpeech(EspeakConfig.from_preferences(device),
                                  root / 'logs/yac-espeak.log', 'en')
        else:
            selected['piper_device'] = device
            speech = Speech(Config.from_settings(selected), root / 'logs/yac-piper.log')
        if confirm_shutdown(speech):
            result = subprocess.run(['systemctl', '--no-ask-password', 'poweroff'])
            if result.returncode:
                print('Shutdown failed. Returning to the console.')
            return result.returncode
        return 0
    except KeyboardInterrupt:
        print('\nReturning to the console.')
        return 130
    except (OSError, ValueError, ImportError, RuntimeError, subprocess.SubprocessError, configparser.Error) as error:
        print('YAC speech launcher could not start: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
