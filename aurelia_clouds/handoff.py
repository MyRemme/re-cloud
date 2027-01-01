"""Collect selected clouds into a self-contained, native Blender playback scene."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace

import bpy
from mathutils import Matrix

from . import cache_mgr, take


def _legacy_keys(ctx, ob, spec):
    """A pre-1.5 file cannot attest to its own frame number."""
    from . import engine, geometry, sequence
    plan = sequence.describe(ctx, ob, sync_sun=False)
    if any(plan[k] != v for k,v in spec.items()):
        raise ValueError('旧版序列与当前配方不匹配，请恢复原参数后校验续烘')
    mesh = geometry.packet(ob.ac_cloud)
    for i in range(spec['count']):
        plan['controls']['weather']['phase'] = i/(spec['count'] if spec['loop'] else spec['count']-1)
        yield engine.plan(SimpleNamespace(**plan['controls']), plan['handles'], True, mesh)[2]


def _selected(ctx):
    return [ob for ob in ctx.selected_objects if ob.type == 'VOLUME' and ob.ac_cloud.is_cloud]


def _path(ob):
    return Path(bpy.path.abspath(ob.data.filepath, library=ob.data.library)).resolve()


_FRAME = re.compile(r'Cloud_([0-9]{5})\.vdb', re.IGNORECASE)


def _mixed_roots(objects):
    """Reserve a common directory if a still also names a numbered frame.

    A batch gathers one scene at a time. A still in an earlier scene must not
    claim CloudBakes/Stills for a file needed by a later scene's sequence.
    Leave ordinary deliveries, including their existing checkpoints, alone.
    """
    sequences, stills = set(), set()
    for ob in objects:
        # Blender's //folder/file is relative to the blend, not a UNC root.
        if _FRAME.fullmatch(ob.data.filepath.replace('\\', '/').rsplit('/', 1)[-1]):
            roots = sequences if ob.data.is_sequence else stills
            roots.add(_path(ob).parent)
    return {root:i for i,root in enumerate(sorted(sequences & stills))}


def _materials(ob, errors):
    # Do not silently export a shader that refers back to another project.
    trees = set()
    for slot in ob.material_slots:
        mat = slot.material
        if mat:
            if mat.library or (mat.animation_data and mat.animation_data.drivers):
                errors.add(f'{ob.name} · 请先本地化材质并移除外部驱动')
            if mat.node_tree:
                trees.add(mat.node_tree)
    checked = set()
    while trees:
        tree = trees.pop()
        if tree in checked:
            continue
        checked.add(tree)
        if tree.library or (tree.animation_data and tree.animation_data.drivers):
            errors.add(f'{ob.name} · 节点组引用外部库或驱动')
        for node in tree.nodes:
            if node.type == 'GROUP' and node.node_tree:
                trees.add(node.node_tree)
            image = getattr(node, 'image', None)
            if image and (image.library or not image.packed_file):
                errors.add(f'{ob.name} · 请先打包材质贴图 {image.name}')
            if getattr(node, 'object', None) or getattr(node, 'filepath', ''):
                errors.add(f'{ob.name} · 材质节点 {node.name} 需要外部对象或文件')


def _collect(ctx, target, clouds=None, *, offset=0, mixed=None, manifests=None):
    if clouds is None:
        clouds = _selected(ctx)
    if mixed is None:
        mixed = _mixed_roots(clouds)
    missing, external, errors = set(), set(), set()
    project = Path(bpy.data.filepath).resolve().parent if bpy.data.filepath else None
    files = {}
    if manifests is None:
        manifests = {}

    def sequence_info(root):
        if root not in manifests:
            before = take.manifest_state(root)
            spec, records = take.inspect_manifest(root)
            if before is None or before != take.manifest_state(root):
                raise ValueError('预检期间序列清单已变化，请重新检查')
            # Local to this delivery. Matching frame digests alone cannot
            # establish that the version key or time range stayed the same.
            stamp, digest = before
            receipt = dict(identity=stamp, size=stamp[2], blake2b=digest)
            index = f'mixed_{mixed[root]:04d}' if root in mixed else f'{offset+len(files):04d}'
            base = Path('CloudBakes')/'Sequences'/f'{index}_{spec["key"]}'
            manifests[root] = spec, records, base, receipt
        return manifests[root]

    def claim(src, relative, key, record=None):
        # A path identifies bytes, not the recipe expected by each user.
        original = files.setdefault(src, (relative, key, record))
        if original[1:] != (key, record):
            errors.add(f'{src.name} · 共享文件的配方记录不一致')

    if not clouds:
        errors.add('请先选中要交接的体积云')
    for ob in clouds:
        _materials(ob, errors)
        if not ob.data.filepath:
            errors.add(f'{ob.name} · 未指定 VDB 文件')
            continue
        src = _path(ob)
        if ob.data.is_sequence:
            manifest = src.parent/'sequence.json'
            if not manifest.is_file():
                missing.add(str(manifest))
                continue
            try:
                spec, records, base, receipt = sequence_info(src.parent)
                if (src.name != take.frame_name(1) or ob.data.frame_duration != spec['count']
                        or ob.data.frame_offset or ob.ac_cloud.key != spec['key']):
                    raise ValueError('序列首帧、偏移、帧数或配方与清单不符')
            except (ValueError, OSError) as exc:
                errors.add(f'{ob.name} · {exc}')
                continue
            if records is not None and manifest in files:
                continue
            if records is None:
                try:
                    keys = list(_legacy_keys(ctx, ob, spec))
                except (ValueError, RuntimeError) as exc:
                    errors.add(f'{ob.name} · {exc}')
                    continue
            claim(manifest, base/'sequence.json', None, receipt)
            for i in range(spec['count']):
                name = take.frame_name(i+1)
                record = records[i] if records else None
                claim(src.parent/name, base/name, record['key'] if record else keys[i], record)
        else:
            frame = _FRAME.fullmatch(src.name)
            if frame and src.parent in mixed:
                try:
                    spec, records, base, _ = sequence_info(src.parent)
                except (ValueError, OSError) as exc:
                    errors.add(f'{ob.name} · {exc}')
                    continue
                number = int(frame[1])
                if 1 <= number <= spec['count']:
                    record = records[number-1] if records else None
                    if record and record['key'] != ob.ac_cloud.key:
                        errors.add(f'{src.name} · 共享文件的配方记录不一致')
                    claim(src, base/take.frame_name(number), ob.ac_cloud.key, record)
                    continue
            claim(src, Path('CloudBakes')/'Stills'/f'{offset+len(files):04d}'/src.name, ob.ac_cloud.key)

    size = 0
    for src, (_, key, record) in files.items():
        if project is None or not src.is_relative_to(project):
            external.add(str(src))
        if not src.is_file():
            missing.add(str(src))
            continue
        n = src.stat().st_size
        size += n
        if not n or (record and n != record['size']):
            errors.add(f'{src.name} · 文件大小异常')
    if target is not None:
        dest = Path(target)
        if dest.exists() or dest.is_symlink():
            errors.add('交接目录已存在，请使用新目录')
        elif not dest.parent.is_dir():
            errors.add('交接目录的上级目录不存在')
        elif shutil.disk_usage(dest.parent).free < size + 8*1024**2:
            errors.add('目标磁盘空间不足，请预留场景及清单空间')
    report = dict(count=len(clouds), bytes=size, missing=sorted(missing), external=sorted(external),
                  errors=sorted(errors), files=len(files))
    return report, clouds, files


def inspect(ctx, target=None):
    return _collect(ctx, target)[0]


def _collection(clouds, files, target):
    """Stage only detached objects. A partial Scene write can crash Blender 5.2.2
    while copying a new, unevaluated view layer in the interactive process.
    """
    collection = bpy.data.collections.new('Clouds')
    copies = []
    volumes = []
    anchor = None
    try:
        for src in clouds:
            v = src.data.copy()
            volumes.append(v)
            v.animation_data_clear()
            v.filepath = '//' + files[_path(src)][0].as_posix()
            # File copies are deduplicated independently from material slots.
            v.materials.clear()
            for slot in src.material_slots:
                v.materials.append(slot.material)
            ob = bpy.data.objects.new(src.name, v)
            copies.append(ob)
            collection.objects.link(ob)
            matrix = src.matrix_world.copy()
            ob.matrix_world = matrix
            # Rotation under a nonuniformly scaled parent can shear. Blender's
            # location, rotation and scale alone cannot encode this matrix.
            if any(abs(a-b)>1e-5 for row, base in zip(matrix, ob.matrix_basis) for a,b in zip(row,base)):
                if anchor is None:
                    anchor = bpy.data.objects.new('交接 · 世界坐标', None)
                    copies.append(anchor)
                    collection.objects.link(anchor)
                ob.parent = anchor
                ob.matrix_basis = Matrix.Identity(4)
                ob.matrix_parent_inverse = matrix
            ob.active_material_index = src.active_material_index
            for attr in ('visible_camera','visible_shadow','visible_diffuse','visible_glossy',
                         'visible_transmission','visible_volume_scatter','hide_render'):
                setattr(ob,attr,getattr(src,attr))
        bpy.data.libraries.write(str(target), {collection}, path_remap='NONE', compress=True)
    finally:
        bpy.data.collections.remove(collection)
        for ob in copies:
            bpy.data.objects.remove(ob,do_unlink=True)
        for v in volumes:
            if not v.users:
                bpy.data.volumes.remove(v)


def _copy(src, dst, key, record):
    dst.parent.mkdir(parents=True, exist_ok=True)
    digest = take.digest(src)
    if record and digest != record['blake2b']:
        raise ValueError(f'{src.name} · 摘要与序列清单不一致')
    shutil.copyfile(src, dst)
    if take.digest(dst) != digest or take.digest(src) != digest:
        raise ValueError(f'{src.name} · 复制校验失败')
    if key is not None and not take.valid_frame(dst, key, record):
        raise ValueError(f'{src.name} · 网格或配方校验失败')
    return digest


def _verify_manifests(files, stage):
    """Recheck only the sequence manifests, including those reused on resume."""
    for src, (relative, key, record) in files.items():
        if key is None:
            expected = record['blake2b']
            if (take.manifest_state(src.parent) != (record['identity'], expected)
                    or take.digest(stage/relative) != expected):
                raise ValueError(f'交接期间序列清单已变化，请重新检查 · {src.parent.name}')


def _write_project(ctx, clouds, files, stage, shot=None):
    project = stage/'Clouds.blend'
    library = stage/'cloud-library.blend'
    _collection(clouds, files, library)
    env = os.environ.copy()
    for key in ('RESOURCES','SCRIPTS','CONFIG','EXTENSIONS','DATAFILES'):
        profile = stage.parent/key.lower()
        profile.mkdir()
        env['BLENDER_USER_'+key] = str(profile)
    result = subprocess.run([bpy.app.binary_path,'-b','--factory-startup','--disable-autoexec',
                             '--python-exit-code','1','--python',str(Path(__file__).with_name('handoff_writer.py')),
                             '--',str(stage),str(ctx.scene.render.fps),repr(ctx.scene.render.fps_base),
                             json.dumps(shot,ensure_ascii=False)],
                            capture_output=True, timeout=180, env=env,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode or not project.is_file():
        print((result.stdout+result.stderr).decode('utf8','replace')[-2000:])
        raise RuntimeError('独立保存交接工程失败，请查看控制台')
    library.unlink()
    return project


def export(ctx, dest, *, on_inspect=None):
    from . import sequence
    if sequence.job.active:
        raise ValueError('请先结束序列任务')
    dest = Path(dest).absolute()
    ctx.view_layer.update()
    report, clouds, files = _collect(ctx, dest)
    if on_inspect is not None:
        on_inspect(report)
    failures = report['errors'] + report['missing']
    if failures:
        raise ValueError('无法交接 · ' + failures[0])
    # Stage next to the destination. Failure must leave no partial delivery.
    with tempfile.TemporaryDirectory(prefix='.re-cloud-',dir=dest.parent) as tmp:
        stage = Path(tmp)/'package'
        checks = {}
        for src, (relative, key, record) in files.items():
            checks[relative.as_posix()] = _copy(src, stage/relative, key, record)
        for src, (relative, key, _) in files.items():
            if key is None:
                _, records = take.inspect_manifest((stage/relative).parent)
                if records:
                    for i, item in enumerate(records, 1):
                        if checks.get((relative.parent/take.frame_name(i)).as_posix()) != item['blake2b']:
                            raise ValueError('交接期间清单已变更')
        project = _write_project(ctx, clouds, files, stage)
        checks[project.name] = take.digest(project)
        result = dict(format=1, count=len(clouds), bytes=report['bytes'], blake2b_256=checks)
        (stage/'handoff.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
        _verify_manifests(files, stage)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError('交接目录已存在，请重新选择')
        stage.rename(dest)
    return result


def action(ctx, code):
    sc = ctx.scene
    parent = sc.ac_handoff_folder.strip()
    if parent.startswith('//') and not bpy.data.filepath:
        raise ValueError('相对目录需要先保存工程')
    dest = Path(bpy.path.abspath(parent))/time.strftime('re-cloud-%Y%m%d-%H%M%S') if parent else None

    def summary(report):
        lines = [f"{report['count']} 朵云 · {report['files']} 个文件 · {cache_mgr.format_bytes(report['bytes'])}",
                 f"外部文件 {len(report['external'])} · 缺失 {len(report['missing'])}"]
        lines.extend(report['errors'])
        lines.extend(report['missing'])
        lines.extend(sorted({str(Path(path).parent) for path in report['external']}))
        sc.ac_handoff_summary = '\n'.join(lines)
        return lines[0]

    if code == 'HANDOFF_COPY':
        if not dest or not dest.is_absolute():
            raise ValueError('请选择交接目标的上级目录')
        export(ctx, dest, on_inspect=summary)
        sc.ac_handoff_summary = '已交接至\n' + str(dest)
        return '已交接至 '+str(dest)
    return summary(inspect(ctx, dest))


def draw(lay, sc, btn):
    h, box = lay.panel('AC_handoff17', default_closed=True)
    h.label(text='工程交接 · 选中云',icon='PACKAGE')
    if box:
        box.label(text='复制当前世界变换、材质和 VDB')
        box.label(text='生成原生播放工程，保留源文件')
        box.prop(sc, 'ac_handoff_folder', text='')
        row = box.row(align=True)
        btn(row, 'HANDOFF_CHECK', '检查依赖', 'VIEWZOOM')
        btn(row, 'HANDOFF_COPY', '复制到新目录', 'DUPLICATE')
        for line in sc.ac_handoff_summary.splitlines():
            for i in range(0, len(line), 28):
                box.label(text=line[i:i+28])
