"""Reproduce a late edit to a native Boolean modifier's animated target during a DEFORM bake."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--report', type=Path, required=True)
parser.add_argument('--baseline', action='store_true')
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
if not args.report.is_absolute() or args.report.exists():
    parser.error('Supply a new absolute report path')

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
import aurelia_clouds as addon

assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
if args.baseline:
    assert addon.bl_info['version'] == (1, 9, 0)
ctx, sc, job = bpy.context, bpy.context.scene, addon.sequence.job


def poll(stop_after=None):
    deadline = time.monotonic()+90
    while job.active and (stop_after is None or job.n < stop_after):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.003)


def plan_keys(ob):
    keys = []
    with addon.sampling.preserve_time(ctx):
        for frame in (1, 2, 3):
            sc.frame_set(frame)
            keys.append(addon.sampling.current_plan(ctx, ob, True)[2][2])
    return keys


def stamp(folder):
    return {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.iterdir() if p.suffix in ('.vdb', '.json')}


def exercise(directory):
    sc.ac_live = sc.ac_hide_source = False
    sc.ac_cloud.folder = directory
    sc.ac_cloud.preview = '96'
    source = sc.objects['Cube']
    bpy.ops.mesh.primitive_cube_add(size=1.2, location=(3, .1, .05))
    tool = ctx.object
    modifier = source.modifiers.new('External cutter', 'BOOLEAN')
    modifier.operation, modifier.object = 'DIFFERENCE', tool
    for frame in (1, 2, 3):
        tool.keyframe_insert(data_path='location', index=0, frame=frame)
    sc.frame_set(1)
    addon.select(ctx, source)
    addon.run(ctx, 'MODEL')
    ob = ctx.object
    p = ob.ac_cloud
    assert p.source == source and not p.booleans
    p.weather_on = p.animate = True
    p.begin, p.end, p.seq_res, p.seq_sample = 1, 3, '64', 'DEFORM'
    p.follow_sun, p.turbulence, p.fidelity = False, .2, 1.
    original = ob.data.session_uid, ob.data.filepath, p.key
    addon.run(ctx, 'SEQ_START')
    poll(2)
    assert job.active and job.n == 2 and job.hits == 0
    indexed = list(job.samples.keys)
    assert len(indexed) == 3 and (job.dest/addon.take.frame_name(2)).is_file()
    # Edit only a frame which has already passed the just-in-time worker check.
    sc.frame_set(2)
    tool.location.x = .9
    tool.keyframe_insert(data_path='location', index=0, frame=2)
    sc.frame_set(1)
    edited = plan_keys(ob)
    assert [a != b for a, b in zip(indexed, edited, strict=True)] == [False, True, False]
    poll()
    first = job.dest
    first_status = job.status
    assert job.samples is None and job.worker.proc is None and job.n == 3
    assert (sc.frame_current, sc.frame_subframe) == (1, 0.)
    meta = json.loads((first/'sequence.json').read_bytes())
    assert [r['key'] for r in meta['frames']] == indexed
    files = stamp(first)
    assert len([name for name in files if name.endswith('.vdb')]) == 3
    stale = ob.data.is_sequence and Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == first
    assert stale == args.baseline, first_status
    if stale:
        addon.run(ctx, 'PREVIEW')
    else:
        assert (ob.data.session_uid, ob.data.filepath, p.key) == original
        assert '未替换' in first_status, first_status

    # Bake the updated take. An unrelated animation edit, a palette adjustment
    # and a moved playhead must neither cancel the take nor move the playhead.
    addon.run(ctx, 'SEQ_START')
    poll(2)
    assert job.active and list(job.samples.keys) == edited
    camera = sc.objects['Camera']
    camera.location.z += 1
    camera.keyframe_insert(data_path='location', frame=2)
    p.gain = 1.25
    sc.frame_set(3, subframe=.375)
    poll()
    assert ob.data.is_sequence and job.dest != first and job.n == 3, job.status
    assert Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == job.dest
    assert (sc.frame_current, sc.frame_subframe) == (3, .375)
    assert job.samples is None and job.worker.proc is None
    current = json.loads((job.dest/'sequence.json').read_bytes())
    assert [r['key'] for r in current['frames']] == edited and stamp(first) == files
    return dict(stale_attached=stale, edited_frame=2, first_status=first_status,
                indexed_key=indexed[1], updated_key=edited[1], preserved_frames=3,
                unrelated_edits_allowed=True, playhead_preserved=True, corrected_take=True)


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-deform-') as tmp:
        result = exercise(tmp)
finally:
    addon.unregister()
report = dict(status='REPRODUCED' if args.baseline else 'PASS', baseline=args.baseline, blender=bpy.app.version_string,
              version=addon.bl_info['version'], **result)
with args.report.open('x', encoding='utf8') as stream:
    json.dump(report, stream, ensure_ascii=False, indent=2)
print('DEFORM CHECK PASS', report, flush=True)
