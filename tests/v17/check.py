"""Run source, thumbnail, manifest and reproducible ZIP checks with stock Python 3.11+."""
import argparse
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(root/'tests'))
import package


def syntax():
    files = list(root.glob('*.py'))
    for folder in (package.addon, root/'tools', root/'tests'):
        files.extend(folder.rglob('*.py'))
    for path in sorted(files):
        compile(path.read_bytes(), path.relative_to(root).as_posix(), 'exec')
    return len(files)


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f'Duplicate key in profiles.json: {name}')
        result[name] = value
    return result


def thumbnail(path):
    # Check the PNG structure and checksums without installing an image library.
    data = path.read_bytes()
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError(f'{path.name}: invalid PNG signature')
    offset = 8
    image = False
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from('>I4s', data, offset)
        end = offset + 8 + size
        if end + 4 > len(data) or zlib.crc32(data[offset+4:end]) != struct.unpack_from('>I', data, end)[0]:
            raise ValueError(f'{path.name}: damaged {kind!r} chunk')
        if offset == 8:
            if kind != b'IHDR' or size != 13 or not all(struct.unpack_from('>II', data, offset+8)):
                raise ValueError(f'{path.name}: invalid PNG dimensions')
        if kind == b'IDAT' and size:
            image = True
        if kind == b'IEND' and not size and end + 4 == len(data) and image:
            return
        offset = end + 4
    raise ValueError(f'{path.name}: incomplete PNG')


def profiles():
    data = json.loads((package.addon/'profiles.json').read_bytes(), object_pairs_hook=unique_fields)
    folder = package.addon/'thumbs'
    expected = {name+'.png' for name in data}
    actual = {p.name for p in folder.iterdir() if p.suffix.lower() == '.png'}
    if not data or expected != actual:
        raise ValueError(f'Thumbnail mismatch: missing {sorted(expected-actual)}, extra {sorted(actual-expected)}')
    for name, profile in data.items():
        thumbnail(folder/(name+'.png'))
        if not all(profile[k] for k in ('root', 'label', 'palette', 'cells')):
            raise ValueError(f'{name}: incomplete cloud definition')
        scales = ('pitch', 'depth', 'boil', 'opacity', 'boost')
        if (not all(math.isfinite(profile[k]) for k in (*scales, 'seed', 'tint'))
                or not all(profile[k] > 0 for k in scales)):
            raise ValueError(f'{name}: invalid physical scale')
        if not all(len(profile[k]) == 3 for k in ('dims', 'mid', 'lower')):
            raise ValueError(f'{name}: invalid grid shape')
        for size, low, center in zip(profile['dims'], profile['lower'], profile['mid']):
            if not (isinstance(size, int) and size > 1 and math.isfinite(low) and math.isfinite(center)
                    and math.isclose(low + (size-1)*profile['pitch']/2, center, abs_tol=1e-6)):
                raise ValueError(f'{name}: inconsistent grid center')
        for cell in profile['cells']:
            if len(cell) != 6 or not all(map(math.isfinite, cell)) or min(cell[2:5]) <= 0:
                raise ValueError(f'{name}: malformed control cell {cell}')
    return len(data)


def rebuild(archive):
    # Never replace a packaged release in the checkout, even on a failed comparison.
    target = package.verify(archive) if archive else None
    for _ in range(2):
        with tempfile.TemporaryDirectory(prefix='re-cloud-check-') as tmp:
            built = package.verify(package.build(Path(tmp)), target.sha256 if target else None)
            if target is None:
                target = built
    return target.report()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Also compare a read-only candidate with both builds')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run without -O so package assertions are active')
    counts = dict(scripts=syntax(), profiles=profiles())
    suite = unittest.defaultTestLoader.discover(str(here), pattern='test_*.py')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.testsRun or not result.wasSuccessful():
        raise SystemExit(1)
    candidate = rebuild(args.archive)
    subprocess.run([sys.executable, '-B', 'tests/v16/verify_package.py'], cwd=root, check=True)
    report = dict(status='PASS', **candidate, **counts, tests=result.testsRun, builds=2,
                  environment=package.build_environment())
    (here/'check_report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    print('BASIC PASS', report)


if __name__ == '__main__':
    main()
