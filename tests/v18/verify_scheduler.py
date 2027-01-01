"""Check timer decisions with Blender objects, a controlled clock and scripted worker replies."""
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import bpy
import numpy as np
import openvdb

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx = bpy.context
sc = ctx.scene
pv = addon.live.preview
sun = bpy.data.objects['Light']
cube = bpy.data.objects['Cube']
clock = SimpleNamespace(ms=0., monotonic=lambda: clock.ms / 1000)
checks = {}


def process(*args, **kwargs):
    # Preview.start / submit / receive still use real temporary IPC files.
    return SimpleNamespace(stdin=BytesIO(), poll=lambda: None, wait=lambda timeout: 0)


def fixture(directory):
    # Assign a tiny CPU-created volume through the normal Blender path. The
    # companion verify_sun_queue.py covers the CUDA worker and rendered data.
    path = directory/'scheduler.vdb'
    grids = []
    for name in ('density', 'sunlight'):
        grid = openvdb.FloatGrid()
        grid.copyFromArray(np.ones((160, 8, 8), dtype='f'))
        grid.name = name
        grids.append(grid)
    openvdb.write(str(path), grids=grids)
    sc.ac_live = sc.ac_adaptive = False
    sc.ac_cloud.folder = str(directory)
    sc.ac_cloud.preview, sc.ac_cloud.seed = '160', 13
    sc.ac_cloud.follow_sun = True
    sun.data.type = 'SUN'
    sc.ac_sun = sun
    spin(.1)
    addon.assign_volume(ctx, None, True, path, [160, 8, 8], 'initial')
    ob = ctx.object
    pv._sync_sun(ob, sun)
    ob.ac_cloud.snapshot = addon.snapshot(ob)
    addon.select(ctx, sun)
    sc.ac_live = True
    return ob


def uid(ob):
    return sc.session_uid, ob.session_uid


def spin(z):
    sun.rotation_euler = (.92, -.21, z)
    ctx.view_layer.update()


def poll(expected=None):
    delay = pv.poll()
    assert not pv.failure and not pv.message.startswith('预览失败'), pv.message
    if expected is not None:
        assert delay == expected, (delay, expected, pv.message)
    return delay


def reply(key):
    assert pv.job and pv.proc.stdin.getvalue().endswith(b'preview\n')
    request = json.loads((pv.root/'request.json').read_bytes())
    assert request['controls']['preview'] == '160'
    path = Path(request['folder'])/'scheduler.vdb'
    result = dict(path=str(path), dims=[160, 8, 8], key=key, hit=True)
    (pv.root/'pending').write_text(json.dumps(result), encoding='utf8')
    (pv.root/'pending').replace(pv.root/'done.json')


def single(ob):
    poll(.075)
    spin(.45)
    poll(.055)
    clock.ms += 159
    poll(.055)
    assert pv.pending and not pv.job
    clock.ms += 2
    poll(.035)
    assert pv.job['token'][0][0] == uid(ob) and not pv.job['grouped']
    poll(.035)  # No worker reply yet.
    reply('single')
    poll(.045)
    assert ob.ac_cloud.key == 'single' and ob.ac_cloud.snapshot == addon.snapshot(ob)
    poll(.075)
    # The hot density shortcut is intentionally exempt from the 160 ms wait.
    spin(.55)
    poll(.035)
    assert pv.job and not pv.pending
    reply('relight')
    poll(.045)
    assert ob.ac_cloud.key == 'relight' and not pv.sun_queue
    checks['single_ms'] = dict(debounce=55, submit=35, busy=35, apply=45, idle=75,
                               hot_density_immediate=True)


def instances(ob):
    clouds = [ob]
    for i in range(1, 16):
        other = ob.copy()
        sc.collection.objects.link(other)
        other.location.x = i*22
        clouds.append(other)
    ctx.view_layer.update()
    assert len({o.data.session_uid for o in clouds}) == 1
    return {uid(o): o for o in clouds}


def wait_pass(clouds, turn):
    # Freeze time for a whole rotation so all 16 individual debounce timers
    # are probed at the same boundary, regardless of machine speed.
    visited = set()
    for _ in clouds:
        poll(turn)
        assert pv.pending and not pv.job
        visited.add(pv.pending[0])
    assert visited == set(clouds) == set(pv.sun_queue)


def shared(clouds, turn):
    pv.stop()
    pv.start()  # Empty worker, no hot density from the single-cloud check.
    for _ in clouds:
        poll(.075)
    spin(.8)
    wait_pass(clouds, turn)
    clock.ms += 159
    wait_pass(clouds, turn)
    spin(1.1)
    wait_pass(clouds, turn)
    clock.ms += 159
    wait_pass(clouds, turn)
    clock.ms += 2
    applied = set()
    for i in range(len(clouds)):
        poll(turn)
        request = pv.job
        assert request and request['grouped'] and not request['stale']
        target = request['token'][0][0]
        assert target in clouds and target not in applied
        ob = clouds[target]
        controls = json.loads((pv.root/'request.json').read_bytes())['controls']
        az, el = addon.live.sun_angles(ob, sun)
        assert abs(controls['azimuth']-az) < .001 and abs(controls['elevation']-el) < .001
        clock.ms += 1000*turn
        if i == 0:
            poll(.035)
            assert pv.job is request and not request['stale']
            clock.ms += 35
        key = f'shared-{i}'
        reply(key)
        poll(turn)
        assert not pv.job and ob.ac_cloud.key == key and ob.ac_cloud.snapshot == addon.snapshot(ob)
        applied.add(target)
        clock.ms += 1000*turn
    assert applied == set(clouds) and ctx.active_object == sun
    for _ in clouds:
        poll(.075)
        assert not pv.job and not pv.pending
    checks['shared'] = dict(instances=len(applied), submissions_per_target=1, turn_ms=1000*turn,
                            idle_ms=75, not_submitted_at_ms=159, first_submit_at_ms=161,
                            reset_on_second_edit=True)


def switch(clouds, turn):
    pv.stop()
    pv.start()
    spin(1.4)
    wait_pass(clouds, turn)
    clock.ms += 161
    poll(turn)
    request = pv.job
    ob = clouds[request['token'][0][0]]
    before = [(o.data.session_uid, o.ac_cloud.key) for o in clouds.values()]
    addon.select(ctx, cube)
    poll(.14)
    assert request['stale'] and not pv.sun_queue
    reply('discard')
    poll(.14)
    assert not pv.job and before == [(o.data.session_uid, o.ac_cloud.key) for o in clouds.values()]
    # Selecting one cloud in the same 16-cloud scene uses the ordinary delays.
    addon.select(ctx, ob)
    poll(.055)
    clock.ms += 161
    poll(.035)
    assert pv.job['token'][0][0] == uid(ob) and not pv.job['grouped']
    reply('selected')
    poll(.045)
    assert ob.ac_cloud.key == 'selected' and ctx.active_object == ob and not pv.sun_queue
    sc.ac_live = False
    poll(.2)
    assert not pv.proc and not pv.job
    checks['selection'] = dict(discarded_stale=True, unrelated_ms=140, disabled_ms=200,
                               active_cloud_uses_single_delays=True)


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-scheduler-') as tmp, \
            patch.object(addon.live, 'time', clock), \
            patch.object(addon.live, 'subprocess', SimpleNamespace(Popen=process, PIPE=-1, DEVNULL=-3)):
        try:
            turn = addon.live._SUN_TURN
            assert 0 < turn < .035
            first = fixture(Path(tmp))
            single(first)
            followers = instances(first)
            shared(followers, turn)
            switch(followers, turn)
        finally:
            pv.stop()
finally:
    addon.unregister()

report = dict(status='PASS', blender=bpy.app.version_string, version=list(addon.bl_info['version']),
              clock='controlled', worker='scripted', checks=checks)
(here/'scheduler_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
print('SCHEDULER PASS', report, flush=True)
