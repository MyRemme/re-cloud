"""Edits outside the starting frame must not replace the active cloud with a stale take."""
import json
from pathlib import Path
import sys
import tempfile
import time

import bpy

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx = bpy.context
scene = ctx.scene
job = addon.sequence.job
checks = {}


def act(code):
    return addon.run(ctx, code)


def advance(index_only=False):
    deadline = time.monotonic() + 60
    while job.active and (not index_only or job.indexing):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.003)


def key(owner, field, value, frame):
    setattr(owner, field, value)
    owner.keyframe_insert(data_path=field, frame=frame)


def run(tmp):
    scene.ac_live = False
    scene.ac_cloud.folder = tmp
    scene.ac_cloud.preview = '96'
    act('NEW')
    ob = ctx.object
    act('ART_盛夏积云')
    act('FX_ADD')
    p = ob.ac_cloud
    p.begin, p.end, p.seq_sample, p.seq_res = 1, 5, 'SCENE', '96'
    ctrl = p.regions[0].target
    for frame, value in ((1, .8), (5, 1.2)):
        key(p, 'density', value, frame)
        key(ctrl, 'location', (value, 0, 0), frame)
    scene.frame_set(1)
    original = ob.data
    for label, owner, field, value in [('last_density', p, 'density', 2.),
                                       ('last_region', ctrl, 'location', (9, 0, 0))]:
        act('SEQ_START')
        advance(index_only=True)
        final_key = job.samples.keys[-1]
        scene.frame_set(5)
        key(owner, field, value, 5)
        scene.frame_set(5)
        assert addon.sampling.current_plan(ctx, ob, False)[2][2] != final_key
        scene.frame_set(1)
        advance()
        assert ob.data == original and '重新采样' in job.status, job.status
        assert not job.worker.proc and job.samples is None
        assert len(list(job.dest.glob('Cloud_*.vdb'))) == 5
        assert json.loads((job.dest/'sequence.json').read_bytes())['frames'][-1]['key'] == final_key
        checks[label] = job.status
    act('SEQ_START')
    advance(index_only=True)
    density_curve = next(curve for curve in ob.animation_data.action.layers[0].strips[0].channelbags[0].fcurves
                         if curve.data_path == 'ac_cloud.density')
    limits = density_curve.modifiers.new('LIMITS')
    limits.use_max_y = True
    limits.max_y = 1.
    scene.frame_set(1)
    advance()
    assert ob.data == original and '重新采样' in job.status, job.status
    checks['limits_modifier'] = True
    density_curve.modifiers.remove(limits)
    # The sun contributes only from frame 5. Its animation still matters.
    sun = scene.ac_sun = bpy.data.objects['Light']
    sun.data.type = 'SUN'
    for frame, enabled in ((1, False), (5, True)):
        key(p, 'follow_sun', enabled, frame)
        key(sun, 'rotation_euler', (.3, .4, .5), frame)
    scene.frame_set(1)
    act('SEQ_START')
    advance(index_only=True)
    key(sun, 'rotation_euler', (.8, .7, .6), 5)
    scene.frame_set(1)
    advance()
    assert ob.data == original and '重新采样' in job.status, job.status
    checks['late_sun'] = True
    p.keyframe_delete(data_path='follow_sun', frame=1)
    p.keyframe_delete(data_path='follow_sun', frame=5)
    p.follow_sun = False
    scene.frame_set(1)
    act('SEQ_START')
    advance(index_only=True)
    scene.frame_set(4, subframe=.625)
    # Pure material edits and unrelated objects do not enter the VDB recipe.
    key(p, 'gain', 1.5, 5)
    key(bpy.data.objects['Cube'], 'location', (10, 0, 0), 5)
    t0 = time.perf_counter()
    for _ in range(10):
        assert not job.samples.changed(ctx, ob)
    checks['guard_ms'] = round((time.perf_counter()-t0)*100, 3)
    advance()
    assert ob.data.is_sequence and (scene.frame_current, scene.frame_subframe) == (4, .625)
    checks['scrub_untouched'] = True
    # Editing a disabled region's animated target changes keys but no VDB recipe.
    act('PREVIEW')
    p.regions[0].enabled = False
    act('SEQ_START')
    advance(index_only=True)
    scene.frame_set(5)
    key(ctrl, 'location', (42, 0, 0), 5)
    scene.frame_set(4, subframe=.625)
    advance()
    assert ob.data.is_sequence and job.n == 5, job.status
    assert (scene.frame_current, scene.frame_subframe) == (4, .625)
    checks['disabled_region_unchanged'] = True
    p.regions[0].enabled = True
    # A modifier on a long, unchanged take must yield between checks.
    act('PREVIEW')
    p.end = 33
    p.seq_res = '64'
    limits = density_curve.modifiers.new('LIMITS')
    limits.use_max_y, limits.max_y = True, 3.
    act('SEQ_START')
    deadline = time.monotonic()+60
    while job.active and not job.samples.rechecked:
        assert time.monotonic() < deadline
        job.poll(ctx)
        time.sleep(.003)
    assert job.active and 0 < job.samples.rechecked <= 16
    assert (scene.frame_current, scene.frame_subframe) == (4, .625)
    advance()
    assert ob.data.is_sequence and ob.data.frame_duration == 33
    checks['sliced_recheck_frames'] = 33


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-edits-') as tmp:
        run(tmp)
finally:
    addon.unregister()
print('ANIMATION EDITS PASS', checks)
(here/'animation_edits_report.json').write_text(json.dumps(dict(status='PASS', **checks), indent=2))
