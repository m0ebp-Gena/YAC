"""Country selection for FT8 and FT4 receive review."""

from modules import chat_int, help_int, hints
from modules.name_call_sel import _edit_line


def select(root, language, read_key, current, countries, heard):
    def hint(name):
        return hints.get_hint(root, language, name)

    def label(entity):
        return entity[1] if entity else chat_int.label(root, language, 'l454', 'All countries')

    def ordered(entities):
        return sorted(set(entities), key=lambda entity: (entity[1].casefold(), entity[0]))

    def show_help():
        chat_int.show_response(help_int.get_help(root, language, 'h080'))

    def heard_choices():
        return [None, *ordered(heard())]

    choices = heard_choices()
    position = choices.index(current) if current in choices else None
    context = chat_int.label(root, language, 'l455', 'Country filter')
    chat_int.show_response(f'{context}. {label(current)}.')
    while True:
        key = read_key().casefold()
        if key == 'b':
            chat_int.show_response(chat_int.label(root, language, 'l491'))
            return current
        if not key:
            return current
        if key == 'h':
            show_help()
        elif key == 'a':
            return None
        elif key == 'e':
            chat_int.finish_response()
            print(hint('m030'), flush=True)
            try:
                query = _edit_line(max_length=64).strip().casefold()
            except (EOFError, KeyboardInterrupt):
                continue
            if not query:
                choices = heard_choices()
            else:
                exact = [entity for entity in countries if query in
                         (entity[0].casefold(), entity[1].casefold())]
                matches = ordered(exact or (entity for entity in countries
                                            if query in entity[1].casefold()))
                if not matches:
                    chat_int.show_response(hint('m031'))
                    continue
                choices = matches
            position = 0
            chat_int.show_response(label(choices[position]))
        elif key in ('.', ',', 'up', 'down'):
            if position is None:
                position = 0
            else:
                position = min(len(choices) - 1, max(0, position + (1 if key in ('.', 'up') else -1)))
            chat_int.show_response(label(choices[position]))
        elif key in ('\r', '\n'):
            return current if position is None else choices[position]
        else:
            chat_int.show_invalid(root, language)
