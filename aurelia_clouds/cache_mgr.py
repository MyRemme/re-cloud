"""OpenVDB disk cache inspection and safe preview cleanup for re-cloud."""
import os
import re
import stat
from pathlib import Path


def format_bytes(num_bytes):
    n = max(0, int(num_bytes or 0))
    if n < 1024:
        return f'{n} B'
    if n < 1024 ** 2:
        return f'{n / 1024:.1f} KB'
    if n < 1024 ** 3:
        return f'{n / (1024 ** 2):.1f} MB'
    if n < 1024 ** 4:
        return f'{n / (1024 ** 3):.2f} GB'
    return f'{n / (1024 ** 4):.2f} TB'


def _norm_path(path_like):
    try:
        resolved = Path(path_like).resolve(strict=False)
    except OSError:
        resolved = Path(os.path.abspath(str(path_like)))
    return os.path.normpath(str(resolved)).lower()


def _resolve_volume_filepath(vol, blend_data, bpy_mod):
    raw = getattr(vol, 'filepath', None)
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.startswith('//'):
        # Prefer Blender's native path resolver when operating on live bpy.data.
        if bpy_mod is not None and (blend_data is getattr(bpy_mod, 'data', None)):
            lib = getattr(vol, 'library', None)
            try:
                text = bpy_mod.path.abspath(text, library=lib)
            except TypeError:
                text = bpy_mod.path.abspath(text)
        else:
            blend_fp = getattr(blend_data, 'filepath', '') or ''
            if blend_fp:
                text = str(Path(blend_fp).resolve(strict=False).parent / text[2:])
            elif bpy_mod is not None:
                text = bpy_mod.path.abspath(text)
    if not text.lower().endswith('.vdb'):
        return None
    return _norm_path(text)


def referenced_vdbs(blend_data=None):
    bpy_mod = None
    try:
        import bpy as _bpy
        bpy_mod = _bpy
    except ImportError:
        bpy_mod = None

    if blend_data is None:
        if bpy_mod is None:
            return set()
        blend_data = bpy_mod.data

    refs = set()
    for vol in getattr(blend_data, 'volumes', ()):
        norm = _resolve_volume_filepath(vol, blend_data, bpy_mod)
        if norm:
            refs.add(norm)
            if getattr(vol, 'is_sequence', False):
                # Blender stores one path for a whole numbered sequence. Protect
                # its siblings, even with a nonzero offset or a trimmed range.
                refs.add(_series_pattern(norm))
    return refs


def _series_pattern(path):
    return re.sub(r'(?:[0-9]+|#+)(?=\.vdb$)', '#', path)


def _in_use(entry, refs):
    path = _norm_path(entry)
    return path in refs or _series_pattern(path) in refs


def _scan_sequences(root, stats):
    """Count generated takes only. Never recurse into Assets or follow directory links."""
    directory = root / 'Sequences'
    if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        return
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not re.fullmatch(r'[a-f0-9]{20}(?:_[a-f0-9]{8})?', entry.name):
                    continue
                if not entry.is_dir(follow_symlinks=False) or entry.is_junction():
                    continue
                try:
                    with os.scandir(entry.path) as files:
                        for file in files:
                            if not re.fullmatch(r'Cloud_[0-9]{5}\.vdb', file.name):
                                continue
                            if not file.is_file(follow_symlinks=False):
                                continue
                            size = file.stat(follow_symlinks=False).st_size
                            stats['sequence_frames'] += 1
                            stats['sequence_bytes'] += size
                            stats['total_count'] += 1
                            stats['total_bytes'] += size
                    stats['sequence_count'] += 1
                except OSError:
                    stats['incomplete_scan'] = True
    except OSError:
        stats['incomplete_scan'] = True


_PREVIEW_NAME = re.compile(r'Preview_([0-9a-f]{20})(?:_[0-9a-f]{8})?\.vdb')


def _owned_preview(entry):
    """Match the path and both grid recipes produced by engine.bake."""
    match = _PREVIEW_NAME.fullmatch(entry.name)
    if not match:
        return False
    try:
        import openvdb
        grids = openvdb.readAllGridMetadata(str(entry))
        return (len(grids) == 2 and {g.name for g in grids} == {'density', 'sunlight'}
                and all(g['recipe'] == match[1] for g in grids))
    except Exception:
        # Missing metadata, unreadable files and unavailable bindings are not proof of ownership.
        return False


def _identity(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def scan_cache(folder, blend_data=None, *, candidates=None):
    """Optionally collect the exact unreferenced files shown in the confirmation dialog."""
    root = Path(folder)
    stats = {
        'exists': False,
        'preview_count': 0,
        'preview_bytes': 0,
        'unknown_preview_count': 0,
        'bake_count': 0,
        'bake_bytes': 0,
        'sequence_count': 0,
        'sequence_frames': 0,
        'sequence_bytes': 0,
        'incomplete_scan': False,
        'unreferenced_preview_count': 0,
        'unreferenced_preview_bytes': 0,
        'total_count': 0,
        'total_bytes': 0,
    }
    if not root.is_dir():
        return stats

    stats['exists'] = True
    _scan_sequences(root, stats)
    refs = referenced_vdbs(blend_data)
    try:
        entries = list(root.iterdir())
    except OSError:
        stats['incomplete_scan'] = True
        return stats

    for entry in entries:
        name = entry.name
        if name.startswith('.') or entry.suffix.lower() != '.vdb':
            continue
        try:
            info = entry.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            size = info.st_size
        except OSError:
            stats['incomplete_scan'] = True
            continue

        stats['total_count'] += 1
        stats['total_bytes'] += size

        low = name.lower()
        if low.startswith('preview_'):
            if not _owned_preview(entry):
                stats['unknown_preview_count'] += 1
                continue
            stats['preview_count'] += 1
            stats['preview_bytes'] += size
            if not _in_use(entry, refs):
                stats['unreferenced_preview_count'] += 1
                stats['unreferenced_preview_bytes'] += size
                if candidates is not None:
                    candidates[entry] = _identity(info)
        elif low.startswith('cloud_'):
            stats['bake_count'] += 1
            stats['bake_bytes'] += size

    return stats


def clean_unused_previews(folder, blend_data=None, *, confirmed=None):
    # Re-read ownership and references after the dialog. Never expand an approved set.
    current = {}
    scan_cache(folder, blend_data, candidates=current)
    if confirmed is None:
        confirmed = current
    deleted = 0
    freed_bytes = 0
    skipped = 0
    for entry, identity in confirmed.items():
        try:
            if current.get(entry) != identity or _identity(entry.lstat()) != identity:
                skipped += 1
                continue
            entry.unlink()
            deleted += 1
            freed_bytes += identity[-1]
        except OSError:
            skipped += 1

    return dict(deleted=deleted, freed_bytes=freed_bytes, skipped=skipped)
