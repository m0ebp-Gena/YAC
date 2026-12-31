"""Shared read-only hardware trial menu."""


def control(app, root, radio, language, key, read_key, watch, decoders, *, topic):
    """Keep the trial out of all normal radio and decoder control menus."""
    from modules import chat_int, help_int
    if key in ('w', 'v'):
        return app._dispatch(root, radio, language, key, None)
    if key == 'h':
        help_int.show_paged(root, language, help_int.get_help(root, language, topic), read_key)
        return app._read_label(root, language, 'l207', '')
    if key in ('s', 'd'):
        settings = key == 's'
        chat_int.show_response(app._read_label(root, language, 'l068' if settings else 'l272', ''))
        subkey = read_key().casefold()
        if settings and subkey == 'j':
            app._debug_control(root, language, read_key, watch)
            return None
        if not settings and subkey == 'v':
            decoders.verify_decoders(read_key)
        elif subkey not in ('b', ''):
            chat_int.show_response(app._read_label(root, language, 'l620', 'Read Only'))
        return app._read_label(root, language, 'l207', '')
    return app._read_label(root, language, 'l620', 'Read Only')
