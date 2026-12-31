"""Stage the optional FreeDV and Horizon downloads from tested platform builds."""
import argparse
import io
from hashlib import sha256
from pathlib import Path
import tarfile
import zipfile

from modules import freedv_update as voice
from modules.ft_engine_update import check_engine_binary
from update_yac import MAX_ARCHIVE


def read_kit(target, kit):
    expected = set(voice.files(target))
    with tarfile.open(kit, 'r:gz') as source:
        payload = {}
        for item in source:
            if not item.name.startswith(('freedv/', 'horizon/')) or item.isdir():
                continue
            name = item.name.removeprefix('freedv/')
            if not item.isfile() or name not in expected or name in payload:
                raise ValueError(f'Unexpected voice file: {item.name}')
            payload[name] = source.extractfile(item).read()
    return payload


def windows_files(archive, folder):
    target = 'windows-x86_64'
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    for name in voice.horizon_files(target):
        leaf = Path(name).name
        if leaf == 'nora2-LICENSE.txt' and not (folder / leaf).exists():
            leaf = 'Nora-LICENSE.txt'
        contents[name] = (folder / leaf).read_bytes()
    return contents


def package(target, contents, output):
    names = voice.files(target)
    if set(contents) != set(names) or not all(contents.values()):
        raise ValueError(f'{target}: missing or extra files: {set(names) ^ set(contents)}')
    for mode, expected in voice.MODEL_DIGESTS.items():
        if sha256(contents['horizon/' + mode + '.bin']).hexdigest() != expected:
            raise ValueError(f'Incorrect model for {mode}')
    for name in voice.tools(target):
        check_engine_binary(io.BytesIO(contents[name]), target)
    path = output / voice.asset_name(target)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name in voice.tools(target) else 0o100644) << 16
            archive.writestr(entry, contents[name], compress_type=zipfile.ZIP_DEFLATED)
    if path.stat().st_size > MAX_ARCHIVE:
        raise ValueError('Voice archive exceeds updater download limit.')
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() or any(archive.read(n) != contents[n] for n in names):
            raise ValueError('Voice package verification failed')
    digest = sha256(path.read_bytes()).hexdigest()
    path.with_suffix('.zip.sha256').write_text(digest + '  ' + path.name + '\n', encoding='ascii')
    print(path.name, path.stat().st_size, 'bytes', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=voice.LIBRARIES)
    parser.add_argument('kit', type=Path, help='Platform engine tarball, or Windows FreeDV ZIP')
    parser.add_argument('--horizon', type=Path, help='Windows Horizon folder with models and licences')
    args = parser.parse_args()
    output = Path(__file__).resolve().parent / 'builds/.work/packages'
    output.mkdir(exist_ok=True, parents=True)
    if args.target.startswith('windows-'):
        if not args.horizon:
            parser.error('Supply the Windows Horizon folder')
        payload = windows_files(args.kit, args.horizon)
    else:
        payload = read_kit(args.target, args.kit)
    package(args.target, payload, output)
