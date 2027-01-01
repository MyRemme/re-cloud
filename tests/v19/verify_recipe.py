"""Factory Blender operator checks. Build a genuine 1.8.1 project without CUDA or rendering."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

import bpy


if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Run in factory background Blender with no input file')
sys.dont_write_bytecode = True
here = Path(__file__).resolve().parent
root = here.parents[1]
ctx = bpy.context
previous = '22f5d4760e1e7b8224cd2e17796b6f2d04a3961a63f3c2ac6d3cda1703120fa1'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def load_addon(directory):
    sys.path.insert(0, str(directory))
    import aurelia_clouds as a
    assert Path(a.__file__).resolve().is_relative_to(directory)
    a.register()
    return a


def make_legacy(directory):
    import openvdb
    old = load_addon(directory/'legacy')
    try:
        assert old.bl_info['version'] == (1, 8, 1)
        sc = ctx.scene
        sc.ac_live = False
        p = sc.ac_cloud
        p.sea_layer, p.sea_height, p.sea_count = 7, 18.25, 31
        p.sea_distribution, p.sea_path, p.sea_avoid_obj = '地表', sc.objects['Cube'], sc.objects['Camera']
        p.sea_shape_near, p.sea_motion, p.sea_wind = 'Peak_0', True, .75
        p.sea_seed, p.sea_lock, p.sea_replace = 167, True, True
        path = directory/'缓存.vdb'
        grids = []
        for name in ('density', 'sunlight'):
            grid = openvdb.FloatGrid()
            grid.name = name
            grid.getAccessor().setValueOn((0, 0, 0), .5)
            grids.append(grid)
        openvdb.write(str(path), grids=grids)
        for name in ('Source', 'Target'):
            volume = bpy.data.volumes.new(name)
            volume.filepath = str(path)
            ob = bpy.data.objects.new(name, volume)
            sc.collection.objects.link(ob)
            p = ob.ac_cloud
            p.is_cloud, p.stage, p.key = True, 'BAKED', 'a'*20
            if name == 'Source':
                old.atmosphere.preset(p, 'JADE')
                p.look_mix, p.look_peak, p.haze_color = .56, 1.375, (1.25, .25, .5)
            else:
                p.gain, p.palette = 1.2, 'rose'
            volume.materials.append(old.material.make(p))
            p.snapshot, p.painted = old.snapshot(ob), old.paint_signature(p)
        tree = ob.active_material.node_tree
        artist = tree.nodes.new('ShaderNodeRGB')
        artist.name = 'Artist'
        tree.links.new(artist.outputs[0], tree.nodes['AC BakedEm'].inputs[0])
        for name in ('Peer', 'Selected', 'Locked', 'Physical', 'ObjectSlot'):
            sibling = ob.copy()
            sibling.name = name
            sc.collection.objects.link(sibling)
        sc.objects['Locked'].ac_cloud.lock_light = True
        sc.objects['Physical'].ac_cloud.light_mode = 'PHYSICAL'
        sibling.material_slots[0].link = 'OBJECT'
        sibling.active_material = ob.active_material.copy()
        old.select(ctx, sc.objects['Source'])
        ctx.view_layer.update()
        assert bpy.ops.wm.save_as_mainfile(filepath=str(directory/'旧工程.blend')) == {'FINISHED'}
    finally:
        old.unregister()


def fixture(directory, archive):
    assert sha(archive) == previous
    with zipfile.ZipFile(archive) as z:
        z.extractall(directory/'legacy')
    env = dict(os.environ, TEMP=str(directory), TMP=str(directory), PYTHONDONTWRITEBYTECODE='1')
    for key in ('RESOURCES', 'SCRIPTS', 'CONFIG', 'DATAFILES', 'EXTENSIONS'):
        folder = directory/key.lower()
        folder.mkdir()
        env['BLENDER_USER_'+key] = str(folder)
    subprocess.run([bpy.app.binary_path, '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code',
                    '1', '--python', str(Path(__file__).resolve()), '--', '--fixture', str(directory)],
                   env=env, check=True, timeout=90)


def select(*names):
    scene = ctx.scene
    addon.select(ctx, scene.objects[names[0]])
    for name in names[1:]:
        scene.objects[name].select_set(True)
    ctx.view_layer.update()
    return ctx.object


def values(p, kind):
    return {k:list(p.haze_color) if k == 'haze_color' else getattr(p, k) for k in recipe.FIELDS[kind]}


def material_state(ob):
    mat = ob.active_material
    tree = mat.node_tree
    p = ob.ac_cloud
    return (ob.data.session_uid, ob.data.filepath, ob.material_slots[0].link, mat.session_uid,
            values(p, 'LOOK'), p.painted, p.palette, p.gain, p.key, p.snapshot, p.light_mode,
            tuple(p.is_property_set(k) for k in recipe.FIELDS['LOOK']),
            tuple((n.name, n.get(addon.atmosphere.MARKER)) for n in tree.nodes),
            sorted((edge.from_socket.as_pointer(), edge.to_socket.as_pointer()) for edge in tree.links),
            tuple((n.name, [(s.position, list(s.color)) for s in n.color_ramp.elements])
                  for n in tree.nodes if n.type == 'VALTORGB'))


def state():
    p = ctx.scene.ac_cloud
    return (values(p, 'LAYER'), values(p, 'LOOK'), p.sea_replace, p.sea_path, p.sea_avoid_obj,
            {ob.name:material_state(ob) for ob in ctx.scene.objects if ob.type == 'VOLUME'},
            len(bpy.data.volumes), len(bpy.data.materials), len(bpy.data.collections),
            sorted(o.name for o in ctx.selected_objects), ctx.object.name)


def invoke(path, kind, export=False, reject=False):
    before = state() if reject else None
    function = bpy.ops.aurelia.recipe_export if export else bpy.ops.aurelia.recipe_import
    try:
        result = function(filepath=str(path), kind=kind)
    except RuntimeError as exc:
        if not reject or not str(exc):
            raise
    else:
        assert result == ({'CANCELLED'} if reject else {'FINISHED'}), (path, kind, result)
    if reject:
        assert state() == before, 'Rejected operation changed settings, links or data-blocks'


def check(directory):
    source = directory/'旧工程.blend'
    files = (source, directory/'缓存.vdb')
    stamps = {p:(sha(p), p.stat().st_mtime_ns) for p in files}
    assert bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False) == {'FINISHED'}
    sc = ctx.scene
    assert not sc.ac_live and 'UNDO' in recipe.AC_OT_recipe_import.bl_options
    active = select('Source')
    active.data.grids.load()
    assert {g.name for g in active.data.grids} == {'density', 'sunlight'}
    look, layer = directory/'光色.json', directory/'图层.json'
    invoke(look, 'LOOK', export=True)
    invoke(layer, 'LAYER', export=True)
    expected, settings = read(look)['values'], read(layer)['values']
    assert expected == values(active.ac_cloud, 'LOOK') and expected['haze_color'][0] == 1.25
    assert settings == values(sc.ac_cloud, 'LAYER') and settings['sea_layer'] == 7
    assert not {'sea_replace', 'sea_path', 'sea_avoid_obj'}.intersection(settings)
    # A complete node tree without its material flag cannot be silently
    # treated as an inactive effect. Check both on and off imports.
    disabled = directory/'关闭光色.json'
    select('Target')
    invoke(disabled, 'LOOK', export=True)
    select('Source')
    flag = addon.atmosphere.MARKER
    del active.active_material[flag]
    for path in (look, disabled):
        invoke(path, 'LOOK', reject=True)
        assert flag not in active.active_material
    active.active_material[flag] = True
    saved = sha(look)
    invoke(look, 'LAYER', export=True, reject=True)
    assert sha(look) == saved
    invoke(layer, 'LOOK', reject=True)
    invoke(look, 'LAYER', reject=True)
    candidate = directory/'损坏.json'
    for template, field, value in ((look, 'look_on', 1), (look, 'look_mix', float('nan')),
                                   (look, 'haze_color', [1, 1]), (look, 'look_style', 'UNKNOWN'),
                                   (look, 'gain', 0), (layer, 'sea_layer', 99), (layer, 'sea_count', True),
                                   (layer, 'sea_replace', True), (layer, 'sea_path', 'Cube'),
                                   (layer, 'sea_scale_min', 4), (layer, 'sea_lod_mid', 10)):
        data = read(template)
        data['values'][field] = value
        candidate.write_text(json.dumps(data), encoding='utf8')
        invoke(candidate, data['kind'], reject=True)
    for raw in (b'{', b'{' + b' '*65536, b'{"version":1,"version":1}',
                look.read_bytes().replace(b'"version": 1', b'"version": 99')):
        candidate.write_bytes(raw)
        invoke(candidate, 'LOOK', reject=True)

    p = sc.ac_cloud
    p.sea_path, p.sea_avoid_obj, p.sea_replace = None, sc.objects['Cube'], False
    p.sea_count, p.sea_layer, p.sea_motion = 4, 1, False
    for lock in ('lock_shape', 'lock_wind'):
        setattr(p, lock, True)
        invoke(layer, 'LAYER', reject=True)
        setattr(p, lock, False)
    unaffected = state()[1:]
    invoke(layer, 'LAYER')
    assert values(p, 'LAYER') == settings and state()[1:] == unaffected
    invoke(directory/'图层往返.json', 'LAYER', export=True)
    assert read(directory/'图层往返.json') == read(layer)
    select('Cube')
    p.lock_light = True
    invoke(look, 'LOOK', reject=True)
    p.lock_light = False
    invoke(look, 'LOOK')
    assert values(p, 'LOOK') == expected and values(p, 'LAYER') == settings

    for name in ('Locked', 'Physical'):
        select(name)
        invoke(look, 'LOOK', reject=True)
    target = select('Target', 'Selected', 'Locked', 'Physical', 'ObjectSlot')
    sc.ac_look_selection = True
    nodes = sc.objects['ObjectSlot'].active_material.node_tree.nodes
    duplicates = [nodes.new('ShaderNodeRGB') for _ in range(2)]
    for node in duplicates:
        node[addon.atmosphere.MARKER] = 'Air'
    invoke(look, 'LOOK', reject=True)
    for node in duplicates:
        nodes.remove(node)

    # Simulate errors after preparing one shader and after committing slot
    # changes. Both failures must restore all original links and RNA defaults.
    paint = addon.atmosphere.paint
    calls = 0
    def fail_second(mat, proxy):
        nonlocal calls
        paint(mat, proxy)
        calls += 1
        if calls == 2:
            raise ValueError('injected shader failure')
    with patch.object(addon.atmosphere, 'paint', fail_second):
        invoke(look, 'LOOK', reject=True)
    assert calls == 2
    write = recipe._write
    committed = False
    def fail_commit(tx, group, fields):
        nonlocal committed
        write(tx, group, fields)
        if group.id_data == target:
            committed = True
            raise ValueError('injected commit failure')
    with patch.object(recipe, '_write', fail_commit):
        invoke(look, 'LOOK', reject=True)
    assert committed

    prior = {o.name:material_state(o) for o in sc.objects if o.type == 'VOLUME'}
    invoke(look, 'LOOK')
    for name in ('Source', 'Locked', 'Physical', 'Peer'):
        assert material_state(sc.objects[name]) == prior[name]
    for name in ('Target', 'Selected', 'ObjectSlot'):
        ob = sc.objects[name]
        assert ob.data == sc.objects['Peer'].data and ob.active_material != sc.objects['Peer'].active_material
        assert ob.material_slots[0].link == 'OBJECT' and values(ob.ac_cloud, 'LOOK') == expected
        assert ob.ac_cloud.painted == addon.paint_signature(ob.ac_cloud)
        assert material_state(ob)[6:11] == prior[name][6:11]
        assert ob.active_material.node_tree.nodes['AC16 Blend'].inputs[2].links[0].from_node.name == 'Artist'
    assert target.active_material == sc.objects['Selected'].active_material
    assert target.active_material != sc.objects['ObjectSlot'].active_material
    applied = state()
    invoke(look, 'LOOK')
    assert state() == applied, 'Reapplying an unchanged look should not allocate materials'
    invoke(directory/'光色往返.json', 'LOOK', export=True)
    assert read(directory/'光色往返.json') == read(look)
    sc.ac_look_selection = False
    # Replacing the grid must not leave an old OBJECT override hiding the
    # refreshed shader on the new volume, or repaint shared siblings.
    others = {o.name:material_state(o) for o in sc.objects if o.type == 'VOLUME' and o != target}
    old_ramps = material_state(target)[-1]
    target.ac_cloud.gain = 2.5
    addon.assign_volume(ctx, target, True, files[1], (32, 32, 32), 'b'*20)
    assert target.active_material == target.data.materials[0], (target.active_material, target.data.materials[0])
    assert target.ac_cloud.painted == addon.paint_signature(target.ac_cloud)
    assert target.material_slots[0].link == 'DATA' and material_state(target)[-1] != old_ramps
    assert all(material_state(sc.objects[k]) == value for k, value in others.items())
    assert bpy.ops.aurelia.cloud(action='LOOK_TOGGLE') == {'FINISHED'}
    tree = target.active_material.node_tree
    assert tree.nodes['AC BakedEm'].inputs[0].links[0].from_node.name == 'Artist'
    assert sc.objects['Selected'].ac_cloud.look_on and target.active_material != sc.objects['Selected'].active_material
    assert bpy.ops.wm.save_as_mainfile(filepath=str(directory/'新副本.blend')) == {'FINISHED'}
    assert bpy.ops.wm.open_mainfile(filepath=str(directory/'新副本.blend'), load_ui=False, use_scripts=False) == {'FINISHED'}
    assert values(ctx.scene.ac_cloud, 'LAYER') == settings
    assert values(ctx.scene.objects['Selected'].ac_cloud, 'LOOK') == expected
    assert not ctx.scene.objects['Target'].ac_cloud.look_on
    assert {p:(sha(p), p.stat().st_mtime_ns) for p in files} == stamps
    return dict(status='PASS', blender=bpy.app.version_string, legacy_sha256=previous,
                version=list(addon.bl_info['version']), look_fields=len(expected), layer_fields=len(settings),
                legacy_unchanged=True, locks=True, shared_isolation=True, grid_refresh=True, marker_check=True, rollback=True, round_trip=True,
                undo='UNDO operator flag checked. Real undo/redo requires the GUI trial.')


def main():
    global addon, recipe
    parser = argparse.ArgumentParser()
    parser.add_argument('--legacy', type=Path, default=root/'re-cloud-1.8.1.zip')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--report', type=Path, default=here/'recipe_report.json')
    parser.add_argument('--fixture', type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if args.fixture:
        return make_legacy(args.fixture)
    with tempfile.TemporaryDirectory(prefix='re-cloud-art-') as tmp:
        directory = Path(tmp).resolve()
        fixture(directory, args.legacy)
        install = root
        if args.archive:
            sys.path.insert(0, str(here.parent))
            import package
            target = package.verify(args.archive)
            install = directory/'candidate'
            with zipfile.ZipFile(target.archive) as z:
                z.extractall(install)
        addon = load_addon(install)
        recipe = addon.art_recipe
        try:
            result = check(directory)
            if args.archive:
                result['archive_sha256'] = target.sha256
        finally:
            addon.unregister()
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    print('RECIPE PASS', result, flush=True)


if __name__ == '__main__':
    main()
