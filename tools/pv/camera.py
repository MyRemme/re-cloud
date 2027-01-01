"""Shoot the frozen Studio16 volumes from a moving camera with the T27b look.

python -B tools/pv/camera.py OUTPUT --blender BLENDER --study Ember --select 0 48 95
Repeat without --select to fill OUTPUT/Ember/0000.png through 0095.png at 24 fps.
Use a new output root for different settings. The source .blend is never saved.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import zipfile

sys.dont_write_bytecode = True
script = Path(__file__).resolve()
repo = script.parents[2]
sys.path.insert(0, str(repo/'tests/v19'))
from render_recipe import sha, shot, write

archive_sha = '732d21a6d1e94c077dbfa00d78aae52be35a2c99e42051630edcfde28fa804e4'
# T27b report inputs. Each digest covers the .blend and every referenced VDB.
locks = {
    'Ember': ('e41d5978218eb712091f18967af7c7146400f5d9c7ebd31634149ff7eb12456e',
              '5bffc4d0b2699a2ec3ec 6b7a7829c51b112d1443 704104ad36034dd5d2ba '
              '8c15495141d0f1abaf1f c2e90ab065bb876d4030 eeb37659dce9270dbbb0'),
    'Azure': ('73001e7a0da80ebfe9120667e5a9c1614e72f473f7f7f82111e1b8fb6387d720',
              '22c71cde8f3136694cdb 2972ac8b92a7ec7e0d01 3bd393904d239a30ef0d '
              'ab59ddca6481e7ad4506 f9aeccf573c761ee83a2'),
    'Lilac': ('1fc88bfb0cfcc8dd9e82bea477605f342c2e4c7a9795e49d15e005ff5b83b88d',
              '36ada3db2b69c8071ff7 3a98793b5aa9b6083a8c 72c13e17256fc38fd99a '
              '7ea58376be5cd2a30b73 b3b791d66e78923054e9 e9e95694af21d8c92928'),
    'Jade': ('ae94bc9bcc35cfd81d65fe6ea3136c7a43d84277cccd08d5b997d1751f8cf2c5',
             '046ea60abb1a0e53c538 46b83926c48815774069 7b9b695888b5ce3a54f2 '
             '7d5fc2431b1778603e3d 7e7bc3ef022fe5ae83de d3f378472ce2b9690b7f'),
}
# Camera-local truck, dolly, rise and aim distance. The nearest banks lie at
# 24–32 m, the hero at 51–68 m. Pivot just beyond the hero to keep the sky in.
tracks = {
    'Ember': (3.4, 5.3, .65, 61),
    'Azure': (-4.1, 6.0, .95, 74),
    'Lilac': (-3.6, 4.6, 1.40, 84),
    'Jade': (4.7, 6.2, -.65, 78),
}


def read(path):
    return json.loads(path.read_bytes())


def snapshot(source, name):
    expected, keys = locks[name]
    names = [name+'_base.blend', *(f'CloudBakes/Cloud_{k}.vdb' for k in keys.split())]
    digests = {k: sha(source/k) for k in names}
    assert hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest() == expected, source
    return {k: dict(sha256=v, mtime_ns=(source/k).stat().st_mtime_ns) for k, v in digests.items()}


def png(path, plan):
    with path.open('rb') as f:
        assert f.read(16) == bytes.fromhex('89504e470d0a1a0a0000000d49484452'), path
        assert struct.unpack('>IIBB', f.read(10)) == (*plan['resolution'], 8, 2), path
        f.seek(-12, 2)
        assert f.read() == bytes.fromhex('0000000049454e44ae426082'), path
    return sha(path)


def checked(out, plan):
    done = set()
    for image in out.glob('*.png'):
        i = int(image.stem)
        assert 0 <= i < plan['frames'] and image.name == f'{i:04d}.png', image
        row = read(image.with_suffix('.json'))
        assert row['frame'] == i and row['plan'] == sha(out/'plan.json'), image
        assert row['sha256'] == png(image, plan), image
        done.add(i)
    return done


def shoot(tmp, out, plan, addon):
    import bpy
    from mathutils import Vector
    name = plan['study']
    ctx = bpy.context
    assert bpy.ops.wm.open_mainfile(filepath=str(tmp/(name+'_base.blend')),
                                   load_ui=False, use_scripts=False) == {'FINISHED'}
    sc = ctx.scene
    sc.ac_live = False
    sc.ac_look_selection = True
    clouds = [o for o in sc.objects if o.type == 'VOLUME']
    active = ctx.object
    assert active in clouds
    paths = {Path(bpy.path.abspath(o.data.filepath)).resolve() for o in clouds}
    assert paths == {tmp/k for k in plan['inputs'] if k.endswith('.vdb')}
    for v in {o.data for o in clouds}:
        assert not v.is_sequence and v.filepath.startswith('//')
        v.grids.load()
        assert not v.grids.error_message and {g.name for g in v.grids} == {'density', 'sunlight'}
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
    fixed = shot(sc, clouds)
    assert fixed['lens'] == 40 and fixed['samples'] == plan['samples']
    assert fixed['volumetric_tile_size'] == '1' and fixed['volumetric_samples'] == 64
    assert bpy.ops.aurelia.cloud(action='LOOK_'+name.upper()) == {'FINISHED'}
    for o in clouds:
        o.ac_cloud.look_detail = plan['detail']
    assert bpy.ops.aurelia.cloud(action='LOOK_SYNC') == {'FINISHED'}
    for o in clouds:
        p = o.ac_cloud
        assert p.look_on and not p.look_fast and p.look_style == name.upper()
        assert abs(p.look_detail - plan['detail']) < 1e-6 and p.painted == addon.paint_signature(p)
    identity = dict(build=bpy.app.build_hash.decode(), blender=bpy.app.version_string, fixed=fixed)
    record = out/'scene.json'
    if record.exists():
        assert read(record) == identity, 'Different Blender build or scene'
    else:
        write(record, identity)
    cam = sc.camera
    base = cam.matrix_world.copy()
    side, push, rise, distance = plan['track']
    target = base @ Vector((0, 0, -distance))
    # Keep scene time fixed. Absolute poses make out-of-order pickups deterministic.
    for i in read(tmp/'todo.json'):
        t = i / (plan['frames'] - 1)
        u = .55*t + .45*t*t*(3 - 2*t) - .5
        cam.location = base @ (Vector((side, rise, -push)) * u)
        cam.rotation_euler = (target - cam.location).to_track_quat('-Z', 'Y').to_euler()
        ctx.view_layer.update()
        matrix = [list(row) for row in cam.matrix_world]
        expected = dict(fixed, camera=matrix)
        assert shot(sc, clouds) == expected
        image = tmp/f'{i:04d}.png'
        r.filepath = str(image)
        start = time.perf_counter()
        assert bpy.ops.render.render(write_still=True) == {'FINISHED'}
        seconds = round(time.perf_counter()-start, 3)
        assert shot(sc, clouds) == expected
        row = dict(frame=i, camera=matrix, plan=sha(out/'plan.json'), sha256=png(image, plan), seconds=seconds)
        info = image.with_suffix('.json')
        write(info, row)
        assert not (out/image.name).exists()
        info.replace(out/info.name)
        image.replace(out/image.name)
        print(name, image.name, seconds, flush=True)


def worker(tmp, out):
    import bpy
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    sys.path.insert(0, str(tmp))
    import aurelia_clouds as addon
    assert Path(addon.__file__).resolve().is_relative_to(tmp) and addon.bl_info['version'] == (2, 0, 1)
    addon.register()
    try:
        with patch.object(addon.E, 'bake', side_effect=AssertionError('Unexpected VDB bake')):
            shoot(tmp, out, read(out/'plan.json'), addon)
    finally:
        addon.unregister()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--blender', required=True)
    parser.add_argument('--source', type=Path, default=repo/'releases/qa16/1.6.3/work-eevee/Studio16')
    parser.add_argument('--archive', type=Path, default=repo/'re-cloud-2.0.1.zip')
    parser.add_argument('--study', choices=tracks, required=True)
    parser.add_argument('--frames', type=int, default=96)
    parser.add_argument('--width', type=int, default=1280)
    parser.add_argument('--samples', type=int, default=256)
    parser.add_argument('--select', nargs='+', type=int)
    args = parser.parse_args()
    if not (2 <= args.frames <= 10000 and args.width >= 16 and args.width % 16 == 0 and args.samples > 0):
        parser.error('Expected 2–10000 frames, width divisible by 16 and positive samples')
    wanted = set(args.select or range(args.frames))
    if not wanted <= set(range(args.frames)):
        parser.error('Frame numbers start at 0 and must be less than --frames')
    source = args.source.resolve(strict=True)
    blender = Path(shutil.which(args.blender) or args.blender).resolve(strict=True)
    out = (args.output/args.study).resolve()
    assert not out.is_relative_to(source) and sha(args.archive) == archive_sha
    inputs = snapshot(source, args.study)
    plan = dict(study=args.study, frames=args.frames, fps=24, track=list(tracks[args.study]),
                resolution=[args.width, args.width*9//16], samples=args.samples, detail=.8,
                inputs=inputs, archive=archive_sha, script=sha(script), helper=sha(repo/'tests/v19/render_recipe.py'))
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        assert read(out/'plan.json') == plan, 'New settings need a new output directory'
    else:
        write(out/'plan.json', plan)
    todo = sorted(wanted - checked(out, plan))
    if todo:
        with tempfile.TemporaryDirectory(dir=out) as folder:
            tmp = Path(folder)
            (tmp/'CloudBakes').mkdir()
            for file in inputs:
                shutil.copy2(source/file, tmp/file)
            assert snapshot(tmp, args.study) == inputs
            with zipfile.ZipFile(args.archive) as z:
                z.extractall(tmp)
            write(tmp/'todo.json', todo)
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
                assert snapshot(source, args.study) == inputs and sha(args.archive) == archive_sha
                assert snapshot(tmp, args.study) == inputs
    done = checked(out, plan)
    assert wanted <= done
    print(out, 'verified', len(done), '/', args.frames, 'new', len(todo))


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    if '--python' in sys.argv and '--' in sys.argv:
        worker(*(Path(p) for p in sys.argv[sys.argv.index('--')+1:]))
    else:
        main()
