"""Render an Ember look round trip and reopen the result in a second, add-on-free Blender.

python -B tests/v19/render_recipe.py NEW_DIRECTORY --blender BLENDER --archive ZIP
python -B tests/v19/render_recipe.py NEW_DIRECTORY --audit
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
from unittest.mock import patch
import zipfile


script = Path(__file__).resolve()
repo = next(p for p in script.parents if (p/'tests/package.py').is_file())
legacy = repo/'releases/qa16/1.6.3'
reference = legacy/'showcase/Ember_EEVEE_restore.json'
base = 'Ember_base.blend'
saved = 'Ember_imported.blend'
recipe = 'Ember.look.json'
labels = ('direct', 'lilac', 'imported', 'native')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write(path, data):
    with path.open('x', encoding='utf8', newline='\n') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def historical():
    assert sha(reference) == '5beb0c81b95935558d81be2d022d3fd3e0d338ceeaf8a8b227ed10ba97f0e768'
    return json.loads(reference.read_bytes())


def snapshot(studio, old):
    result = {}
    for name in [base, *('CloudBakes/'+n for n in old['vdb_sha256'])]:
        path = studio/name
        stat = path.stat()
        result[name] = dict(bytes=stat.st_size, mtime_ns=stat.st_mtime_ns, sha256=sha(path))
        expected = ('82edc8d67e2db250d24b7f0e144872e529041ce924b85bd6460b0e6f2d8616c3' if name == base
                    else old['vdb_sha256'][path.name])
        assert result[name]['sha256'] == expected, name
    return result


def shot(sc, clouds):
    """Use the exact scene lock recorded by tests/v16/render.py in the historical log."""
    def matrix(obj):
        return [list(row) for row in obj.matrix_world]

    def socket(value):
        x = getattr(value, 'default_value', None)
        return tuple(x) if hasattr(x, '__iter__') and not isinstance(x, str) else x

    def node(n):
        ramp = [(e.position, tuple(e.color)) for e in n.color_ramp.elements] if hasattr(n, 'color_ramp') else []
        return n.name, n.type, [socket(v) for v in n.inputs], ramp

    world = sc.world.node_tree
    nodes = ([node(n) for n in world.nodes], [(link.from_node.name, link.from_socket.identifier,
                                              link.to_node.name, link.to_socket.identifier) for link in world.links])
    sun, = [ob for ob in sc.objects if ob.type == 'LIGHT']
    return dict(frame=sc.frame_current, camera=matrix(sc.camera), lens=sc.camera.data.lens,
                sun=matrix(sun), energy=sun.data.energy, world=hashlib.sha256(repr(nodes).encode()).hexdigest(),
                transform=sc.view_settings.view_transform, look=sc.view_settings.look, exposure=sc.view_settings.exposure,
                resolution=[sc.render.resolution_x, sc.render.resolution_y], engine=sc.render.engine,
                volumes={ob.name: [ob.data.filepath, matrix(ob)] for ob in clouds},
                samples=sc.eevee.taa_render_samples, volumetric_tile_size=sc.eevee.volumetric_tile_size,
                volumetric_samples=sc.eevee.volumetric_samples)


def render(studio, out, addon=None):
    import bpy
    ctx = bpy.context
    old = historical()
    before = snapshot(studio, old)
    source = studio/(base if addon else saved)
    assert bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False) == {'FINISHED'}
    sc = ctx.scene
    clouds = [obj for obj in sc.objects if obj.type == 'VOLUME']
    active = ctx.object
    assert len(clouds) == old['objects'] == 16 and active in clouds
    assert len({obj.data for obj in clouds}) == old['volumes'] == 6
    volumes = {obj.name: obj.data for obj in clouds}
    paths = {Path(bpy.path.abspath(v.filepath)).resolve() for v in volumes.values()}
    assert paths == {studio/'CloudBakes'/filename for filename in old['vdb_sha256']}
    for volume in set(volumes.values()):
        assert not volume.is_sequence and volume.filepath.startswith('//')
        volume.grids.load()
        assert not volume.grids.error_message and {g.name for g in volume.grids} == {'density', 'sunlight'}
    if addon:
        sc.ac_live = False
        sc.ac_look_selection = True
        for obj in list(ctx.selected_objects):
            obj.select_set(False)
        for obj in clouds:
            p = obj.ac_cloud
            assert p.is_cloud and not p.look_on and not p.lock_light and p.light_mode != 'PHYSICAL'
            obj.select_set(True)
        ctx.view_layer.objects.active = active
        active.ac_cloud.look_fast = False
        sc.render.engine = 'BLENDER_EEVEE'
        sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = 1280, 720, 100
        sc.render.image_settings.file_format = 'PNG'
        sc.render.image_settings.color_mode = 'RGB'
        sc.render.image_settings.color_depth = '8'
        sc.render.use_file_extension = sc.render.use_persistent_data = True
        sc.eevee.taa_render_samples = 256
        sc.eevee.volumetric_tile_size = '1'
        sc.eevee.volumetric_samples = 64
    else:
        assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object, 'ac_cloud')
    ctx.view_layer.update()
    sun = next(obj.data for obj in sc.objects if obj.type == 'LIGHT')
    extra = dict(sun_color=list(sun.color), sun_angle=sun.angle, camera_shift=[sc.camera.data.shift_x,
                                                                               sc.camera.data.shift_y])
    rows = []

    def check():
        ctx.view_layer.update()
        assert ctx.object == active and set(ctx.selected_objects) == set(clouds)
        assert sc.render.resolution_percentage == 100 and shot(sc, clouds) == old['shot']
        assert list(sun.color) == extra['sun_color'] and sun.angle == extra['sun_angle']
        assert [sc.camera.data.shift_x, sc.camera.data.shift_y] == extra['camera_shift']
        assert {o.name: o.data for o in sc.objects if o.type == 'VOLUME'} == volumes
        assert set(studio.rglob('*.vdb')) == paths and snapshot(studio, old) == before

    def values(obj):
        p = obj.ac_cloud
        return {key: list(p.haze_color) if key == 'haze_color' else getattr(p, key)
                for key in addon.atmosphere.FIELDS}

    def frame(label, style, expected=None):
        check()
        assert all(o.active_material.get('ac_tone_v16') for o in clouds)
        if addon:
            for obj in clouds:
                p = obj.ac_cloud
                assert p.look_on and not p.look_fast and p.look_style == style, obj.name
                assert p.painted == addon.paint_signature(p) and values(obj) == expected, obj.name
        image = out/f'Ember_{label}.png'
        assert not image.exists()
        sc.render.filepath = str(image)
        start = time.perf_counter()
        assert bpy.ops.render.render(write_still=True) == {'FINISHED'}
        duration = time.perf_counter()-start
        check()
        rows.append(dict(label=label, style=style, image=image.name, sha256=sha(image),
                         seconds=round(duration, 4), selected=len(ctx.selected_objects),
                         materials=len({o.active_material for o in clouds})))
        print('RECIPE RENDER', label, rows[-1]['seconds'], flush=True)

    check()
    if addon:
        assert bpy.ops.aurelia.cloud(action='LOOK_EMBER') == {'FINISHED'}
        direct = values(active)
        path = out/recipe
        assert bpy.ops.aurelia.recipe_export(filepath=str(path), kind='LOOK') == {'FINISHED'}
        payload = path.read_bytes()
        legacy_values = dict(direct)
        assert legacy_values.pop('look_detail', 0.) == 0.
        assert json.loads(payload) == dict(format='re-cloud.art', version=1, kind='LOOK', values=legacy_values)
        frame('direct', 'EMBER', direct)
        assert bpy.ops.aurelia.cloud(action='LOOK_LILAC') == {'FINISHED'}
        frame('lilac', 'LILAC', values(active))
        assert bpy.ops.aurelia.recipe_import(filepath=str(path), kind='LOOK') == {'FINISHED'}
        assert path.read_bytes() == payload
        frame('imported', 'EMBER', direct)
        # Save only inside the isolated copy. A new Blender process must be able
        # to render the imported shaders without any registered re-cloud code.
        sc.render.filepath = '//renders/Ember'
        # This short-lived copy is reopened directly by the next factory
        # process. It needs no file-browser thumbnail in the sandbox profile.
        ctx.preferences.filepaths.file_preview_type = 'NONE'
        assert bpy.ops.wm.save_as_mainfile(filepath=str(studio/saved), copy=True,
                                           relative_remap=False) == {'FINISHED'}
    else:
        frame('native', 'EMBER')
    check()
    log = dict(blender=bpy.app.version_string, renders=rows, shot=shot(sc, clouds), extra=extra,
               saved_sha256=sha(studio/saved), vdb_unchanged=True, addon_loaded=bool(addon))
    if addon:
        log.update(version=addon.bl_info['version'], recipe_sha256=sha(out/recipe))
    write(out/('roundtrip.json' if addon else 'native.json'), log)


def worker(mode, archive, studio, out):
    import bpy
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    if mode == 'native':
        render(studio, out)
        return
    assert mode == 'roundtrip'
    with tempfile.TemporaryDirectory(dir=studio.parent) as tmp:
        with zipfile.ZipFile(archive) as z:
            z.extractall(tmp)
        sys.path.insert(0, tmp)
        import aurelia_clouds as addon
        assert Path(addon.__file__).resolve().is_relative_to(Path(tmp).resolve())
        addon.register()
        try:
            with patch.object(addon.E, 'bake', side_effect=AssertionError('Unexpected VDB bake')):
                render(studio, out, addon)
        finally:
            addon.unregister()


def audit(out):
    sys.path.insert(0, str(repo/'tests/v16'))
    from measure import difference, image
    old = historical()
    first, second = (json.loads((out/name).read_bytes()) for name in ('roundtrip.json', 'native.json'))
    assert first['addon_loaded'] and not second['addon_loaded']
    assert first['vdb_unchanged'] and second['vdb_unchanged']
    assert first['shot'] == second['shot'] == old['shot']
    for key in ('blender', 'extra', 'saved_sha256'):
        assert first[key] == second[key]
    assert first['recipe_sha256'] == sha(out/recipe)
    rows = first['renders'] + second['renders']
    assert tuple(row['label'] for row in rows) == labels
    original = image(reference.parent, next(r for r in old['renders'] if r['label'] == 'after'))
    frames, images = {}, {}
    for row in rows:
        label = row['label']
        assert row['selected'] == old['objects'] and row['image'] == f'Ember_{label}.png'
        pixels = image(out, row)
        assert pixels.shape == (720, 1280, 3) and pixels.std() > 10
        frames[label] = pixels
        images[label] = dict(**row, rgb_sha256=hashlib.sha256(pixels.astype('uint8').tobytes()).hexdigest(),
                             vs_direct=difference(frames['direct'], pixels))
    assert images['lilac']['vs_direct']['mean_8bit'] > 1, 'Changing the palette had no visible effect'
    for key in ('imported', 'native'):
        assert images[key]['vs_direct']['pixels_changed'] == 0, (key, images[key]['vs_direct'])
    return dict(blender=first['blender'], images=images, shot=first['shot'], extra=first['extra'],
                recipe=recipe, recipe_sha256=first['recipe_sha256'], version=first['version'],
                saved_sha256=first['saved_sha256'], native_without_addon=True, vdb_unchanged=True,
                direct_vs_163=difference(original, frames['direct']))


def main():
    sys.path.insert(0, str(repo/'tests'))
    import package
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--blender')
    parser.add_argument('--audit', action='store_true', help='Recheck archived JSON and decoded images only')
    parser.add_argument('--source', type=Path, default=legacy/'work-eevee/Studio16')
    package.add_arguments(parser)
    args = parser.parse_args()
    out = args.directory.resolve()
    if args.audit:
        report = json.loads((out/'report.json').read_bytes())
        assert report['status'] == 'PASS' and report['result'] == audit(out)
        print('RECIPE AUDIT PASS', out, flush=True)
        return
    if not args.blender:
        parser.error('Provide --blender for a new render')
    blender = Path(shutil.which(args.blender) or args.blender).resolve(strict=True)
    target = package.candidate(args)
    source = args.source.resolve(strict=True)
    if out.is_relative_to(legacy) or out.is_relative_to(source):
        raise ValueError('Use a new output directory outside the historical assets')
    old = historical()
    inputs = snapshot(source, old)
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        studio = Path(tmp)/'Studio16'
        (studio/'CloudBakes').mkdir(parents=True)
        for name in inputs:
            shutil.copy2(source/name, studio/name)
        copies = snapshot(studio, old)
        for mode in ('roundtrip', 'native'):
            user = Path(tmp)/mode
            user.mkdir()
            env = dict(os.environ, TEMP=str(user), TMP=str(user), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
            for key in ('RESOURCES', 'SCRIPTS', 'CONFIG', 'EXTENSIONS', 'DATAFILES'):
                path = user/key
                path.mkdir()
                env['BLENDER_USER_'+key] = str(path)
            command = [str(blender), '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1',
                       '--python', str(script), '--', mode, str(target.archive), str(studio), str(out)]
            with (out/(mode+'.log')).open('xb') as log:
                subprocess.run(command, cwd=repo, stdout=log, stderr=subprocess.STDOUT, env=env,
                               check=True, timeout=600)
            assert snapshot(studio, old) == copies
    assert snapshot(source, old) == inputs and sha(target.archive) == target.sha256
    result = audit(out)
    package.require_version(result['version'], 'rendered add-on')
    write(out/'report.json', dict(status='PASS', archive=target.report(), inputs=inputs, result=result,
                                  source_unchanged=True, script_sha256=sha(script)))
    print('RECIPE RENDER PASS', out, result['direct_vs_163'], flush=True)


if __name__ == '__main__':
    if '--' in sys.argv and '--python' in sys.argv:
        mode, archive, studio, out = sys.argv[sys.argv.index('--')+1:]
        worker(mode, Path(archive), Path(studio), Path(out))
    else:
        main()
