"""FreeDV live audio and reporting controls."""
import logging
from time import monotonic

from modules import audio_setup, audio_routing, chat_int, freedv_audio, freedv_reporter, help_int, hints, name_call_sel
from modules.decoder_trace import read_command

LOG = logging.getLogger('yac')

# Primary HF calling frequencies from https://qso.freedv.org/.
PRESETS = {
    '1': '1.870', '2': '3.625', '3': '5.4035', '4': '7.177', '6': '14.236',
    '7': '18.118', '8': '21.313', '9': '24.933', '0': '28.330',
}
FORWARD = {'.', 'up'}
BACKWARD = {',', 'down'}
ENTER = {'\r', '\n'}
REPORTING = {'off': 'l571', 'station': 'l572', 'station_rx': 'l573'}


def report_options(yac, root, language, read_key, *, title='l542'):
    path = root / 'yac.ini'
    current = yac._read_settings(path).get('freedv_reporting', 'off')
    choices = tuple(REPORTING)
    position = choices.index(current) if current in REPORTING else 0

    def label(token):
        chat_int.show_response(chat_int.label(root, language, token))

    label('l570')
    label(REPORTING[choices[position]])
    while True:
        key = read_command(read_key, 'FreeDV reporting')
        if key in {'b', ''}:
            break
        if key in ENTER:
            choice = choices[position]
            if choice != current:
                try:
                    yac._write_yac_value(path, 'freedv_reporting', choice)
                except (OSError, UnicodeError):
                    LOG.exception('Could not save FreeDV reporting preference')
                    label('l003')
                    continue
            break
        if key == 'h':
            help_int.show_paged(root, language, help_int.get_help(root, language, 'h123'), read_key)
        elif key in FORWARD | BACKWARD:
            step = 1 if key in FORWARD else -1
            position = (position + step) % len(choices)
            label(REPORTING[choices[position]])
        else:
            chat_int.show_invalid(root, language)
    label(title)


def transmit_supported(radio):
    """Use production FT profiles, independently of automatic audio switching."""
    from modules.ft_reply import MODELS
    return not radio.is_dummy and getattr(radio, 'model_id', '').casefold() in MODELS


def control(decoder, read_key, *, horizon_engines=None):
    from modules import horizon as digital

    horizon = horizon_engines is not None
    choices = horizon_engines if horizon else [1, 2]
    version = decoder.horizon_version if horizon else decoder.freedv_version
    title = 'l633' if horizon else 'l542'
    name = 'Horizon' if horizon else 'FreeDV'
    on, off = ('l634', 'l635') if horizon else ('l543', 'l544')

    yac, root, language = decoder.yac, decoder.root, decoder.language
    radio = decoder.radio
    session = None
    route = None
    confirmed_input = None
    reminded = False
    last_high = None
    ini = root / 'yac.ini'
    filters = freedv_reporter.Filters.from_settings(yac._read_settings(ini))

    def save_filters(scope, region):
        yac._set_yac_value(ini, 'freedv_band_filter', 'current' if scope else 'all',
                           freedv_region_filter=str(region or 'worldwide'))

    reporter = None
    report_config = None
    report_tx = False
    next_radio_read = 0
    read_operator_key = read_key
    if horizon:
        LOG.debug('Horizon selected engine %s', version)

    def label(token):
        chat_int.show_response(chat_int.label(root, language, token))

    def home():
        label(title)
        if horizon:
            label(digital.LABELS[version])

    def help_page(token):
        help_int.show_paged(root, language, help_int.get_help(root, language, token), read_key)

    def frequency():
        return yac._current_frequency(root, radio, allow_sub=True)

    def where_am_i():
        chat_int.show_response(yac._dispatch(root, radio, language, 'w', None))
        check_band()

    def refresh_reporter(force=False):
        nonlocal next_radio_read
        if reporter is None or (not force and (report_tx or monotonic() < next_radio_read)):
            return
        next_radio_read = monotonic() + 2
        try:
            hz = round(float(frequency()) * 1_000_000)
            mode = yac._current_mode(radio)
        except (OSError, RuntimeError, TypeError, ValueError):
            hz, mode = 0, None
        if hz > 0 and mode == 'USB':
            reporter.set_state(hz, mode, version, report_tx)
        else:
            reporter.state = None

    def read_key(idle=None):
        if reporter is None:
            return read_operator_key() if idle is None else read_operator_key(idle)

        def tick():
            if idle is not None:
                idle()
            refresh_reporter()

        return read_operator_key(tick)

    def sync_reporting(active):
        nonlocal reporter, report_config
        settings = yac._read_settings(root / 'yac.ini')
        preference = settings.get('freedv_reporting', 'off')
        call, grid = settings.get('call', ''), settings.get('ft_grid', '')
        desired = None
        if active and not radio.is_dummy and preference in ('station', 'station_rx'):
            if (name_call_sel.valid_station_value('call', call)
                    and name_call_sel.valid_station_value('ft_grid', grid)):
                desired = (call, grid, preference)
            else:
                chat_int.show_response(hints.get_hint(root, language, 'm173'))
        if desired == report_config:
            return
        if reporter is not None:
            reporter.close()
            reporter = None
        report_config = desired
        if desired is not None:
            reporter = freedv_reporter.Publisher(call, grid, report_rx=preference == 'station_rx',
                                                 rx_only=not transmit_supported(radio))
            refresh_reporter(force=True)

    def heard(call, snr):
        target = reporter
        if target is not None:
            target.received(call, snr)

    def power_advice(hz, rig=None):
        nonlocal reminded, last_high
        from modules import freedv_tx, swr_radio, region_plan
        if not region_plan.on_60m(hz):
            reminded = False
            last_high = None
            return
        first = not reminded
        if first:
            chat_int.show_response(hints.get_hint(root, language, 'm215'))
            reminded = True
        if not first and rig is None:
            return
        try:
            if rig is None:
                if not transmit_supported(radio):
                    return
                rig = swr_radio.Radio(yac, root, radio)
            watts = freedv_tx.power_setting(rig)
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError):
            LOG.debug('%s 60 m power unavailable', name, exc_info=True)
            return
        high = round(watts, 1) if watts > 100 else None
        if high is not None and high != last_high:
            chat_int.show_response(hints.get_hint(root, language, 'm216', watts=f'{high:g}'))
        last_high = high

    def check_band():
        try:
            dial = frequency()
            if isinstance(dial, (int, float, str)):
                power_advice(round(float(dial) * 1_000_000))
        except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
            LOG.debug('%s band unavailable for reminder', name)

    def tune(target, sideband):
        if reporter is not None:
            reporter.state = None
        try:
            result = yac._tune_dx_spot(root, radio, language, target, sideband)
        finally:
            refresh_reporter(force=True)
        check_band()
        return result

    def ensure_usb():
        current = yac._current_mode(radio)
        if current == 'USB':
            return True
        if current is not None:
            for code, name in yac._available_modes(radio):
                if name == 'USB':
                    return yac._set_mode(radio, code) and yac._current_mode(radio) == 'USB'
        return False

    def country_region(callsign):
        countries = decoder.country_database()
        return countries.regions.get(countries.lookup(callsign))

    ranges = yac._frequency_ranges(radio)
    available = {key: target for key, target in PRESETS.items()
                 if any(low <= round(float(target) * 1_000_000) <= high for low, high in ranges)}

    def bands():
        label('l636' if horizon else 'l545')
        current = frequency()
        if current is None:
            chat_int.show_response(yac._radio_error(root, radio, language))
            home()
            return
        chat_int.show_response(current)
        presets = list(available.values())
        while True:
            key = read_command(read_key, name + ' bands')
            if key in ENTER | {'b', ''}:
                home()
                return
            if key == 'h':
                help_page('h141' if horizon else 'h118')
            elif key in '1234567890' and len(key) == 1:
                if key in available:
                    chat_int.show_response(tune(available[key], 'USB'))
                    current = frequency() or current
                else:
                    label('l129')
            elif key in FORWARD | BACKWARD:
                mhz = float(current)
                low, high = next(((lo, hi) for lo, hi, _, name in yac.AMATEUR_BANDS
                                  if lo <= mhz <= hi), (mhz, mhz))
                candidates = (item for item in presets if float(item) > high) if key in FORWARD else (
                    item for item in reversed(presets) if float(item) < low)
                if target := next(candidates, None):
                    chat_int.show_response(tune(target, 'USB'))
                    current = frequency() or current
                else:
                    chat_int.show_response(current)
            else:
                chat_int.show_invalid(root, language)

    def start():
        attempted = set()
        while True:
            try:
                if decoder.session is not None:
                    decoder.stop()
                if not ensure_usb():
                    chat_int.show_response(hints.get_hint(root, language, 'm212' if horizon else 'm198'))
                    return None
                settings = yac._read_settings(root / 'yac.ini')
                with freedv_audio.capture_startup_diagnostics():
                    listening = freedv_audio.Listening(root, settings, version,
                                                       on_heard=heard)
                sync_reporting(True)
                return listening
            except freedv_audio.DeviceError as error:
                LOG.debug('%s needs %s audio setup', name, error.role)
                hint = 'm162' if error.role == 'recording' else 'm163'
                chat_int.show_response(hints.get_hint(root, language, hint))
                if error.role in attempted:
                    return None
                attempted.add(error.role)
                configured = audio_setup.configure_freedv_device(yac, root, language, read_key, error.role)
                home()
                if not configured:
                    return None
            except (ImportError, OSError, RuntimeError, AttributeError, ValueError):
                LOG.exception('%s could not start with %s', name, version)
                chat_int.show_response(hints.get_hint(root, language, 'm213' if horizon else 'm149'))
                return None

    def switch_version(target):
        nonlocal session, version
        if target == version:
            if horizon:
                label(digital.LABELS[version])
            return
        if reporter is not None:
            reporter.state = None
        LOG.debug('%s engine %s', name, target)
        version = target
        if horizon:
            decoder.horizon_version = target
        else:
            decoder.freedv_version = target
        label(digital.LABELS[target] if horizon else ('l574' if target == 1 else 'l575'))
        if session is not None:
            session.close()
            session = start()
            if session is None:
                sync_reporting(False)
                label(off)
        refresh_reporter(force=True)

    def select_reporter_version(target, target_hz, sideband):
        if target == version:
            return
        dial = frequency()
        if (dial is not None and round(float(dial) * 1_000_000) == target_hz
                and yac._current_mode(radio) == sideband):
            switch_version(target)

    def restore_route():
        nonlocal route
        if route is not None:
            route.restore()
            if not route.original:
                route = None

    def transmit(recording=None):
        nonlocal report_tx, session, route, confirmed_input
        from modules import freedv_tx, swr_radio

        if not transmit_supported(radio):
            label('l129')
            return
        settings = yac._read_settings(root / 'yac.ini')
        rig = stream = None
        was_listening = session is not None
        over_attempted = False
        over_ended = False
        try:
            from modules import ft_reply
            ft_reply.verify_civ_transmit_target(yac, radio)
            rig = swr_radio.Radio(yac, root, radio)
            if rig.tx_state() is not False or not ensure_usb():
                chat_int.show_response(hints.get_hint(root, language, 'm212' if horizon else 'm198'))
                return
            dial = freedv_tx.check_radio(yac, root, radio, rig, settings)
            power_advice(dial[1], rig)
            automatic = audio_routing.supported(radio)
            playback = settings.get('ft_audio_output')
            if not automatic and (not playback or confirmed_input != playback):
                chat_int.show_response(hints.get_hint(root, language, 'm200'))
                if read_command(read_key, name + ' audio source') != 'y':
                    home()
                    return
                confirmed_input = playback
            if session is not None:
                session.close()
                session = None
            if recording is None:
                stream = freedv_tx.Streaming(root, settings, version)
            else:
                label('l626')
                stream = freedv_tx.Prepared(root, settings, version, recording)
            if automatic:
                if route is None:
                    route = audio_routing.Routing(rig, audio_routing.COMMANDS[dial[0]], root, language)
                if not route.prepare(read_key):
                    return
            if recording is not None and freedv_tx.cancel_pending(read_key):
                return
            if freedv_tx.check_radio(yac, root, radio, rig, settings) != dial:
                raise ValueError('Transmit tuning changed')
            sync_reporting(True)
            over_attempted = True
            def on_air():
                nonlocal report_tx
                label('l640' if horizon else 'l586')
                report_tx = True
                if reporter is not None and reporter.state is not None:
                    reporter.set_state(*reporter.state[:2], version, True)

            if recording is None:
                freedv_tx.over(rig, stream, read_key, on_air)
            else:
                freedv_tx.play_once(rig, stream, read_key, on_air)
            if recording is not None and rig.tx_state() is not False:
                raise RuntimeError('FreeDV receive not confirmed')
            over_ended = True
            label('l076')
        except Exception:
            LOG.exception('%s over failed with %s', name, version)
            chat_int.show_response(hints.get_hint(root, language, 'm214' if horizon else 'm172'))
            restore_route()
        finally:
            if report_tx:
                report_tx = False
                refresh_reporter(force=True)
            if stream is not None:
                stream.close()
            if (was_listening or over_attempted) and session is None and rig is not None:
                try:
                    receiving = rig.tx_state() is False
                except (OSError, RuntimeError, ValueError):
                    receiving = False
                if receiving:
                    if over_attempted and not over_ended:
                        label('l076')
                    session = start()
                    if session is None:
                        sync_reporting(False)
                        label(off)
                    elif not over_attempted:
                        label(on)
                else:
                    sync_reporting(False)
                    chat_int.show_response(hints.get_hint(root, language, 'm042'))

        return over_attempted

    def start_listening():
        nonlocal session
        session = start()
        if session is not None:
            label(on)

    home()
    if not horizon:
        label('l574' if version == 1 else 'l575')
    try:
        start_listening()
        check_band()
        while True:
            key = read_command(read_key, name)
            if session is not None and not session.active:
                session.close()
                session = None
                sync_reporting(False)
                chat_int.show_response(hints.get_hint(root, language, 'm213' if horizon else 'm149'))
                label(off)
            if key in {'b', ''}:
                if session is not None:
                    session.close()
                    session = None
                chat_int.show_back(root, language)
                return
            if key == 'h':
                help_page('h138' if horizon else 'h116')
            elif key == 'w':
                where_am_i()
            elif key == 'd':
                switch_version(choices[(choices.index(version) + 1) % len(choices)])
            elif key == 's':
                if session is not None:
                    session.close()
                    session = None
                    restore_route()
                    sync_reporting(False)
                    label(off)
                else:
                    start_listening()
            elif key == 'j':
                freedv_reporter.control(root, language, read_key, tune, frequency(),
                                        live_frequency=frequency, selection=filters,
                                        country_region=country_region, select_version=select_reporter_version,
                                        where_am_i=where_am_i, save_filters=save_filters,
                                        horizon_engines=choices if horizon else None)
                home()
            elif key == 'p':
                report_options(yac, root, language, read_key, title=title)
                sync_reporting(session is not None)
            elif key == 't':
                from modules import freedv_preview
                freedv_preview.control(yac, root, language, read_key, version, title=title)
            elif key == 'k':
                transmit()
            elif key == 'x':
                label(on if session is not None else off)
            elif key == 'g':
                bands()
            elif key in '1234567890' and len(key) == 1:
                from modules import freedv_macros

                def pause_audio():
                    nonlocal session
                    if session is None:
                        return False
                    session.close()
                    session = None
                    sync_reporting(False)
                    return True

                def resume_audio():
                    nonlocal session
                    session = start()
                    sync_reporting(session is not None)
                    if session is None:
                        label(off)

                freedv_macros.control(yac, root, language, read_key, version,
                                      key, transmit, pause_audio, resume_audio)
                home()
            else:
                chat_int.show_invalid(root, language)
    finally:
        if reporter is not None:
            reporter.close()
        if session is not None:
            session.close()
        restore_route()
