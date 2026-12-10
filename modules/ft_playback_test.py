"""Run a bounded, operator-started data audio test on the selected radio."""
import logging
import math
import struct
import time

from modules import audio_setup, chat_int, help_int, hints, mic_gain, region_plan, split_control, swr_radio

LOG = logging.getLogger('yac')
DURATION = 2.5
TONE_HZ = 1500


class TestExpired(Exception):
    pass


class DataModeRequired(Exception):
    pass


class FrequencyCheckFailed(Exception):
    pass


def run(yac, root, radio, language, device, read_key, read_timed_key, *, pending=None):
    if radio.is_dummy or radio.manufacturer_key not in {'icom', 'yaesu'}:
        chat_int.show_response(chat_int.label(root, language, 'l129', 'Not Supported'))
        return False, None

    ini = root / 'yac.ini'
    settings = yac._read_settings(ini)
    drive = 1
    if settings.get('ft_test_drive_device') == device:
        try:
            drive = min(100, max(0, int(settings.get('ft_test_drive', '1'))))
        except (TypeError, ValueError):
            pass

    def say(message, **values):
        chat_int.show_response(hints.get_hint(root, language, message, **values))

    last_reading = None
    adjusting = False
    chat_int.show_response(device)
    say('m049', drive=drive)
    while True:
        key = read_key().casefold()
        if key in ('b', ''):
            return False, last_reading
        if key in ('\r', '\n'):
            if not audio_setup.confirm_save(root, language, read_key):
                return True, last_reading
            try:
                choice = audio_setup.DeviceChoice(
                    {'ft_test_drive': str(drive), 'ft_test_drive_device': device}, lambda: None)
                audio_setup.save_choices(yac, ini, pending or {}, 'drive', choice)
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
            reading = transmit_once(yac, root, radio, language, device, drive, read_timed_key)
            if reading is not None:
                last_reading = reading
        elif key == 'v':
            if last_reading is None:
                say('m049', drive=drive)
            else:
                chat_int.show_response(last_reading)
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h094'))
        elif key:
            chat_int.show_invalid(root, language)


def transmit_once(yac, root, radio, language, device, drive, read_timed_key):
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
        if not region_plan.contains(root, region, hz + TONE_HZ):
            raise FrequencyCheckFailed('m045')
        dial = yac._current_frequency(root, radio)
        if dial is None or round(float(dial) * 1_000_000) != hz:
            raise FrequencyCheckFailed('m046')
        mode = rig.read('mode') if rig.family == 'icom' else yac._current_mode_code(radio)
        if not (mode[:1] == b'\x01' and mode[1] != 0 if rig.family == 'icom' else mode == 'C'):
            raise DataModeRequired('USB-D' if rig.family == 'icom' else 'DATA-U')
        return dial

    try:
        import sounddevice as sd

        rig = swr_radio.Radio(yac, root, radio)
        settings = yac._read_settings(root / 'yac.ini')
        region = region_plan.selected(settings)
        watch = radio._yac_connection_watch
        dial = checked_frequency()
        devices = sd.query_devices()
        outputs = [index for index, item in enumerate(devices)
                   if item['name'] == device and item['max_output_channels'] > 0]
        if len(outputs) > 1:
            hosts = sd.query_hostapis()
            outputs = [index for index in outputs
                       if hosts[devices[index]['hostapi']]['name'] in {'Windows WASAPI', 'WASAPI'}]
        if len(outputs) != 1:
            raise ValueError('Playback device missing or ambiguous')
        index = outputs[0]
        info = sd.query_devices(index)
        rate = round(info['default_samplerate'])
        channels = min(2, int(info['max_output_channels']))
        sd.check_output_settings(device=index, channels=channels, dtype='float32', samplerate=rate)
    except FrequencyCheckFailed as error:
        say(str(error))
        return
    except DataModeRequired as error:
        say('m044', mode=str(error))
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
        if time.monotonic() >= deadline or watch.lost:
            raise TestExpired
        if sample_at is not None and time.monotonic() >= sample_at:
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
                if checked_frequency() != dial:
                    raise FrequencyCheckFailed('m046')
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
    except TestExpired:
        pass
    except FrequencyCheckFailed as error:
        say(str(error))
        return
    except DataModeRequired as error:
        say('m044', mode=str(error))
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
