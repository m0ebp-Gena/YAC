"""Read, write and restore private YAC setup archives without extracting them."""
import base64
from configparser import ConfigParser
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
import zipfile

from modules import ft_reply, ini_settings, memories

PREFIX = 'YAC-Personal-Backup-'
LOG_PREFIX = 'YAC-Log-'
UNDO_FILE = '.restore-undo.json'
MANIFEST = 'setup.json'
CONTACTS = 'contacts.adi'
MAX_SETUP = 2 * 1024 * 1024
MAX_CONTACTS = 64 * 1024 * 1024
PORTABLE = {
    'call', 'name', 'lang', 'region', 'ft_grid', 'ft_distance', 'ft_distance_unit',
    'step_ssb', 'step_cw', 'step_am', 'step_fm', 'af_gain_step', 'rf_gain_step',
    'repeater_offset_10m_hz', 'repeater_offset_6m_hz', 'repeater_offset_2m_hz',
    'repeater_offset_70cm_hz', 'repeater_offset_23cm_hz', memories.KEY,
}
ALSA_OUTPUT = re.compile(r'plughw:CARD=[A-Za-z0-9_-]+,DEV=[0-9]+')
ADIF_FIELD = re.compile(rb'<[A-Z0-9_]+:([0-9]{1,7})(?::[A-Z])?>', re.IGNORECASE)


def locations(log_directory=None):
    log_directory = log_directory or ft_reply.log_directory()
    return log_directory.parent / 'Backups', Path.home() / 'Downloads'


def machine_id():
    node = platform.node()
    if sys.platform == 'linux':
        try:
            node = Path('/etc/machine-id').read_text(encoding='ascii').strip() or node
        except OSError:
            pass
    return hashlib.sha256(f'{sys.platform}:{node}'.encode()).hexdigest()


def pi_preferences():
    return Path.home() / '.config/yac/piper.ini'


def parser(path):
    config = ConfigParser(interpolation=None)
    config.read(path, encoding='utf-8-sig')
    return config


def contacts_path():
    return ft_reply.log_directory() / 'YAC.adi'


def contact_records(data):
    if len(data) > MAX_CONTACTS:
        raise ValueError('Contact log is too large')
    records = [line.strip() for line in data.splitlines() if line.strip()]
    for record in records:
        offset = 0
        end = len(record) - 5
        while offset < end:
            field = ADIF_FIELD.match(record, offset, end)
            if field is None:
                raise ValueError('Invalid ADIF record')
            offset = field.end() + int(field[1])
        if offset <= 0 or offset != end or record[end:].upper() != b'<EOR>':
            raise ValueError('Invalid ADIF record boundary')
    return records


def snapshot(root):
    settings = ini_settings.read_settings(root / 'yac.ini')
    data = {
        'format': 1, 'kind': 'personal', 'platform': sys.platform,
        'machine': machine_id(),
        'settings': {name: value for name, value in settings.items() if name in PORTABLE},
    }
    if sys.platform == 'linux':
        output = parser(pi_preferences()).get('piper', 'device', fallback='')
        if ALSA_OUTPUT.fullmatch(output):
            data['speech_output'] = output
    validate(data)
    return data


def validate(data):
    if (not isinstance(data, dict) or data.get('format') != 1
            or data.get('kind') != 'personal'
            or data.get('platform') not in {'linux', 'darwin', 'win32'}
            or not isinstance(data.get('machine'), str)):
        raise ValueError('Unsupported YAC backup')
    settings = data.get('settings')
    if not isinstance(settings, dict) or not set(settings) <= PORTABLE:
        raise ValueError('Invalid backup settings')
    for name, value in settings.items():
        if (not isinstance(value, str) or any(c in value for c in '\r\n\x00')
                or (name != memories.KEY and len(value) > 256)):
            raise ValueError('Invalid setting value')
    if settings.get('lang', '') not in ini_settings.LANGUAGES | {''}:
        raise ValueError('Invalid language')
    if settings.get('region', '1') not in {'1', '2', '3'} or len(settings.get('call', '')) > 10:
        raise ValueError('Invalid station settings')
    memories.read_bookmarks(settings.get(memories.KEY, '[]'))
    output = data.get('speech_output', '')
    if not isinstance(output, str) or (output and not ALSA_OUTPUT.fullmatch(output)):
        raise ValueError('Invalid speech output')


def write_archive(folder, data, contacts=None, *, recovery=False):
    if (data is None) == (contacts is None):
        raise ValueError('Expected one backup type')
    manifest = b'' if data is None else json.dumps(data, ensure_ascii=False).encode('utf-8')
    if len(manifest) > MAX_SETUP:
        raise ValueError('Setup is too large')
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y-%m-%d-%H%M%S-%f')
    prefix = LOG_PREFIX if data is None else PREFIX
    name = prefix + ('Before-Restore-' if recovery else '') + stamp + '.zip'
    path = folder / name
    with path.open('xb') as stream:
        try:
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
                if manifest:
                    archive.writestr(MANIFEST, manifest)
                if contacts is not None:
                    archive.writestr(CONTACTS, contacts)
            stream.flush()
            os.fsync(stream.fileno())
            read_archive(path)
        except BaseException:
            stream.close()
            path.unlink()
            raise
    return path


def read_archive(path, *, include_contacts=True):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if sorted(names) not in ([MANIFEST], [CONTACTS], [CONTACTS, MANIFEST]):
            raise ValueError('Unexpected backup contents')
        data = None
        if MANIFEST in names:
            if archive.getinfo(MANIFEST).file_size > MAX_SETUP:
                raise ValueError('Setup is too large')
            data = json.loads(archive.read(MANIFEST))
            validate(data)
        contacts = None
        if include_contacts and CONTACTS in names:
            if archive.getinfo(CONTACTS).file_size > MAX_CONTACTS:
                raise ValueError('Contact log is too large')
            contacts = archive.read(CONTACTS)
            contact_records(contacts)
        return data, contacts


def candidates(folder, downloads, *, logs=False):
    paths = {}
    for directory in (folder, downloads):
        if directory.is_dir():
            for path in directory.glob('YAC-*.zip'):
                if not path.name.startswith((PREFIX, LOG_PREFIX)) or not path.is_file() or path.is_symlink():
                    continue
                if logs and path.name.startswith(PREFIX):
                    try:
                        with zipfile.ZipFile(path) as archive:
                            if CONTACTS not in archive.namelist():
                                continue
                    except (OSError, zipfile.BadZipFile):
                        continue
                elif not logs and path.name.startswith((LOG_PREFIX, PREFIX + 'Before-Restore-')):
                    continue
                match = re.search(r'\d{4}-\d{2}-\d{2}-\d{6}-\d{6}\.zip$', path.name)
                try:
                    stamp = datetime.strptime(match[0][:-4], '%Y-%m-%d-%H%M%S-%f') if match else None
                except ValueError:
                    stamp = None
                paths[path] = stamp or datetime.fromtimestamp(path.stat().st_mtime)
    return sorted(paths.items(), key=lambda item: (item[1], str(item[0])), reverse=True)


def replace_file(path, content):
    if path.is_symlink():
        raise OSError('Refusing to replace a linked settings file')
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def apply_settings_changes(changes, originals):
    applied = []
    try:
        for path, content in changes.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                replace_file(path, content)
            applied.append(path)
    except OSError:
        for path in reversed(applied):
            if originals[path] is None:
                path.unlink()
            else:
                replace_file(path, originals[path])
        raise


def read_originals(paths):
    if any(path.is_symlink() for path in paths):
        raise OSError('Refusing to replace a linked settings file')
    return {path: path.read_bytes() if path.exists() else None for path in paths}


def restore(app, root, data, recover):
    """Restore portable settings and replace the undo copy after a successful restore."""
    validate(data)
    ini = root / 'yac.ini'
    text = ini.read_text(encoding='utf-8-sig') if ini.exists() else ''
    settings = dict(data['settings'])
    settings.setdefault(memories.KEY, '[]')
    for key, value in settings.items():
        text = app._with_yac_value(text, key, value)
    changes = {ini: text.encode()}
    output = data.get('speech_output')
    if recover and data['platform'] == sys.platform == 'linux' and output and pi_preferences().is_file():
        from modules.pi_audio_output import playback_devices
        if output in playback_devices():
            from io import StringIO
            config = parser(pi_preferences())
            if not config.has_section('piper'):
                config.add_section('piper')
            config['piper']['device'] = output
            stream = StringIO()
            config.write(stream)
            changes[pi_preferences()] = stream.getvalue().encode()
    undo_path = root / UNDO_FILE
    originals = read_originals((*changes, undo_path))
    checkpoint = {
        path.name: None if originals[path] is None else base64.b64encode(originals[path]).decode('ascii')
        for path in changes
    }
    encoded = json.dumps(checkpoint).encode('ascii')
    if len(encoded) > MAX_SETUP:
        raise ValueError('Undo copy is too large')
    changes[undo_path] = encoded
    apply_settings_changes(changes, originals)


def undo_restore(root):
    undo_path = root / UNDO_FILE
    if undo_path.is_symlink() or undo_path.stat().st_size > MAX_SETUP:
        raise ValueError('Invalid undo copy')
    encoded = undo_path.read_bytes()
    checkpoint = json.loads(encoded)
    targets = {'yac.ini': root / 'yac.ini'}
    if sys.platform == 'linux':
        targets['piper.ini'] = pi_preferences()
    if (not isinstance(checkpoint, dict) or 'yac.ini' not in checkpoint
            or not set(checkpoint) <= targets.keys()
            or any(value is not None and not isinstance(value, str) for value in checkpoint.values())):
        raise ValueError('Invalid undo copy')
    changes = {targets[key]: None if value is None else base64.b64decode(value, validate=True)
               for key, value in checkpoint.items()}
    changes[undo_path] = None
    originals = read_originals(changes)
    if originals[undo_path] != encoded:
        raise OSError('Undo copy changed')
    apply_settings_changes(changes, originals)


def restore_contacts(folder, contacts):
    log = contacts_path()
    if log.is_symlink():
        raise OSError('Refusing to replace a linked contact log')
    original = log.read_bytes() if log.is_file() else b''
    existing = contact_records(original)
    known = set(existing)
    additions = list(dict.fromkeys(record for record in contact_records(contacts) if record not in known))
    if not additions:
        return
    separator = b'\n' if original and not original.endswith(b'\n') else b''
    merged = original + separator + b''.join(record + b'\n' for record in additions)
    contact_records(merged)
    if original:
        write_archive(folder, None, original, recovery=True)
    replace_file(log, merged)
