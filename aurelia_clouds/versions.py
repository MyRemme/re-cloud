"""Object-scoped history and read-only discovery of numbered takes."""
import json
from pathlib import Path
import re

import bpy

from . import cache_mgr, take

_NAME = re.compile(r'[a-f0-9]{20}(?:_[a-f0-9]{8})?')
_FRAME = re.compile(r'Cloud_(\d{5})\.vdb')
_listing = None


def invalidate():
    global _listing
    _listing = None


def _known(ob):
    # Store recipe IDs, never absolute paths. They survive moving a project.
    try:
        saved = json.loads(ob.get('ac_take_index', '{}'))
    except (ValueError, TypeError, RecursionError):
        saved = {}
    known = {}
    if isinstance(saved, dict):
        for key, value in saved.items():
            if (take._hex(key, 20) and isinstance(value, list) and len(value) == 2
                    and all(type(n) is int and 1 <= n <= 99999 for n in value)):
                known[key] = value
    p = ob.ac_cloud
    for prop in ('ac_last_take','ac_sample_take','ac_pending_take'):
        name = ob.get(prop)
        if isinstance(name, str) and _NAME.fullmatch(name):
            known.setdefault(name[:20], [p.begin, max(0, p.end-p.begin+1)])
    return known


def _completed(ob):
    names = set(str(ob.get('ac_completed_takes', '')).split())
    if ob.get('ac_last_take_confirmed'):
        names.add(str(ob.get('ac_last_take','')))
    names.add(str(ob.get('ac_sample_take','')))
    return {name for name in names if _NAME.fullmatch(name)}


def remember(ob, spec, completed=None):
    known = _known(ob)
    known[spec['key']] = [spec['start'], spec['count']]
    ob['ac_take_index'] = json.dumps(known, separators=(',', ':'))
    if completed:
        ob['ac_completed_takes'] = ' '.join(sorted(_completed(ob) | {completed}))
    invalidate()


def _active(ob):
    if ob.data.is_sequence and ob.data.filepath:
        return Path(bpy.path.abspath(ob.data.filepath, library=ob.data.library)).resolve().parent


def _info(path, span, active, completed):
    start, count = span
    status, reason = 'PARTIAL', '尚未生成完整清单'
    sizes = {}
    records = None
    legacy = False
    try:
        if not path.is_dir() or path.resolve() != path:
            raise ValueError('目录已丢失或为链接')
        for item in path.iterdir():
            match = _FRAME.fullmatch(item.name)
            if match and item.is_file() and not item.is_symlink():
                sizes[int(match[1])] = item.stat().st_size
        if (path/'sequence.json').exists():
            spec, records = take.inspect_manifest(path)
            if spec['key'] != path.name[:20]:
                raise ValueError('清单与目录不匹配')
            start, count = spec['start'], spec['count']
            legacy = records is None
            status, reason = 'COMPLETE', '旧版，需匹配当前配方' if legacy else ''
            if records and any(i in sizes and sizes[i] != r['size'] for i,r in enumerate(records,1)):
                status, reason = 'INVALID', '文件大小与清单不符'
        elif path.name in completed or path == active:
            status, reason = 'INVALID', '已完成版的清单丢失'
    except (ValueError, OSError, RuntimeError) as exc:
        status, reason = 'INVALID', str(exc)
    missing = [start+i for i in range(count) if i+1 not in sizes]
    if missing and status == 'COMPLETE':
        status, reason = 'INVALID', '清单中的帧已缺失'
    return dict(name=path.name, path=str(path), start=start, count=count, missing=missing,
                status=status, reason=reason, bytes=sum(sizes.values()), current=path == active,
                legacy=legacy)


def scan(ctx, ob):
    """Fast listing only. Switching always verifies digests and both VDB grids."""
    from . import folder
    if not ob or ob.type != 'VOLUME' or not ob.ac_cloud.is_cloud:
        raise ValueError('请先选择一朵云')
    root = folder(ctx.scene)/'Sequences'
    active = _active(ob)
    known = _known(ob)
    names = set()
    if active and active.parent == root and _NAME.fullmatch(active.name):
        known.setdefault(active.name[:20], [ob.data.frame_start, ob.data.frame_duration])
        names.add(active.name)
    for prop in ('ac_last_take','ac_sample_take','ac_pending_take'):
        name = ob.get(prop)
        if isinstance(name, str) and _NAME.fullmatch(name):
            names.add(name)
    if root.is_dir():
        names.update(p.name for p in root.iterdir()
                     if _NAME.fullmatch(p.name) and p.name[:20] in known and p.is_dir())
    completed = _completed(ob)
    rows = [_info(root/name, known[name[:20]], active, completed) for name in sorted(names)]
    return sorted(rows, key=lambda r: not r['current'])


def fingerprints(path, count):
    def identity(p):
        stat = p.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    return [identity(path/'sequence.json')] + [identity(path/take.frame_name(i)) for i in range(1,count+1)]


def switch(ctx, ob, name):
    from . import sequence
    if sequence.job.active:
        raise ValueError('请先结束序列任务')
    if not ob or ob.library or ob.data.library:
        raise ValueError('请选择本地云')
    if not _NAME.fullmatch(name):
        raise ValueError('版本目录名无效')
    row = next((r for r in scan(ctx, ob) if r['name'] == name), None)
    if not row or row['status'] != 'COMPLETE':
        raise ValueError('版本不可用，原云已保留。请刷新并检查清单和缺帧')
    path = Path(row['path'])
    spec, records = take.inspect_manifest(path)
    if spec['key'] != name[:20]:
        raise ValueError('清单与目录不匹配')
    if records is None:
        # Pre-checksum caches can only be verified by rebuilding their plans.
        original = sequence.describe(ctx, ob, sync_sun=False)
        if original['mode'] != 'FIXED' or any(original[k] != v for k,v in spec.items()):
            raise ValueError('旧版序列需要与原配方一致，请恢复原参数后校验')
        spec = original
    sequence.job.start_version(ctx, ob, path, spec, records)


def attach(ob, path, spec):
    """Replace only the native volume. Keep the current material and editable controls."""
    old = ob.data
    volume = old.copy()
    try:
        first = str(path/take.frame_name(1))
        try:
            volume.filepath = bpy.path.relpath(first) if bpy.data.filepath else first
        except ValueError:
            volume.filepath = first
        volume.is_sequence = True
        volume.frame_start = spec['start']
        volume.frame_duration = spec['count']
        volume.frame_offset = 0
        volume.sequence_mode = 'REPEAT' if spec['loop'] else 'EXTEND'
        ob.data = volume
    except Exception:
        if not volume.users:
            bpy.data.volumes.remove(volume)
        raise
    p = ob.ac_cloud
    p.stage = 'SEQUENCE'
    p.key = spec['key']
    p.preview_level = 0
    p.label = f"{spec['count']} 帧 · {max(spec['dims'])} 体素"
    ob.update_tag()
    if not old.users and not old.library:
        bpy.data.volumes.remove(old)


def action(ctx, ob, code):
    global _listing
    if code == 'SEQ_VERSIONS':
        rows = scan(ctx, ob)
        _listing = (ctx.scene.session_uid, ob.session_uid, rows)
        return f'找到 {len(rows)} 个版本 · 切换时校验全部帧'
    switch(ctx, ob, code.removeprefix('SEQ_VERSION_'))
    return '已开始校验，完成后切换序列'


def draw(box, ob, btn):
    btn(box, 'SEQ_VERSIONS', '刷新序列版本', 'FILE_REFRESH')
    if not _listing or _listing[:2] != (bpy.context.scene.session_uid, ob.session_uid):
        return
    if not _listing[2]:
        box.label(text='当前缓存中未找到此云的序列')
        return
    box.label(text='切换仅载入 VDB，保留当前编辑参数')
    labels = dict(COMPLETE='完整', PARTIAL='未完成', INVALID='异常')
    for item in _listing[2]:
        card = box.box()
        start, count = item['start'], item['count']
        label = labels[item['status']]
        card.label(text=f"{'当前 · ' if item['current'] else ''}{label} · {start}–{start+count-1} 帧")
        card.label(text=f"{cache_mgr.format_bytes(item['bytes'])} · 缺 {len(item['missing'])} 帧")
        if item['missing']:
            frames = ', '.join(map(str,item['missing'][:5]))
            card.label(text=frames+(' …' if len(item['missing'])>5 else ''))
        if item['reason']:
            card.label(text=item['reason'])
        path = item['path']
        for i in range(0, len(path), 28):
            card.label(text=path[i:i+28])
        if item['status'] == 'COMPLETE':
            btn(card, 'SEQ_VERSION_'+item['name'], '校验并切换' if not item['current'] else '重新校验当前版', 'IMPORT')
