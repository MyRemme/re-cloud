"""Print observations for the 1.6.1 review. Only run in a fresh background Blender.

See docs/reviews/1.6.1.md for the command and expected outcomes. This diagnostic
does not require the bugs to be present. All generated VDBs live in a temp folder.
"""
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

import bpy
import openvdb

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import aurelia_clouds as addon

ctx = bpy.context
scene = ctx.scene
job = addon.sequence.job


def observe(case, **fields):
    print('REVIEW', case, json.dumps(fields, ensure_ascii=False), flush=True)


def act(code):
    return addon.run(ctx, code)


def outcome(code):
    try:
        return act(code)
    except (KeyError, ValueError) as exc:
        return f'{type(exc).__name__}: {exc}'


def new_cloud():
    addon.select(ctx, bpy.data.objects['Cube'])
    act('NEW')
    return ctx.object


def poll_until(done):
    deadline = time.monotonic() + 45
    while not done():
        if not job.active or time.monotonic() >= deadline:
            raise RuntimeError(job.status)
        job.poll(ctx)
        time.sleep(.005)


def external_files(folder):
    smoke = openvdb.FloatGrid()
    smoke.name = 'smoke'
    smoke.getAccessor().setValueOn((0, 0, 0), 1.0)
    names = ['Preview_smoke_00001.vdb', 'Preview_smoke_00002.vdb',
             'Preview_client.vdb', 'Cloud_00001.vdb']
    for name in names:
        openvdb.write(str(folder / name), grids=[smoke])
    scan = act('CACHE_SCAN')
    result = act('CACHE_CLEAN')
    observe('R01', scan=scan, result=result, missing=[n for n in names if not (folder / n).exists()])


def shared_layer():
    scene.ac_cloud.sea_count = 4
    scene.ac_cloud.sea_replace = True
    other = bpy.data.scenes.new('Review B')
    for code in ('SEA_CLEAR', 'SEA_GENERATE'):
        act('SEA_GENERATE')
        layer = next(c for c in scene.collection.children if c.get('ac_cloud_sea'))
        other.collection.children.link(layer)
        ctx.view_layer.update()
        before = [o.name for o in other.objects if o.type == 'VOLUME']
        addon.select(ctx, bpy.data.objects['Cube'])
        result = outcome(code)
        after = [o.name for o in other.objects if o.type == 'VOLUME']
        observe('R02', action=code, result=result, before=before, after=after)
        # Isolate the next trial if the build preserved the shared collection.
        for child in list(other.collection.children):
            other.collection.children.unlink(child)
        act('SEA_CLEAR')


def damaged_material():
    marker = addon.atmosphere.MARKER
    for key in ('Grade', 'Air'):
        ob = new_cloud()
        act('LOOK_EMBER')
        nodes = ob.active_material.node_tree.nodes
        duplicate = nodes.new(nodes['AC16 ' + key].bl_idname)
        duplicate[marker] = key
        validation = outcome('LOOK_AZURE')
        off = outcome('LOOK_TOGGLE')
        remaining = [n.name for n in nodes if n.get(marker)]
        links = nodes['AC BakedEm'].inputs[0].links
        source = links[0].from_node.name if links else None
        observe('R04', duplicate=key, validation=validation, off=off,
                remaining=remaining, source=source, reapply=outcome('LOOK_AZURE'))

    broken = new_cloud()
    act('LOOK_EMBER')
    nodes = broken.active_material.node_tree.nodes
    nodes.remove(nodes['AC16 Grade'])
    target = new_cloud()
    new_cloud()
    act('LOOK_JADE')
    broken.select_set(True)
    target.select_set(True)
    ctx.view_layer.update()
    observe('R04', sync=outcome('LOOK_SYNC'), healthy_target_enabled=target.ac_cloud.look_on)


def shared_sun():
    sun = bpy.data.objects['Light']
    sun.data.type = 'SUN'
    scene.ac_sun = sun
    sun.rotation_euler = (.3, .5, .7)
    pair = [new_cloud(), new_cloud()]
    for ob in pair:
        addon.select(ctx, ob)
        ob.ac_cloud.follow_sun = True
        act('PREVIEW')
    before = [o.ac_cloud.key for o in pair]
    addon.select(ctx, sun)
    sun.rotation_euler = (.8, -.2, 1.4)
    ctx.view_layer.update()
    scene.ac_live = True
    preview = addon.live.preview
    deadline = time.monotonic() + 20
    idle = 0
    try:
        while True:
            preview.poll()
            fresh = [o.ac_cloud.snapshot == addon.snapshot(o) for o in pair]
            idle = idle + 1 if any(fresh) and not preview.job and not preview.pending else 0
            if all(fresh) or idle >= 60 or time.monotonic() >= deadline:
                break
            time.sleep(.02)
        observe('R05', before=before, after=[o.ac_cloud.key for o in pair],
                current=fresh, idle_polls=idle, message=preview.message)
    finally:
        preview.stop()
        scene.ac_live = False


def animated(mode):
    ob = new_cloud()
    act('ART_盛夏积云')
    p = ob.ac_cloud
    p.seq_sample, p.seq_res = mode, '96'
    p.begin, p.end, p.resume = 1, 5, True
    return ob


def cancelled_take():
    ob = animated('FIXED')
    act('SEQ_START')
    poll_until(lambda: not job.active)
    first = job.dest
    act('PREVIEW')
    ob.ac_cloud.resume = False
    act('SEQ_START')
    second = job.dest
    act('SEQ_CANCEL')
    ob.ac_cloud.resume = True
    observe('R06', first=first.name, second=second.name, last=ob.get('ac_last_take'),
            original_manifest=(first / 'sequence.json').is_file(), load=outcome('SEQ_LOAD'))
    # In this disposable scene only, confirm the original take is still usable.
    if not ob.data.is_sequence and ob.get('ac_last_take') == second.name:
        del ob['ac_last_take']
        observe('R06-control', load=outcome('SEQ_LOAD'), hits=job.hits)


def late_keyframe():
    ob = animated('SCENE')
    p = ob.ac_cloud
    for frame, value in [(1, .8), (5, 1.2)]:
        p.density = value
        p.keyframe_insert(data_path='density', frame=frame)
    scene.frame_set(1)
    act('SEQ_START')
    poll_until(lambda: not job.indexing)
    indexed = job.samples.keys[-1]
    scene.frame_set(5)
    p.density = 2.0
    p.keyframe_insert(data_path='density', frame=5)
    scene.frame_set(5)
    edited = addon.sampling.current_plan(ctx, ob, False)[2][2]
    scene.frame_set(1)
    detected = job.samples.changed(ctx, ob)
    poll_until(lambda: not job.active)
    manifest = job.dest / 'sequence.json'
    published = json.loads(manifest.read_bytes())['frames'][-1]['key'] if manifest.exists() else None
    observe('R07', indexed=indexed, edited=edited, detected=detected, published=published,
            attached=ob.data.is_sequence, status=job.status)


def driver_cleanup():
    # Exercise control flow only. No real driver calls or allocations in this case.
    for failure in (None, 'cuCtxPushCurrent_v2', 'cuMemGetInfo_v2', 'cuModuleUnload'):
        calls = []

        def simulate(driver, name, *args):
            calls.append(name)
            if name == failure:
                raise RuntimeError(name)

        with patch.object(addon.device, 'WinDLL', return_value=None), \
                patch.object(addon.device.Driver, 'cmd', simulate):
            try:
                addon.device.Driver().close()
            except RuntimeError as exc:
                if str(exc) != failure:
                    raise
        observe('R08', failure=failure, retained=calls.count('cuDevicePrimaryCtxRetain'),
                popped=calls.count('cuCtxPopCurrent_v2'),
                released=calls.count('cuDevicePrimaryCtxRelease_v2'))


with tempfile.TemporaryDirectory(prefix='re-cloud-review-') as tmp:
    addon.register()
    try:
        scene.ac_live = scene.ac_adaptive = False
        scene.ac_cloud.folder = tmp
        scene.ac_cloud.preview = '96'
        external_files(Path(tmp))
        shared_layer()
        damaged_material()
        shared_sun()
        cancelled_take()
        late_keyframe()
        driver_cleanup()
    finally:
        addon.unregister()
