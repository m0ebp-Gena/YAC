"""Run a single WSPR beacon with Nexus owning the CAT connection."""
import json
import math
import socket
import time

from modules import chat_int, ft_reply, hints, nexus_ft8, power_control
from modules import region_plan, split_control, swr_radio, verify_settings


def run(manager, read_key):
    from modules import audio_routing

    app, root, radio, language = manager.yac, manager.root, manager.radio, manager.language
    current = manager.session
    watch = radio._yac_connection_watch

    def say(key, **values):
        chat_int.show_response(hints.get_hint(root, language, key, **values))

    try:
        if not isinstance(current, nexus_ft8.NexusReceive) or current.mode != 'WSPR':
            say('m194')
            return False
        settings = app._read_settings(root / 'yac.ini')
        model = ft_reply.transmit_model(radio, settings)
        if nexus_ft8.wspr_engine(root) is None or not model or watch.lost or radio.is_dummy:
            ft_reply.LOG.debug('WSPR transmit unavailable: model=%s connection_lost=%s demo=%s',
                               radio.model_id, watch.lost, radio.is_dummy)
            say('m111')
            return False
        spec = power_control.prepare(app, root, radio)
        raw = verify_settings.read(app, radio, spec) if spec else None
        if raw is None:
            chat_int.show_response(manager.label('l127'))
            return False
        watts = power_control.native_to_watts(spec, int(raw))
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
        native_civ = ft_reply.native_civ_for_transmit(radio, settings, current.engine)
        rigctld = 'rigctld.exe' if nexus_ft8.sys.platform == 'win32' else 'rigctld'
        if not 1 <= drive <= 100:
            raise ValueError('Invalid playback drive')
        if not native_civ and not (current.engine.parent / 'hamlib' / rigctld).is_file():
            raise ValueError('Missing drive or Hamlib')
        ft_reply.verify_civ_transmit_target(app, radio)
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
                                       current.grid, 'WSPR', input_channel=current.input_channel,
                                       radio_args=args, native_civ=native_civ)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        ft_reply.LOG.exception('WSPR preparation failed')
        say('m111')
        return False

    back = released = transmitting = announced_power = False
    outcome = 'm111'
    target = None
    next_poll = 0
    route = None
    try:
        if audio_routing.supported(radio):
            route = audio_routing.Routing(rig, audio_routing.COMMANDS[mode], root, language)
            if not route.prepare(read_key):
                return False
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
                    if native_civ:
                        ft_reply.LOG.info('WSPR CAT backend: Nexus native CI-V model=%s port=%s status=%s',
                                          radio.model_id, radio.port, station.get('catDetail'))
                    target = math.floor((time.time() + 1) / 120) + 1
                    reply = engine.command(f'YAC_WSPR_ONCE {target} {power}').strip()
                    if reply != b'OK':
                        raise RuntimeError(f'Nexus refused WSPR beacon: {reply!r}')
                    ft_reply.LOG.debug('WSPR beacon queued port=%s utc_start_epoch=%d',
                                       radio.port, target * 120)
                    say('m102', power=power)
                elif now >= deadline:
                    raise ft_reply.Finished('m111')
            elif station.get('transmitting') is True:
                if not transmitting:
                    ft_reply.LOG.debug('WSPR Nexus reports transmit port=%s', radio.port)
                    say('m103')
                    transmitting = True
                if not announced_power:
                    announced_power = ft_reply.announce_tx_power(manager, station)
            elif transmitting:
                ft_reply.LOG.debug('WSPR Nexus reports receive port=%s', radio.port)
                raise ft_reply.Finished('m104')
            elif time.time() >= target * 120 + 10:
                raise ft_reply.Finished('m111')
            engine.poll()

        while True:
            tick()
            key = read_key(tick).casefold()
            if key in ('x', 'b'):
                ft_reply.LOG.debug('WSPR stop requested key=%s port=%s transmit_seen=%s',
                                   key.upper(), radio.port, transmitting)
                back = key == 'b'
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
                reconnected = (ft_reply.reopen_after_nexus(watch, radio) if native_civ
                               else watch.reconnect(radio))
                if not reconnected or rig.tx_state() is not False:
                    raise OSError('Radio receive not confirmed')
            except (OSError, RuntimeError, ValueError):
                watch.report_error()
                say('m042')
                outcome = 'm111'
            else:
                ft_reply.LOG.debug('WSPR radio receive verified after CAT hand-back port=%s', radio.port)
                if route is not None:
                    route.restore()
                if not back:
                    manager.start('w', clear=False)
        elif route is not None:
            route.restore()
    say(outcome)
    return back
