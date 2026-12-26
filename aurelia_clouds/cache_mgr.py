"""OpenVDB disk cache inspection and safe preview cleanup for re_cloud."""
import os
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
    return refs


def scan_cache(folder, blend_data=None):
    root = Path(folder)
    stats = {
        'exists': False,
        'preview_count': 0,
        'preview_bytes': 0,
        'bake_count': 0,
        'bake_bytes': 0,
        'unreferenced_preview_count': 0,
        'unreferenced_preview_bytes': 0,
        'total_count': 0,
        'total_bytes': 0,
    }
    if not root.is_dir():
        return stats

    stats['exists'] = True
    refs = referenced_vdbs(blend_data)
    try:
        entries = list(root.iterdir())
    except OSError:
        return stats

    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        name = entry.name
        if name.startswith('.') or entry.suffix.lower() != '.vdb':
            continue
        try:
            size = entry.stat().st_size
        except OSError:
            continue

        stats['total_count'] += 1
        stats['total_bytes'] += size

        low = name.lower()
        if low.startswith('preview_'):
            stats['preview_count'] += 1
            stats['preview_bytes'] += size
            if _norm_path(entry) not in refs:
                stats['unreferenced_preview_count'] += 1
                stats['unreferenced_preview_bytes'] += size
        elif low.startswith('cloud_'):
            stats['bake_count'] += 1
            stats['bake_bytes'] += size

    return stats


def clean_unused_previews(folder, blend_data=None):
    root = Path(folder)
    deleted = 0
    freed_bytes = 0
    skipped = 0
    if not root.is_dir():
        return dict(deleted=deleted, freed_bytes=freed_bytes, skipped=skipped)

    refs = referenced_vdbs(blend_data)
    try:
        entries = list(root.iterdir())
    except OSError:
        return dict(deleted=deleted, freed_bytes=freed_bytes, skipped=skipped)

    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        name = entry.name
        if name.startswith('.') or entry.suffix.lower() != '.vdb':
            continue
        if not name.lower().startswith('preview_'):
            continue
        if _norm_path(entry) in refs:
            continue
        try:
            size = entry.stat().st_size
        except FileNotFoundError:
            continue
        except OSError:
            size = 0
        try:
            entry.unlink()
            deleted += 1
            freed_bytes += size
        except FileNotFoundError:
            continue
        except (PermissionError, OSError):
            skipped += 1

    return dict(deleted=deleted, freed_bytes=freed_bytes, skipped=skipped)
