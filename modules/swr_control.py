"""Spot SWR checks and operator-stopped tuning with verified RX restoration."""
import logging
import statistics
import time

from modules import chat_int, help_int, hints, power_control, region_plan, split_control, swr_radio

LOG = logging.getLogger('yac')
TRANSMIT_SECONDS = 2.5
ERRORS = (OSError, RuntimeError, ValueError, KeyError, TypeError,
          split_control.Unavailable, split_control.CommandFileError)


class Measurement:
    def __init__(self, backend):
        self.backend = backend
        self.journal = []
        self.possible_tx = False
        self.original = {}
        self.changed = False

    def change(self, field, value):
        before = self.backend.read(field)
        if before != value:
            self.changed = True
            self.journal.append((field, before))
            self.backend.write(field, value)

    def restore(self):
        b = self.backend
        # Never restore a user's potentially high power while TX is uncertain.
        if self.possible_tx:
            for attempt in range(2):
                try:
                    b.tx(False)
                    self.possible_tx = False
                    break
                except (KeyboardInterrupt, *ERRORS):
                    LOG.exception('SWR receive request failed')
            if self.possible_tx:
                return 'l374'
        elif self.journal and b.tx_state() is not False:
            return 'l374'
        if not self.changed:
            return None
        # Leave the journal intact until everything is verified. A rejected
        # restoration remains retryable through g, including after reconnect.
        while self.journal:
            field, value = self.journal[-1]
            try:
                if b.tx_state() is not False:
                    return 'l374'
                b.write(field, value)
            except (KeyboardInterrupt, *ERRORS):
                LOG.exception('SWR restoration failed field=%s', field)
                return 'l373'
            self.journal.pop()
        for field, value in self.original.items():
            try:
                if b.tx_state() is not False:
                    return 'l374'
                if b.read(field) != value:
                    b.write(field, value)
            except (KeyboardInterrupt, *ERRORS):
                LOG.exception('SWR original setting not restored field=%s', field)
                return 'l373'
        self.changed = False
        return None


def recover(radio):
    pending = getattr(radio, '_swr_pending', None)
    if pending is None:
        return None
    try:
        error = pending.restore()
    except (KeyboardInterrupt, *ERRORS):
        LOG.exception('SWR recovery failed')
        error = 'l373'
    if error is None:
        radio._swr_pending = None
    return error


class _TuneComplete(Exception):
    """Wake the timed keyboard reader so the caller can release PTT."""


def _tune_samples(rig, read_key, deadline, clock, watch, target):
    """Keep only the last three samples. A relay search can change SWR."""
    samples = []
    next_sample = clock() + 0.5

    def poll():
        nonlocal next_sample
        if watch is not None and watch.lost:
            raise swr_radio.Unavailable('Lost connection while tuning')
        if clock() >= deadline:
            raise _TuneComplete
        if clock() < next_sample:
            return
        if (rig.read('frequency') != rig.context_hz or rig.read('mode') != rig.measurement_mode()
                or int(rig.read('power')) != target):
            raise swr_radio.Invalid('Tuning context changed')
        if clock() >= deadline:
            raise _TuneComplete
        reading = rig.sample()
        if clock() >= deadline:
            raise _TuneComplete
        samples.append(reading)
        del samples[:-3]
        next_sample = clock() + 0.4

    try:
        while True:
            poll()
            if read_key(poll).casefold() in {'x', 'b', ''}:
                break
    except _TuneComplete:
        pass
    return samples


def measure(yac, root, radio, language, *, clock=time.monotonic, sleep=time.sleep,
            read_key=None, tune=False, watch=None, expected_power=None):
    label = lambda token, **values: yac._read_label(root, language, token, '').format(**values)
    def message(code):
        return hints.get_hint(root, language, code)

    pending_error = recover(radio)
    if pending_error:
        return label(pending_error)
    try:
        b = swr_radio.Radio(yac, root, radio)
    except swr_radio.Unsupported:
        return label('l129')
    except ERRORS:
        return label('l372')
    try:
        hz = b.context()
        b.context_hz = hz
        if tune and (read_key is None or not b.spec.get('tune_hf_seconds') or not 1_800_000 <= hz < 30_000_000):
            return label('l129')
        region = region_plan.selected(yac._read_settings(root / 'yac.ini'))
        margin = b.spec.get('frequency_margin_hz', 0)
        # G G and G T are operator-started carriers. Check the entire
        # model's margin, even when the generic plan has no 60 m entry.
        sixty = region_plan.on_60m(hz)
        if sixty:
            low, high = region_plan.BAND_60M
            allowed = low <= hz - margin and hz + margin < high
        else:
            allowed = all(region_plan.contains(root, region, frequency)
                          for frequency in (hz - margin, hz, hz + margin))
        if not allowed:
            LOG.info('SWR blocked by YAC plan hz=%s margin=%s region=%s tune=%s', hz, margin, region, tune)
            return message('m217' if tune else 'm218')
        if not any(low <= hz - margin and hz + margin < high
                   for low, high in b.spec['transmit_ranges_hz']):
            LOG.info('SWR blocked by model range hz=%s margin=%s tune=%s', hz, margin, tune)
            return message('m219')
        if b.tx_state() is not False:
            return label('l374')
        original = {name: b.read(name) for name in ('mode', 'frequency', 'power')}
        if b.spec.get('operator_power'):
            native = int(original['power'])
            if not 0 <= native <= 255 or (expected_power is not None and native != expected_power):
                return message('m220')
    except split_control.ClarifierActive as error:
        if read_key is not None:
            from modules import offset_control
            offset_control.offer_offset_off(yac, root, radio, language, error, read_key, b.tx_state)
            return None
        return message('m221')
    except (swr_radio.Invalid, split_control.Unavailable) as exc:
        LOG.info('SWR preflight blocked: %s', exc)
        return message('m221')
    except ERRORS:
        return label('l372')

    if sixty:
        chat_int.show_response(message('m215'))
        if b.spec.get('operator_power'):
            watts = power_control.native_to_watts(b.power, native)
            if watts > 100:
                chat_int.show_response(hints.get_hint(root, language, 'm216', watts=f'{watts:.1f}'))

    transaction = Measurement(b)
    transaction.original = original
    radio._swr_pending = transaction
    unavailable = label('l372')
    result = unavailable
    started = False
    try:
        # Journal extra originals before changing mode. Mode-specific slots
        # are captured again by change() after selecting the carrier mode.
        for field in dict.fromkeys((*b.spec.get('prepare', {}), *b.spec.get('mode_snapshot_fields', {}))):
            allowed_modes = b.spec.get('mode_snapshot_fields', {}).get(field)
            if allowed_modes is None or original['mode'] in allowed_modes:
                transaction.original[field] = b.read(field)
        if 'vox' in b.spec.get('prepare', {}):
            transaction.change('vox', b.spec['prepare']['vox'])
        for field in b.spec.get('mode_snapshot_fields', {}):
            if field in transaction.original:
                # Restore a mode's independent DATA flag only after restoring
                # that mode. AM's own flag is journalled separately below.
                transaction.journal.append((field, transaction.original[field]))
                transaction.changed = True
        # Frequency is restored after the mode, but before re-enabling VOX.
        transaction.journal.append(('frequency', original['frequency']))
        transaction.changed = True
        transaction.change('mode', b.measurement_mode())
        if radio.model_id == '019':
            # On CW, VX controls break-in. Check it again in the test mode
            # and journal any change before returning to the original mode.
            transaction.change('vox', b.spec['prepare']['vox'])
        # Mode changes can shift a displayed frequency on some radios.
        if int(b.read('frequency')) != hz:
            b.write('frequency', original['frequency'])
        for field, value in b.spec.get('prepare', {}).items():
            if field != 'vox':
                transaction.change(field, value)
        if b.spec.get('operator_power'):
            # A change of mode must not silently select a different power.
            target = int(original['power'])
        else:
            target = b.power_value(b.watts(hz))
            transaction.change('power', target)
        # Fresh readback, not a frequency saved before an operator changed VFO.
        if b.context() != hz or b.read('mode') != b.measurement_mode() or int(b.read('power')) != target:
            raise swr_radio.Invalid('Measurement context changed')
        chat_int.show_response(label('l630' if tune else 'l377'))
        if (watch is not None and watch.lost) or b.tx_state() is not False:
            raise swr_radio.Invalid('Receive not confirmed before keying')
        transaction.possible_tx = True
        deadline = clock() + (b.spec['tune_hf_seconds'] if tune else TRANSMIT_SECONDS)
        b.tx(True)
        started = True
        if tune:
            samples = _tune_samples(b, read_key, deadline, clock, watch, target)
            # Release before formatting results or speaking. Keep restoration retryable.
            b.tx(False)
            transaction.possible_tx = False
        else:
            sleep(max(0, min(b.spec.get('settle_seconds', 0.2), deadline - clock())))
            samples = []
            # Never extend the transmit window to chase an absent reading.
            # A serial timeout can delay a stop; the finally path always requests RX.
            while clock() < deadline and len(samples) < b.spec.get('sample_count', 3):
                sleep(min(b.spec.get('sample_interval_seconds', 0.15), max(0, deadline - clock())))
                if clock() >= deadline:
                    break
                if int(b.read('frequency')) != hz:
                    raise swr_radio.Invalid('Frequency changed during measurement')
                if clock() >= deadline:
                    break
                sample = b.sample()
                if clock() >= deadline:
                    break
                samples.append(sample)
        if len(samples) >= 2 and b.spec.get('raw_dots'):
            dots = [value for value, _, _ in samples]
            if max(dots) - min(dots) <= 1:
                result = label('l527', value=max(dots))
        elif len(samples) >= 2:
            if b.spec.get('operator_power'):
                result = label('l631')
            value = statistics.median(item[0] for item in samples)
            over = sum(item[1] for item in samples) >= 2
            if max(item[0] for item in samples) - min(item[0] for item in samples) <= max(0.2, value * 0.1):
                displayed = f'{value:.1f}'
                ratio = float(displayed)
                result = label('l376' if over else 'l375', value=displayed)
                low_rf = [watts for _, _, watts in samples if watts is not None]
                if low_rf:
                    result += '. ' + hints.get_hint(root, language, 'm145', power=f'{min(low_rf):.1f}')
                elif ratio <= 1.5 and not over:
                    if ratio == 1.0:
                        result = label('l397')
                    result += '. ' + hints.get_hint(root, language, 'm003')
                if ratio >= 2.5 or over:
                    result += '. ' + hints.get_hint(root, language, 'm002')
        if not tune and result != unavailable and result != label('l631'):
            sleep(max(0, deadline - clock()))
        LOG.debug('SWR model=%s frequency=%s native_power=%s samples=%s',
                  radio.model_id, hz, target, samples)
    except (EOFError, KeyboardInterrupt):
        result = label('l355')
    except swr_radio.TXRefused:
        LOG.exception('SWR TX refused at %s Hz', hz)
        result = message('m222')
    except swr_radio.Invalid as exc:
        LOG.info('SWR stopped at %s Hz: %s', hz, exc)
        result = message('m224')
    except ERRORS:
        LOG.exception('SWR measurement failed at %s Hz', hz)
        if transaction.possible_tx and not started:
            result = message('m223')
    finally:
        error = recover(radio)
        if error:
            result = label(error)
    if tune and started and error is None:
        chat_int.show_response(label('l076'))
    return result


def control(yac, root, radio, language, read_key, watch=None):
    say = lambda token: chat_int.show_response(yac._read_label(root, language, token, ''))
    say('l370')
    if getattr(radio, '_swr_pending', None) is not None:
        error = recover(radio)
        if error:
            say(error)
            chat_int.show_back(root, language)
            return
    try:
        spec = swr_radio.profile(root, radio)
        ranges = spec['transmit_ranges_hz']
    except ERRORS:
        ranges = ()
        spec = {}
    if ranges and min(low for low, _ in ranges) < 30_000_000 and max(high for _, high in ranges) == 54_000_000:
        chat_int.show_response(hints.get_hint(root, language, 'm140'))
    chat_int.show_response(hints.get_hint(root, language, 'm001'))
    chat_int.show_response(hints.get_hint(root, language, 'm144'))
    prompt = 'l629' if spec.get('tune_hf_seconds') else 'l371'
    expected_power = None
    if spec.get('operator_power'):
        try:
            backend = swr_radio.Radio(yac, root, radio)
            expected_power = int(backend.read('power'))
            if not 0 <= expected_power <= 255:
                raise ValueError('Invalid power setting')
            watts = round(power_control.native_to_watts(backend.power, expected_power))
            chat_int.show_response(yac._read_label(root, language, 'l119', '').format(value=watts))
        except ERRORS:
            say('l372')
            chat_int.show_back(root, language)
            return
        chat_int.show_response(hints.get_hint(root, language, 'm201'))
    say(prompt)
    while True:
        try:
            key = read_key().casefold()
        except (EOFError, KeyboardInterrupt):
            error = recover(radio)
            if error:
                say(error)
            chat_int.show_done(root, language)
            return
        if watch is not None and watch.lost:
            return
        if key == 'g' or (key == 't' and spec.get('tune_hf_seconds')):
            result = measure(yac, root, radio, language, read_key=read_key,
                             tune=key == 't', watch=watch, expected_power=expected_power)
            if result is not None:
                chat_int.show_response(result)
            if watch is not None and watch.lost:
                return
            say(prompt)
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h035'))
        elif key == 'b':
            error = recover(radio)
            if error:
                say(error)
            chat_int.show_back(root, language)
            return
        elif key:
            chat_int.show_invalid(root, language)
