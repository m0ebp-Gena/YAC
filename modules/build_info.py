"""Read the build identity recorded by YAC and its add-on installers."""
from datetime import date
import json
import re
from urllib.parse import urlparse

RELEASE_TAG = re.compile(r'v\d+(?:-beta)?-(\d{4}-\d{2}-\d{2})(-r\d+)?')


def release_details(tag):
    match = RELEASE_TAG.fullmatch(tag) if isinstance(tag, str) else None
    if match:
        try:
            build_date = date.fromisoformat(match[1])
        except ValueError:
            return ''
        revision = f' {match[2][1:]}' if match[2] else ''
        return f'{build_date}{revision}'
    return ''


def build_metadata(root):
    try:
        metadata = json.loads((root / 'release.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return metadata if isinstance(metadata, dict) else {}


def yac_version(root, version):
    metadata = build_metadata(root)
    details = release_details(metadata.get('tag'))
    candidate = metadata.get('release_candidate')
    name = f'{version} {details}' if details else version
    return f'{name} RC{candidate}' if type(candidate) is int and candidate > 0 else name


def private_build(root):
    metadata = build_metadata(root)
    initials = metadata.get('private_for')
    details = release_details(metadata.get('tag'))
    if not details or not isinstance(initials, str) or not re.fullmatch(r'[A-Z]{1,4}', initials):
        return ''
    built = date.fromisoformat(details.partition(' ')[0])
    return f'Private {built.day} {built:%b %Y} {initials}'


def release_tag_from_url(url):
    parts = urlparse(url).path.split('/')
    if len(parts) == 7 and parts[3:5] == ['releases', 'download'] and release_details(parts[5]):
        return parts[5]
    return ''


def record_bundle_release(folder, asset):
    tag = release_tag_from_url(asset.get('browser_download_url', ''))
    if tag:
        (folder / '.yac-release').write_text(tag + '\n', encoding='ascii')


def bundle_version(binary):
    try:
        return release_details((binary.parent / '.yac-release').read_text(encoding='ascii').strip())
    except (OSError, ValueError):
        # Older installs recorded the URL only when GitHub provided no digest.
        try:
            marker = (binary.parent / '.yac-bundle').read_text(encoding='utf-8').strip()
            return release_details(release_tag_from_url(marker))
        except (OSError, ValueError):
            return ''
