"""Stage a standalone, checksummed FT8 and FT4 decoder release asset."""

import argparse
import hashlib
from pathlib import Path
import zipfile

from modules.ft_engine_update import (ENGINE_FILES, ENGINE_TARGETS, MAX_RADIO_EXPANDED, MAX_WINDOWS_WSPR_EXPANDED,
                                      WINDOWS_FILES, WINDOWS_WSPR_FILES,
                                      asset_name, check_engine_binary, hamlib_files, support_files)
from modules.nexus_ft8 import COUNTRY_DATA, COUNTRY_FILES, WINDOWS_ENGINE_MACHINES
from update_yac import MAX_ARCHIVE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=ENGINE_TARGETS)
    parser.add_argument('engine', type=Path)
    parser.add_argument('jimmy_source', type=Path, help='Prepared Jimmy Next checkout used for the engine build')
    parser.add_argument('--output-dir', type=Path, default=Path('builds/.work/ft-engine-assets'))
    parser.add_argument('--legacy', action='store_true', help='Build the engine-only ZIP for older YAC updaters')
    parser.add_argument('--hamlib-dir', type=Path, help='Stage a radio-control ZIP with the native Hamlib tools, libraries and notices')
    parser.add_argument('--windows-wspr', action='store_true', help='Include the Windows WSPR host and patches beside the FT host')
    args = parser.parse_args()

    nexus = args.jimmy_source / 'EngineHost/.nexus-src'
    files = (args.engine, args.jimmy_source / 'LICENSE', nexus / 'COPYING', nexus / 'NOTICE')
    if args.legacy and args.target in WINDOWS_ENGINE_MACHINES:
        parser.error('Older YAC updaters do not support Windows engine ZIPs')
    if args.legacy and args.hamlib_dir:
        parser.error('Legacy engine ZIPs cannot include Hamlib')
    with_hamlib = args.hamlib_dir is not None
    names = ENGINE_FILES if args.legacy else support_files(args.target, with_hamlib=with_hamlib)
    if not args.legacy:
        country_directory = Path(__file__).resolve().parent / COUNTRY_DATA
        files += tuple(country_directory / name for name in COUNTRY_FILES)
        if args.target in WINDOWS_ENGINE_MACHINES:
            files += tuple(args.engine.parent / name for name in WINDOWS_FILES)
    if with_hamlib:
        hamlib = tuple(args.hamlib_dir / Path(name).name for name in hamlib_files(args.target))
        for tool in hamlib[:2]:
            with tool.open('rb') as stream:
                check_engine_binary(stream, args.target)
        files += hamlib
    if args.windows_wspr:
        if args.target not in WINDOWS_ENGINE_MACHINES or not with_hamlib:
            parser.error('--windows-wspr requires Windows and --hamlib-dir')
        names += WINDOWS_WSPR_FILES
        files += tuple(args.engine.parent / name for name in WINDOWS_WSPR_FILES)
        with (args.engine.parent / WINDOWS_WSPR_FILES[0]).open('rb') as stream:
            check_engine_binary(stream, args.target)
    sizes = [path.stat().st_size for path in files]
    limit = MAX_WINDOWS_WSPR_EXPANDED if args.windows_wspr else MAX_RADIO_EXPANDED if with_hamlib else MAX_ARCHIVE
    if not all(sizes) or sum(sizes) > limit:
        parser.error('Invalid decoder package size')
    with args.engine.open('rb') as stream:
        check_engine_binary(stream, args.target)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    archive = args.output_dir / asset_name(args.target, legacy=args.legacy, with_hamlib=with_hamlib)
    checksum = archive.with_suffix('.zip.sha256')
    if archive.exists() or checksum.exists():
        parser.error('Choose an output directory without an existing decoder asset')
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as package:
        for path, name in zip(files, names, strict=True):
            package.write(path, name)
    with zipfile.ZipFile(archive) as package:
        if package.testzip() is not None:
            raise ValueError('Decoder archive integrity check failed')
    data = archive.read_bytes()
    if len(data) > MAX_ARCHIVE:
        raise ValueError('Decoder archive exceeds download size limit')
    with checksum.open('x', encoding='ascii', newline='\n') as stream:
        stream.write(f'{hashlib.sha256(data).hexdigest()}  {archive.name}\n')
    print(f'Created {archive} and its SHA-256 checksum')


if __name__ == '__main__':
    main()
