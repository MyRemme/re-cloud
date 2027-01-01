"""Recover, repair and move a 252-frame take. Optionally retain it with -- --sample-output NEW_DIR."""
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

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Run with Blender -b --factory-startup and no .blend file')

here = Path(__file__).resolve().parent
ctx = bpy.context
START, COUNT = 100, 252
FRAMES = (START, START+COUNT//2, START+COUNT-1)


def signature(root, pattern='*'):
    files = {}
    for path in root.rglob(pattern):
        if path.is_file():
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            files[path.relative_to(root)] = path.stat().st_mtime_ns, digest
    return files


def native(directory, all_frames=False):
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object, 'ac_cloud')
    bpy.ops.wm.open_mainfile(filepath=str(directory/'Clouds.blend'), load_ui=False, use_scripts=False)
    assert not hasattr(bpy.types.Object, 'ac_cloud')
    assert not bpy.data.libraries and len(bpy.data.scenes) == 1
    assert (ctx.scene.frame_start, ctx.scene.frame_end) == (START, START+COUNT-1)
    ob, = [o for o in ctx.scene.objects if o.type == 'VOLUME']
    vol = ob.data
    assert vol.is_sequence and vol.filepath.startswith('//') and vol.sequence_mode == 'REPEAT'
    assert (vol.frame_start, vol.frame_duration, vol.frame_offset) == (START, COUNT, 0)
    manifest, = (directory/'CloudBakes').rglob('sequence.json')
    # Include the loop boundary so a repeated or skipped last frame cannot pass.
    frames = range(START, START+COUNT+1) if all_frames else FRAMES
    for frame in frames:
        ctx.scene.frame_set(frame)
        grids = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data.grids
        grids.load()
        assert not grids.error_message and {g.name for g in grids} == {'density', 'sunlight'}
        path = Path(bpy.path.abspath(grids.frame_filepath)).resolve()
        assert path == manifest.parent/f'Cloud_{(frame-START)%COUNT+1:05d}.vdb', path
    if all_frames:
        assert 'aurelia_clouds' not in sys.modules
        result = dict(status='PASS', blender=bpy.app.version_string, without_addon=True,
                      project_sha256=hashlib.sha256((directory/'Clouds.blend').read_bytes()).hexdigest(),
                      handoff_sha256=hashlib.sha256((directory/'handoff.json').read_bytes()).hexdigest(),
                      first=START, last=START+COUNT-1, frames=COUNT, wrap_frame=START+COUNT,
                      wrap_file=path.name, grids=['density', 'sunlight'])
        print('NATIVE ALL', json.dumps(result), flush=True)
    print('NATIVE MIGRATION PASS', frames, flush=True)


def act(code):
    return addon.run(ctx, code)


def poll(limit=None):
    deadline = time.monotonic()+180
    while job.active and (limit is None or job.n < limit):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        if not job.indexing:
            time.sleep(.003)


def verified_load(ob, folder):
    act('SEQ_LOAD')
    assert job.hits == job.n == COUNT and job.dest == folder and ob.data.is_sequence, job.status
    assert Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == folder
    return job.hits


def interrupt_and_resume(ob, *, full_disk, previous=None):
    # Force a second take for the worker-exit case so the last good take remains loadable.
    preview = ob.data
    ob.ac_cloud.resume = previous is None
    act('SEQ_START')
    poll(8)
    folder = job.dest
    assert job.active and folder != previous
    if full_disk:
        empty = shutil.disk_usage(folder)._replace(free=0)
        with patch.object(shutil, 'disk_usage', return_value=empty):
            try:
                poll()
            except OSError as exc:
                assert '空间不足' in str(exc), exc
            else:
                raise AssertionError('Out-of-space signal ignored')
    else:
        # Terminate only the isolated worker created for this test's new take.
        worker = job.worker.proc
        worker.terminate()
        worker.wait(timeout=10)
        try:
            poll()
        except (RuntimeError, OSError) as exc:
            assert str(exc)
        else:
            raise AssertionError('Worker exit ignored')
    assert not job.active and job.worker.proc is None and job.samples is None
    assert ob.data == preview and ob.get('ac_pending_take') == folder.name
    assert not (folder/'sequence.json').exists()
    partial = signature(folder, 'Cloud_*.vdb')
    assert 8 <= len(partial) < COUNT
    ob.ac_cloud.resume = True
    if previous:
        verified_load(ob, previous)
        act('PREVIEW')
    act('SEQ_START')
    poll()
    assert job.dest == folder and job.n == COUNT and job.hits >= len(partial), job.status
    assert partial.items() <= signature(folder).items() and ob.data.is_sequence
    assert 'ac_pending_take' not in ob
    act('PREVIEW')
    return folder, dict(preserved=len(partial), verified=verified_load(ob, folder))


def repair(ob, folder):
    act('PREVIEW')
    preview = ob.data
    original = signature(folder, 'Cloud_*.vdb')
    assert len(original) == COUNT
    # One-based file numbers straddle both 32-frame verification boundaries.
    damaged = {'missing': (1, 33, 130), 'short': (31, 65, 251), 'same_size': (32, 64, 252)}
    good = original.copy()
    for kind, indices in damaged.items():
        for i in indices:
            name = Path(addon.take.frame_name(i))
            path = folder/name
            stamp, _ = good.pop(name)
            if kind == 'missing':
                path.unlink()
            elif kind == 'short':
                with path.open('r+b') as stream:
                    stream.truncate(128)
            else:
                data = bytearray(path.read_bytes())
                data[len(data)//2] ^= 1
                path.write_bytes(data)
                os.utime(path, ns=(path.stat().st_atime_ns, stamp))
                assert path.stat().st_mtime_ns == stamp
    try:
        act('SEQ_LOAD')
    except ValueError as exc:
        assert str(START) in str(exc), exc
    else:
        raise AssertionError('Damaged take was attached')
    assert ob.data == preview and good.items() <= signature(folder).items()
    act('SEQ_START')
    poll()
    assert job.dest == folder and job.hits == len(good) == 243 and ob.data.is_sequence, job.status
    repaired = signature(folder, 'Cloud_*.vdb')
    assert len(repaired) == COUNT and good.items() <= repaired.items()
    act('PREVIEW')
    return dict(untouched=len(good), repaired=COUNT-len(good), faults=damaged,
                verified=verified_load(ob, folder))


def recovery(source):
    sc = ctx.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(source/'云缓存')
    sc.ac_cloud.preview = '96'
    act('NEW')
    ob = ctx.object
    ob.ac_cloud.seed = 13
    act('ART_盛夏积云')
    act('FX_GRAPH')
    act('FX_ADD')
    region = ob.ac_cloud.regions[0].target
    for frame, x in ((100,-6), (226,6), (352,-6)):
        region.location.x = x
        region.keyframe_insert('location', frame=frame)
    p = ob.ac_cloud
    p.seq_sample, p.seq_res, p.begin, p.end = 'SCENE', '64', START, START+COUNT-1
    sc.frame_set(44, subframe=.875)
    first, disk = interrupt_and_resume(ob, full_disk=True)
    repaired = repair(ob, first)
    baseline = signature(first)
    act('PREVIEW')
    final, worker = interrupt_and_resume(ob, full_disk=False, previous=first)
    assert signature(first) == baseline
    assert (sc.frame_current, sc.frame_subframe) == (44, .875)
    result = dict(frames=COUNT, source_disk_full=disk, worker_exit=worker, **repaired)
    print('RECOVERY PASS', result, flush=True)
    return ob, final, result


def migrate(source, ob, folder):
    addon.select(ctx, ob)
    ctx.view_layer.update()
    bpy.ops.wm.save_as_mainfile(filepath=str(source/'原始工程.blend'))
    original = signature(source)
    old_data, old_path = ob.data, ob.data.filepath
    dest = source.parent/'导出'/'云海交接'
    dest.parent.mkdir()
    empty = shutil.disk_usage(dest.parent)._replace(free=0)
    with patch.object(shutil, 'disk_usage', return_value=empty):
        try:
            addon.handoff.export(ctx, dest)
        except (OSError, ValueError, RuntimeError) as exc:
            assert '空间' in str(exc), exc
        else:
            raise AssertionError('Export ignored destination disk exhaustion')
    assert not list(dest.parent.iterdir()) and signature(source) == original
    assert ob.data == old_data and ob.data.filepath == old_path
    exported = addon.handoff.export(ctx, dest)
    assert ob.data == old_data and ob.data.filepath == old_path
    moved = source.parent/'接收端'/'云海 镜头一'
    shutil.copytree(dest, moved)
    delivery = json.loads((moved/'handoff.json').read_bytes())
    assert delivery == exported and delivery['count'] == 1
    files = signature(moved/'CloudBakes')
    expected = signature(folder, 'Cloud_*.vdb')
    assert len(files) == COUNT+1
    assert {p.name:s[1] for p,s in files.items() if p.suffix == '.vdb'} == {p.name:s[1] for p,s in expected.items()}
    manifest, = (moved/'CloudBakes').rglob('sequence.json')
    assert manifest.read_bytes() == (folder/'sequence.json').read_bytes()
    # Verify the delivered index independently of the add-on's digest helper.
    checks = {}
    for path in [moved/'Clouds.blend', *(moved/'CloudBakes'/name for name in files)]:
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, lambda: hashlib.blake2b(digest_size=32))
        checks[path.relative_to(moved).as_posix()] = digest.hexdigest()
    assert delivery['blake2b_256'] == checks
    subprocess.run([bpy.app.binary_path, '-b', '--factory-startup', '--disable-autoexec',
                    '--python-exit-code', '1', '--python', str(Path(__file__).resolve()),
                    '--', '--native', str(moved)], check=True, timeout=120)
    assert signature(source) == original
    if '--sample-output' in sys.argv:
        target = Path(sys.argv[sys.argv.index('--sample-output')+1]).resolve()
        # The checked copy survives temporary scene cleanup only when requested.
        shutil.copytree(moved, target)
        assert signature(target) == signature(moved)
    return dict(destination_disk_full=True, source_unchanged=True, copied=COUNT,
                handoff_digests=len(checks), native_frames=FRAMES)


if '--native' in sys.argv:
    native(Path(sys.argv[-1]).resolve(), all_frames='--all-frames' in sys.argv)
else:
    sys.path.insert(0, str(here.parents[1]))
    import aurelia_clouds as addon
    job = addon.sequence.job
    addon.register()
    try:
        with tempfile.TemporaryDirectory(prefix='re-cloud-migration-') as tmp:
            source = Path(tmp).resolve()/'制作端'
            source.mkdir()
            try:
                ob, folder, report = recovery(source)
                if '--recovery-only' not in sys.argv:
                    report.update(migrate(source, ob, folder))
            finally:
                job.stop()
    finally:
        addon.unregister()
    if '--recovery-only' not in sys.argv:
        report['status'] = 'PASS'
        (here/'migration_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
        print('MIGRATION PASS', report, flush=True)
