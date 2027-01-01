"""Collect selected scenes as portable shots sharing a checked VDB cache."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace

import bpy

from . import cache_mgr, handoff, sequence, take

FORMAT = 're-cloud.shots/1'


def partial(dest):
    path = Path(dest)
    return path.with_name(path.name+'.partial')


def _metadata(sc):
    data = dict(name=sc.name, start=sc.frame_start, end=sc.frame_end,
                fps=sc.render.fps, fps_base=sc.render.fps_base,
                render={k:getattr(sc.render, k) for k in ('resolution_x', 'resolution_y',
                        'resolution_percentage', 'pixel_aspect_x', 'pixel_aspect_y')})
    cam = sc.camera
    if cam:
        if cam.type != 'CAMERA' or cam.data.type not in ('PERSP', 'ORTHO'):
            raise ValueError('仅支持透视或正交相机')
        settings = ('type', 'lens', 'sensor_fit', 'sensor_width', 'sensor_height', 'ortho_scale',
                    'shift_x', 'shift_y', 'clip_start', 'clip_end')
        focus = cam.data.dof
        dof = {k:getattr(focus,k) for k in ('use_dof','focus_distance','aperture_fstop',
               'aperture_blades','aperture_rotation','aperture_ratio')}
        if focus.use_dof and focus.focus_object:
            if focus.focus_subtarget:
                raise ValueError('骨骼对焦暂不支持，请改用固定焦距')
            axis = cam.matrix_world.col[2].xyz.normalized()
            offset = focus.focus_object.matrix_world.translation - cam.matrix_world.translation
            dof['focus_distance'] = abs(axis.dot(offset))
        data['camera'] = dict(name=cam.name, dof=dof, settings={k:getattr(cam.data,k) for k in settings},
                              matrix=[list(row) for row in cam.matrix_world])
    return data


def _plan(ctx):
    if sequence.job.active:
        raise ValueError('请先结束序列任务')
    selected = sorted((s for s in bpy.data.scenes if s.ac_batch_include and not s.library),
                      key=lambda s:s.name)
    if not selected:
        raise ValueError('请先勾选要交付的场景')
    files, items, rows, plan = {}, [], [], []
    offset = 0
    # Traverse each Blender scene once. Mixed references and the per-shot
    # plans must see the same clouds and the same version of each manifest.
    manifests = {}
    for sc in selected:
        view = ctx.view_layer if sc == ctx.scene else sc.view_layers[0]
        view.update()
        local = SimpleNamespace(scene=sc, view_layer=view)
        clouds = sorted((o for o in sc.objects if o.type == 'VOLUME' and o.ac_cloud.is_cloud),
                        key=lambda o:o.name)
        try:
            items.append((local, clouds, _metadata(sc)))
        except (ValueError, OSError) as exc:
            raise ValueError(f'{sc.name} · {exc}') from exc
    mixed = handoff._mixed_roots(ob for _, clouds, _ in items for ob in clouds)
    for i, (local, clouds, shot) in enumerate(items, 1):
        sc = local.scene
        try:
            info, _, sources = handoff._collect(local, None, clouds, offset=offset, mixed=mixed,
                                               manifests=manifests)
            # Shared entries still consume local slots, even if another shot owns the copy.
            offset += len(sources)
            errors = info['errors'] + info['missing']
            if errors:
                raise ValueError(errors[0])
            names = []
            for source, spec in sources.items():
                actual = files.setdefault(source, spec)
                if actual[1:] != spec[1:]:
                    raise ValueError(f'{source.name} · 共享文件的配方记录不一致')
                names.append(actual[0].as_posix())
        except (ValueError, OSError) as exc:
            raise ValueError(f'{sc.name} · {exc}') from exc
        rows.append(dict(name=sc.name, project=f'Shot_{i:03d}.blend', count=len(clouds),
                         status='PENDING', files=names, bytes=info['bytes'],
                         camera=shot.get('camera',{}).get('name'), start=shot['start'], end=shot['end'],
                         fps=shot['fps'], fps_base=shot['fps_base']))
        # Cache ownership depends on the scene list and source mapping. Always
        # regenerate the small projects so a resumed shot picks up art edits.
        plan.append([sc.name, [(str(src), files[src][1]) for src in sources]])
    if len({spec[0] for spec in files.values()}) != len(files):
        raise ValueError('多个源文件映射到了同一个交付路径')
    identity = hashlib.sha256(json.dumps(plan,ensure_ascii=False).encode()).hexdigest()
    size = sum(p.stat().st_size for p in files)
    result = dict(format=FORMAT, status='PENDING', plan=identity, shots=rows, bytes=size,
                  saved_bytes=sum(row['bytes'] for row in rows)-size, unique_files=len(files),
                  copied=0, reused=0, blake2b_256={})
    return result, items, files


def _paths(stage, rows):
    allowed = {'batch.json'}
    for row in rows:
        allowed.add(row['project'])
        allowed.update(row['files'])
    folders = {p.as_posix() for name in allowed for p in Path(name).parents}
    for root, dirs, files in os.walk(stage):
        for name in dirs+files:
            path = Path(root)/name
            if (path.is_symlink() or path.resolve(strict=True) != path
                    or path.relative_to(stage).as_posix() not in (folders if name in dirs else allowed)):
                raise ValueError('断点目录含非本次交付内容，请改用新目录 · '+name)


def _checkpoint(stage, result, work):
    temp = work/'batch.json'
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    os.replace(temp,stage/'batch.json')


def _resume(stage, result):
    if stage.is_symlink() or stage.resolve() != stage:
        raise ValueError('断点目录不能是链接')
    if not stage.exists():
        return
    _paths(stage,result['shots'])
    path = stage/'batch.json'
    if not path.is_file():
        raise ValueError('断点目录没有批次清单，请使用新目录')
    saved = json.loads(path.read_bytes())
    if (not isinstance(saved,dict) or saved.get('format') != FORMAT
            or saved.get('status') not in ('COPYING','WRITING','INTERRUPTED')
            or saved.get('destination') != result['destination']
            or saved.get('plan') != result['plan']):
        raise ValueError('断点与当前场景或缓存列表不符，请使用新目录')


def _cache(stage, work, result, files):
    checks = result['blake2b_256']
    for src, (relative, key, record) in files.items():
        dest = stage/relative
        name = relative.as_posix()
        if (dest.is_file() and dest.stat().st_size == src.stat().st_size
                and (digest := take.digest(dest)) == take.digest(src)
                and (digest == record['blake2b'] if key is None else take.valid_frame(dest,key,record))):
            result['reused'] += 1
        else:
            if shutil.disk_usage(stage).free < src.stat().st_size + 8*1024**2:
                raise ValueError('空间不足，请释放后继续')
            temp = work/src.name
            digest = handoff._copy(src,temp,key,record)
            dest.parent.mkdir(exist_ok=True, parents=True)
            os.replace(temp,dest)
            result['copied'] += 1
        checks[name] = digest
    for relative, key, _ in files.values():
        if key is None:
            _, records = take.inspect_manifest((stage/relative).parent)
            for i, item in enumerate(records or [], 1):
                name = (relative.parent/take.frame_name(i)).as_posix()
                if checks.get(name) != item['blake2b']:
                    raise ValueError('交接期间序列清单有变，请重新检查')


@contextmanager
def _exclusive(dest):
    # On Windows the OS also releases and removes this lock on process exit.
    path = dest.with_name('.'+dest.name+'.re-cloud-lock')
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os,'O_TEMPORARY',0)
    try:
        fd = os.open(path,flags,0o600)
    except FileExistsError as exc:
        raise ValueError('该批次正在交付或锁文件被占用') from exc
    try:
        yield
    finally:
        os.close(fd)
        if not hasattr(os,'O_TEMPORARY'):
            path.unlink(missing_ok=True)


def export(ctx, dest):
    dest = Path(dest)
    if not dest.name or not dest.parent.is_dir():
        raise ValueError('请先选择已有的上级目录')
    dest = dest.parent.resolve()/dest.name
    with _exclusive(dest):
        return _deliver(ctx,dest)


def _deliver(ctx,dest):
    if dest.exists() or dest.is_symlink():
        raise ValueError('交付目录已存在，请更换批次名称')
    stage = partial(dest)
    report, items, files = _plan(ctx)
    report['destination'] = dest.name
    if any(p.is_relative_to(stage) for p in files):
        raise ValueError('源缓存不能位于断点目录内')
    _resume(stage, report)
    stamps = {src:(src.stat().st_size,src.stat().st_mtime_ns) for src in files}
    shots = report['shots']
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.cloud-batch-') as scratch:
        work = Path(scratch)
        report['status'] = 'COPYING'
        if stage.exists():
            _checkpoint(stage,report,work)
        else:
            initial = work/'initial'
            initial.mkdir()
            _checkpoint(initial,report,work)
            initial.rename(stage)
        current = None
        try:
            _cache(stage,work,report,files)
            report['status'] = 'WRITING'
            for row,(local,clouds,shot) in zip(shots,items,strict=True):
                current = row
                row['status'] = 'WRITING'
                _checkpoint(stage,report,work)
                with tempfile.TemporaryDirectory(dir=work) as folder:
                    package = Path(folder)/'package'
                    package.mkdir()
                    project = handoff._write_project(local,clouds,files,package,
                                                     dict(**shot,cache_root=str(stage)))
                    name = row['project']
                    report['blake2b_256'][name] = take.digest(project)
                    os.replace(project,stage/name)
                row['status'] = 'PASS'
                current = None
            for src, (size, stamp) in stamps.items():
                stat = src.stat()
                if (stat.st_size,stat.st_mtime_ns) != (size,stamp):
                    raise ValueError(f'交接期间源文件已变化 · {src.name}')
            _paths(stage,shots)
            for name, expected in report['blake2b_256'].items():
                if take.digest(stage/name) != expected:
                    raise ValueError('交付文件在写入期间发生变化 · '+name)
            handoff._verify_manifests(files, stage)
            if dest.exists() or dest.is_symlink():
                raise FileExistsError('交接目录已被占用')
            report['status'] = 'PASS'
            _checkpoint(stage,report,work)
            stage.rename(dest)
        except Exception as exc:
            report.update(status='INTERRUPTED',error=str(exc))
            if current is not None:
                current.update(status='FAIL',error=str(exc))
            _checkpoint(stage,report,work)
            raise
    return report


def action(ctx, code):
    sc = ctx.scene
    sc.ac_batch_summary = ''
    if code == 'BATCH_CHECK':
        result = _plan(ctx)[0]
    else:
        parent = sc.ac_handoff_folder.strip()
        name = sc.ac_batch_name.strip()
        if not parent or (parent.startswith('//') and not bpy.data.filepath):
            raise ValueError('请先指定上级目录，未保存工程请使用绝对路径')
        if not name or name in ('.','..') or any(c in name for c in '\\/:*?"<>|') or name.endswith('.'):
            raise ValueError('批次名称只能是一个普通目录名')
        dest = Path(bpy.path.abspath(parent))/name
        if not dest.is_absolute():
            raise ValueError('请选择绝对目录或工程相对目录')
        try:
            result = export(ctx,dest)
        except Exception as exc:
            sc.ac_batch_summary = '交付中断 · '+str(exc)
            raise
    lines = [f"{len(result['shots'])} 镜头 · {result['unique_files']} 个缓存文件",
             f"合计 {cache_mgr.format_bytes(result['bytes'])} · 节省 {cache_mgr.format_bytes(result['saved_bytes'])}"]
    if result['status'] == 'PASS':
        lines.append(f"新复制 {result['copied']} · 续传复用 {result['reused']}")
    lines.extend(f"{r['name']} · {r['count']} 朵 · {r['project']}" for r in result['shots'])
    sc.ac_batch_summary = '\n'.join(lines)
    return lines[0]


def draw(lay, sc, btn):
    title, box = lay.panel('AC_batch19', default_closed=True)
    title.label(text='批量交付 · 按场景',icon='SCENE_DATA')
    if not box:
        return
    box.label(text='每景全部插件云及当前机位')
    for scene in bpy.data.scenes:
        if not scene.library:
            box.prop(scene,'ac_batch_include',text=scene.name)
    box.prop(sc,'ac_handoff_folder',text='')
    box.prop(sc,'ac_batch_name')
    row = box.row(align=True)
    btn(row,'BATCH_CHECK','检查镜头','VIEWZOOM')
    btn(row,'BATCH_EXPORT','交付 / 续传','DUPLICATE')
    for line in sc.ac_batch_summary.splitlines():
        for i in range(0,len(line),28):
            box.label(text=line[i:i+28])


def register():
    bpy.types.Scene.ac_batch_include = bpy.props.BoolProperty(name='批量交付此场景',options=set())
    bpy.types.Scene.ac_batch_name = bpy.props.StringProperty(name='批次',default='CloudShots')
    bpy.types.Scene.ac_batch_summary = bpy.props.StringProperty(options={'SKIP_SAVE'})


def unregister():
    del bpy.types.Scene.ac_batch_summary,bpy.types.Scene.ac_batch_name,bpy.types.Scene.ac_batch_include
