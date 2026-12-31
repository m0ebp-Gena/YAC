"""Install FreeDV and Horizon together. Older updaters only recognise yac-freedv assets."""
from contextlib import nullcontext
import hashlib
import io
from pathlib import Path
import shutil
import stat
import tempfile
import zipfile

from modules import freedv_audio
from modules.build_info import record_bundle_release
from modules.ft_engine_update import check_engine_binary
from modules.nexus_ft8 import engine_target
from modules.update_lock import application_lock

LIBRARIES = {
    'windows-x86_64': ('yac_rade.dll', 'librade.dll', 'libssp-0.dll'),
    'macos-arm64': ('yac_rade.dylib', 'librade.0.1.dylib'),
    'macos-x86_64': ('yac_rade.dylib', 'librade.0.1.dylib'),
    'linux-arm64': ('yac_rade.so', 'librade.so.0.1'),
    'linux-x86_64': ('yac_rade.so', 'librade.so.0.1'),
}
NOTICES = ('FreeDV-backend-notices.txt', 'RADE-LICENSE.txt', 'OPUS-COPYING.txt')
WINDOWS_NOTICES = ('GCC-COPYING3.txt', 'GCC-COPYING.RUNTIME.txt')


def asset_name(target):
    return f'yac-voice-{target}.zip'


def tools(target):
    suffix = '.exe' if target.startswith('windows-') else ''
    return ('rade_rx_wav' + suffix, 'rade_tx_wav' + suffix)


# The native loaders read fixed-size weights. Reject truncated or mismatched
# models before handing the files to them on any supported architecture.
MODEL_DIGESTS = {
    'nora2': 'f0582a627f22b99bd21629b6e9443be68f3c33dcb920acb25cd5d50af082ffe6',
    'mondrian': '0ed4159a40a8af90926457c9a92584faaeaee7702bd1ce63cf22bf018a75a9aa',
}


def horizon_files(target):
    suffix = {'windows': '.dll', 'macos': '.dylib', 'linux': '.so'}[target.split('-')[0]]
    return tuple('horizon/' + engine + ext for engine in MODEL_DIGESTS
                 for ext in (suffix, '.bin', '-LICENSE.txt'))


def files(target):
    extra = WINDOWS_NOTICES if target.startswith('windows-') else ()
    return (*LIBRARIES[target], *tools(target), *NOTICES, *extra, *horizon_files(target))


def bundle_id(asset):
    return asset.get('digest') or asset['browser_download_url']


def current(folder, target, asset):
    marker = folder / '.yac-bundle'
    return (not folder.is_symlink() and not marker.is_symlink() and marker.is_file()
            and marker.read_text(encoding='utf-8').strip() == bundle_id(asset)
            and not (folder / 'horizon').is_symlink()
            and all((folder / name).is_file() and not (folder / name).is_symlink()
                    for name in files(target)))


def offer(root, release):
    from update_yac import checked_asset_pair

    target = engine_target()
    if target not in LIBRARIES:
        return None
    name = asset_name(target)
    assets = release.get('assets', ())
    archives = [asset for asset in assets if asset.get('name') == name]
    checksums = [asset for asset in assets if asset.get('name') == name + '.sha256']
    if len(archives) != 1 or len(checksums) != 1:
        return None
    try:
        pair = checked_asset_pair(archives[0], checksums[0])
        if not current(root / 'freedv', target, archives[0]):
            return target, pair
    except (OSError, KeyError, ValueError):
        return None


def install(root, target, assets, *, staging=False):
    from update_yac import MAX_ARCHIVE, verified_download

    archive, checksum = assets
    if target != engine_target() or target not in LIBRARIES or archive.get('name') != asset_name(target):
        raise ValueError('Unexpected FreeDV package platform or name.')
    destination = root / 'freedv'
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise ValueError('Unexpected FreeDV installation path.')
    if current(destination, target, archive):
        return
    data = verified_download(archive, checksum)
    digest = archive.get('digest')
    if digest and digest != 'sha256:' + hashlib.sha256(data).hexdigest():
        raise ValueError('FreeDV release digest mismatch.')

    with (zipfile.ZipFile(io.BytesIO(data)) as package,
          tempfile.TemporaryDirectory(prefix='.freedv-download-', dir=root) as temporary):
        entries = package.infolist()
        if (sorted(entry.filename for entry in entries) != sorted(files(target))
                or sum(entry.file_size for entry in entries) > 2 * MAX_ARCHIVE
                or any(stat.S_ISLNK(entry.external_attr >> 16) or not entry.file_size
                       for entry in entries)):
            raise ValueError('Unexpected contents in FreeDV archive.')
        stage = Path(temporary) / 'freedv'
        (stage / 'horizon').mkdir(parents=True)
        for entry in entries:
            with package.open(entry) as source, (stage / entry.filename).open('wb') as output:
                shutil.copyfileobj(source, output)
        for name in tools(target):
            executable = stage / name
            with executable.open('rb') as binary:
                check_engine_binary(binary, target)
            executable.chmod(0o755)
        # Check the library and its loader dependencies without opening audio or CAT.
        engine = freedv_audio.load_engine(freedv_audio.engine_path(stage.parent).resolve())
        try:
            for symbol in ('yac_rade_open_mode', 'yac_rade_tx_open', 'yac_rade_take_call'):
                getattr(engine, symbol)
        except AttributeError as error:
            raise ValueError('FreeDV runtime is missing a required function.') from error
        finally:
            # Windows holds an open DLL's directory in use. Release the test handle before renaming.
            if target.startswith('windows-'):
                import _ctypes
                _ctypes.FreeLibrary(engine._handle)
        # Open both models before replacing any working installation.
        from modules import horizon
        for mode, expected in MODEL_DIGESTS.items():
            library, weights = horizon.paths(stage.parent, mode)
            if hashlib.sha256(weights.read_bytes()).hexdigest() != expected:
                raise ValueError('Unexpected Horizon model.')
            runtime = freedv_audio.load_engine(library)
            try:
                horizon.Codec(stage.parent, mode, runtime=runtime).close()
            except AttributeError as error:
                raise ValueError('Horizon runtime is missing a required function.') from error
            finally:
                if target.startswith('windows-'):
                    _ctypes.FreeLibrary(runtime._handle)
        (stage / '.yac-bundle').write_text(bundle_id(archive) + '\n', encoding='utf-8')
        record_bundle_release(stage, archive)
        lock = nullcontext() if staging else application_lock(root, exclusive=True, filename='.freedv-update.lock')
        with lock:
            if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
                raise ValueError('Unexpected FreeDV installation path.')
            if current(destination, target, archive):
                return
            if not destination.exists():
                stage.rename(destination)
                return
            # Keep the backup outside the staging context so a failed rollback
            # cannot cause the only remaining copy to be cleaned up.
            backup_root = Path(tempfile.mkdtemp(prefix='.freedv-backup-', dir=root))
            backup = backup_root / 'freedv'
            try:
                destination.rename(backup)
                try:
                    stage.rename(destination)
                except OSError:
                    try:
                        backup.rename(destination)
                    except OSError as error:
                        raise OSError(f'Previous FreeDV runtime remains in {backup}') from error
                    raise
                shutil.rmtree(backup)
            finally:
                if not backup.exists():
                    backup_root.rmdir()
