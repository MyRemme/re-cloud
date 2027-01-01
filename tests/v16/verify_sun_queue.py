"""Exercise the live preview worker against disposable Blender clouds and a native VDB sequence."""
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import aurelia_clouds as addon

ctx = bpy.context
sc = ctx.scene
pv = addon.live.preview
sun = bpy.data.objects['Light']
cube = bpy.data.objects['Cube']
checks = {}


def passed(name, **details):
    checks[name] = details or True
    print('PASS', name, details, flush=True)


def spin(z):
    sun.rotation_euler = (.75, -.25, z)
    ctx.view_layer.update()


def new_cloud(seed, follow=True):
    addon.select(ctx, cube)
    sc.ac_cloud.seed = seed
    addon.run(ctx, 'NEW')
    ob = ctx.object
    ob.ac_cloud.follow_sun = follow
    ob.rotation_euler.z = seed * .17
    addon.run(ctx, 'PREVIEW')
    return ob


def state(ob):
    p = ob.ac_cloud
    return ob.data.session_uid, ob.data.filepath, p.key, p.snapshot, p.azimuth, p.elevation


def until(done, observe=None):
    deadline = time.monotonic() + 45
    while True:
        pv.poll()
        assert not pv.failure and time.monotonic() < deadline, (pv.message, pv.failure)
        if observe:
            observe()
        if done():
            return
        time.sleep(.006)


def fresh(ob):
    p = ob.ac_cloud
    az, el = addon.live.sun_angles(ob, sun)
    return (abs(az-p.azimuth) < .001 and abs(el-p.elevation) < .001
            and p.snapshot == addon.snapshot(ob))


def check_pair(pair, before, level):
    assert ctx.active_object == sun and not pv.job
    synced = [fresh(ob) for ob in pair]
    assert synced == [True, True], synced
    for ob, key in zip(pair, before):
        p = ob.ac_cloud
        assert p.key != key and p.preview_level == level
        if int(p.preview) == level:
            assert p.key == addon.engine.plan(p, None, True)[2]
        assert Path(bpy.path.abspath(ob.data.filepath)).stem.startswith('Preview_' + p.key)


def verify():
    sc.ac_live = sc.ac_adaptive = False
    sc.ac_cloud.preview = '96'
    sc.ac_refine = '256'
    sun.data.type = 'SUN'
    sc.ac_sun = sun
    spin(.1)
    pair = [new_cloud(1), new_cloud(2)]
    before = [ob.ac_cloud.key for ob in pair]
    addon.select(ctx, sun)
    sc.ac_live = True
    spin(.5)
    idle = 0

    def settled():
        nonlocal idle
        idle = idle + 1 if not pv.pending and not pv.job else 0
        return idle >= 60 or (all(fresh(ob) for ob in pair) and not pv.job)

    until(settled)
    check_pair(pair, before, 96)
    passed('shared_sun', updated=2)

    # A broken weather graph on the first follower must not reset the queue.
    pv.stop()
    sc.ac_live = False
    broken, healthy = pair
    addon.select(ctx, broken)
    addon.run(ctx, 'FX_GRAPH')
    graph = broken.ac_cloud.curve_tree
    graph.nodes.remove(graph.nodes['密度'])
    previous = [ob.ac_cloud.key for ob in pair]
    pv.last_cloud = (sc.session_uid, broken.session_uid)
    addon.select(ctx, sun)
    sc.ac_live = True
    spin(.55)
    pv.poll()
    assert '高度曲线节点缺失' in pv.message and pv.owner == pv.last_cloud
    until(lambda: fresh(healthy) and not pv.job)
    assert healthy.ac_cloud.key != previous[1] and broken.ac_cloud.key == previous[0]
    addon.weather.apply_height(broken.ac_cloud)
    until(lambda: all(fresh(ob) for ob in pair) and not pv.job)
    assert broken.ac_cloud.key != previous[0]
    broken.ac_cloud.weather_on = False
    until(lambda: fresh(broken) and not pv.job)
    passed('broken_follower_recovered')

    pv.stop()
    sc.ac_live = False
    fixed = new_cloud(3, follow=False)
    fixed_state = state(fixed)
    seq = new_cloud(4)
    p = seq.ac_cloud
    p.weather_on = p.animate = True
    p.begin, p.end, p.seq_res = 1, 3, '64'
    addon.run(ctx, 'SEQ_START')
    job = addon.sequence.job
    deadline = time.monotonic() + 45
    while job.active:
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.005)
    assert seq.data.is_sequence, job.status
    sequence_state = state(seq)
    files = {f: f.stat().st_mtime_ns for f in job.dest.glob('*.vdb')}
    assert len(files) == 3

    addon.select(ctx, seq)
    sc.ac_live = True
    pv.poll()  # The last active sequence must never block the other clouds.
    addon.select(ctx, sun)
    before = [ob.ac_cloud.key for ob in pair]
    sc.ac_adaptive = True
    spin(.6)
    until(lambda: pv.job)
    request = pv.job
    target, = [o for o in pair if o.session_uid == request['token'][0][0][1]]
    with patch.object(addon, 'assign_volume', wraps=addon.assign_volume) as assign:
        # Selecting the request owner keeps its UID valid, but not the old light direction.
        addon.select(ctx, target)
        spin(.65)
        until(lambda: pv.job is not request)
        assert not assign.called, 'stale draft assigned after switching selection'
        addon.select(ctx, sun)
        until(lambda: pv.job)
        for i in range(14):
            spin(.7 + .03*i)
            pv.poll()
            assert not pv.failure
        until(lambda: not pv.job and all(fresh(o) and o.ac_cloud.preview_level == 256 for o in pair))
        assert not any(c.kwargs.get('provisional') for c in assign.call_args_list)
    check_pair(pair, before, 256)
    passed('coalesced_rotations', changes=14, final_level=256)

    sc.ac_adaptive = False
    spin(1.7)
    until(lambda: pv.job)
    pending = [state(ob) for ob in pair]
    addon.select(ctx, cube)
    until(lambda: not pv.job)
    assert ctx.active_object == cube and [state(ob) for ob in pair] == pending
    passed('switch_while_busy')

    addon.select(ctx, sun)
    spin(2.1)
    until(lambda: pv.job)
    uid = pv.job['token'][0][0][1]
    victim, = [o for o in pair if o.session_uid == uid]
    survivor, = [o for o in pair if o != victim]
    bpy.data.objects.remove(victim, do_unlink=True)
    ctx.view_layer.update()
    until(lambda: not pv.job and fresh(survivor))
    assert ctx.active_object == sun and survivor.ac_cloud.key == addon.engine.plan(
        survivor.ac_cloud, None, True)[2]
    passed('deleted_inflight_target')

    sc.ac_adaptive = True
    spin(2.3)
    until(lambda: not pv.job and fresh(survivor) and survivor.ac_cloud.preview_level == 256)
    key = survivor.ac_cloud.key
    spin(2.6)
    levels = []
    until(lambda: not pv.job and fresh(survivor), lambda: levels.append(survivor.ac_cloud.preview_level))
    assert min(levels) == 256 and '快速重算光照' in pv.message and survivor.ac_cloud.key != key
    passed('single_cloud_fast_relight', minimum_level=min(levels))
    assert state(fixed) == fixed_state and state(seq) == sequence_state and seq.data.is_sequence
    assert files == {f: f.stat().st_mtime_ns for f in job.dest.glob('*.vdb')}
    passed('non_follower_and_native_sequence_untouched', frames=len(files))


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-sun-') as tmp:
        sc.ac_cloud.folder = tmp
        try:
            verify()
        finally:
            pv.stop()
            addon.sequence.job.stop()
finally:
    addon.unregister()

report = dict(status='PASS', blender=bpy.app.version_string, checks=checks)
Path(__file__).with_name('sun_queue_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
