"""Select and save the operating region."""
from modules import region_plan, setting_selector


def control(yac, root, language, read_key, watch=None):
    path = root / 'yac.ini'
    current = region_plan.selected(yac._read_settings(path))

    def describe(value):
        return yac._read_label(root, language, 'l368', '').format(value=value)

    def apply(target):
        yac._set_yac_value(path, 'region', str(target))
        return describe(target)

    setting_selector.control(root, language, (1, 2, 3), current, describe, apply,
                             read_key, watch, 'h034')
