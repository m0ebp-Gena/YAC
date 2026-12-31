"""Package the portable Python source for Linux and macOS testing."""
import argparse
from datetime import date
from pathlib import Path
import zipfile
import hashlib
import json
from modules.build_outputs import publish
from modules.ft_engine_update import check_engine_header, hamlib_files
from modules.nexus_ft8 import BUNDLED_ENGINES, BUNDLED_WSPR_ENGINES, COUNTRY_DATA
from modules.package_layout import documents
import shutil

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--date", default=date.today().isoformat())
parser.add_argument("--stage-only", action="store_true", help="Create a checked local package without rotating release artifacts")
parser.add_argument('--revision', type=int, default=0, help='Same-day release revision')
parser.add_argument('--tag', help='GitHub release tag to record in the package')
parser.add_argument('--private-for', help='Tester initials for a private staged build')
parser.add_argument('--stage-dir', default='builds/.work/packages', help='Local staging folder within builds/.work')
parser.add_argument('--nexus-linux-arm64', type=Path, help='Include a verified Linux ARM64 engine in a local test package')
parser.add_argument('--nexus-linux-arm64-wspr', type=Path, help='Include a verified Linux ARM64 FT8, FT4 and WSPR engine')
parser.add_argument('--nexus-linux-x86_64', type=Path, help='Include a verified Linux x64 FT8, FT4 and WSPR engine')
parser.add_argument('--nexus-macos-arm64', type=Path, help='Include a verified Apple Silicon engine in a local test package')
parser.add_argument('--hamlib-dir', type=Path, help='Bundle Hamlib for the single included engine')
args = parser.parse_args()
if args.revision < 0:
    parser.error('revision must be nonnegative')
if args.nexus_linux_arm64 and args.nexus_linux_arm64_wspr:
    parser.error('choose one Linux ARM64 engine')
engines = {target: path for target, path in (('linux-arm64', args.nexus_linux_arm64_wspr or args.nexus_linux_arm64),
                                           ('linux-x86_64', args.nexus_linux_x86_64),
                                           ('macos-arm64', args.nexus_macos_arm64)) if path is not None}
if engines and not args.stage_only:
    parser.error('bundled test engines require --stage-only')
if args.hamlib_dir and len(engines) != 1:
    parser.error('--hamlib-dir requires exactly one bundled engine')
bundle_paths = dict(BUNDLED_ENGINES)
if args.nexus_linux_arm64_wspr:
    bundle_paths['linux-arm64'] = BUNDLED_WSPR_ENGINES['linux-arm64']
for target, engine in engines.items():
    with engine.open('rb') as stream:
        check_engine_header(stream.read(20), target)
release_suffix = '-r' + str(args.revision) if args.revision else ''
date.fromisoformat(args.date)
folder = "yac-mac-linux-" + args.date + release_suffix
files = [root / name for name in (
    "LICENSE", "COPYING", "changelog.txt", "update_yac.py", "yac.py", "install-yac.sh", "install_yac.py", "requirements.txt", "requirements-decoders.txt",
    "doc/decoder-controls.md", "doc/CWKit-LICENSE.txt",
    "doc/AUDIO-LICENSES.txt",
    "pi/piper-launcher.py",
    "experiments/freedv/record-receive.sh",
    "doc/split-controls.md", "doc/antenna-controls.md", "doc/tuner-controls.md",
    "yac.ini.example", "error-codes.txt",
    "doc/ic-7600-support.md", "doc/ic-9700-support.md",
    "doc/filter-controls.md",
    "doc/ts-480-support.md",
    "doc/mic-gain.md", "doc/speech-processor.txt", "doc/settings-controls.md", "doc/swr-controls.txt",
)]
files.extend(path for path in (root / 'doc').iterdir()
             if path.is_file() and path.suffix in {'.md', '.html'})
release_details = root / 'doc' / ('in-this-release-' + args.date + '.txt')
if release_details.is_file():
    files.append(release_details)
files = list(set(files))
for directory in [root / "modules", root / "rad_cmds", root / "doc/supported-radios", *(root / "lang" / language for language in ("en", "de", "pl", "es"))]:
    files.extend(path for path in directory.rglob("*") if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc")
if not engines:
    files = [path for path in files if not path.is_relative_to(root / COUNTRY_DATA)]
staging = (root / args.stage_dir).resolve()
if not staging.is_relative_to((root / 'builds/.work').resolve()):
    parser.error('Use a staging folder under builds/.work')
if args.stage_dir != 'builds/.work/packages' and not args.stage_only:
    parser.error('A separate staging folder requires --stage-only')
if args.private_for and (not args.stage_only or not args.private_for.isascii()
                         or not args.private_for.isalpha() or not args.private_for.isupper()
                         or len(args.private_for) > 4 or args.stage_dir == 'builds/.work/packages'):
    parser.error('Use one to four uppercase initials, --stage-only and a separate --stage-dir')
staging.mkdir(parents=True, exist_ok=True)
archive = staging / (folder + '.zip')
with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
    metadata = {'tag': args.tag or 'v001-' + args.date + release_suffix, 'published_at': args.date + 'T00:00:00Z'}
    if args.private_for:
        metadata['private_for'] = args.private_for
    package.writestr(folder + '/release.json', json.dumps(metadata))
    for target, engine in engines.items():
        bundled = bundle_paths[target]
        entry = zipfile.ZipInfo(folder + '/' + bundled.as_posix())
        entry.external_attr = 0o100755 << 16
        entry.compress_type = zipfile.ZIP_DEFLATED
        package.writestr(entry, engine.read_bytes())
        jimmy = root / 'builds/.work/nexus-channel/JimmyNext'
        for name, notice in (
            ('Jimmy-Next-LICENSE.txt', jimmy / 'LICENSE'),
            ('Nexus-COPYING.txt', jimmy / 'EngineHost/.nexus-src/COPYING'),
            ('Nexus-NOTICE.txt', jimmy / 'EngineHost/.nexus-src/NOTICE'),
        ):
            package.write(notice, folder + '/' + (bundled.parent / name).as_posix())
        if args.hamlib_dir:
            support = hamlib_files(target)
            for name in support:
                component = args.hamlib_dir / Path(name).name
                entry = zipfile.ZipInfo(folder + '/' + (bundled.parent / name).as_posix())
                entry.external_attr = (0o100755 if name in support[:2] else 0o100644) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                data = component.read_bytes()
                if name in support[:2]:
                    check_engine_header(data[:20], target)
                package.writestr(entry, data)
    for path in sorted(files):
        entry = zipfile.ZipInfo((Path(folder) / path.relative_to(root)).as_posix())
        mode = (0o100755 if path.name in {"install-yac.sh", "record-receive.sh"}
                else 0o100444 if path.name.endswith('-template.txt') else 0o100644)
        if path.name == "record-receive.sh":
            entry.create_system = 3
        entry.external_attr = mode << 16
        entry.compress_type = zipfile.ZIP_DEFLATED
        package.writestr(entry, path.read_bytes())
    # The repository's install.sh is the complete Pi installer. The general
    # Mac/Linux package exposes the short command without shipping Pi setup.
    entry = zipfile.ZipInfo(folder + '/install.sh')
    entry.external_attr = 0o100755 << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    package.writestr(entry, (root / 'install-yac.sh').read_bytes().replace(b'install-yac.sh', b'install.sh'))
    for relative, source in sorted(documents(root, 'mac-linux').items()):
        entry = zipfile.ZipInfo(folder + '/' + relative.as_posix())
        entry.external_attr = (0o100444 if source.name.endswith('-template.txt') else 0o100644) << 16
        entry.compress_type = zipfile.ZIP_DEFLATED
        package.writestr(entry, source.read_bytes())
with zipfile.ZipFile(archive) as package:
    assert package.testzip() is None
    assert b"\r" not in package.read(folder + "/install-yac.sh")
    assert package.read(folder + '/install.sh') == (root / 'install-yac.sh').read_bytes().replace(b'install-yac.sh', b'install.sh')
    assert 'install_yac.py --pi' not in package.read(folder + '/install.sh').decode()
    assert package.read(folder + "/yac.py") == (root / "yac.py").read_bytes()
    for guide in (root / 'doc/supported-radios').glob('*.txt'):
        assert package.read(folder + '/doc/supported-radios/' + guide.name) == guide.read_bytes()
    for required in ("modules/__init__.py", "modules/dummy_radio.py", "lang/es/labels/l107"):
        assert package.read(folder + "/" + required) == (root / required).read_bytes()
    for relative, source in documents(root, 'mac-linux').items():
        assert package.read(folder + '/' + relative.as_posix()) == source.read_bytes()
    assert not any(name.endswith(("yac.ini", "YAC.exe", ".pyc", ".log")) for name in package.namelist())
    assert not any(name.endswith('-template.txt') for name in package.namelist()), 'Private test template in public package'
# Validate the actual release artifact through the same extraction path used on update.
import tempfile
import update_yac
with tempfile.TemporaryDirectory(prefix='yac-source-check-') as temporary:
    extracted = update_yac.extract_source(archive.read_bytes(), Path(temporary))
    assert (extracted / 'modules/__init__.py').is_file()
    for target, engine in engines.items():
        bundled = bundle_paths[target]
        assert (extracted / bundled).read_bytes() == engine.read_bytes()
        if args.hamlib_dir:
            for name in hamlib_files(target):
                assert (extracted / bundled.parent / name).read_bytes() == (
                    args.hamlib_dir / Path(name).name).read_bytes()
checksum = Path(str(archive) + '.sha256')
checksum.write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n', encoding='ascii')
if not engines:
    # Older installed updaters require this exact asset name.
    legacy = staging / 'yac-source.zip'
    shutil.copyfile(archive, legacy)
    legacy_checksum = Path(str(legacy) + '.sha256')
    legacy_checksum.write_text(hashlib.sha256(legacy.read_bytes()).hexdigest() + '  ' + legacy.name + '\n', encoding='ascii')
    if not args.stage_only:
        archive = publish(root, args.date, [archive, checksum, legacy, legacy_checksum])[0]
print("Created and checked " + str(archive))
