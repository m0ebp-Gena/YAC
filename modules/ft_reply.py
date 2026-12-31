"""Run one Nexus-managed FT contact while YAC's serial connection is released."""
from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import re
import socket
import time

from modules import (chat_int, ft_country, ft_decode_filter, hints, mic_gain,
                     nexus_ft8, region_plan, split_control, swr_radio)
from modules.update_lock import application_lock

LOG = logging.getLogger('yac')
MODELS = {'0761': 1042, '0800': 1049, '0840': 1051, 'ic-705': 3085,
          'ic-7300': 3073, 'ic-7300mk2': 3094, 'ic-7600': 3063, 'ic-7610': 3078, 'ic-9700': 3081}
ICOM_ADDRESSES = {'ic-705': 0xA4, 'ic-7300': 0x94, 'ic-7300mk2': 0xB6,
                  'ic-7600': 0x7A, 'ic-7610': 0x98, 'ic-9700': 0xA2}


CLOCK_MAX_AGE = 600
CLOCK_MAX_OFFSET_MS = 1000
IC7110_NATIVE_MODEL = 0x594143BA


def _native_civ_selected(model_id, settings):
    selection = settings.get('ft_native_civ_test', '').strip().casefold()
    return selection == 'true' or (selection == 'ic-7110' and model_id == selection)


def transmit_model(radio, settings):
    model_id = radio.model_id.casefold()
    if (model_id == 'ic-7110' and nexus_ft8.sys.platform == 'win32'
            and radio.protocol == 'CI-V'
            and _native_civ_selected(model_id, settings)
            and settings.get('ft_ic7110_bench_tx', '').casefold() == 'true'):
        return IC7110_NATIVE_MODEL
    return MODELS.get(model_id)


def verify_civ_transmit_target(app, radio):
    if radio.protocol != 'CI-V':
        return
    model_id = radio.model_id.casefold()
    ic7110 = model_id == 'ic-7110'
    if radio.civ_address != (0xBA if ic7110 else ICOM_ADDRESSES.get(model_id)):
        raise ValueError('Non-default CI-V address')
    if ic7110 and app._icom_active_vfo(radio) != 0:
        raise ValueError('IC-7110 bench transmit requires Main')


def native_civ_for_transmit(radio, settings, engine):
    enabled = (nexus_ft8.sys.platform == 'win32'
               and radio.protocol == 'CI-V'
               and radio.model_id.casefold() in {'ic-705', 'ic-7110', 'ic-7300', 'ic-7610', 'ic-9700'}
               and _native_civ_selected(radio.model_id.casefold(), settings))
    if enabled and not nexus_ft8.supports_native_civ(engine):
        raise ValueError('Nexus does not support the native CI-V test')
    return enabled


def clock_readiness(manager, station, now, utc):
    """Bridge a missing Nexus measurement with a recent session sample."""
    offset = station.get('clockOffsetMs')
    gross = station.get('clockGrossMs')
    if any(type(value) is int and abs(value) > CLOCK_MAX_OFFSET_MS for value in (offset, gross)):
        manager.ft_clock_sample = None
        return None, 'm059'
    if station.get('clockRepairTxHeld') is True:
        manager.ft_clock_sample = None
        return None, 'm060'
    age = station.get('clockAgeSecs')
    if type(offset) is int and age is None:
        return offset, None
    if type(offset) is int and 0 <= age < CLOCK_MAX_AGE:
        manager.ft_clock_sample = (offset, now - age, utc - age)
        return offset, None
    if manager.ft_clock_sample is not None:
        cached_offset, checked, checked_utc = manager.ft_clock_sample
        elapsed = now - checked
        if 0 <= elapsed < CLOCK_MAX_AGE and abs(utc - checked_utc - elapsed) <= 0.25:
            return cached_offset, None
        manager.ft_clock_sample = None
    return None, None


def reopen_after_nexus(watch, radio, timeout=8):
    """Give Windows a bounded interval to release the original CAT port."""
    started = time.monotonic()
    attempts = 0
    while True:
        attempts += 1
        if watch.reconnect(radio):
            LOG.debug('CAT hand-back port=%s attempts=%d elapsed=%.3fs',
                      radio.port, attempts, time.monotonic() - started)
            return True
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            LOG.warning('CAT hand-back timed out port=%s attempts=%d', radio.port, attempts)
            return False
        time.sleep(min(0.5, remaining))


def log_clock_diagnostic(mode, station):
    LOG.debug('%s Nexus clock diagnostic: offset_ms=%r gross_ms=%r age_secs=%r '
              'agreeing_servers=%r tx_held=%r note=%r',
              mode, station.get('clockOffsetMs'), station.get('clockGrossMs'),
              station.get('clockAgeSecs'), station.get('clockServers'),
              station.get('clockRepairTxHeld'), station.get('clockOwnerNote'))


def log_cq_timing(mode, period, attempt, event, **details):
    if not LOG.isEnabledFor(logging.DEBUG):
        return
    utc = time.time()
    LOG.debug('%s CQ %d %s utc=%s slot_phase=%.3fs %s', mode, attempt, event,
              datetime.fromtimestamp(utc, timezone.utc).isoformat(timespec='milliseconds'),
              utc % period, details)


def cq_can_queue(utc, period, tx_even):
    slot, phase = divmod(utc, period)
    # CALL_CQ can start immediately in a transmit slot. Arm it during the
    # opposite slot, clear of both boundaries, so Nexus waits for the next one.
    return (slot % 2 != (0 if tx_even else 1)) and 1.5 <= phase < period - 1.5


def announce_tx_power(manager, station):
    watts = station.get('txPoW')
    if isinstance(watts, (int, float)) and math.isfinite(watts) and watts > 0:
        chat_int.show_response(hints.get_hint(
            manager.root, manager.language, 'm106', watts=f'{watts:.2g}'))
        return True
    return False


class Finished(Exception):
    def __init__(self, message, **values):
        self.message = message
        self.values = values


def log_directory():
    folder = Path.home() / 'Documents'
    if nexus_ft8.sys.platform == 'win32':
        import os
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
                folder = Path(os.path.expandvars(winreg.QueryValueEx(key, 'Personal')[0]))
        except OSError:
            pass
    return (folder if folder.is_dir() else Path.home()) / 'YAC' / 'Logs'


def contact_log_lock(folder):
    return application_lock(folder, exclusive=True, filename='.contacts.lock')


def flush_pending(folder):
    with contact_log_lock(folder):
        _flush_pending(folder)


def _flush_pending(folder):
    log = folder / 'YAC.adi'
    marker = folder / '.log-created'
    if marker.exists() and not log.is_file():
        raise OSError('The existing ADIF log is missing')
    pending = folder / 'pending.adi'
    if not pending.exists():
        return
    records = pending.read_bytes().splitlines(keepends=True)
    if not records:
        return
    old = log.read_bytes() if log.exists() else b''
    if old.strip() and not old.rstrip().lower().endswith(b'<eor>'):
        raise OSError('The ADIF log does not end at a record boundary')
    with log.open('ab') as stream:
        for record in records:
            if record.strip() and record.strip() not in old.splitlines():
                stream.write(record)
        stream.flush()
        import os
        os.fsync(stream.fileno())
    marker.touch()
    pending.unlink()


def save_contact(folder, fields):
    from os import fsync
    record = ''.join(f'<{key}:{len(str(value))}>{value}' for key, value in fields.items()
                     if value is not None and value != '') + '<EOR>\n'
    with contact_log_lock(folder):
        with (folder / 'pending.adi').open('a', encoding='ascii', newline='\n') as stream:
            stream.write(record)
            stream.flush()
            fsync(stream.fileno())
        _flush_pending(folder)


def eligible(manager, message, operator):
    words = message.upper().split()
    if not words or words[0] != 'CQ':
        return None
    _, call = ft_country.review_message(message)
    if not call or call == operator:
        return None
    if manager.ft_country_filter is not None:
        if manager.country_database().lookup(call) != manager.ft_country_filter:
            return None
    if manager.ft_filter == 2:
        if not manager.ft_distance:
            return None
        cutoff, unit = manager.ft_distance
        distance = ft_decode_filter.message_distance(message, manager.ft_origin)
        if unit == 'mi':
            cutoff *= ft_decode_filter.KM_PER_MILE
        if distance is None or distance <= cutoff:
            return None
    grid = words[-1] if len(words) >= 3 and ft_decode_filter.GRID.fullmatch(words[-1]) else None
    return call, grid


def base_call(value):
    parts = value.upper().strip('<>').split('/')
    return next((part for part in reversed(parts) if ft_decode_filter.CALL.fullmatch(part)),
                value.upper().strip('<>'))


def worked_calls(folder, band=None):
    """Read complete, length-tagged records from YAC's contact log and pending log."""
    field_tag = re.compile(r'<([A-Z0-9_]+):([0-9]{1,7})(?::[A-Z])?>', re.IGNORECASE)
    calls = set()
    for filename in ('YAC.adi', 'pending.adi'):
        path = folder / filename
        try:
            data = path.read_text(encoding='ascii')
        except FileNotFoundError:
            if filename == 'YAC.adi' and (folder / '.log-created').exists():
                raise
            continue
        for line in data.splitlines():
            record = line.strip()
            if not record:
                continue
            end = len(record) - 5
            fields = {}
            offset = 0
            while offset < end:
                field = field_tag.match(record, offset, end)
                if field is None:
                    raise ValueError('Invalid worked contact record')
                offset = field.end() + int(field[2])
                fields[field[1].upper()] = record[field.end():offset].upper()
            if offset != end or record[end:].upper() != '<EOR>' or not fields.get('CALL'):
                raise ValueError('Incomplete worked contact record')
            if band is None or fields.get('BAND') == band:
                calls.add(base_call(fields['CALL']))
    return calls


def directed_answer(message, station, operator):
    """Return True for an answer to us, False for another addressee, or None."""
    words = message.upper().split()
    if len(words) < 3:
        return None
    to, sender = (word.strip('<>') for word in words[:2])
    if not ft_decode_filter.CALL.fullmatch(to) or not ft_decode_filter.CALL.fullmatch(sender):
        return None
    if base_call(sender) == base_call(station):
        return base_call(to) == base_call(operator)
    return None


def cq_answer(message, operator):
    words = message.upper().split()
    if len(words) != 3:
        return None
    sender = words[1].strip('<>')
    if not ft_decode_filter.CALL.fullmatch(sender) or base_call(sender) == base_call(operator):
        return None
    if directed_answer(message, sender, operator) is not True:
        return None
    grid = words[2]
    if ft_decode_filter.GRID.fullmatch(grid):
        return sender, grid
    if len(grid) == 3 and grid[0] in '+-' and grid[1:].isascii() and grid[1:].isdigit():
        return sender, None
    return None


def run(manager, read_key, *, calling_cq=False, target_call=None):
    from modules import audio_routing

    app, root, radio, language = manager.yac, manager.root, manager.radio, manager.language

    def say(key, **values):
        chat_int.show_response(hints.get_hint(root, language, key, **values))

    current = manager.session
    if not isinstance(current, nexus_ft8.NexusReceive) or manager.kind != 'f':
        say('m055')
        return
    watch = radio._yac_connection_watch
    settings = app._read_settings(root / 'yac.ini')
    model = transmit_model(radio, settings)
    if not model or watch.lost or radio.is_dummy:
        LOG.debug('FT transmit unavailable: model=%s connection_lost=%s demo=%s',
                  radio.model_id, watch.lost, radio.is_dummy)
        say('m057')
        return
    output = settings.get('ft_audio_output')
    if not output or settings.get('ft_test_drive_device') != output:
        say('m056')
        return
    try:
        drive = int(settings['ft_test_drive'])
        if not 1 <= drive <= 100:
            raise ValueError('Invalid playback drive')
        native_civ = native_civ_for_transmit(radio, settings, current.engine)
        if (nexus_ft8.sys.platform == 'win32' and not native_civ
                and not (current.engine.parent / 'hamlib/rigctld.exe').is_file()):
            raise ValueError('Hamlib is missing beside the engine')
        verify_civ_transmit_target(app, radio)
        region = region_plan.selected(settings)
        hz = region_plan.transmit_frequency(app, root, radio)
        if (hz is None or not all(region_plan.contains(root, region, hz + delta)
                                  for delta in (0, 4000))
                or split_control.Radio(app, root, radio).prepare().on):
            raise ValueError('Split or transmit frequency unavailable')
        rig = swr_radio.Radio(app, root, radio)
        mode = rig.read('mode') if rig.family == 'icom' else app._current_mode_code(radio)
        if not (mode[0] == 1 and mode[1] != 0 if rig.family == 'icom' else mode == 'C'):
            say('m044', mode='USB-D' if rig.family == 'icom' else 'DATA-U')
            return
        if rig.tx_state() is not False:
            raise ValueError('Radio is not in receive')
        folder = log_directory()
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / 'pending.adi').open('ab'):
            pass
        try:
            flush_pending(folder)
        except (OSError, RuntimeError):
            LOG.warning('FT log pending contacts will be retained', exc_info=True)
    except (OSError, RuntimeError, KeyError, ValueError, TypeError):
        LOG.exception('FT reply preparation failed')
        say('m057')
        return

    band = next((value for low, high, _, value in app.AMATEUR_BANDS
                 if low <= hz / 1_000_000 <= high), None)
    worked = set()
    worked_filter = settings.get('ft_worked_filter')
    if worked_filter in ('all', 'band'):
        try:
            if worked_filter == 'band' and band is None:
                raise ValueError('No band for worked contact filter')
            worked = worked_calls(folder, band if worked_filter == 'band' else None)
        except (OSError, ValueError):
            LOG.exception('FT worked contact filter could not read the log')
            say('m177')
            return
    if target_call and base_call(target_call) in worked:
        say('m197', call=target_call)
        return

    with socket.socket() as candidate:
        candidate.bind(('127.0.0.1', 0))
        rig_port = candidate.getsockname()[1]
    args = ['--rig-model', str(model), '--rig-port', radio.port,
            '--rig-baud', str(radio.baudrate), '--rigctld-port', str(rig_port),
            '--ptt-method', 'cat', '--ptt-data-source', '--dont-set-mode', '--dial-freq', str(hz),
            '--clock-check', 'on']
    candidates = []
    call = None
    answers = set()
    cq_count = 0
    cq_on_air = False
    cq_deadline = None
    cq_listen_until = None

    def decoded(message, line):
        if call is not None:
            answer = directed_answer(message, call, current.callsign)
            if answer is not None:
                answers.add(answer)
            return
        if calling_cq:
            match = cq_answer(message, current.callsign) if cq_count else None
        else:
            match = eligible(manager, message, current.callsign)
        if (match and (target_call is None or match[0] == target_call)
                and base_call(match[0]) not in worked and len(candidates) < 32):
            candidates.append((message, line, *match))

    engine = nexus_ft8.NexusReceive(
        decoded, current.engine, current.input_device, output, current.callsign,
        current.grid, current.mode, input_channel=current.input_channel, radio_args=args,
        native_civ=native_civ,
    )
    port_released = False
    back = False
    outcome = 'm057'
    outcome_values = {}
    period = 7.5 if current.mode == 'FT4' else 15
    route = None
    try:
        if audio_routing.supported(radio):
            route = audio_routing.Routing(rig, audio_routing.COMMANDS[mode], root, language)
            if not route.prepare(read_key):
                return
        manager.stop()
        watch.serial_handed_off = True
        port_released = True
        radio.close()
        if calling_cq:
            log_cq_timing(current.mode, period, 1, 'starting Nexus')
        engine.start()
        if calling_cq:
            log_cq_timing(current.mode, period, 1, 'Nexus control ready')
        if engine.command(f'SET_TX_LEVEL {drive / 100:.2f}').strip() != b'OK':
            raise RuntimeError('Nexus refused the saved drive')
        next_poll = 0
        ready_deadline = time.monotonic() + 30
        contact_deadline = None
        ready = False
        reported_cached_clock = False
        fields = None
        answered = False
        listen_until = None
        say('m058')

        def tick():
            nonlocal next_poll, call, ready, contact_deadline, fields, answered, listen_until
            nonlocal cq_count, cq_on_air, cq_deadline, cq_listen_until
            nonlocal reported_cached_clock
            now = time.monotonic()
            if now < next_poll:
                return
            next_poll = now + 0.4
            status = json.loads(engine.command('SNAPSHOT'))
            station = status['radio']
            if station.get('transmitting') is True:
                LOG.debug('%s Nexus transmit power estimate watts=%r', current.mode, station.get('txPoW'))
            offset, clock_error = clock_readiness(manager, station, now, time.time())
            radio_ready = (station.get('catOk') is True and station.get('txAllowed') is True
                           and round(station['dialMhz'] * 1_000_000) == hz)
            if clock_error == 'm059' or (radio_ready and clock_error and (ready or now >= ready_deadline)):
                log_clock_diagnostic(current.mode, station)
                raise Finished(clock_error)
            if not radio_ready or offset is None:
                if ready or now >= ready_deadline:
                    if offset is None:
                        log_clock_diagnostic(current.mode, station)
                    if calling_cq:
                        log_cq_timing(current.mode, period, cq_count or 1, 'readiness failed',
                                      cat_ok=station.get('catOk'), tx_allowed=station.get('txAllowed'),
                                      dial_mhz=station.get('dialMhz'), expected_hz=hz, clock_ms=offset,
                                      slot_refused=station.get('slotKeyRefused'))
                    unreachable = str(station.get('clockOwnerNote', '')).startswith('no time server reachable')
                    raise Finished(('m195' if unreachable else 'm060') if radio_ready else 'm057')
                return
            if station.get('clockOffsetMs') is None and not reported_cached_clock:
                LOG.debug('%s using a recent clock check from this YAC session', current.mode)
                reported_cached_clock = True
            if not ready:
                ready = True
                if native_civ:
                    LOG.info('FT CAT backend: Nexus native CI-V model=%s port=%s status=%s',
                             radio.model_id, radio.port, station.get('catDetail'))
                if calling_cq:
                    log_cq_timing(current.mode, period, 1, 'radio and clock ready', clock_ms=offset)
                elif target_call:
                    say('m196', call=target_call)
                else:
                    say('m061')
            if calling_cq and call is None and cq_deadline is not None:
                # Nexus owns the repeat slots. Its counter survives a missed
                # status poll. Wait for RX before treating an over as complete.
                tx = station.get('transmitting')
                qso = status.get('qso') or {}
                count = qso.get('txCount') if qso.get('cqRunning') else None
                if tx is True and not cq_on_air:
                    cq_on_air = True
                    cq_count = max(cq_count + 1, count or 0)
                    log_cq_timing(current.mode, period, cq_count, 'Nexus reports transmit')
                    if cq_count > 2:
                        raise RuntimeError('Unexpected third CQ')
                elif tx is False and (cq_on_air or (isinstance(count, int) and count > cq_count)):
                    cq_on_air = False
                    cq_count = max(cq_count, count or 0)
                    log_cq_timing(current.mode, period, cq_count, 'Nexus reports receive')
                    if cq_count >= 2 and cq_listen_until is None:
                        # Pre-limit engines need an explicit stop while listening.
                        if status.get('yacCqLimit') != 2 and engine.command('END_CQ').strip() != b'OK':
                            raise RuntimeError('Nexus refused to end CQ')
                        cq_listen_until = now + period + 3
            engine.poll()
            if engine.error:
                raise RuntimeError(engine.error)
            if (call is None and candidates
                    and (not calling_cq or station.get('transmitting') is False)):
                message, line, call, grid = candidates[0]
                snr = int(line.rsplit('. ', 1)[-1].removesuffix(' dB.').replace(' ', ''))
                reply = json.dumps({'dxcall': call, 'dxgrid': grid, 'replyMsg': message,
                                    'replySnr': snr}, ensure_ascii=True)
                if engine.command('REPLY ' + reply).strip() != b'OK':
                    raise RuntimeError('Nexus refused the CQ reply')
                when = datetime.now(timezone.utc)
                fields = {'CALL': call, 'QSO_DATE': when.strftime('%Y%m%d'),
                          'TIME_ON': when.strftime('%H%M%S'), 'BAND': band,
                          'FREQ': f'{hz / 1_000_000:.6f}',
                          'MODE': 'FT8' if current.mode == 'FT8' else 'MFSK',
                          'SUBMODE': 'FT4' if current.mode == 'FT4' else None,
                          'RST_SENT': f'{snr:+03d}', 'GRIDSQUARE': grid,
                          'STATION_CALLSIGN': current.callsign, 'MY_GRIDSQUARE': current.grid}
                contact_deadline = now + 180
                answered = calling_cq
                say('m069' if calling_cq else 'm062', call=call)
                return
            if call is None:
                if calling_cq:
                    if cq_listen_until is not None and now >= cq_listen_until:
                        raise Finished('m073')
                    if cq_deadline is None:
                        if station.get('transmitting') is not False:
                            raise RuntimeError('Radio is not in receive for CQ')
                        use_next_slot = status.get('yacNextCqSlot') is True
                        command = 'CALL_CQ_NEXT' if use_next_slot else 'CALL_CQ'
                        if not use_next_slot:
                            tx_even = station.get('txEven')
                            if not isinstance(tx_even, bool):
                                raise RuntimeError('Nexus did not report the CQ transmit cycle')
                            if not cq_can_queue(time.time(), period, tx_even):
                                return
                        log_cq_timing(current.mode, period, cq_count + 1, f'requesting {command}')
                        reply = engine.command(command).strip()
                        log_cq_timing(current.mode, period, cq_count + 1, f'{command} response', reply=reply)
                        accepted = re.fullmatch(rb'OK [0-9]+', reply) if use_next_slot else reply == b'OK'
                        if not accepted:
                            raise RuntimeError('Nexus refused Call CQ')
                        # Watchdog only. It never schedules another transmission.
                        cq_deadline = now + 5 * period
                        say('m072')
                    elif cq_listen_until is None and now >= cq_deadline:
                        log_cq_timing(current.mode, period, cq_count, 'transmit timeout',
                                      transmitting=cq_on_air, slot_refused=station.get('slotKeyRefused'))
                        raise Finished('m067')
                return
            qso = status.get('qso') or {}
            state = qso.get('state')
            if not answered:
                if True in answers or (qso.get('dxcall') == call and isinstance(qso.get('rxReport'), int)):
                    answered = True
                    if listen_until is not None:
                        if engine.command('SET_TX_ENABLED 1').strip() != b'OK':
                            raise RuntimeError('Nexus refused to resume TX after the answer')
                    LOG.info('FT directed reply from %s', call)
                    say('m069', call=call)
                elif False in answers:
                    LOG.info('FT station %s answered another station', call)
                    raise Finished('m070', call=call)
                elif listen_until is not None and now >= listen_until:
                    LOG.info('FT station %s did not answer after two calls', call)
                    raise Finished('m071', call=call)
                elif (listen_until is None and qso.get('dxcall') == call
                      and isinstance(qso.get('txCount'), int) and qso['txCount'] >= 2
                      and station.get('transmitting') is False):
                    if engine.command('SET_TX_ENABLED 0').strip() != b'OK':
                        raise RuntimeError('Nexus refused to pause TX after two calls')
                    # Allow the following receive slot and its decode tail.
                    # TX is paused meanwhile, so a third call cannot start.
                    listen_until = now + period + 3

            if (qso.get('dxcall') == call and state == 'Done' and not qso.get('txNow')
                    and station.get('transmitting') is False and isinstance(qso.get('rxReport'), int)):
                fields['RST_RCVD'] = f"{qso['rxReport']:+03d}"
                try:
                    save_contact(folder, fields)
                except (OSError, RuntimeError):
                    LOG.exception('FT QSO save failed: %r', fields)
                    raise Finished('m064')
                raise Finished('m063', call=fields['CALL'], sent=fields['RST_SENT'],
                               received=fields['RST_RCVD'])
            if qso.get('stalled') or qso.get('watchdogStopped') or now >= contact_deadline:
                raise Finished('m067')

        while True:
            tick()
            key = read_key(tick).casefold()
            if key in {'x', 'b'}:
                back = key == 'b'
                outcome = 'm068'
                break
    except Finished as result:
        outcome = result.message
        outcome_values = result.values
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        if calling_cq and call is None:
            outcome = 'm202'
        LOG.exception('FT contact failed')
    finally:
        if port_released:
            LOG.debug('Stopping Nexus for CAT hand-back port=%s pid=%s',
                      radio.port, getattr(engine.process, 'pid', None))
            try:
                if engine.control_port is not None:
                    try:
                        engine.halt_tx()
                    finally:
                        engine.shutdown_radio()
            except (OSError, RuntimeError, ValueError):
                LOG.exception('Nexus graceful shutdown failed')
            finally:
                try:
                    engine.close()
                except (OSError, RuntimeError):
                    LOG.exception('Closing the FT contact engine failed')
                finally:
                    watch.serial_handed_off = False
            reopened = False
            try:
                reopened = reopen_after_nexus(watch, radio)
                if not reopened:
                    raise OSError('Could not reopen original radio')
                if mic_gain.tx_state(app, radio, {'family': rig.family}) is not False:
                    raise OSError('Receive not confirmed')
            except (OSError, ValueError, RuntimeError):
                LOG.exception('Could not restore YAC radio control')
                watch.report_error()
                if reopened:
                    say('m042')
                else:
                    chat_int.show_response(manager.label('l592'))
            else:
                if route is not None:
                    route.restore()
                manager.start('f', clear=False)
        elif route is not None:
            route.restore()
    say(outcome, **outcome_values)
    if back:
        chat_int.show_response(manager.label('l491'))
