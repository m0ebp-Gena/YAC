"""Accessible ADIF exchange for YAC's contact log."""

from collections import Counter
import logging
from pathlib import Path
import re
import unicodedata

from modules import (audio_setup, chat_int, ft_country, ft_reply, help_int, hints,
                     name_call_sel, nexus_ft8, setup_backup)

LOG = logging.getLogger('yac')
TAG = re.compile(r'<([A-Z0-9_]+)(?::([0-9]{1,7})(?::([A-Z]))?)?>', re.IGNORECASE)
SPACE = re.compile(r'\s*')


def parse(text):
    boundary = re.search(r'<EO[HR]>', text, re.IGNORECASE)
    offset = boundary.end() if boundary and boundary[0].upper() == '<EOH>' else 0
    fields = []
    while (offset := SPACE.match(text, offset).end()) < len(text):
        tag = TAG.match(text, offset)
        if tag is None:
            raise ValueError('Invalid ADIF field')
        name = tag[1].upper()
        offset = tag.end()
        if tag[2] is None:
            if name != 'EOR' or not fields:
                raise ValueError('Invalid ADIF record boundary')
            yield fields
            fields = []
            continue
        end = offset + int(tag[2])
        if end > len(text):
            raise ValueError('Truncated ADIF field')
        fields.append((name, tag[3], text[offset:end]))
        offset = end
    if fields:
        raise ValueError('Missing ADIF record boundary')


def import_records(data):
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('cp1252')
    return list(parse(text))


def identity(fields):
    values = {name: value.strip().upper() for name, _, value in fields}
    call, date, time = (values.get(name, '') for name in ('CALL', 'QSO_DATE', 'TIME_ON'))
    if not call or not date or not time:
        raise ValueError('ADIF contact is missing a callsign, date or time')
    mode = values.get('SUBMODE') or values.get('MODE', '')
    return call, date, time.ljust(6, '0'), values.get('BAND') or values.get('FREQ', ''), mode


def encode_record(fields):
    parts = []
    for name, field_type, value in fields:
        value = unicodedata.normalize('NFKD', value)
        value = ''.join(char for char in value if not unicodedata.combining(char))
        value = value.encode('ascii', 'replace').decode('ascii')
        value = value.replace('\r', ' ').replace('\n', ' ')
        suffix = ':' + field_type.upper() if field_type else ''
        parts.append(f'<{name}:{len(value)}{suffix}>{value}')
    return (''.join(parts) + '<EOR>\n').encode('ascii')


def read_limited(path):
    with path.open('rb') as stream:
        data = stream.read(setup_backup.MAX_CONTACTS + 1)
    if len(data) > setup_backup.MAX_CONTACTS:
        raise ValueError('ADIF file is too large')
    return data


def current_records(folder):
    records = []
    for name in ('YAC.adi', 'pending.adi'):
        path = folder / name
        try:
            records.extend(setup_backup.contact_records(read_limited(path)))
        except FileNotFoundError:
            if name == 'YAC.adi' and (folder / '.log-created').exists():
                raise
    return records


def additions(folder, incoming):
    known = {identity(fields) for record in current_records(folder)
             for fields in parse(record.decode('ascii'))}
    new = []
    for fields in incoming:
        key = identity(fields)
        if key not in known:
            known.add(key)
            new.append(encode_record(fields))
    return new


def choose_path(root, language, *, exporting):
    chat_int.finish_response()
    print(chat_int.label(root, language, 'l602'), flush=True)
    value = name_call_sel._edit_line(max_length=4096).strip().strip('"')
    if not value:
        return None
    path = Path(value).expanduser()
    if exporting and not path.suffix:
        path = path.with_suffix('.adi')
    if not path.is_absolute() or path.suffix.casefold() not in {'.adi', '.adif'}:
        raise ValueError('An absolute ADIF path is required')
    return path


def exchange(root, language, read_key, *, exporting):
    def say(token, **values):
        chat_int.show_response(hints.get_hint(root, language, token, **values))

    try:
        path = choose_path(root, language, exporting=exporting)
        if path is None:
            return
        folder = ft_reply.log_directory()
        log = folder / 'YAC.adi'
        if exporting:
            if path.resolve() in {log.resolve(), (folder / 'pending.adi').resolve()}:
                raise ValueError('Choose a copy outside the active log')
            with ft_reply.contact_log_lock(folder):
                records = list(dict.fromkeys(current_records(folder)))
            data = b'YAC contact log\n<PROGRAMID:3>YAC<EOH>\n' + b''.join(line + b'\n' for line in records)
            if path.exists():
                say('m180')
                if not audio_setup.confirm_save(root, language, read_key, allow_back=True):
                    return
                setup_backup.replace_file(path, data)
            else:
                stream = path.open('xb')
                try:
                    with stream:
                        stream.write(data)
                except OSError:
                    path.unlink(missing_ok=True)
                    raise
            say('m181', count=len(records))
            return

        incoming = import_records(read_limited(path))
        with ft_reply.contact_log_lock(folder):
            new = additions(folder, incoming)
        say('m178', count=len(new), skipped=len(incoming) - len(new))
        if not new or not audio_setup.confirm_save(root, language, read_key, allow_back=True):
            return
        with ft_reply.contact_log_lock(folder):
            if additions(folder, incoming) != new:
                raise ValueError('Contact log changed after import preview')
            old = read_limited(log) if log.exists() else b''
            separator = b'\n' if old and not old.endswith(b'\n') else b''
            data = old + separator + b''.join(new)
            if len(data) > setup_backup.MAX_CONTACTS:
                raise ValueError('Combined contact log is too large')
            setup_backup.replace_file(log, data)
            (folder / '.log-created').touch()
        say('m179', count=len(new))
    except (EOFError, KeyboardInterrupt):
        return
    except (OSError, RuntimeError, ValueError):
        LOG.exception('Contact log exchange failed')
        say('m182')


def show_status(root, language):
    try:
        count = len(set(current_records(ft_reply.log_directory())))
    except (OSError, ValueError):
        LOG.exception('Contact log count unavailable')
        chat_int.show_response(hints.get_hint(root, language, 'm182'))
        return
    chat_int.show_response(hints.get_hint(root, language, 'm183', count=count))


def detail_lines(root, language, bands, records):
    records = set(records)
    counts = Counter()
    entities = set()
    try:
        countries = ft_country.Countries(nexus_ft8.country_file(root))
    except (OSError, UnicodeError):
        LOG.debug('Contact country data unavailable', exc_info=True)
        countries = None

    for record in records:
        data = {name: value.strip().upper() for name, _, value in next(parse(record.decode('ascii')))}
        if band := data.get('BAND'):
            counts[band] += 1
        if countries and (entity := countries.lookup(data.get('CALL', '')))[0]:
            entities.add(entity)

    country_line = (hints.get_hint(root, language, 'm184', count=len(entities)) if countries
                    else hints.get_hint(root, language, 'm186'))
    lines = [hints.get_hint(root, language, 'm183', count=len(records)), country_line]
    for _, _, token, band in bands:
        if count := counts.pop(band.upper(), 0):
            lines.append(hints.get_hint(root, language, 'm185',
                                        band=chat_int.label(root, language, token, band), count=count))
    for band, count in sorted(counts.items()):
        lines.append(hints.get_hint(root, language, 'm185', band=band, count=count))
    return lines


def details(root, language, read_key, bands):
    try:
        lines = detail_lines(root, language, bands, current_records(ft_reply.log_directory()))
    except (OSError, ValueError):
        LOG.exception('Contact log details unavailable')
        chat_int.show_response(hints.get_hint(root, language, 'm182'))
        return
    position = 0
    chat_int.show_response(lines[position])
    while True:
        key = read_key().casefold()
        if key in ('b', ''):
            return
        if key in ('.', ',', 'up', 'down'):
            direction = 1 if key in ('.', 'up') else -1
            position = max(0, min(len(lines) - 1, position + direction))
            chat_int.show_response(lines[position])
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h130'))
        else:
            chat_int.show_invalid(root, language)


def control(root, language, read_key, bands):
    show_status(root, language)
    while True:
        key = read_key().casefold()
        if key in ('b', ''):
            return
        if key in ('i', 'e'):
            chat_int.show_response(chat_int.label(root, language, 'l600' if key == 'i' else 'l601'))
            exchange(root, language, read_key, exporting=key == 'e')
        elif key == 'd':
            details(root, language, read_key, bands)
            show_status(root, language)
        elif key == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h129'))
        else:
            chat_int.show_invalid(root, language)
