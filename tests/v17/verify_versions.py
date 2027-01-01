"""Black-box checks for listing, validating and switching disposable VDB takes."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Run with Blender -b --factory-startup and no .blend file')

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx = bpy.context
job = addon.sequence.job
START, COUNT = 7, 5


def act(code):
    return addon.run(ctx, code)


def poll(limit=None):
    deadline = time.monotonic() + 60
    while job.active and (limit is None or job.n < limit):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.004)


def new_cloud(seed, mode):
    addon.select(ctx, ctx.scene.objects['Cube'])
    act('NEW')
    act('ART_盛夏积云')
    p = ctx.object.ac_cloud
    p.seed, p.begin, p.end = seed, START, START+COUNT-1
    p.seq_sample, p.seq_res = mode, '64'
    if mode == 'SCENE':
        for frame, value in ((p.begin, .85), (p.end, 1.15)):
            p.density = value
            p.keyframe_insert(data_path='density', frame=frame)
    ctx.scene.frame_set(9, subframe=.375)
    return ctx.object


def bake(resume, cancel=False):
    ctx.object.ac_cloud.resume = resume
    act('SEQ_START')
    poll(2 if cancel else None)
    if cancel:
        assert job.active and job.n == 2
        act('SEQ_CANCEL')
        assert not (job.dest/'sequence.json').exists()
    else:
        assert job.n == COUNT and ctx.object.data.is_sequence, job.status
    assert not job.active and job.worker.proc is None
    return job.dest


def state(ob):
    v, p = ob.data, ob.ac_cloud
    return (ctx.scene.frame_current, ctx.scene.frame_subframe, ctx.object.session_uid,
            v.session_uid, v.filepath, v.is_sequence, v.frame_start, v.frame_duration,
            v.frame_offset, v.sequence_mode, ob.active_material.session_uid,
            p.stage, p.key, p.snapshot, p.painted, ob.get('ac_last_take'),
            ob.get('ac_last_take_confirmed'), ob.get('ac_pending_take'), ob.get('ac_sample_take'))


def signature(*folders):
    return {path:(path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
            for folder in folders for path in folder.iterdir()
            if path.match('Cloud_*.vdb') or path.name == 'sequence.json'}


def scan(ob, directories, current):
    before = state(ob)
    rows = addon.versions.scan(ctx, ob)
    assert state(ob) == before, 'Scanning changed the cloud or playhead'
    found = {row['name']:row for row in rows}
    assert len(rows) == len(found) and set(found) == {folder.name for folder in directories}, rows
    for directory in directories:
        row = found[directory.name]
        assert isinstance(row['path'],str) and Path(row['path']).resolve() == directory, row
        assert row['current'] == (directory == current), row
        assert (row['start'], row['count']) == (START, COUNT), row
        files = [directory/f'Cloud_{i+1:05d}.vdb' for i in range(COUNT)]
        assert row['bytes'] == sum(path.stat().st_size for path in files if path.is_file()), row
        assert row['missing'] == [START+i for i,path in enumerate(files) if not path.is_file()], row
    return found


def reject(ob, directory):
    before = state(ob)
    files = signature(directory)
    try:
        addon.versions.switch(ctx, ob, directory.name)
        poll()
    except (ValueError, RuntimeError, OSError) as exc:
        assert str(exc)
    else:
        raise AssertionError(f'Invalid version accepted: {directory.name} {job.status}')
    assert not job.active and job.worker.proc is None and job.samples is None and state(ob) == before
    assert signature(directory) == files, 'Switching unexpectedly repaired or rewrote files'


def native_frame(ob, directory):
    volume = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
    volume.grids.load()
    assert {grid.name for grid in volume.grids} == {'density','sunlight'}
    index = ctx.scene.frame_current - START + 1
    assert Path(bpy.path.abspath(volume.grids.frame_filepath)).resolve() == directory/f'Cloud_{index:05d}.vdb'


def reject_changed_folder(ob, directory):
    before = state(ob)
    settings = ctx.scene.ac_cloud
    folder = settings.folder
    addon.versions.switch(ctx, ob, directory.name)
    assert job.active
    try:
        settings.folder = str(directory.parent.parent/'changed')
        poll()
    except ValueError as exc:
        assert '目录' in str(exc)
    else:
        raise AssertionError('A take was attached after changing the cache root')
    finally:
        settings.folder = folder
    assert not job.active and job.worker.proc is None and state(ob) == before


def switch(ob, directory, pending=None, *, cancel=False, menu=False):
    before = state(ob)
    if menu:
        act('SEQ_VERSIONS')
        act('SEQ_VERSION_'+directory.name)
    else:
        addon.versions.switch(ctx, ob, directory.name)
    assert job.active and state(ob) == before, 'Attachment changed before verification'
    if cancel:
        act('SEQ_CANCEL')
        assert state(ob) == before
    else:
        poll()
        assert job.hits == COUNT and ob.data.is_sequence, job.status
        assert Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == directory
        assert ob.get('ac_last_take') == directory.name
        assert ob.get('ac_pending_take') == (pending.name if pending else None)
        assert state(ob)[:3] == before[:3]
        native_frame(ob, directory)
    assert not job.active and job.worker.proc is None


@contextmanager
def damaged(path, replacement=None):
    # Only called on an inactive take created inside this test's temporary cache.
    saved = path.rename(path.with_suffix('.backup'))
    try:
        if replacement is not None:
            path.write_bytes(replacement)
        yield
    finally:
        saved.replace(path)


def check(root, mode):
    sc = ctx.scene
    sc.ac_live = False
    sc.ac_cloud.preview = '96'
    sc.ac_cloud.folder = str(root/'CloudBakes')
    other = new_cloud(179, mode)
    foreign = bake(True)
    ob = new_cloud(23, mode)
    first = bake(True)
    second = bake(False)
    pending = bake(False, cancel=True)
    directories = [first, second, pending]
    assert len(set(directories)) == 3 and all(d.name[:20] == first.name for d in directories)
    assert foreign.name != first.name
    before = signature(first, second, foreign)
    partial = signature(pending)
    rows = scan(ob, directories, second)
    assert rows[first.name]['status'] == rows[second.name]['status'] == 'COMPLETE'
    assert rows[pending.name]['status'] == 'PARTIAL' and rows[pending.name]['missing']
    scan(other, [foreign], foreign)
    reject(ob, foreign)
    reject(ob, pending)
    switch(ob, first, pending, cancel=True)
    reject_changed_folder(ob, first)
    manifest = first/'sequence.json'
    with damaged(manifest):
        assert scan(ob, directories, second)[first.name]['status'] == 'INVALID'
        reject(ob, first)
    if mode == 'FIXED':
        old = json.loads(manifest.read_bytes())
        legacy = {key:old[key] for key in ('key','start','count','dims','loop','bytes')}
        with damaged(manifest, json.dumps(legacy).encode()):
            p = ob.ac_cloud
            sc.ac_sun = sc.objects['Light']
            sc.ac_sun.data.type = 'SUN'
            p.follow_sun = True
            angles = p.azimuth, p.elevation
            p.seed += 1
            reject(ob, first)
            assert (p.azimuth, p.elevation) == angles
            p.seed -= 1
            p.follow_sun = False
    for broken in (b'{', json.dumps(dict(json.loads(manifest.read_bytes()), checksum='0'*64)).encode()):
        with damaged(manifest, broken):
            assert scan(ob, directories, second)[first.name]['status'] == 'INVALID'
            reject(ob, first)
    middle = first/'Cloud_00003.vdb'
    with damaged(middle):
        row = scan(ob, directories, second)[first.name]
        assert row['status'] != 'COMPLETE' and row['missing'] == [9], row
        reject(ob, first)
    # Damage after listing without changing byte length. Switching must revalidate.
    assert scan(ob, directories, second)[first.name]['status'] == 'COMPLETE'
    blob = bytearray(middle.read_bytes())
    blob[len(blob)//2] ^= 1
    with damaged(middle, blob):
        reject(ob, first)
    switch(ob, first, pending)
    scan(ob, directories, first)
    project = root/'versions.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(project))
    bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False, use_scripts=False)
    ob = ctx.object
    scan(ob, directories, first)
    native_frame(ob, first)
    assert ob.get('ac_pending_take') == pending.name
    act('PREVIEW')
    scan(ob, directories, None)
    switch(ob, second, pending, menu=True)
    assert signature(first, second, foreign) == before and signature(pending) == partial
    assert bake(True) == pending and job.hits >= len(partial)
    assert partial.items() <= signature(pending).items()
    resumed = job.hits
    # A later recipe must not hide the original versions or overwrite editable controls.
    ob.ac_cloud.seed += 1
    seed = ob.ac_cloud.seed
    latest = bake(True)
    assert latest.name[:20] != first.name
    directories.append(latest)
    assert all(row['status'] == 'COMPLETE' for row in scan(ob, directories, latest).values())
    switch(ob, first)
    assert ob.ac_cloud.seed == seed
    scan(ob, directories, first)
    assert signature(first, second, foreign) == before
    return dict(completed=4, resumed=resumed, missing_frame=9, rejected=9 if mode=='FIXED' else 8,
                reopened=True, cross_recipe=True, missing_manifest=True)


results = {}
addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-versions-') as tmp:
        for mode in ('FIXED','SCENE'):
            results[mode] = check(Path(tmp)/mode, mode)
finally:
    addon.unregister()
results['status'] = 'PASS'
(here/'versions_report.json').write_text(json.dumps(results, indent=2), encoding='utf8')
print('VERSIONS PASS', results, flush=True)
