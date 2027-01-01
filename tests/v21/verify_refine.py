"""T28 group refinement with a scripted child. Use factory background Blender.

Turn an actual Sun twice, reject a stale reply and change the active object.
The timed CUDA/viewport measurements are separate in preview/run.py.
"""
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

assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx, sc = bpy.context, bpy.context.scene
sun, cube = bpy.data.objects['Light'], bpy.data.objects['Cube']
pv = addon.live.preview
clock = SimpleNamespace(seconds=0., monotonic=lambda: clock.seconds)


def process(*args, **kwargs):
    return SimpleNamespace(stdin=BytesIO(), poll=lambda: None, wait=lambda timeout: 0)


def spin(z):
    sun.rotation_euler = (.92, -.21, z)
    ctx.view_layer.update()


def grid(path, level, key, *, mismatch=False):
    if not path.is_file():
        grids = []
        for name in ('density', 'sunlight'):
            item = openvdb.FloatGrid()
            item.copyFromArray(np.ones((level, 8, 8), dtype='f'))
            item.name = name
            item['recipe'] = 'different' if mismatch and name == 'sunlight' else key
            grids.append(item)
        openvdb.write(str(path), grids=grids)
    return path


def tick(advance=0.):
    clock.seconds += advance
    delay = pv.poll()
    assert not pv.failure and not pv.message.startswith('预览失败'), pv.message
    return delay


def group(directory):
    sc.ac_live = False
    sc.ac_adaptive, sc.ac_refine = True, '384'
    sc.ac_cloud.folder = str(directory)
    sc.ac_cloud.preview, sc.ac_cloud.seed = '224', 13
    sc.ac_cloud.follow_sun = True
    sun.data.type = 'SUN'
    sc.ac_sun = sun
    spin(.1)
    initial = grid(directory/'384.vdb', 384, 'initial')
    addon.assign_volume(ctx, None, True, initial, [384, 8, 8], 'initial')
    first = ctx.object
    pv._sync_sun(first, sun)
    first.ac_cloud.snapshot = addon.snapshot(first)
    members = [first]
    for i in range(15):
        ob = first.copy()
        sc.collection.objects.link(ob)
        ob.location.x = (i+1)*22
        members.append(ob)
    addon.select(ctx, sun)
    ctx.view_layer.update()
    sc.ac_live = True
    return {(sc.session_uid, o.session_uid):o for o in members}


def respond(key):
    assert pv.job and pv.proc.stdin.getvalue().endswith(b'preview\n')
    req = json.loads((pv.root/'request.json').read_bytes())
    level = int(req['controls']['preview'])
    assert pv.job['token'][2] == level
    path = grid(Path(req['folder'])/f'Preview_{key}.vdb', level, key)
    msg = dict(path=str(path), dims=[level,8,8], key=key, hit=True)
    (pv.root/'pending').write_text(json.dumps(msg), encoding='utf8')
    (pv.root/'pending').replace(pv.root/'done.json')


def bindings(clouds):
    return {uid:(ob.data.session_uid,ob.ac_cloud.key) for uid,ob in clouds.items()}


def stage(clouds, key, level, *, first_delay=.01):
    changed = set()
    submissions = 0
    for i in range(len(clouds)):
        before = bindings(clouds)
        tick(.01)
        if pv.job:
            assert bindings(clouds) == before
            assert pv.job['grouped'] and not pv.job['stale']
            assert pv.job['token'][2] == level
            submissions += 1
            respond(key)
            tick(first_delay if i == 0 else .01)
        assert not pv.job
        uid, = [uid for uid,value in bindings(clouds).items() if before[uid] != value]
        assert uid not in changed
        changed.add(uid)
        ob = clouds[uid]
        az,el = addon.live.sun_angles(ob,sun)
        p = ob.ac_cloud
        assert abs(p.azimuth-az) < .001 and abs(p.elevation-el) < .001
        assert p.key == key and p.preview_level == level and p.snapshot == addon.snapshot(ob)
        assert addon.engine.cached_grids(Path(ob.data.filepath),key)
    assert changed == set(clouds) and submissions == 1
    assert len({ob.data.session_uid for ob in clouds.values()}) == len(clouds)
    assert len({ob.active_material.session_uid for ob in clouds.values()}) == len(clouds)
    return submissions


def check(directory):
    clouds = group(directory)
    old = bindings(clouds)
    spin(.8)
    assert not pv.proc
    tick()
    assert set(pv.sun_queue) == set(clouds) and pv.job['grouped']
    assert pv.job['token'][2] == 80
    # An A -> B -> A rotation supersedes even a reply with identical angles.
    spin(1.0)
    tick(.01)
    spin(.8)
    respond('superseded')
    tick(.01)
    assert not pv.job and old == bindings(clouds) and pv.sun_preview is None
    spin(.9)
    tick(.01)
    # Original lamp position has been stable > 450ms but the new one has not.
    spin(1.3)
    respond('old-light')
    tick(.50)
    assert not pv.job and old == bindings(clouds) and pv.sun_preview is None
    # Even a slow first response must not promote the next 15 to 384.
    drafts = stage(clouds,'new-draft',80,first_delay=.55)
    assert set(pv.waiting) == set(clouds)
    finals = stage(clouds,'final',384)
    assert not pv.waiting and not pv.pending
    tick(.01)
    assert not pv.job and pv.sun_preview is None

    # A second lamp edit after the previous reply must discard the shortcut.
    spin(1.45)
    tick(.01)
    assert pv.job['token'][2] == 80
    respond('interim')
    tick(.01)
    assert pv.sun_preview
    spin(1.55)
    before = bindings(clouds)
    tick(.01)
    assert pv.job['token'][2] == 80 and before == bindings(clouds)
    respond('changed-light')
    tick(.01)

    # The next follower has not had a worker request yet. Respect a user's
    # replacement while it waited in the shared Sun queue.
    uid = next(iter(pv.sun_queue))
    external = clouds[uid]
    external.data = external.data.copy()
    before = bindings(clouds)
    tick(.01)
    assert not pv.job and uid in pv.paused and before == bindings(clouds)
    assert pv.sun_preview is None
    tick(.01)
    assert pv.job and pv.job['token'][2] == 80
    respond('after-hold')
    tick(.01)

    # An otherwise identical neighbor with a different seed needs its own job.
    different = clouds[next(iter(pv.sun_queue))]
    different.ac_cloud.seed += 1
    tick(.01)
    assert pv.job and pv.job['token'][0][0][1] == different.session_uid
    respond('different-seed')
    tick(.01)
    tick(.01)
    assert pv.job
    respond('header-ok')
    tick(.01)
    # Do not mutate a file Blender may still have open. Substitute the
    # metadata of a replacement whose second recipe tag is incorrect.
    invalid = grid(directory/'different.vdb',80,'header-ok',mismatch=True)
    assert not addon.engine.cached_grids(invalid,'header-ok')
    assert not addon.engine.cached_grids(directory/'missing.vdb','header-ok')
    check_file = addon.engine.cached_grids
    before = bindings(clouds)
    with patch.object(addon.engine,'cached_grids',side_effect=lambda path,key:check_file(invalid,key)) as validate:
        tick(.01)
        validate.assert_called_once_with(directory/'Preview_header-ok.vdb','header-ok')
    assert pv.job and before == bindings(clouds) and pv.sun_preview is None
    respond('fallback')
    tick(.01)

    # An identical direction from a different Sun must not inherit a file
    # or deliver its outstanding reply back to the original lamp.
    other = sun.copy()
    sc.collection.objects.link(other)
    sc.ac_sun = other
    addon.select(ctx,other)
    ctx.view_layer.update()
    before = bindings(clouds)
    tick(.01)
    assert pv.job and before == bindings(clouds)
    respond('other-lamp')
    sc.ac_sun = sun
    addon.select(ctx,sun)
    ctx.view_layer.update()
    tick(.01)
    assert not pv.job and not pv.sun_preview and before == bindings(clouds)

    # While the child is working, give control to a non-cloud.
    spin(1.7)
    tick(.01)
    assert pv.job and pv.job['grouped']
    original = bindings(clouds)
    addon.select(ctx, cube)
    tick(.03)
    assert pv.job['stale'] and not pv.sun_queue
    respond('wrong-target')
    tick(.02)
    assert not pv.job and original == bindings(clouds)
    ob = next(iter(clouds.values()))
    addon.select(ctx, ob)
    tick(.02)
    assert pv.job and not pv.job['grouped']
    assert pv.job['token'][0][0] == (sc.session_uid,ob.session_uid)
    respond('selected')
    tick(.02)
    assert ob.ac_cloud.key == 'selected' and ctx.active_object == ob
    sc.ac_live = False
    tick()
    assert not pv.proc and not pv.job and not pv.waiting and pv.sun_preview is None
    return dict(confirmed=len(clouds), cold_queue=True, rejected_old_light=True,
                all_drafted_before_refine=True, draft_submissions=drafts, final_submissions=finals,
                new_lamp_edit=True, switched_lamp=True, repeated_angle=True,
                queued_volume_protected=True, isolated_slots=True,
                different_seed=True, bad_header_fallback=True, rejected_old_target=True, selected_alone=True)


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='refine-') as tmp, \
            patch.object(addon.live, 'time', clock), \
            patch.object(addon.live, 'subprocess', SimpleNamespace(Popen=process, PIPE=-1, DEVNULL=-3)):
        try:
            checks = check(Path(tmp))
        finally:
            pv.stop()
finally:
    addon.unregister()

report = dict(status='PASS', blender=bpy.app.version_string, version=addon.bl_info['version'],
              worker='scripted', clock='controlled', checks=checks)
with (here/'refine.json').open('x', encoding='utf8') as fp:
    json.dump(report, fp, indent=2)
print('REFINE PASS', report, flush=True)
