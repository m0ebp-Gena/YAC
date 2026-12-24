"""Install the optional FT8 and FT4 engine from a YAC release."""

import io
import hashlib
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import zipfile

from modules.ini_settings import read_settings
from modules.build_info import record_bundle_release
from modules.nexus_ft8 import (COUNTRY_FILES, LINUX_ENGINE_MACHINES, MACOS_ENGINE_MACHINES,
                              WINDOWS_ENGINE_MACHINES, WSPR_ENGINE, configured_engine, country_file,
                              downloaded_engine, engine_target, support_engine)


ENGINE_FILES = ('jimmy-engine-host', 'Jimmy-Next-LICENSE.txt',
                'Nexus-COPYING.txt', 'Nexus-NOTICE.txt')
WINDOWS_FILES = (
    'libfftw3f-3.dll', 'libgcc_s_seh-1.dll', 'libgfortran-5.dll', 'libquadmath-0.dll',
    'libstdc++-6.dll', 'libwinpthread-1.dll', 'SOURCES.txt',
    'licenses/gcc-fortran/COPYING.RUNTIME', 'licenses/gcc-fortran/COPYING3',
    'licenses/libgcc/COPYING.RUNTIME', 'licenses/libgcc/COPYING3',
    'licenses/libquadmath/COPYING.LIB', 'licenses/libstdc++/COPYING.RUNTIME',
    'licenses/libstdc++/COPYING3', 'licenses/libwinpthread/COPYING',
)
WINDOWS_WSPR_FILES = (WSPR_ENGINE.name, 'wspr-enginehost.patch', 'wspr-nexus.patch', 'wspr-receive.patch')
ENGINE_TARGETS = (*LINUX_ENGINE_MACHINES, *MACOS_ENGINE_MACHINES, *WINDOWS_ENGINE_MACHINES)
MAX_RADIO_EXPANDED = 96 * 1024 * 1024
MAX_WINDOWS_WSPR_EXPANDED = 128 * 1024 * 1024
HAMLIB_NOTICES = ('hamlib/COPYING.txt', 'hamlib/COPYING.LIB.txt', 'hamlib/LICENSE.txt',
                  'hamlib/SOURCES.txt')


def hamlib_files(target):
    if target in WINDOWS_ENGINE_MACHINES:
        return ('hamlib/rigctld.exe', 'hamlib/rigctl.exe', 'hamlib/libhamlib-4.dll',
                'hamlib/libusb-1.0.dll', 'hamlib/libgcc_s_seh-1.dll', 'hamlib/libwinpthread-1.dll',
                *HAMLIB_NOTICES)
    libraries = ('libhamlib.so.4', 'libusb-1.0.so.0') if target in LINUX_ENGINE_MACHINES else (
        'libhamlib.4.dylib', 'libusb-1.0.0.dylib')
    return ('hamlib/rigctld', 'hamlib/rigctl', *(f'hamlib/{name}' for name in libraries),
            *HAMLIB_NOTICES)


def asset_name(target, *, legacy=False, with_hamlib=False):
    component = 'engine' if legacy else 'radio' if with_hamlib else 'support'
    return f'yac-ft-{component}-{target}.zip'


def support_files(target, *, with_hamlib=False):
    dependencies = WINDOWS_FILES if target in WINDOWS_ENGINE_MACHINES else ()
    hamlib = hamlib_files(target) if with_hamlib else ()
    return (support_engine(target).name, *ENGINE_FILES[1:], *COUNTRY_FILES, *dependencies, *hamlib)


def _bundle_id(asset):
    return asset.get('digest') or asset['browser_download_url']


def _bundle_is_current(destination, asset):
    marker = destination / '.yac-bundle'
    return marker.is_file() and not marker.is_symlink() and marker.read_text().strip() == _bundle_id(asset)


def offer(root, release, *, refresh=False):
    from update_yac import checked_asset_pair

    target = engine_target()
    if target is None:
        return None
    assets = release.get('assets', [])
    try:
        settings = read_settings(root / 'yac.ini')
        current = configured_engine(root, settings)
        has_engine = current.is_file()
        if refresh:
            if not has_engine or settings.get('ft_engine', '').strip():
                return None
            names = [asset_name(target, with_hamlib=True)]
        else:
            names = [asset_name(target, with_hamlib=True), asset_name(target)]
        if not refresh and has_engine and country_file(root).is_file():
            return None
        if not refresh and not has_engine and target not in WINDOWS_ENGINE_MACHINES:
            names.append(asset_name(target, legacy=True))
        for name in names:
            archive = [asset for asset in assets if asset.get('name') == name]
            checksum = [asset for asset in assets if asset.get('name') == name + '.sha256']
            if len(archive) == len(checksum) == 1:
                if refresh and _bundle_is_current((root / support_engine(target)).parent, archive[0]):
                    return None
                return target, checked_asset_pair(archive[0], checksum[0])
    except (OSError, KeyError, ValueError, RuntimeError):
        return None


def check_engine_header(header, target):
    if target in MACOS_ENGINE_MACHINES:
        # Little-endian 64-bit Mach-O, matching CPU type, MH_EXECUTE.
        valid = (len(header) == 20 and header[:4] == b'\xcf\xfa\xed\xfe'
                 and int.from_bytes(header[4:8], 'little') == MACOS_ENGINE_MACHINES[target]
                 and header[12:16] == b'\x02\x00\x00\x00')
    else:
        valid = (len(header) == 20 and header[:6] == b'\x7fELF\x02\x01'
                 and int.from_bytes(header[16:18], 'little') in (2, 3)
                 and int.from_bytes(header[18:20], 'little') == LINUX_ENGINE_MACHINES[target])
    if not valid:
        raise ValueError('Decoder executable does not match the selected platform.')


def check_engine_binary(binary, target):
    header = binary.read(64)
    if target not in WINDOWS_ENGINE_MACHINES:
        check_engine_header(header[:20], target)
        return
    pe_offset = int.from_bytes(header[60:64], 'little')
    if len(header) == 64 and header[:2] == b'MZ' and 64 <= pe_offset <= 65536:
        binary.seek(pe_offset)
        pe = binary.read(26)
        if (len(pe) == 26 and pe[:4] == b'PE\0\0'
                and int.from_bytes(pe[4:6], 'little') == WINDOWS_ENGINE_MACHINES[target]
                and int.from_bytes(pe[22:24], 'little') & 0x2002 == 0x0002
                and pe[24:26] == b'\x0b\x02'):
            return
    raise ValueError('Decoder executable does not match the selected Windows platform.')


def install(root, target, assets, *, replace=False):
    from update_yac import MAX_ARCHIVE, verified_download

    if target != engine_target():
        raise ValueError('Decoder platform changed before installation.')
    name = assets[0].get('name')
    legacy = name == asset_name(target, legacy=True) and target not in WINDOWS_ENGINE_MACHINES
    with_hamlib = name == asset_name(target, with_hamlib=True)
    if not (legacy or with_hamlib or name == asset_name(target)):
        raise ValueError('Unexpected decoder asset name.')
    files = ENGINE_FILES if legacy else support_files(target, with_hamlib=with_hamlib)
    engine = root / (downloaded_engine(target) if legacy else support_engine(target))
    destination = engine.parent
    parent = destination.parent
    if parent.is_symlink() or destination.is_symlink() or engine.is_symlink():
        raise ValueError('Unexpected decoder installation link.')
    if engine.is_file() and (not replace or _bundle_is_current(destination, assets[0])):
        return
    if destination.exists() and (not replace or not engine.is_file() or not with_hamlib):
        raise ValueError('Decoder installation directory is already in use.')

    data = verified_download(*assets)
    digest = assets[0].get('digest')
    if digest and digest != 'sha256:' + hashlib.sha256(data).hexdigest():
        raise ValueError('Decoder release digest mismatch.')
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        entries = package.infolist()
        with_wspr = target in WINDOWS_ENGINE_MACHINES and with_hamlib and WSPR_ENGINE.name in package.namelist()
        if with_wspr:
            files += WINDOWS_WSPR_FILES
        limit = MAX_WINDOWS_WSPR_EXPANDED if with_wspr else MAX_RADIO_EXPANDED if with_hamlib else MAX_ARCHIVE
        if (sorted(entry.filename for entry in entries) != sorted(files)
                or sum(entry.file_size for entry in entries) > limit
                or any(stat.S_ISLNK(entry.external_attr >> 16) or not entry.file_size
                       for entry in entries)):
            raise ValueError('Unexpected contents in decoder archive.')
        with package.open(files[0]) as binary:
            check_engine_binary(binary, target)
        tools = hamlib_files(target)[:2] if with_hamlib else ()
        wspr = (WSPR_ENGINE.name,) if WSPR_ENGINE.name in files else ()
        for executable in (*tools, *wspr):
            with package.open(executable) as binary:
                check_engine_binary(binary, target)
        parent.mkdir(exist_ok=True)
        # Publish the executable and its notices together. A second downloader
        # can finish concurrently without replacing the first complete install.
        with tempfile.TemporaryDirectory(prefix='.download-', dir=parent) as temporary:
            stage = Path(temporary) / target
            stage.mkdir()
            for name in files:
                (stage / name).parent.mkdir(parents=True, exist_ok=True)
                with package.open(name) as source, (stage / name).open('wb') as output:
                    shutil.copyfileobj(source, output)
            binary = stage / engine.name
            binary.chmod(0o755)
            # A matching ELF can still require libraries absent on this host.
            try:
                for tool in tools:
                    executable = stage / tool
                    executable.chmod(0o755)
                    result = subprocess.run([str(executable.resolve()), '--version'], cwd=stage,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
                    if result.returncode or b'hamlib' not in result.stdout.lower():
                        raise RuntimeError(f'{executable.name} failed its Hamlib startup check.')
                for executable in (binary, *(stage / name for name in wspr)):
                    result = subprocess.run([str(executable.resolve()), '--list-devices'],
                                            cwd=stage, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.PIPE, timeout=10)
                    if result.returncode:
                        detail = result.stderr.decode('utf-8', errors='replace').strip()
                        raise RuntimeError(f'Decoder startup check failed ({result.returncode}): {detail}')
            except subprocess.TimeoutExpired as error:
                raise RuntimeError('Decoder startup check timed out.') from error
            if with_hamlib:
                (stage / '.yac-bundle').write_text(_bundle_id(assets[0]) + '\n')
            record_bundle_release(stage, assets[0])
            if replace and engine.is_file():
                if _bundle_is_current(destination, assets[0]):
                    return
                backup = Path(temporary) / 'previous'
                destination.rename(backup)
                try:
                    stage.rename(destination)
                except OSError:
                    if not destination.exists():
                        backup.rename(destination)
                    raise
            else:
                try:
                    stage.rename(destination)
                except OSError:
                    if destination.is_symlink() or engine.is_symlink() or not engine.is_file():
                        raise
