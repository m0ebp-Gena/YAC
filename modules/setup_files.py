"""Keyboard controls for private setup backups and restores."""
from configparser import Error
import logging
from zipfile import BadZipFile

from modules import chat_int, help_int, hints, setup_backup

LOG = logging.getLogger('yac')
ENTER = {'\n', '\r'}
FORWARD = {'.', 'up'}
BACKWARD = {',', 'down'}
BACKUP_ERRORS = (OSError, ValueError, Error, BadZipFile, RuntimeError)
MONTHS = {
    'en': 'January February March April May June July August September October November December',
    'de': 'Januar Februar März April Mai Juni Juli August September Oktober November Dezember',
    'es': 'enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre',
    'pl': 'stycznia lutego marca kwietnia maja czerwca lipca sierpnia września października listopada grudnia',
}


def control(app, root, language, read_key):
    """Run Backups until the caller should return to Top Level."""
    folder, downloads = setup_backup.locations()
    logs = False

    def say(message, **values):
        chat_int.show_response(hints.get_hint(root, language, message, **values))

    def show_label(label_id, fallback):
        chat_int.show_response(chat_int.label(root, language, label_id, fallback))

    def help_text():
        chat_int.show_response(help_int.get_help(root, language, 'h104' if logs else 'h103'))

    def next_key():
        return read_key().casefold()

    def confirm(prompt, accept, cancel):
        chat_int.show_response(prompt)
        while True:
            key = next_key()
            if key in accept:
                return True
            if key in cancel:
                return False
            if key == 'h':
                help_text()
                chat_int.show_response(prompt)
            elif key:
                chat_int.show_invalid(root, language)

    def browse(items, describe, info):
        index = 0
        describe(items[index])
        while True:
            key = next_key()
            if key in ENTER:
                return items[index]
            if key == 'b':
                return None
            if key in FORWARD | BACKWARD:
                index = (index + (1 if key in FORWARD else -1)) % len(items)
                describe(items[index])
            elif key == 'h':
                help_text()
                describe(items[index])
            elif key == 'i':
                info(items[index])
            elif key:
                chat_int.show_invalid(root, language)

    def save():
        if logs:
            log = setup_backup.contacts_path()
            if not log.is_file():
                say('m132')
                return False
            path = setup_backup.write_archive(folder, None, log.read_bytes())
        else:
            path = setup_backup.write_archive(folder, setup_backup.snapshot(root))
        LOG.info('Backup saved: %s', path)
        say('m118')
        return True

    def restore():
        paths = setup_backup.candidates(folder, downloads, logs=logs)
        if not paths:
            say('m122')
            return False

        def describe(item):
            label = chat_int.label(root, language, 'l507', 'Backup-{index:02d}')
            chat_int.show_response(label.format(index=item[0]))

        def info(item):
            _, (path, stamp) = item
            location = 'm134' if path.parent == downloads else 'm133'
            month = MONTHS.get(language, MONTHS['en']).split()[stamp.month - 1]
            say('m136', date=f'{stamp.day} {month} {stamp.year}',
                time=stamp.strftime('%H:%M'),
                location=hints.get_hint(root, language, location))

        choices = list(enumerate(paths, start=1))
        while choices:
            selected = browse(choices, describe, info)
            if selected is None:
                return False
            _, (path, _) = selected
            try:
                data, contacts = setup_backup.read_archive(path, include_contacts=logs)
                if (logs and contacts is None) or (not logs and data is None):
                    raise ValueError('Unexpected backup type')
            except BACKUP_ERRORS:
                LOG.exception('Could not read private backup')
                say('m123')
                choices.remove(selected)
                continue
            break
        else:
            return False
        if logs:
            if not confirm(hints.get_hint(root, language, 'm128'), {'y'}, ENTER | {'n', 'b'}):
                return False
            setup_backup.restore_contacts(folder, contacts)
            say('m137')
            return True
        recover = data['machine'] == setup_backup.machine_id()
        setup_backup.restore(app, root, data, recover)
        LOG.info('Settings restored from %s; undo copy saved', path)
        chat_int.show_done(root, language)
        return True

    def undo():
        if not (root / setup_backup.UNDO_FILE).is_file():
            say('m138')
            return False
        if not confirm(chat_int.label(root, language, 'l508', 'Roll Back?'), ENTER, {'b'}):
            return False
        setup_backup.undo_restore(root)
        LOG.info('Last settings restore undone')
        chat_int.show_done(root, language)
        return True

    while True:
        if logs:
            show_label('l506', 'Contact Log')
        else:
            show_label('l505', 'Backups')
        key = next_key()
        try:
            if key == 'b':
                if logs:
                    logs = False
                    continue
                return
            if key == 'h':
                help_text()
            elif key == 's':
                if save():
                    return
            elif key == 'r':
                if restore():
                    return
            elif key == 'l' and not logs:
                logs = True
            elif key == 'u' and not logs:
                if undo():
                    return
            elif key:
                chat_int.show_invalid(root, language)
        except BACKUP_ERRORS:
            LOG.exception('Setup backup operation failed')
            say('m131')
