"""Edit YAC's per-mode tuning step; never change a radio setting."""
from modules import chat_int, help_int


def bounded_step(value, maximum):
    if len(value) <= 3 and value.isascii() and value.isdecimal():
        number = int(value)
        if 1 <= number <= maximum:
            return number
    return None


def edit_bounded_step(yac, root, language, key, current, maximum, watch):
    prompt = chat_int.label(root, language, 'l432', 'Enter Step {value}?')
    chat_int.finish_response()
    try:
        print(prompt.format(value=current), end=' ', flush=True)
        entered = input().strip()
    except (EOFError, KeyboardInterrupt):
        print()
        entered = ''
    if watch.lost:
        return None
    value = bounded_step(entered, maximum)
    if value is None:
        token, fallback = ('l356', 'Invalid') if entered else ('l355', 'Aborted')
        chat_int.show_response(chat_int.label(root, language, token, fallback))
        return None
    yac._set_yac_value(root / 'yac.ini', key, str(value))
    result = chat_int.label(root, language, 'l433', 'Step {value}')
    chat_int.show_response(result.format(value=value))
    return value


def control(yac, root, radio, language, settings):
    def say(token, fallback):
        chat_int.show_response(yac._read_label(root, language, token, fallback))

    while True:
        profile = yac._step_size_key(yac._current_mode(radio))
        if profile is None:
            say('l072', 'NOT Understood.')
            return
        setting_key, mode_name = profile
        chat_int.show_step_size_prompt(root, language, yac._spoken_mode(mode_name, root, language),
                                       yac._step_size_value(settings, setting_key))
        try:
            entered = input().strip()
        except (EOFError, KeyboardInterrupt):
            print()
            say('l355', 'Aborted')
            return
        if entered.casefold() == 'h':
            chat_int.show_response(help_int.get_help(root, language, 'h067'))
            continue
        if not entered:
            say('l355', 'Aborted')
            return
        try:
            value = int(entered)
        except ValueError:
            value = 0
        if not entered.isascii() or not entered.isdecimal() or value <= 0:
            say('l356', 'Invalid')
            return
        yac._set_yac_value(root / 'yac.ini', setting_key, str(value))
        settings[setting_key] = str(value)
        template = yac._read_label(root, language, 'l070', 'Step size {value} Hz applied.')
        chat_int.show_response(template.format(value=value))
        return
