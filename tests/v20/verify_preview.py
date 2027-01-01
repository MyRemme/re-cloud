"""Late worker results must not undo a user's replacement of a Volume or its VDB path."""
import argparse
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
ctx, sc, pv = bpy.context, bpy.context.scene, addon.live.preview
clock = SimpleNamespace(ms=0., monotonic=lambda: clock.ms/1000)


def process(*args, **kwargs):
    # Leave the regular temporary IPC directory, request, polling and Volume
    # assignment code intact. Only the worker response and time are scripted.
    return SimpleNamespace(stdin=BytesIO(), poll=lambda: None, wait=lambda timeout: 0)


def grid(path, size, value):
    grids = []
    for name in ('density', 'sunlight'):
        field = openvdb.FloatGrid()
        field.copyFromArray(np.full((size, 8, 8), value, dtype='f'))
        field.name = name
        grids.append(field)
    openvdb.write(str(path), grids=grids)


def poll(ms=0):
    clock.ms += ms
    delay = pv.poll()
    assert not pv.failure and not pv.message.startswith('预览失败'), pv.message
    return delay


def reply(key):
    assert pv.job and pv.proc.stdin.getvalue().endswith(b'preview\n')
    request = json.loads((pv.root/'request.json').read_bytes())
    level = int(request['controls']['preview'])
    path = Path(request['folder'])/f'preview{level}.vdb'
    assert path.is_file()
    response = dict(path=str(path), dims=[level, 8, 8], hit=True, key=key)
    (pv.root/'pending').write_text(json.dumps(response), encoding='utf8')
    (pv.root/'pending').replace(pv.root/'done.json')


def start(ob, adaptive=False):
    sc.ac_live, sc.ac_adaptive = True, adaptive
    ob.ac_cloud.seed += 1
    if adaptive:
        assert poll() == .035
    else:
        assert poll() == .055 and pv.pending
        assert poll(161) == .035
    assert pv.job and not pv.job['stale']


def binding(ob):
    return ob.data.session_uid, ob.data.filepath, ob.ac_cloud.key, ob.ac_cloud.snapshot


def scenario(directory, mode):
    pv.stop()
    sc.ac_live = sc.ac_adaptive = False
    sc.ac_cloud.folder = str(directory)
    sc.ac_cloud.preview, sc.ac_refine = '96', '256'
    addon.assign_volume(ctx, None, True, directory/'preview96.vdb', [96, 8, 8], 'original')
    ctx.view_layer.update()
    ob = ctx.object
    with patch.object(addon, 'assign_volume', wraps=addon.assign_volume) as assign:
        if mode in ('unrelated', 'look'):
            other = ob.copy()
            sc.collection.objects.link(other)
            ctx.view_layer.update()
            initial = binding(other)
            start(ob)
            sc.objects['Camera'].location.z += 1
            ob.name = 'Renamed during preview'
            if mode == 'look':
                sc.ac_look_selection = False
                addon.run(ctx, 'LOOK_AZURE')
            else:
                ob.ac_cloud.gain = 1.25
            poll(35)  # Repainting isolates a shared Volume on purpose.
            assert ob.data != other.data and pv.job and not pv.job['stale']
            reply('accepted')
            assert poll(35) == .045 and ob.ac_cloud.key == 'accepted'
            assert assign.call_count == 1 and binding(other) == initial
            return dict(camera_edit=True, renamed=True, shared_repaint=True)

        if mode == 'path':
            ob.ac_cloud.weather_on = ob.ac_cloud.animate = True
            ob.ac_cloud.begin, ob.ac_cloud.end = 1, 32
            sc.frame_set(1)
        start(ob, adaptive=mode == 'provisional')
        initial = binding(ob)
        if mode in ('path', 'sea', 'scene'):
            ob.data.filepath = str(directory/'external.vdb')
            assert ob.data.session_uid == initial[0] and ob.data.filepath != initial[1]
            poll(35)  # Discover a path edit before the old response arrives.
        else:
            ob.data = ob.data.copy()
            assert ob.data.session_uid != initial[0] and ob.data.filepath == initial[1]
        if mode == 'provisional':
            ob.ac_cloud.seed += 1  # Old fast draft now differs from the current token.
        chosen = binding(ob)
        reply('obsolete')
        poll(35)
        replaced = assign.call_count == 1 and ob.ac_cloud.key == 'obsolete'
        assert replaced == args.baseline, (mode, replaced, pv.message)
        if args.baseline:
            assert bool(assign.call_args.kwargs.get('provisional')) == (mode == 'provisional')
            pv.stop()
        else:
            assert not assign.called and not pv.job and not pv.pending
            if mode == 'path':
                sc.frame_set(2)
                poll(200)
                poll(200)
                assert not pv.job and not pv.pending, 'Moving the playhead released the hold'
                other = next(o for o in sc.objects if o.type == 'VOLUME' and o != ob)
                addon.select(ctx, other)
                addon.sequence.job._begin(ctx, other)
                addon.sequence.job.stop()
                addon.select(ctx, ob)
            if mode == 'sea':
                sc.ac_cloud.sea_count = 4
                with patch.object(addon.cloudsea.engine, 'bake', side_effect=RuntimeError('test bake failure')) as bake:
                    try:
                        addon.run(ctx, 'SEA_GENERATE')
                    except RuntimeError as exc:
                        assert 'test bake failure' in str(exc), exc
                    else:
                        raise AssertionError('Expected a cloud sea bake failure')
                    assert bake.called
                addon.select(ctx, ob)
            if mode == 'scene':
                isolated = bpy.data.scenes.new('No preview')
                isolated.ac_live = False
                with ctx.temp_override(scene=isolated):
                    assert ctx.scene == isolated and poll(200) == .2
                assert ctx.scene == sc
                bpy.data.scenes.remove(isolated)
            for delay in (200, 500, 1500, 46000, 200):
                poll(delay)
                assert binding(ob) == chosen and not pv.job and not pv.pending and not assign.called, mode
            assert pv.proc is None, 'Idle worker should still be released'
        assign.reset_mock()
        start(ob)
        reply('fresh')
        assert poll(35) == .045 and assign.call_count == 1 and ob.ac_cloud.key == 'fresh'
        assert ob.ac_cloud.snapshot == addon.snapshot(ob)
        return dict(stale_attached=replaced, resumed_on_seed_edit=True)


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-binding-') as tmp, \
            patch.object(addon.live, 'time', clock), \
            patch.object(addon.live, 'subprocess', SimpleNamespace(Popen=process, PIPE=-1, DEVNULL=-3)):
        folder = Path(tmp)
        grid(folder/'preview96.vdb', 96, 1.)
        grid(folder/'preview80.vdb', 80, .7)
        grid(folder/'external.vdb', 96, .25)
        checks = {mode: scenario(folder, mode) for mode in ('volume', 'path', 'provisional', 'unrelated')}
        if not args.baseline:
            for mode in ('look', 'sea', 'scene'):
                checks[mode] = scenario(folder, mode)
            checks['path'].update(scrub_protected=True, other_bake_protected=True)
finally:
    addon.unregister()
report = dict(status='PASS', baseline=args.baseline, blender=bpy.app.version_string,
              version=addon.bl_info['version'], worker='scripted', checks=checks)
with args.report.open('x', encoding='utf8') as stream:
    json.dump(report, stream, ensure_ascii=False, indent=2)
print('PREVIEW CHECK PASS', report, flush=True)
