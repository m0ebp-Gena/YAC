"""Run a single WSPR beacon with Nexus owning the CAT connection."""
import json
import math
import socket
import time

from modules import chat_int, ft_reply, hints, nexus_ft8, power_control
from modules import region_plan, split_control, swr_radio, verify_settings


def run(manager, read_key):
    app, root, radio, language = manager.yac, manager.root, manager.radio, manager.language
    current = manager.session
    watch = radio._yac_connection_watch

    def say(key, **values):
        chat_int.show_response(hints.get_hint(root, language, key, **values))

    try:
        model = ft_reply.MODELS.get(radio.model_id)
        if (nexus_ft8.wspr_engine(root) is None or not model or watch.lost or radio.is_dummy
                or not isinstance(current, nexus_ft8.NexusReceive) or current.mode != 'WSPR'):
            say('m055')
            return False
        settings = app._read_settings(root / 'yac.ini')
        spec = power_control.prepare(app, root, radio)
        raw = verify_settings.read(app, radio, spec) if spec else None
        if raw is None:
            chat_int.show_response(manager.label('l127'))
            return False
        watts = int(raw)
        if spec.get('encoding') == 'bcd':
            watts = watts * spec['watts_at_full_scale'] / 255
        if not 0 < watts <= 5:
            say('m101')
            return False
        power = min((value for value in range(1, 38) if value % 10 in (0, 3, 7)),
                    key=lambda value: abs(value - (30 + 10 * math.log10(watts))))
        output = settings.get('ft_audio_output')
        if not output or settings.get('ft_test_drive_device') != output:
            say('m056')
            return False
        drive = int(settings['ft_test_drive'])
        rigctld = 'rigctld.exe' if nexus_ft8.sys.platform == 'win32' else 'rigctld'
        if not 1 <= drive <= 100 or not (current.engine.parent / 'hamlib' / rigctld).is_file():
            raise ValueError('Missing drive or Hamlib')
        if radio.protocol == 'CI-V' and radio.civ_address != ft_reply.ICOM_ADDRESSES[radio.model_id]:
            raise ValueError('Non-default CI-V address')
        region = region_plan.selected(settings)
        hz = region_plan.transmit_frequency(app, root, radio)
        rig = swr_radio.Radio(app, root, radio)
        if (hz is None or not all(region_plan.contains(root, region, hz + delta) for delta in (0, 4000))
                or split_control.Radio(app, root, radio).prepare().on or rig.tx_state() is not False):
            raise ValueError('Transmit frequency or radio state unavailable')
        mode = rig.read('mode') if rig.family == 'icom' else app._current_mode_code(radio)
        if not (mode and mode[0] == 1 and mode[1] != 0 if rig.family == 'icom' else mode == 'C'):
            say('m044', mode='USB-D' if rig.family == 'icom' else 'DATA-U')
            return False
        with socket.socket() as candidate:
            candidate.bind(('127.0.0.1', 0))
            rig_port = candidate.getsockname()[1]
        args = ['--rig-model', str(model), '--rig-port', radio.port, '--rig-baud', str(radio.baudrate),
                '--rigctld-port', str(rig_port), '--ptt-method', 'cat', '--ptt-data-source',
                '--dont-set-mode', '--dial-freq', str(hz), '--clock-check', 'on']
        engine = nexus_ft8.NexusReceive(lambda _message, line: manager.wspr_results.append(line),
                                       current.engine, current.input_device, output, current.callsign,
                                       current.grid, 'WSPR', input_channel=current.input_channel, radio_args=args)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        ft_reply.LOG.exception('WSPR preparation failed')
        say('m111')
        return False

    back = released = transmitting = announced_power = False
    outcome = 'm111'
    target = None
    next_poll = 0
    try:
        manager.stop()
        watch.serial_handed_off = released = True
        radio.close()
        engine.start()
        if engine.command(f'SET_TX_LEVEL {drive / 100:.2f}').strip() != b'OK':
            raise RuntimeError('Nexus refused playback drive')
        deadline = time.monotonic() + 30

        def tick():
            nonlocal target, transmitting, next_poll, announced_power
            now = time.monotonic()
            if now < next_poll:
                return
            next_poll = now + 0.25
            station = json.loads(engine.command('SNAPSHOT'))['radio']
            if target is None:
                offset = station.get('clockOffsetMs')
                if (station.get('catOk') is True and station.get('txAllowed') is True
                        and round(station['dialMhz'] * 1_000_000) == hz and isinstance(offset, int)):
                    if abs(offset) > 1000:
                        raise ft_reply.Finished('m059')
                    target = math.floor((time.time() + 1) / 120) + 1
                    reply = engine.command(f'YAC_WSPR_ONCE {target} {power}').strip()
                    if reply != b'OK':
                        raise RuntimeError(f'Nexus refused WSPR beacon: {reply!r}')
                    say('m102', power=power)
                elif now >= deadline:
                    raise ft_reply.Finished('m111')
            elif station.get('transmitting') is True:
                if not transmitting:
                    say('m103')
                    transmitting = True
                if not announced_power:
                    announced_power = ft_reply.announce_tx_power(manager, station)
            elif transmitting:
                raise ft_reply.Finished('m104')
            elif time.time() >= target * 120 + 10:
                raise ft_reply.Finished('m111')
            engine.poll()

        while True:
            tick()
            key = read_key(tick).casefold()
            if key in ('x', 'q'):
                back = key == 'q'
                outcome = 'm068'
                break
            if key == 'h':
                say('m105')
    except ft_reply.Finished as result:
        outcome = result.message
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        ft_reply.LOG.exception('WSPR beacon failed')
    finally:
        if released:
            try:
                if engine.control_port is not None:
                    try:
                        engine.halt_tx()
                    finally:
                        engine.shutdown_radio()
            except (OSError, RuntimeError, ValueError):
                ft_reply.LOG.exception('WSPR engine shutdown failed')
            finally:
                try:
                    engine.close()
                except (OSError, RuntimeError):
                    ft_reply.LOG.exception('Closing the WSPR engine failed')
                finally:
                    watch.serial_handed_off = False
            try:
                if not watch.reconnect(radio) or rig.tx_state() is not False:
                    raise OSError('Radio receive not confirmed')
            except (OSError, RuntimeError, ValueError):
                watch.report_error()
                say('m042')
                outcome = 'm111'
            else:
                if not back:
                    manager.start('w', clear=False)
    say(outcome)
    return back
