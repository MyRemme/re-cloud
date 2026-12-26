"""Integrity and atomic publication of one numbered VDB sequence. No bpy."""
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path


def frame_name(index):
    return f'Cloud_{index:05d}.vdb'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, lambda: hashlib.blake2b(digest_size=32)).hexdigest()


def record(path, recipe):
    return dict(key=recipe, size=path.stat().st_size, blake2b=digest(path))


def _stamp(meta):
    encoded = json.dumps(meta, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.blake2b(encoded, digest_size=32).hexdigest()


def _hex(value, length):
    return isinstance(value, str) and len(value) == length and all(c in '0123456789abcdef' for c in value)


def read_manifest(folder, spec):
    manifest = folder / 'sequence.json'
    if not manifest.is_file():
        raise ValueError('未找到完整序列，请继续烘焙')
    try:
        meta = json.loads(manifest.read_bytes())
        if not isinstance(meta, dict) or any(meta[k] != spec[k] for k in ('key', 'start', 'count', 'loop', 'dims')):
            raise ValueError
        if 'format' not in meta and 'frames' not in meta and spec.get('mode', 'FIXED') == 'FIXED':
            return None  # 1.4.0. Verify both grids against each planned recipe instead.
        if meta['format'] != 2 or meta['mode'] != spec.get('mode', 'FIXED'):
            raise ValueError
        if meta.pop('checksum') != _stamp(meta):
            raise ValueError
        records = meta['frames']
        if not isinstance(records, list) or len(records) != spec['count']:
            raise ValueError
        for item in records:
            if not _hex(item['key'], 20) or not _hex(item['blake2b'], 64):
                raise ValueError
            if not isinstance(item['size'], int) or item['size'] <= 0:
                raise ValueError
        if sum(item['size'] for item in records) != meta['bytes']:
            raise ValueError
        return records
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise ValueError('序列清单损坏或参数不匹配，请校验续烘') from exc


def publish(folder, spec, records):
    if len(records) != spec['count']:
        raise ValueError('序列不完整')
    meta = {k:spec[k] for k in ('count', 'start', 'loop', 'dims', 'key', 'mode')}
    meta.update(format=2, frames=records, bytes=sum(r['size'] for r in records))
    meta['checksum'] = _stamp(meta)
    tmp = folder / ('.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(meta, separators=(',', ':')), encoding='utf8')
        os.replace(tmp, folder / 'sequence.json')
    finally:
        tmp.unlink(missing_ok=True)


def valid_frame(path, key, expected=None):
    """Checksummed takes need no grid decompression. Validate old or partial files in the worker."""
    if not path.is_file():
        return False
    try:
        if expected is not None:
            if expected['key'] != key or expected['size'] != path.stat().st_size or digest(path) != expected['blake2b']:
                return False
        import openvdb as v
        if expected is None:
            grids, _ = v.readAll(str(path))
        else:
            grids = v.readAllGridMetadata(str(path))
        return (len(grids) == 2 and {g.name for g in grids} == {'density', 'sunlight'}
                and all(g['recipe'] == key for g in grids))
    except Exception:
        return False


def verify_batch(job):
    """Validate a contiguous prefix without rebuilding plans or re-evaluating meshes."""
    folder = Path(job['folder'])
    for i, item in enumerate(job['batch']):
        path = folder / frame_name(job['start_index']+i+1)
        if not valid_frame(path, item['key'], item):
            return dict(verified=i, damaged=True)
    return dict(verified=len(job['batch']), damaged=False)


def ensure_files(folder, records):
    # A frame could disappear after it was processed and before the last one finished.
    with os.scandir(folder) as entries:
        sizes = {entry.name:entry.stat().st_size for entry in entries
                 if entry.name.startswith('Cloud_') and entry.name.endswith('.vdb') and entry.is_file()}
    for i, item in enumerate(records, 1):
        if sizes.get(frame_name(i)) != item['size']:
            raise ValueError(f'{frame_name(i)} 已丢失或被改写，请校验续烘')


def copy_frame(src, dst, key, expected):
    """Reuse unchanged frames without sharing mutable file data between takes."""
    if not src.is_file() or src.stat().st_size != expected['size']:
        return False
    tmp = dst.parent / ('.' + uuid.uuid4().hex + '.vdb')
    try:
        shutil.copyfile(src, tmp)
        if not valid_frame(tmp, key, expected):
            return False
        os.replace(tmp, dst)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def process_frame(job, recipe, device_factory):
    from . import engine
    folder = Path(job['folder'])
    path = folder / job['sequence']
    key = recipe[2]
    if job.get('expected_key', key) != key:
        raise ValueError('场景已变动，请重新采样')
    expected = job.get('expected')
    if valid_frame(path, key, expected):
        return path, True, expected or record(path, key)
    if job.get('verify'):
        raise ValueError('文件缺失、损坏或配方不匹配，请校验续烘')
    previous = job.get('previous')
    if previous and copy_frame(Path(previous['path']), path, key, previous['record']):
        return path, True, previous['record']
    # Bypass the ordinary metadata-only cache: a payload may be corrupt
    # even if both grid headers are still readable.
    path, _ = engine.bake(recipe, folder, False, refresh=True,
                          device_factory=device_factory, sequence_file=path)
    return path, False, record(path, key)
