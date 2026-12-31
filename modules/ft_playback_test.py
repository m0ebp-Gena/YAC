"""Run a bounded, operator-started data audio test on the selected radio."""
import logging
import math
import struct
import time

from modules import audio_routing, audio_setup, chat_int, help_int, hints, mic_gain, region_plan, split_control, swr_radio

LOG = logging.getLogger('yac')
DURATION = 5.0
TONE_HZ = 1500


class TestExpired(Exception):
    pass


class DataModeRequired(Exception):
    def __init__(self, mode, hz):
        super().__init__(mode, hz)
        self.mode = mode
        self.hz = hz


class FrequencyCheckFailed(Exception):
    pass


def drive_mode_supported(family, mode, routed):
    # FreeDV uses USB. Preserve the full mode for the second check before PTT.
    if family == 'icom':
        # CI-V 26 returns mode, data flag and filter. Both USB and USB-D work.
        return (isinstance(mode, (bytes, bytearray)) and len(mode) == 3
                and mode[0] == 1 and mode[1] in (0, 1) and mode[2] in (1, 2, 3))
    if family == 'yaesu':
        return mode in ('2', 'C') or (routed and mode == '1')
    return False


def offer_usb(yac, root, radio, language, rig, mode, hz, watch, read_key):
    """Y changes the radio mode only. T must start a new set of checks."""
    icom = rig.family == 'icom'
    code = mode[0] if icom else mode
    try:
        name = yac._mode_name(radio, code, root, language)
    except (KeyError, ValueError, TypeError):
        name = '?'
    chat_int.show_response(hints.get_hint(root, language, 'm203', mode=name))
    chat_int.show_response(chat_int.label(root, language, 'l632'))
    while True:
        try:
            key = read_key().casefold()
        except (EOFError, KeyboardInterrupt):
            return
        if key in ('n', 'b', ''):
            return
        if key == 'y':
            try:
                if (watch.lost or rig.tx_state() is not False or rig.context() != hz
                        or rig.read('mode') != mode or rig.tx_state() is not False):
                    raise ValueError('Radio changed during USB prompt')
                if icom:
                    # Select plain USB and preserve the filter.
                    rig.write('mode', bytes((1, 0, mode[2])))
                elif not yac._set_mode(radio, '2') or yac._current_mode_code(radio) != '2':
                    raise ValueError('USB readback failed')
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                LOG.exception('Drive Set USB selection failed')
                chat_int.show_response(yac._radio_error(root, radio, language))
                return
            chat_int.show_response('USB')
            return
        chat_int.show_invalid(root, language)


def offer_drive(manager, read_key):
    """Handle missing drive without continuing into the original TX request."""
    from modules.ft_reply import MODELS

    app, root, radio, language = manager.yac, manager.root, manager.radio, manager.language
    if (radio.is_dummy or radio.model_id.casefold() not in MODELS
            or radio._yac_connection_watch.lost
            or radio.manufacturer_key not in {'icom', 'yaesu'}):
        return False
    settings = app._read_settings(root / 'yac.ini')
    device = settings.get('ft_audio_output')
    try:
        drive = int(settings.get('ft_test_drive', ''))
    except (TypeError, ValueError):
        drive = 0
    if device and device == settings.get('ft_test_drive_device') and 1 <= drive <= 100:
        return False
    if not device:
        chat_int.show_response(hints.get_hint(root, language, 'm175'))
        audio_setup.configure_radio_device(app, root, language, read_key, 'playback',
                                           manager.session.engine)
        device = app._read_settings(root / 'yac.ini').get('ft_audio_output')
    if device:
        chat_int.show_response(hints.get_hint(root, language, 'm176'))
        chat_int.show_response(chat_int.label(root, language, 'l492'))
        run(app, root, radio, language, device, read_key, read_key)
    chat_int.show_response('WSPR' if manager.kind == 'w' else manager.ft_mode)
    return True


def run(yac, root, radio, language, device, read_key, read_timed_key, *, pending=None):
    if radio.is_dummy or radio.manufacturer_key not in {'icom', 'yaesu'}:
        chat_int.show_response(chat_int.label(root, language, 'l129', 'Not Supported'))
        return False, None

    ini = root / 'yac.ini'
    settings = yac._read_settings(ini)
    needs_test = pending is not None and settings.get('ft_audio_output') != device
    tested_drive = None
    if pending is not None and 'drive' in pending:
        settings = {**settings, **pending['drive'].values}
    drive = 1
    if settings.get('ft_test_drive_device') == device:
        try:
            drive = min(100, max(0, int(settings.get('ft_test_drive', '1'))))
        except (TypeError, ValueError):
            pass
    if pending is not None and 'drive' in pending and settings.get('ft_test_drive_device') == device:
        tested_drive = drive
    initial_drive = drive
    tested_here = False

    def say(message, **values):
        chat_int.show_response(hints.get_hint(root, language, message, **values))

    last_reading = None
    adjusting = False
    chat_int.show_response(device)
    say('m049', drive=drive)
    while True:
        key = read_key().casefold()
        if not key or (key == 'b' and (pending is None or (drive == initial_drive and not tested_here))):
            return False, last_reading
        if key in ('\r', '\n', 'b'):
            if needs_test and drive != tested_drive:
                say('m148')
                continue
            choice = audio_setup.DeviceChoice(
                {'ft_test_drive': str(drive), 'ft_test_drive_device': device}, lambda: None)
            if pending is not None:
                pending['drive'] = choice
                return True, last_reading
            if not audio_setup.confirm_save(root, language, read_key, allow_back=True):
                return True, last_reading
            try:
                audio_setup.save_choices(yac, ini, {'drive': choice})
            except (OSError, ValueError):
                LOG.exception('Saving the playback test drive failed')
                say('m051')
                continue
            say('m050', drive=drive)
            return True, last_reading
        if key == 'c':
            adjusting = True
            say('m049', drive=drive)
        elif adjusting and key in {',', '.', 'up', 'down'}:
            direction = 1 if key in {'.', 'up'} else -1
            drive = min(100, max(0, drive + direction))
            say('m049', drive=drive)
        elif key == 't':
            adjusting = False
            reading = transmit_once(yac, root, radio, language, device, drive, read_timed_key,
                                    read_key=read_key)
            if reading is not None:
                last_reading = reading
                tested_drive = drive
                tested_here = True
        elif key == 'v':
            if last_reading is None:
                say('m049', drive=drive)
            else:
                chat_int.show_response(last_reading)
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h094'))
        elif key:
            chat_int.show_invalid(root, language)


def transmit_once(yac, root, radio, language, device, drive, read_timed_key, *, read_key=None):
    def say(message, **values):
        chat_int.show_response(hints.get_hint(root, language, message, **values))

    def checked_frequency():
        if watch.lost or rig.tx_state() is not False:
            raise ValueError('Receive state could not be confirmed')
        if split_control.Radio(yac, root, radio).prepare().on:
            raise ValueError('Turn split off before the playback test')
        hz = region_plan.transmit_frequency(yac, root, radio)
        if hz is None:
            raise FrequencyCheckFailed('m046')
        mode = rig.read('mode') if rig.family == 'icom' else yac._current_mode_code(radio)
        routed = audio_routing.supported(radio)
        tone_frequency = hz - TONE_HZ if mode == '1' else hz + TONE_HZ
        if not region_plan.contains(root, region, tone_frequency):
            raise FrequencyCheckFailed('m045')
        dial = yac._current_frequency(root, radio)
        if dial is None or round(float(dial) * 1_000_000) != hz:
            raise FrequencyCheckFailed('m046')
        if not drive_mode_supported(rig.family, mode, routed):
            raise DataModeRequired(mode, hz)
        commands = audio_routing.COMMANDS.get(mode) if routed else None
        return dial, mode, commands

    try:
        import sounddevice as sd

        rig = swr_radio.Radio(yac, root, radio)
        settings = yac._read_settings(root / 'yac.ini')
        region = region_plan.selected(settings)
        watch = radio._yac_connection_watch
        dial, mode, commands = checked_frequency()
        devices = sd.query_devices()
        index = audio_setup.radio_output_index(sd, devices, device)
        info = sd.query_devices(index)
        rate = round(info['default_samplerate'])
        channels = min(2, int(info['max_output_channels']))
        sd.check_output_settings(device=index, channels=channels, dtype='float32', samplerate=rate)
    except FrequencyCheckFailed as error:
        say(str(error))
        return
    except DataModeRequired as error:
        if read_key is None or error.mode is None:
            say('m044', mode='USB')
        else:
            offer_usb(yac, root, radio, language, rig, error.mode, error.hz, watch, read_key)
            say('m154')
        return
    except split_control.ClarifierActive as error:
        if read_key is not None:
            from modules import offset_control
            offset_control.offer_offset_off(yac, root, radio, language, error, read_key, rig.tx_state)
            say('m154')
            return
        LOG.exception('FT playback test preparation failed')
        say('m039')
        return
    except Exception:
        LOG.exception('FT playback test preparation failed')
        say('m039')
        return

    deadline = 0
    phase = 0
    may_be_keyed = False
    released = False
    sample_at = None
    last_reading = None
    route = audio_routing.Routing(rig, commands, root, language) if commands else None

    def render(outdata, frames, _timing, _status):
        nonlocal phase
        if not deadline or time.monotonic() >= deadline:
            outdata[:] = bytes(len(outdata))
            return
        scale = drive / 100
        samples = [scale * math.sin(math.tau * TONE_HZ * (phase + n) / rate)
                   for n in range(frames)]
        phase = (phase + frames) % rate
        outdata[:] = struct.pack(f'<{frames * channels}f',
                                 *(sample for sample in samples for _ in range(channels)))

    def check_deadline():
        nonlocal sample_at
        now = time.monotonic()
        if now >= deadline or watch.lost:
            raise TestExpired
        if sample_at is not None and now >= sample_at:
            sample_at = None
            sample()

    def sample():
        nonlocal last_reading
        try:
            rf = int(rig.read('rf'))
        except (OSError, RuntimeError, ValueError):
            LOG.exception('FT playback RF reading failed')
            rf = None
        try:
            alc = mic_gain.alc(yac, radio, {'family': rig.family})
        except (OSError, RuntimeError, ValueError):
            LOG.exception('FT playback ALC reading failed')
            alc = None
        LOG.info('FT playback reading: drive=%s RF=%s ALC=%s', drive, rf, alc)
        last_reading = hints.get_hint(root, language, 'm048', drive=drive,
                                      rf=rf if rf is not None else '?',
                                      alc=alc if alc is not None else '?')

    try:
        with sd.RawOutputStream(device=index, channels=channels, dtype='float32',
                                samplerate=rate, callback=render):
            try:
                if checked_frequency() != (dial, mode, commands):
                    raise FrequencyCheckFailed('m046')
                if route is not None:
                    try:
                        if not route.prepare(read_key or (lambda: 'n')):
                            return
                        if checked_frequency() != (dial, mode, commands):
                            raise FrequencyCheckFailed('m046')
                    except (OSError, RuntimeError, ValueError):
                        LOG.exception('FT-DX10 transmit audio setup failed')
                        raise FrequencyCheckFailed('m169')
                may_be_keyed = True
                limit = time.monotonic() + DURATION
                rig.tx(True)
                deadline = limit
                sample_at = time.monotonic() + 1
                LOG.info('FT playback test transmitting on %s MHz', dial)
                say('m053')
                while True:
                    check_deadline()
                    key = read_timed_key(check_deadline).casefold()
                    if key == 'x':
                        LOG.info('FT playback stop requested with x')
                        break
            finally:
                deadline = 0
                if may_be_keyed:
                    rig.tx(False)
                    released = True
                if route is not None:
                    route.restore()
    except TestExpired:
        pass
    except FrequencyCheckFailed as error:
        say(str(error))
        return
    except DataModeRequired:
        say('m044', mode='USB')
        return
    except Exception:
        LOG.exception('FT playback test failed')
        say('m039' if not may_be_keyed or released else 'm042')
        return
    if released:
        LOG.info('FT playback test ended: receive confirmed')
        say('m054')
        if last_reading is not None:
            chat_int.show_response(last_reading)
    return last_reading
