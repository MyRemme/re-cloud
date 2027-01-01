"""Compare higher-resolution shared volumes in the locked Jade PV shot.

python -B tools/pv/ridge.py NEW_ROOT --blender BLENDER --select 0 28 56
Add --foreground in a separate root to include the near bank. Omit --select
to finish NEW_ROOT/Jade using exactly the same 768 bakes.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.dont_write_bytecode = True
script = Path(__file__).resolve()
sys.path.insert(0, str(script.parent))
import camera as cam

# Each group uses one data-block and one bake. At frame 28 the first occupied
# volume on all 1248 sampled rays through x720–927, y624–719 is 墨云.002.
GROUPS = {
    'Ridge_0': ('山海', 0, [384, 96, 80], '012f8bb1e1a00948fdd9', [768, 192, 160]),
    'Peak_1': ('墨云', 1, [384, 200, 176], 'fc55e473525c6a4f4e6e', [768, 400, 336]),
}
# Canonical JSON digests of film/Jade/scene.json.fixed and cameras 0, 28, 56.
FIXED = '89382e40e5ab477959f936521ba65c7aeaed8248de9065ea0a97588d07c370e2'
POSES = 'c81b2cf3851e482f0682083bef45dc139b2faee2e8a97b85f984801699406805'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


# A second shot variation uses the add-on's own noise layers at finer scales.
TEXTURE = dict(warp_scale=.56, warp_gain=.88, macro_scale=.64, macro_gain=.78,
               billow_gain=1.28, cell_gain=1.22, edge_gain=1.38, micro_gain=1.25,
               roughness=1.14, octaves=6)
TUNED = {'Ridge_0': ('f975659069b1af6b5a86', [768, 200, 160]),
         'Peak_1': ('466fbfd1c2cc83e7461c', [768, 408, 352])}


def spec(profile, texture=False):
    name, slot, dims, key, target = GROUPS[profile]
    if texture:
        key, target = TUNED[profile]
    source = cam.locks['Jade'][1].split()[slot]
    return dict(profile=profile, overrides=TEXTURE if texture else {}, objects=[name, name+'.001', name+'.002'], dims=dims, target=target,
                source=f'CloudBakes/Cloud_{source}.vdb', file=f'{profile}_768/Cloud_{key}.vdb')


def fields(path, recipe):
    import numpy as np
    import openvdb as v
    model, _, key = recipe
    dims = model['dims']
    grids, _ = v.readAll(str(path))
    assert sorted(g.name for g in grids) == ['density', 'sunlight']
    report = dict(recipe=key, dims=dims, sha256=cam.sha(path), bytes=path.stat().st_size)
    for g in grids:
        assert isinstance(g, v.FloatGrid) and g['recipe'] == key and g.activeVoxelCount() > 0
        assert g.gridClass == v.GridClass.FOG_VOLUME and g.saveFloatAsHalf
        lo, hi = g.evalActiveVoxelBoundingBox()
        assert all(0 <= a <= b < n for a, b, n in zip(lo, hi, dims, strict=True))
        assert np.allclose(g.transform.voxelSize(), model['pitch']*model['unit'])
        assert np.allclose(g.transform.indexToWorld((0, 0, 0)), model['origin'])
        # Hash in x-order without a second 400 MB dense copy of the foreground.
        h, positive = hashlib.sha256(), False
        a = np.empty((32, *dims[1:]), dtype=np.float32)
        for x in range(0, dims[0], len(a)):
            a.fill(0)
            g.copyToArray(a, ijk=(x, 0, 0))
            assert np.isfinite(a).all()
            positive |= bool(a.max() > 0)
            h.update(a)
        assert positive
        report[g.name] = dict(active=int(g.activeVoxelCount()), sha256=h.hexdigest())
    return report


def replace(tmp, out, addon, clouds, sc, group):
    import bpy
    source, dest = group['source'], group['file']
    ridge = [o for o in clouds if o.ac_cloud.profile == group['profile']]
    assert sorted(o.name for o in ridge) == group['objects']
    volume, = {o.data for o in ridge}
    assert all((o.data == volume) == (o in ridge) for o in clouds)
    assert Path(bpy.path.abspath(volume.filepath)).resolve() == tmp/source

    def bindings():
        return [(o.data, o.active_material, [(s.link, s.material) for s in o.material_slots]) for o in clouds]

    original = bindings()
    for obj in ridge:
        p = obj.ac_cloud
        assert p.stage == 'BAKED' and p.quality == '384' and p.snapshot == addon.snapshot(obj)
        assert not p.weather_on and not p.edited and not p.outline
        # Keep the baked local sun. These differently scaled instances share it.
        old = addon.E.plan(p, None, False)
        assert old[2] == p.key and old[0]['dims'] == group['dims']
        assert f'CloudBakes/Cloud_{old[2]}.vdb' == source
        p.quality = '768'
        assert p.snapshot == addon.snapshot(obj, baked_quality='384')
        for name, value in group['overrides'].items():
            setattr(p, name, value)
            assert abs(getattr(p, name) - value) < 1e-5
        new = addon.E.plan(p, None, False)
        assert new[0]['dims'] == group['target'] and Path(dest).name == f'Cloud_{new[2]}.vdb'

    before = fields(tmp/source, old)
    path = tmp/dest
    if not path.exists():
        assert not (out/dest).exists() and not (out/'plan.json').exists()
        baked, hit = addon.E.bake(new, path.parent, False, refresh=True, device_index=sc.ac_device_index)
        assert not hit and baked == path
    after = fields(path, new)
    assert before['sha256'] != after['sha256']
    volume.grids.unload()
    volume.filepath = '//' + dest
    for obj in ridge:
        p = obj.ac_cloud
        p.key = new[2]
        p.label = ' × '.join(map(str, group['target'])) + '   %.1f MB' % (after['bytes']/1e6)
        p.snapshot = addon.snapshot(obj)
        obj.update_tag()
    bpy.context.view_layer.update()
    for v in {o.data for o in clouds}:
        assert v.filepath.startswith('//') and not v.is_sequence
        v.grids.load()
        assert not v.grids.error_message and sorted(g.name for g in v.grids) == ['density', 'sunlight']
    assert bindings() == original and Path(bpy.path.abspath(volume.filepath)).resolve() == path
    return dict(group, before=before, after=after)


def changed_scene(source, groups):
    expected = dict(source, volumes=dict(source['volumes']))
    for group in groups:
        for name in group['objects']:
            assert source['volumes'][name][0][2:].replace(chr(92), '/') == group['source']
            expected['volumes'][name] = ['//'+group['file'], source['volumes'][name][1]]
    return expected


def shoot(tmp, out, addon):
    import bpy
    from mathutils import Vector
    ctx = bpy.context
    plan = cam.read(tmp/'base.json')
    assert bpy.ops.wm.open_mainfile(filepath=str(tmp/'Jade_base.blend'), load_ui=False,
                                   use_scripts=False) == {'FINISHED'}
    sc = ctx.scene
    sc.ac_live, sc.ac_look_selection = False, True
    clouds = [o for o in sc.objects if o.type == 'VOLUME']
    active = ctx.object
    assert active in clouds and len(clouds) == 12
    for o in list(ctx.selected_objects):
        o.select_set(False)
    for o in clouds:
        o.select_set(True)
    ctx.view_layer.objects.active = active
    active.ac_cloud.look_fast = False
    r = sc.render
    r.engine = 'BLENDER_EEVEE'
    r.resolution_x, r.resolution_y = plan['resolution']
    r.resolution_percentage = 100
    r.image_settings.file_format = 'PNG'
    r.image_settings.color_mode, r.image_settings.color_depth = 'RGB', '8'
    r.use_file_extension = r.use_persistent_data = True
    sc.eevee.taa_render_samples = plan['samples']
    sc.eevee.volumetric_tile_size, sc.eevee.volumetric_samples = '1', 64
    ctx.view_layer.update()
    source = cam.shot(sc, clouds)
    assert digest(source) == FIXED, 'Expected the original Jade camera, volumes and lights'
    assert bpy.ops.aurelia.cloud(action='LOOK_JADE') == {'FINISHED'}
    for o in clouds:
        o.ac_cloud.look_detail = plan['detail']
    assert bpy.ops.aurelia.cloud(action='LOOK_SYNC') == {'FINISHED'}
    assert cam.shot(sc, clouds) == source
    changes = [replace(tmp, out, addon, clouds, sc, group) for group in plan['groups']]
    for o in clouds:
        p = o.ac_cloud
        assert p.look_on and not p.look_fast and p.look_style == 'JADE'
        assert abs(p.look_detail - plan['detail']) < 1e-6 and p.painted == addon.paint_signature(p)
    fixed = cam.shot(sc, clouds)
    assert fixed == changed_scene(source, changes)
    plan['replacements'] = changes
    scene = dict(blender=bpy.app.version_string, build=bpy.app.build_hash.decode(),
                 original=source, fixed=fixed, replacements=changes)
    camera = sc.camera
    base = camera.matrix_world.copy()
    side, push, rise, distance = plan['track']
    target = base @ Vector((0, 0, -distance))

    def pose(i):
        t = i/(plan['frames']-1)
        u = .55*t + .45*t*t*(3-2*t) - .5
        camera.location = base @ (Vector((side, rise, -push))*u)
        camera.rotation_euler = (target-camera.location).to_track_quat('-Z', 'Y').to_euler()
        ctx.view_layer.update()
        return [list(row) for row in camera.matrix_world]

    assert digest([pose(i) for i in (0, 28, 56)]) == POSES
    if (out/'plan.json').exists():
        assert cam.read(out/'plan.json') == plan and cam.read(out/'scene.json') == scene
    else:
        for change in changes:
            file = change['file']
            (out/file).parent.mkdir()
            shutil.copy2(tmp/file, out/file)
            assert cam.sha(out/file) == change['after']['sha256']
        cam.write(out/'scene.json', scene)
        cam.write(out/'plan.json', plan)
    for i in cam.read(tmp/'todo.json'):
        expected = dict(fixed, camera=pose(i))
        assert cam.shot(sc, clouds) == expected
        image = tmp/f'{i:04d}.png'
        r.filepath = str(image)
        start = time.perf_counter()
        assert bpy.ops.render.render(write_still=True) == {'FINISHED'}
        seconds = round(time.perf_counter()-start, 3)
        assert cam.shot(sc, clouds) == expected and not (out/image.name).exists()
        row = dict(frame=i, camera=expected['camera'], plan=cam.sha(out/'plan.json'),
                   sha256=cam.png(image, plan), seconds=seconds)
        info = image.with_suffix('.json')
        cam.write(info, row)
        info.replace(out/info.name)
        image.replace(out/image.name)
        print('Jade 768', image.name, seconds, flush=True)
    for change in changes:
        assert cam.sha(tmp/change['file']) == change['after']['sha256']


def worker(tmp, out):
    import bpy
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    sys.path.insert(0, str(tmp))
    import aurelia_clouds as addon
    assert Path(addon.__file__).resolve().is_relative_to(tmp) and addon.bl_info['version'] == (2, 0, 1)
    addon.register()
    try:
        shoot(tmp, out, addon)
    finally:
        addon.unregister()


def verified(out, base):
    plan = cam.read(out/'plan.json')
    changes = plan['replacements']
    assert plan == dict(base, replacements=changes)
    for change, group in zip(changes, base['groups'], strict=True):
        before, after = change['before'], change['after']
        assert change == dict(group, before=before, after=after)
        assert before['sha256'] == base['inputs'][group['source']]['sha256']
        assert cam.sha(out/group['file']) == after['sha256']
        assert before['dims'] == group['dims'] and after['dims'] == group['target']
    scene = cam.read(out/'scene.json')
    assert scene['replacements'] == changes and digest(scene['original']) == FIXED
    assert scene['fixed'] == changed_scene(scene['original'], changes)
    done = cam.checked(out, plan)
    if {0, 28, 56} <= done:
        assert digest([cam.read(out/f'{i:04d}.json')['camera'] for i in (0, 28, 56)]) == POSES
    return done


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--blender', required=True)
    parser.add_argument('--source', type=Path, default=cam.repo/'releases/qa16/1.6.3/work-eevee/Studio16')
    parser.add_argument('--archive', type=Path, default=cam.repo/'re-cloud-2.0.1.zip')
    parser.add_argument('--select', type=int, nargs='+')
    parser.add_argument('--foreground', action='store_true', help='Also bake the shared Peak_1 cloud at 768')
    parser.add_argument('--texture', action='store_true', help='Use finer shaping noise on the replacement volumes')
    args = parser.parse_args()
    wanted = set(args.select or range(57))
    if not wanted <= set(range(57)):
        parser.error('Jade frames are numbered 0 to 56')
    source = args.source.resolve(strict=True)
    out = (args.output/'Jade').resolve()
    blender = Path(shutil.which(args.blender) or args.blender).resolve(strict=True)
    assert not out.is_relative_to(source) and cam.sha(args.archive) == cam.archive_sha
    inputs = cam.snapshot(source, 'Jade')
    groups = [spec('Ridge_0',args.texture)]
    if args.foreground:
        groups.append(spec('Peak_1',args.texture))
    base = dict(study='Jade', frames=57, fps=24, track=list(cam.tracks['Jade']), resolution=[1280, 720],
                samples=128, detail=.8, inputs=inputs, groups=groups, archive=cam.archive_sha, script=cam.sha(script),
                camera_script=cam.sha(cam.script), helper=cam.sha(cam.repo/'tests/v19/render_recipe.py'),
                original_scene_sha256=FIXED, original_poses_0_28_56_sha256=POSES)
    done = verified(out, base) if out.exists() else set()
    todo = sorted(wanted-done)
    if todo:
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out) as folder:
            tmp = Path(folder)
            (tmp/'CloudBakes').mkdir()
            for file in inputs:
                shutil.copy2(source/file, tmp/file)
            assert cam.snapshot(tmp, 'Jade') == inputs
            if (out/'plan.json').exists():
                for group in groups:
                    file = group['file']
                    (tmp/file).parent.mkdir()
                    shutil.copy2(out/file, tmp/file)
            with zipfile.ZipFile(args.archive) as z:
                z.extractall(tmp)
            cam.write(tmp/'base.json', base)
            cam.write(tmp/'todo.json', todo)
            env = dict(os.environ, TEMP=folder, TMP=folder, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
            for key in ('RESOURCES', 'SCRIPTS', 'CONFIG', 'EXTENSIONS', 'DATAFILES'):
                (tmp/key).mkdir()
                env['BLENDER_USER_'+key] = str(tmp/key)
            cmd = [str(blender), '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1',
                   '--python', str(script), '--', folder, str(out)]
            try:
                with (out/f'run-{time.time_ns()}.log').open('xb') as log:
                    subprocess.run(cmd, cwd=tmp, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   check=True, timeout=300+180*len(todo))
            finally:
                assert cam.snapshot(source, 'Jade') == inputs and cam.sha(args.archive) == cam.archive_sha
                assert cam.snapshot(tmp, 'Jade') == inputs
        done = verified(out, base)
    assert wanted <= done
    print(out, 'verified', len(done), '/ 57, new', len(todo), flush=True)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    if '--python' in sys.argv and '--' in sys.argv:
        worker(*(Path(p) for p in sys.argv[sys.argv.index('--')+1:]))
    else:
        main()
