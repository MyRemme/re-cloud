"""Blender -b --factory-startup --disable-autoexec --python-exit-code 1
--python tests/v20/verify_interleaved.py -- --report ABSOLUTE_JSON [--baseline]

Use --baseline with the extracted T21a 2.0.0 archive, not the 1.9.0 release.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

import bpy


if not __debug__ or not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use a factory background Blender with no input file and no -O')
sys.dont_write_bytecode = True
parser = argparse.ArgumentParser()
parser.add_argument('--report', type=Path, required=True)
parser.add_argument('--baseline', action='store_true')
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
if not args.report.is_absolute() or args.report.exists():
    parser.error('Supply a new absolute report path')

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
import aurelia_clouds as addon

assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
ctx, sc, job = bpy.context, bpy.context.scene, addon.sequence.job


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Fingerprint the extracted file names and contents. T21a and subsequent
# candidates share bl_info.version. The original T21a ZIP SHA-256 is
# 0f0c2044fe2f260437f7f4a6177baa09ca624b2e5f6bd8a2fdacf7c3e1a199b3.
files = sorted((p.relative_to(root).as_posix(), sha(p)) for p in (root/'aurelia_clouds').rglob('*')
               if p.is_file() and '__pycache__' not in p.parts)
content_sha = hashlib.sha256(json.dumps(files, separators=(',', ':')).encode()).hexdigest()
if args.baseline:
    assert addon.bl_info['version'] == (2, 0, 0)
    assert content_sha == '84bc24709bae69fda3b5d683bc2ee8fb88ba280e07ddc7ab71793216338c0480', content_sha


def poll(until=None):
    deadline = time.monotonic()+180
    while job.active and not (until and until()):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.003)
    if until:
        assert job.active and until(), ('Missed the requested edit window', job.status)
    else:
        assert job.samples is None and job.worker.proc is None, job.status


def playhead():
    return sc.frame_current, sc.frame_subframe


def original(ob):
    return (ob.data.session_uid, ob.data.filepath, ob.ac_cloud.key, ob.ac_cloud.stage,
            ob.get('ac_last_take'), ob.get('ac_sample_take'), ob.get('ac_last_take_confirmed'))


def keys(ob, deform):
    evaluated = []
    with addon.sampling.preserve_time(ctx):
        for frame in range(1, ob.ac_cloud.end+1):
            sc.frame_set(frame)
            evaluated.append(addon.sampling.current_plan(ctx, ob, deform)[2][2])
    return evaluated


def assert_take(folder, expected):
    meta, records = addon.take.inspect_manifest(folder)
    assert meta['count'] == len(expected) and meta['start'] == 1
    assert [item['key'] for item in records] == expected
    stamps = {}
    for i, record in enumerate(records, 1):
        frame = folder/addon.take.frame_name(i)
        assert frame.stat().st_size == record['size'] and addon.take.digest(frame) == record['blake2b']
        stamps[frame.name] = frame.stat().st_mtime_ns, record['blake2b']
    manifest = folder/'sequence.json'
    stamps[manifest.name] = manifest.stat().st_mtime_ns, sha(manifest)
    return stamps


def configure(ob, mode, count):
    p = ob.ac_cloud
    p.weather_on = p.animate = p.resume = True
    p.follow_sun = False
    p.begin, p.end, p.seq_res, p.seq_sample = 1, count, '64', mode
    sc.frame_set(1)
    ctx.view_layer.update()


def deform_fixture():
    source = sc.objects['Cube']
    bpy.ops.mesh.primitive_cube_add(size=1.2, location=(3, .1, .05))
    cutter = ctx.object
    modifier = source.modifiers.new('External cutter', 'BOOLEAN')
    modifier.operation, modifier.object = 'DIFFERENCE', cutter
    # Constant extrapolation past frame 3. The cut changes frame 2 alone.
    for frame in (1, 2, 3):
        assert cutter.keyframe_insert(data_path='location', index=0, frame=frame)
    sc.frame_set(1)
    addon.select(ctx, source)
    addon.run(ctx, 'MODEL')
    ob = ctx.object
    assert ob.ac_cloud.source == source and not ob.ac_cloud.booleans
    ob.ac_cloud.turbulence, ob.ac_cloud.fidelity = .2, 1.
    configure(ob, 'DEFORM', 33)

    def edit():
        sc.frame_set(2)
        cutter.location.x = .9
        assert cutter.keyframe_insert(data_path='location', index=0, frame=2)
        sc.frame_set(1)

    return ob, edit


def wind_fixture():
    sc.frame_set(1)
    addon.select(ctx, sc.objects['Camera'])
    addon.run(ctx, 'NEW')
    ob = ctx.object
    p = ob.ac_cloud
    configure(ob, 'SCENE', 5)
    assert not p.regions
    controllers = []
    for name in ('Wind A', 'Wind B'):
        obj = bpy.data.objects.new(name, None)
        sc.collection.objects.link(obj)
        obj.rotation_euler = (.3, 0, 0)
        region = p.regions.add()
        region.enabled, region.target, region.amount = True, obj, .1
        controllers.append(obj)
    a, b = controllers
    for frame in range(1, 6):
        b.rotation_euler = (.3, 0, 0) if frame < 5 else (0, .3, 0)
        assert b.keyframe_insert(data_path='rotation_euler', frame=frame)
    p.wind_object = a
    sc.frame_set(1)
    ctx.view_layer.update()

    def edit():
        # Both objects are already in the owner set. No F-curve changes.
        before = [r.target.session_uid for r in p.regions]
        assert p.wind_object == a and before == [a.session_uid, b.session_uid]
        p.wind_object = b
        ctx.view_layer.update()
        assert p.wind_object == b and before == [r.target.session_uid for r in p.regions]

    return ob, edit


def verify(directory, deform):
    sc.ac_cloud.folder = str(directory)
    ob, edit = deform_fixture() if deform else wind_fixture()
    previous = original(ob)
    count, changed = (33, 2) if deform else (5, 5)
    assert not ob.data.is_sequence and playhead() == (1, 0.)
    addon.run(ctx, 'SEQ_START')

    def inside_recheck():
        return job.n == count and 2 <= job.samples.rechecked < count

    if deform:
        # Wait for the actual recheck cursor, not a time delay or the worker
        # frame count. Frame 2 has already passed both evaluation stages.
        poll(inside_recheck)
    else:
        poll(lambda: job.n == 2 and not job.indexing)
    indexed = list(job.samples.keys)
    assert len(indexed) == count and job.hits == 0
    rechecked, processed = job.samples.rechecked, job.n
    first = job.dest
    assert (first/addon.take.frame_name(2)).is_file()
    edit()
    # Do not evaluate the rest of the timeline between the edit and resume.
    poll()
    first_status = job.status
    assert job.n == count and playhead() == (1, 0.)
    stale = ob.data.is_sequence and Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == first
    assert stale == args.baseline, (deform, rechecked, first_status)
    assert not any(getattr(fn, '__self__', None).__class__ is addon.sampling.Samples
                   for events in (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.frame_change_post)
                   for fn in events)
    if not stale:
        assert original(ob) == previous and '未替换' in first_status, first_status
    expected = keys(ob, deform)
    differences = [i for i,(x,y) in enumerate(zip(indexed, expected, strict=True), 1) if x != y]
    assert differences == [changed], differences
    stamps = assert_take(first, indexed)
    if stale:
        addon.run(ctx, 'PREVIEW')

    # The new take must attach after the changed recipe is baked. Moving the
    # playhead or adjusting gain must not invalidate another clean recheck.
    addon.run(ctx, 'SEQ_START')
    poll(inside_recheck if deform else lambda: job.n == 2 and not job.indexing)
    assert list(job.samples.keys) == expected
    ob.ac_cloud.gain = 1.25
    sc.frame_set(4, subframe=.375)
    poll()
    assert playhead() == (4, .375)
    assert ob.data.is_sequence and job.n == count and job.dest != first, job.status
    assert Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == job.dest
    assert_take(job.dest, expected)
    assert assert_take(first, indexed) == stamps
    return dict(edited_frame=changed, changed_frames=differences, processed_at_edit=processed,
                rechecked_at_edit=rechecked, stale_attached=stale, first_status=first_status,
                indexed_key=indexed[changed-1], edited_key=expected[changed-1], corrected_take=True,
                original_take_unchanged=True, playhead_preserved=True, gain_edit_allowed=True)


report = dict(status='FAIL', blender=bpy.app.version_string, version=addon.bl_info['version'],
              contents_sha256=content_sha, baseline=args.baseline)
try:
    addon.register()
    try:
        sc.ac_live = sc.ac_hide_source = False
        sc.ac_cloud.preview = '96'
        with tempfile.TemporaryDirectory(prefix='re-cloud-interleaved-') as temp:
            report['deform'] = verify(Path(temp)/'deform', True)
            report['scene'] = verify(Path(temp)/'scene', False)
    finally:
        job.stop()
        addon.unregister()
    report['status'] = 'REPRODUCED' if args.baseline else 'PASS'
except Exception as exc:
    report['error'] = repr(exc)
    raise
finally:
    with args.report.open('x', encoding='utf8') as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
print('INTERLEAVED', report, flush=True)
