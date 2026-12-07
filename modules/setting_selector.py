"""Read a setting before accepting an explicit selection change."""
from modules import chat_int, help_int


def control(root, language, choices, current, describe, apply, read_key, watch,
            help_id, *, forward_command=False, top_level=False, exit_commands=()):
    """Browse without writing, then apply the displayed choice once."""
    index = choices.index(current) if current in choices else None
    chat_int.show_response(describe(current))
    while True:
        try:
            key = read_key().casefold()
        except (EOFError, KeyboardInterrupt, RuntimeError, OSError):
            return
        if watch is not None and watch.lost:
            return
        if key in ('\r', '\n'):
            if index is not None and choices[index] != current:
                chat_int.show_response(apply(choices[index]))
            if top_level:
                chat_int.show_back(root, language)
            else:
                chat_int.show_done(root, language)
            return
        if key == 'h':
            chat_int.show_response(help_int.get_help(root, language, help_id))
        elif key in ('.', ',', 'up', 'down'):
            direction = 1 if key in ('.', 'up') else -1
            index = (0 if direction == 1 else len(choices) - 1) if index is None else (
                index + direction) % len(choices)
            chat_int.show_response(describe(choices[index]), movement=True)
        elif key in exit_commands:
            return key
        elif forward_command and key in chat_int.TOP_LEVEL_COMMANDS:
            return key
        elif key:
            chat_int.show_invalid(root, language)


def vfo(yac, root, radio, language, read_key, watch):
    def label(token):
        return yac._read_label(root, language, token, '')

    if radio.protocol == 'CAT' and radio.model_id == '020' and yac.ts480_control.variant(yac, radio) is not None:
        names = ('VFO A', 'VFO B')
        value = yac.ts480_control.vfo(yac, radio)
        if value not in ('0', '1'):
            chat_int.show_response(yac._radio_error(root, radio, language))
            return
        current = int(value)

        def apply(target):
            return yac.ts480_control.select_vfo(yac, root, radio, language, target=str(target))
    elif yac._icom_supported(radio):
        names = yac._icom_profile(radio).get('vfo_labels', ('VFO A', 'VFO B'))
        current = yac._icom_active_vfo(radio)

        def apply(target):
            return yac._icom_select_vfo(root, radio, language, selected=target)
    elif yac._ftx1(radio):
        names = ('Main', 'Sub')
        current = yac._yaesu_vfo_side

        def apply(target):
            yac._yaesu_vfo_side = target
            return names[target]
    else:
        chat_int.show_response(label('l129'))
        return

    from modules import dualwatch
    has_dualwatch = dualwatch.supported(yac, radio)
    while True:
        command = control(root, language, (0, 1), current,
                          lambda target: label('l409') if target is None else names[target],
                          apply, read_key, watch, 'h106' if has_dualwatch else 'h068',
                          exit_commands=('d',) if has_dualwatch else ())
        if command != 'd':
            return
        if dualwatch.control(yac, root, radio, language, read_key, watch) != 'b':
            return
        current = yac._icom_active_vfo(radio)
