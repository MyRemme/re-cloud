"""Blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python
tests/v19/verify_batch.py -- [--archive ZIP] --output NEW_DIR
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import zipfile

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

sys.dont_write_bytecode = True
script = Path(__file__).resolve()
repo = script.parents[2]
ctx = bpy.context


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False)+'\n', encoding='utf8')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, lambda: hashlib.blake2b(digest_size=32)).hexdigest()


def signature(root):
    return {path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, digest(path))
            for path in root.rglob('*') if path.is_file()}


def matrix(ob):
    return [x for row in ob.matrix_world for x in row]


def timing(volume):
    return ([volume.frame_start, volume.frame_duration, volume.frame_offset, volume.sequence_mode]
            if volume.is_sequence else None)


def native(directory, expected_file, index):
    """One pristine process per shot. Import neither the test package nor the add-on."""
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Scene, 'ac_batch_include')
    shot = json.loads((directory/'batch.json').read_bytes())['shots'][index]
    expected = json.loads(expected_file.read_bytes())[shot['name']]
    project = directory/shot['project']
    assert bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=True, use_scripts=False) == {'FINISHED'}
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object, 'ac_cloud')
    assert len(bpy.data.scenes) == 1 and not bpy.data.libraries
    sc = ctx.scene
    start, end = expected['range']
    assert (sc.frame_start, sc.frame_end) == (start, end)
    assert sc.render.fps == expected['fps'] and abs(sc.render.fps_base-expected['fps_base']) < 1e-6
    camera = sc.camera
    assert camera and camera.type == 'CAMERA' and abs(camera.data.lens-expected['lens']) < 1e-5
    clouds = sorted((o for o in sc.objects if o.type == 'VOLUME'), key=lambda o:o.matrix_world.translation.x)
    objects = {camera, *clouds}
    if expected['sheared']:
        assert camera.parent and camera.parent.type == 'EMPTY'
        objects.add(camera.parent)
        assert camera.data.dof.use_dof and camera.data.dof.aperture_fstop == 3.25
        assert camera.data.dof.focus_distance == 42
    assert set(bpy.data.objects) == set(sc.objects) == objects
    assert len(clouds) == shot['count'] == len(expected['clouds'])
    for frame in expected['frames']:
        sc.frame_set(frame)
        dg = ctx.evaluated_depsgraph_get()
        assert max(abs(x-y) for x,y in zip(matrix(camera), expected['camera'])) < 1e-5
        for ob, item in zip(clouds, expected['clouds'], strict=True):
            assert max(abs(x-y) for x,y in zip(matrix(ob), item['matrix'])) < 1e-5
            assert ob.active_material and ob.data.filepath.startswith('//') and timing(ob.data) == item['timing']
            grids = ob.evaluated_get(dg).data.grids
            grids.load()
            assert not grids.error_message and sorted(g.name for g in grids) == ['density', 'sunlight']
            path = Path(bpy.path.abspath(grids.frame_filepath)).resolve()
            assert path.is_relative_to(directory/'CloudBakes')
            assert path.relative_to(directory).as_posix() in shot['files']
            assert digest(path) == item['frames'][str(frame)], (shot['name'], frame, ob.name)
    print('NATIVE BATCH PASS', shot['project'], expected['frames'], flush=True)


def state():
    scenes = [(s.session_uid, s.ac_batch_include, s.frame_start, s.frame_end, s.frame_current,
               s.frame_subframe, s.render.fps, s.render.fps_base, s.camera.session_uid,
               s.camera.data.lens, matrix(s.camera), sorted(o.session_uid for o in s.objects))
              for s in bpy.data.scenes]
    clouds = [(o.session_uid, o.data.session_uid, o.data.filepath, timing(o.data), o.ac_cloud.key,
               o.active_material.session_uid, matrix(o)) for o in bpy.data.objects if o.type == 'VOLUME']
    ids = [sorted((d.session_uid, d.name) for d in blocks) for blocks in
           (bpy.data.collections, bpy.data.objects, bpy.data.volumes, bpy.data.materials, bpy.data.cameras)]
    return (bpy.data.filepath, ctx.scene.session_uid, ctx.object.session_uid,
            sorted(o.session_uid for o in ctx.selected_objects), scenes, clouds, ids)


def setup(source):
    first = ctx.scene
    first.name = '01 晨光'
    other = bpy.data.scenes.new('02 远景')
    skip = bpy.data.scenes.new('03 不交付')
    cache = source/'云缓存'
    for scene in (first, other, skip):
        scene.ac_live = False
        scene.ac_batch_include = scene != skip
        scene.ac_cloud.folder = str(cache)
    first.frame_start, first.frame_end = 7, 11
    first.render.fps, first.render.fps_base = 30, 1.001
    other.frame_start, other.frame_end = 8, 10
    other.render.fps, other.render.fps_base = 25, 1.
    first.camera.data.lens = 38
    other.camera = None
    camera = bpy.data.objects.new('镜头二', bpy.data.cameras.new('长焦'))
    other.collection.objects.link(camera)
    other.camera = camera
    camera.data.lens = 58
    for ob, loc in [(first.camera, (3, -45, 6)), (camera, (-8, -63, 4))]:
        ob.location = loc
        ob.rotation_euler = (-ob.location).to_track_quat('-Z', 'Y').to_euler()
    skip.collection.objects.link(first.camera)
    skip.camera = first.camera
    anchor = bpy.data.objects.new('镜头变换', None)
    other.collection.objects.link(anchor)
    anchor.scale = (1.3, 0.8, 1.6)
    camera.parent = anchor
    camera.data.dof.use_dof = True
    camera.data.dof.aperture_fstop = 3.25
    camera.data.dof.focus_distance = 42
    cube = first.objects['Cube']
    first.ac_cloud.preview = '96'

    def cloud(seed):
        addon.select(ctx, cube)
        first.ac_cloud.seed = seed
        addon.run(ctx, 'NEW')
        return ctx.object

    stills = {}
    for scene, seed in ((first, 3), (other, 5), (skip, 7)):
        ob = cloud(seed)
        ob.ac_cloud.quality = '256'
        addon.run(ctx, 'BAKE')
        ob.location.x = -11
        stills[scene.name] = Path(bpy.path.abspath(ob.data.filepath)).resolve()
        if scene != first:
            addon.select(ctx, cube)
            original, = ob.users_collection
            scene.collection.objects.link(ob)
            original.objects.unlink(ob)
        if scene == other:
            instance = ob.copy()
            scene.collection.objects.link(instance)
            instance.location.x = 12
    assert len(set(stills.values())) == 3
    seq = cloud(13)
    addon.run(ctx, 'ART_盛夏积云')
    p = seq.ac_cloud
    p.begin, p.end, p.seq_res, p.seq_sample, p.loop = 7, 11, '64', 'FIXED', False
    addon.run(ctx, 'SEQ_START')
    job = addon.sequence.job
    deadline = time.monotonic()+60
    while job.active:
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.004)
    assert job.n == 5 and seq.data.is_sequence and job.worker.proc is None, job.status
    shared = seq.copy()
    other.collection.objects.link(shared)
    shared.location.x = 2
    assert shared.data == seq.data
    files = [job.dest/f'Cloud_{i:05d}.vdb' for i in range(1, 6)] + [job.dest/'sequence.json']
    expected = {}
    for scene, n in ((other, 3), (first, 2)):
        ctx.window.scene = scene
        scene.frame_set(9, subframe=.25)
        ctx.view_layer.update()
        frames = [scene.frame_start, 9, scene.frame_end]
        still = stills[scene.name]
        clouds = []
        for ob in sorted((o for o in scene.objects if o.type == 'VOLUME'), key=lambda o:o.location.x):
            hashes = {str(f):digest(files[f-7] if ob.data.is_sequence else still) for f in frames}
            clouds.append(dict(matrix=matrix(ob), timing=timing(ob.data), frames=hashes))
        assert len(clouds) == n
        expected[scene.name] = dict(frames=frames, range=frames[::2], sheared=scene == other, fps=scene.render.fps,
                                    fps_base=scene.render.fps_base, lens=scene.camera.data.lens,
                                    camera=matrix(scene.camera), clouds=clouds, still=digest(still))
    addon.select(ctx, cube)  # No cloud selected. The scene flags alone determine the export.
    ctx.view_layer.update()
    assert bpy.ops.wm.save_as_mainfile(filepath=str(source/'源工程.blend')) == {'FINISHED'}
    return expected, files, [stills[first.name], stills[other.name]]


def reject(dest):
    before = state()
    existing = signature(dest) if dest.exists() else None
    try:
        batch.export(ctx, dest)
    except (OSError, ValueError, RuntimeError) as exc:
        assert str(exc)
    else:
        raise AssertionError(f'Invalid batch succeeded: {dest.name}')
    assert state() == before
    if existing is None:
        assert not dest.exists()
    else:
        assert dest.is_dir() and signature(dest) == existing


def negatives(root, frame):
    occupied = root/'已有目录'
    occupied.mkdir()
    reject(occupied)
    (occupied/'保留.txt').write_text('keep', encoding='utf8')
    reject(occupied)
    backup = frame.rename(frame.with_suffix('.backup'))
    try:
        reject(root/'缺帧')
        data = bytearray(backup.read_bytes())
        data[len(data)//2] ^= 1
        frame.write_bytes(data)
        reject(root/'等长损坏')
    finally:
        backup.replace(frame)


def interrupt(dest):
    original = handoff._copy
    before = state()
    done = []

    def copy(src, dst, key, record):
        if len(done) == 2:
            raise OSError('T17 simulated copy interruption')
        result = original(src, dst, key, record)
        done.append(src)
        return result

    with patch.object(handoff, '_copy', side_effect=copy) as attempt:
        try:
            batch.export(ctx, dest)
        except (OSError, ValueError, RuntimeError) as exc:
            assert str(exc) and attempt.call_count == 3 and len(done) == 2, exc
        else:
            raise AssertionError('Copy interruption ignored')
    partial = batch.partial(dest)
    assert state() == before and not dest.exists()
    assert json.loads((partial/'batch.json').read_bytes())['status'] != 'PASS'
    cached = signature(partial/'CloudBakes')
    assert len(cached) == 2 and Counter(item[1] for item in cached.values()) == Counter(map(digest, done))
    return cached


def validate(dest, report, expected, files, stills, cached):
    assert report['status'] == 'PASS' and report['copied'] == 6 and report['reused'] == 2
    assert report['bytes'] == sum(p.stat().st_size for p in files+stills)
    assert not batch.partial(dest).exists()
    saved = json.loads((dest/'batch.json').read_bytes())
    for key in ('status', 'shots', 'bytes', 'copied', 'reused', 'blake2b_256'):
        assert saved[key] == report[key], key
    projects = {'Shot_001.blend', 'Shot_002.blend'}
    assert {p.name for p in dest.iterdir()} == projects | {'batch.json', 'CloudBakes'}
    assert cached.items() <= signature(dest/'CloudBakes').items(), 'Resumed export rewrote verified files'
    checks = {k:h for k, (_,h) in signature(dest).items() if k != 'batch.json'}
    assert checks == report['blake2b_256'] and len(checks) == 10
    shots = report['shots']
    assert len(shots) == 2 and {row['name'] for row in shots} == set(expected)
    assert {row['project'] for row in shots} == projects
    shared = [digest(p) for p in files]
    for row in shots:
        spec = expected[row['name']]
        assert row['status'] == 'PASS' and row['count'] == len(spec['clouds'])
        assert len(set(row['files'])) == len(row['files']) == 7
        assert all(k.startswith('CloudBakes/') and k in checks for k in row['files'])
        assert Counter(checks[k] for k in row['files']) == Counter([*shared, spec['still']])
    a, b = [set(s['files']) for s in shots]
    assert len(a & b) == 6 and a | b == checks.keys()-projects


def shared_slots(tmp):
    # Real data-blocks in three scenes. A, then A+B, then a same-named B
    # from another directory. A shared reference must still consume a slot.
    scenes = [bpy.data.scenes.new('位置测试'+str(n)) for n in range(3)]
    saved = [sc for sc in bpy.data.scenes if sc.ac_batch_include]
    originals = [ob for ob in bpy.data.objects if ob.type == 'VOLUME' and not ob.data.is_sequence]
    copies = []
    try:
        for sc in saved:
            sc.ac_batch_include = False
        for sc in scenes:
            sc.ac_batch_include = True
        first, second = originals[:2]
        for i,(scene,src) in enumerate(((scenes[0],first), (scenes[1],first),
                                        (scenes[1],second), (scenes[2],second))):
            ob = src.copy()
            ob.data = src.data.copy()
            copies.append(ob)
            ob.name = '测试占位'+str(i)
            scene.collection.objects.link(ob)
        original = handoff._path(second)
        duplicate = tmp/original.name
        shutil.copyfile(original,duplicate)
        copies[-1].data.filepath = str(duplicate)
        plan, _, mapping = batch._plan(ctx)
        assert len(mapping) == len({s[0] for s in mapping.values()}) == 3
        assert set(plan['shots'][1]['files']).isdisjoint(plan['shots'][2]['files'])
    finally:
        for ob in copies:
            data = ob.data
            bpy.data.objects.remove(ob,do_unlink=True)
            bpy.data.volumes.remove(data)
        for sc in scenes:
            bpy.data.scenes.remove(sc)
        for sc in saved:
            sc.ac_batch_include = True


def more_interruptions(tmp):
    dest = tmp/'恢复检查'
    before = state()
    interrupt(dest)
    stage = batch.partial(dest)
    extra = stage/'我的文件.txt'
    extra.write_bytes(b'keep')
    backup = signature(stage)
    reject(dest)
    assert signature(stage) == backup
    extra.unlink()
    other = bpy.data.scenes['02 远景']
    other.ac_batch_include = False
    try:
        reject(dest)
    finally:
        other.ac_batch_include = True
    # Break a copied file without changing its size. The intact one must be reused.
    item = next((stage/'CloudBakes').rglob('*.vdb'))
    item.write_bytes(bytes(item.stat().st_size))
    original = handoff._write_project
    calls = 0

    def write(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('interrupted second shot')
        return original(*args, **kwargs)

    with patch.object(handoff,'_write_project',side_effect=write):
        reject(dest)
    data = json.loads((stage/'batch.json').read_bytes())
    assert [r['status'] for r in data['shots']] == ['PASS','FAIL']
    assert data['reused'] == 1 and data['copied'] == 7 and not dest.exists()
    assert state() == before
    # A camera change after an interruption must propagate even to the first shot.
    ctx.scene.camera.data.lens += 2
    previous = ctx.scene.ac_handoff_folder, ctx.scene.ac_batch_name
    try:
        ctx.scene.ac_handoff_folder, ctx.scene.ac_batch_name = str(dest.parent), dest.name
        assert bpy.ops.aurelia.cloud(action='BATCH_EXPORT') == {'FINISHED'}
        assert '新复制 0 · 续传复用 8' in ctx.scene.ac_batch_summary
        result = json.loads((dest/'batch.json').read_bytes())
        assert result['reused'] == 8 and result['copied'] == 0
        assert result['blake2b_256']['Shot_001.blend'] != data['blake2b_256']['Shot_001.blend']
    finally:
        ctx.scene.ac_handoff_folder, ctx.scene.ac_batch_name = previous
        ctx.scene.camera.data.lens -= 2
    assert state() == before


def check(tmp, out):
    source = tmp/'制作端'
    source.mkdir()
    expected, files, stills = setup(source)
    original, before = signature(source), state()
    negatives(tmp, files[3])
    shared_slots(tmp)
    more_interruptions(tmp)
    assert bpy.ops.aurelia.cloud(action='BATCH_CHECK') == {'FINISHED'}
    assert '2 镜头' in ctx.scene.ac_batch_summary and '8 个缓存文件' in ctx.scene.ac_batch_summary
    dest = tmp/'双镜头交付'
    with batch._exclusive(dest):
        reject(dest)
    cached = interrupt(dest)
    assert signature(source) == original and state() == before
    with patch.object(handoff, '_copy', wraps=handoff._copy) as copy:
        report = batch.export(ctx, dest)
        assert copy.call_count == 6
    validate(dest, report, expected, files, stills, cached)
    reject(dest)
    # A completed batch can have the same name as another batch's checkpoint.
    collision = tmp/'另一批'
    folder = batch.partial(collision)
    shutil.copytree(dest, folder)
    for status, name in [('PASS',collision.name), ('WRITING','其他目标'), ('UNKNOWN',collision.name)]:
        save(folder/'batch.json', dict(report,status=status,destination=name))
        copy_before = signature(folder)
        reject(collision)
        assert signature(folder) == copy_before
    moved = tmp/'异地接收'/'镜头 样例'
    shutil.copytree(dest, moved)
    signature_before = signature(moved)
    assert signature_before == signature(dest)
    expected_file = tmp/'expected.json'
    save(expected_file, expected)
    evidence = []
    for index, row in enumerate(report['shots']):
        env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        for key in ('RESOURCES', 'CONFIG', 'SCRIPTS', 'EXTENSIONS', 'DATAFILES'):
            directory = tmp/f'native-{index}'/key.lower()
            directory.mkdir(parents=True)
            env['BLENDER_USER_'+key] = str(directory)
        cmd = [bpy.app.binary_path, '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code',
               '1', '--python', str(script), '--', '--native', str(moved), str(expected_file), str(index)]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, timeout=120)
        print(result.stdout.decode('utf8', 'replace'), flush=True)
        result.check_returncode()
        assert b'NATIVE BATCH PASS' in result.stdout and b'Library file, loading empty scene' not in result.stdout
        spec = expected[row['name']]
        evidence.append(dict(name=row['name'], project=row['project'], count=row['count'], files=len(row['files']),
                             frames=spec['frames'], fps=spec['fps'], fps_base=round(spec['fps_base'], 6),
                             lens=spec['lens'], sheared_camera=spec['sheared'], without_addon=True, linked_libraries=0))
    assert signature(source) == original and state() == before
    assert signature(moved) == signature_before
    shutil.copytree(moved, out/'sample')
    assert signature(out/'sample') == signature_before
    return dict(status='PASS', blender=bpy.app.version_string, sample='sample', shots=evidence,
                bytes=report['bytes'], copied=report['copied'], reused=report['reused'], interrupted_after=len(cached),
                unique_files=8, shared_files=6, saved_bytes=report['saved_bytes'],
                source_unchanged=True, outside_scene_excluded=True, interrupted_second_shot=True,
                same_name_slots_isolated=True, corrupted_partial_repaired=True, changed_plan_rejected=True, foreign_partial_protected=True,
                rejected=['empty_directory', 'existing_files', 'missing', 'same_size_damage', 'completed_batch',
                          'completed_as_partial', 'different_destination', 'unknown_status', 'locked_batch'])


def main(argv):
    if argv and argv[0] == '--native':
        _, moved, expected, index = argv
        native(Path(moved).resolve(), Path(expected), int(index))
        return
    sys.path.insert(0, str(repo/'tests'))
    import package
    parser = argparse.ArgumentParser(description=__doc__)
    package.add_arguments(parser)
    parser.set_defaults(archive=None)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    target = package.candidate(args) if args.archive else None
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='re-cloud-batch-') as temp:
        tmp = Path(temp).resolve()
        modules = repo
        if target:
            modules = tmp/'addon'
            with zipfile.ZipFile(target.archive) as archive:
                archive.extractall(modules)
        sys.path.insert(0, str(modules))
        global addon, batch, handoff
        import aurelia_clouds as addon
        from aurelia_clouds import batch, handoff
        assert Path(addon.__file__).resolve().is_relative_to(modules/'aurelia_clouds')
        package.require_version(addon.bl_info['version'], addon.__file__, args.expected_version)
        addon.register()
        try:
            report = check(tmp, out)
        finally:
            addon.sequence.job.stop()
            addon.unregister()
    report['package'] = target.report() if target else dict(version=package.VERSION_TEXT, source=True)
    save(out/'batch_report.json', report)
    print('BATCH PASS', report, flush=True)


if __name__ == '__main__':
    main(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
