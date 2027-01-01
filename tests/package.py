"""Reproducible, verified Blender add-on ZIP. Only distribute plugin files."""
import argparse
import ast
import hashlib
import json
import os
import platform
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

root = Path(__file__).resolve().parents[1]
addon = root/'aurelia_clouds'


def read_version(source):
    """Read bl_info without importing Blender, from either source or ZIP bytes."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'bl_info' for t in node.targets):
            return tuple(ast.literal_eval(node.value)['version'])
    raise ValueError('Missing bl_info in aurelia_clouds/__init__.py')


VERSION = read_version((addon/'__init__.py').read_bytes())
VERSION_TEXT = '.'.join(map(str, VERSION))
ARCHIVE = root/f're-cloud-{VERSION_TEXT}.zip'


def build_environment():
    return dict(python=platform.python_version(), zlib=zlib.ZLIB_RUNTIME_VERSION,
                zlib_ng=getattr(zlib, 'ZLIBNG_VERSION', None))


def require_version(actual, where, expected=VERSION_TEXT):
    text = '.'.join(map(str, actual)) if not isinstance(actual, str) else actual
    if text != expected:
        raise ValueError(f'{where}: expected version {expected}, got {text}')


def release_files():
    modules = ('__init__', 'art_recipe', 'atmosphere', 'batch', 'cache_mgr', 'cloudsea', 'device', 'distribution', 'engine',
               'flow', 'geometry', 'handoff', 'handoff_writer', 'live', 'material', 'presets', 'preview_worker',
               'sampling', 'sequence', 'shape', 'take', 'versions', 'weather')
    files = [addon/(name+'.py') for name in modules]
    files += [addon/name for name in ('profiles.json','cumulus.cu','cumulus.ptx')]
    profiles = json.loads((addon/'profiles.json').read_text(encoding='utf8'))
    assert len(profiles) == 42
    files += [addon/'thumbs'/(name+'.png') for name in profiles]
    assert set(addon.glob('*.py')) == set(files[:len(modules)]), 'Review the release module list'
    return sorted(files)


@dataclass(frozen=True)
class Candidate:
    archive: Path
    sha256: str
    files: int

    def args(self):
        return ['--archive', str(self.archive), '--expected-version', VERSION_TEXT, '--sha256', self.sha256]

    def report(self):
        return dict(archive=self.archive.name, version=VERSION_TEXT, sha256=self.sha256, files=self.files)


def verify(archive=ARCHIVE, sha256=None):
    archive = Path(archive).resolve()
    with zipfile.ZipFile(archive) as z:
        require_version(read_version(z.read('aurelia_clouds/__init__.py')), archive)
        files = release_files()
        names = [p.relative_to(root).as_posix() for p in files]
        if sorted(z.namelist()) != sorted(names):
            raise ValueError(f'{archive}: expected {len(names)} release files, got a different file list')
        for name in names:
            if z.read(name) != (root/name).read_bytes():
                raise ValueError(f'{archive}: {name} differs from source for version {VERSION_TEXT}')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if sha256 is not None and digest != sha256:
        raise ValueError(f'{archive}: expected SHA-256 {sha256}, got {digest}. '
                         f'All source files match, but ZIP bytes differ. Check the original '
                         f'archive and compression environment. Local runtime {build_environment()}')
    return Candidate(archive, digest, len(files))


def add_arguments(parser):
    parser.add_argument('--archive', type=Path, default=ARCHIVE)
    parser.add_argument('--expected-version', default=VERSION_TEXT)
    parser.add_argument('--sha256')


def candidate(args):
    require_version(VERSION, 'source', args.expected_version)
    return verify(args.archive, args.sha256)


def build(output_dir=root):
    archive = output_dir/ARCHIVE.name
    files = release_files()
    # Build next to the output file. A failed build leaves the previous release intact.
    with tempfile.NamedTemporaryFile(dir=output_dir, suffix='.tmp', delete=False) as fp:
        tmp = Path(fp.name)
    try:
        with zipfile.ZipFile(tmp, 'w') as z:
            for path in files:
                data = path.read_bytes()
                if path.suffix == '.py':
                    compile(data, str(path), 'exec')
                entry = zipfile.ZipInfo(path.relative_to(root).as_posix(), (2026,12,26,0,0,0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        artifact = verify(tmp)
        os.replace(tmp, archive)
    finally:
        tmp.unlink(missing_ok=True)
    print(archive, artifact.files, artifact.sha256)
    return archive


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', type=Path, metavar='ZIP',
                        help='Read only. Compare all ZIP entries to the source and print SHA-256')
    parser.add_argument('--sha256', help='Also require the exact digest of the supplied ZIP')
    args = parser.parse_args()
    if args.verify is not None:
        print('PACKAGE PASS', verify(args.verify, args.sha256).report())
    elif args.sha256 is not None:
        parser.error('--sha256 requires --verify ZIP')
    else:
        build()
