"""Blender operator checks for non-destructive art presets, paste and multi-cloud sync."""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
import aurelia_clouds as addon

ctx = bpy.context
weather = addon.weather


def cloud(name, source=False):
    volume = bpy.data.volumes.new(name)
    ob = bpy.data.objects.new(name, volume)
    ctx.scene.collection.objects.link(ob)
    p = ob.ac_cloud
    p.is_cloud, p.stage, p.key, p.snapshot = True, 'BAKED', name, 'before'
    p.palette, p.weather_on = 'gold', True
    if source:
        p.seed, p.erosion, p.wind_speed = 847, .375, 2.5
        p.response = (.5, .5, .5, .75, 1., 1.5)
        p.curve0 = (.25, .625, .75, .625, .25)
        addon.atmosphere.preset(p, 'JADE')
        p.look_mix = .75
    weather.make_graph(p)
    curve = p.curve_tree.nodes['密度'].mapping
    curve.curves[0].points.new(.42, .875 if source else .25)
    curve.update()
    mat = addon.material.make(p)
    volume.materials.append(mat)
    if not source:
        tree = mat.node_tree
        artist = tree.nodes.new('ShaderNodeRGB')
        artist.name = 'Artist'
        tree.links.new(artist.outputs[0], tree.nodes['AC BakedEm'].inputs[0])
        tree.nodes['AC Color'].color_ramp.elements[0].color = (.75, .25, .5, 1)
    p.painted = addon.paint_signature(p)
    return ob


def select(first, *others):
    addon.select(ctx, first)
    for ob in others:
        ob.select_set(True)
    ctx.view_layer.update()
    assert ctx.object == first


def material_state(ob):
    mat = ob.active_material
    tree = mat.node_tree
    return (ob.data.session_uid, ob.material_slots[0].link, ob.visible_shadow, mat.session_uid,
            tuple((n.name, n.get(addon.atmosphere.MARKER)) for n in tree.nodes),
            tuple((n.name, [(s.position, tuple(s.color)) for s in n.color_ramp.elements])
                  for n in tree.nodes if n.type == 'VALTORGB'),
            sorted((e.from_socket.as_pointer(), e.to_socket.as_pointer()) for e in tree.links))


def state(ob):
    p = ob.ac_cloud
    values = weather.copy_settings(p)
    return (values, p.art, p.painted, p.snapshot, p.key, ob.data.filepath,
            p.curve_tree.session_uid if p.curve_tree else None,
            {k for k in values if k != 'graph' and p.is_property_set(k)}, material_state(ob))


def scene_state():
    inventory = tuple(sorted((item.session_uid, item.users) for item in ids)
                      for ids in (bpy.data.objects, bpy.data.volumes, bpy.data.node_groups, bpy.data.materials))
    return (inventory, {o.name:state(o) for o in ctx.scene.objects if o.type == 'VOLUME'},
            ctx.scene.ac_cloud.clipboard, ctx.object.name, sorted(o.name for o in ctx.selected_objects))


def act(code, reject=None, old=False):
    before = scene_state() if reject and not old else None
    try:
        result = bpy.ops.aurelia.cloud(action=code)
    except RuntimeError as exc:
        if not reject or reject not in str(exc):
            raise
    else:
        assert result == ({'CANCELLED'} if reject else {'FINISHED'}), (code, result)
    ctx.view_layer.update()
    if before is not None:
        assert scene_state() == before, f'{code} left partial edits after failure'


def check(old):
    sc = ctx.scene
    sc.ac_live = False
    src = cloud('Source', source=True)
    a, b = cloud('A'), cloud('B')
    ctx.view_layer.update()
    select(src, a, b)
    first, last = [o for o in ctx.selected_objects if o != src]
    peer = first.copy()
    peer.name = 'Unselected'
    sc.collection.objects.link(peer)
    last.material_slots[0].link = 'OBJECT'
    last.active_material = last.data.materials[0].copy()
    ctx.view_layer.update()
    select(src, first, last)  # A copied object may inherit the selected flag.
    act('FX_COPY')
    assert [o for o in ctx.selected_objects if o != src] == [first, last]
    targets = (first, last)
    before = [state(ob) for ob in targets]
    # A missing named node on the last target used to cancel only after all
    # earlier clouds and the last target's curves and settings were changed.
    color = last.active_material.node_tree.nodes['AC Color']
    color.name = 'Renamed by artist'
    act('FX_BATCH', '原有云体色带', old=old)
    changes = [ob.ac_cloud.seed == src.ac_cloud.seed for ob in targets]
    curves = [ob.ac_cloud.curve_tree.session_uid != saved[6] for ob, saved in zip(targets, before)]
    result = dict(seed_changed_on_error=changes, curves_replaced_on_error=curves)
    assert changes == curves == [old, old], result
    if old:
        assert material_state(first) != before[0][-1]
        return result

    select(last)
    act('FX_PASTE', '原有云体色带')
    act('ART_盛夏积云', '原有云体色带')
    color.name = 'AC Color'
    result.update(damaged_paste=True, damaged_preset=True)
    select(src, first, last)
    commit = weather._commit
    committed = []

    def fail_late(tx, ob, p, values, shader):
        commit(tx, ob, p, values, shader)
        committed.append(ob.name)
        assert ob.active_material == shader and p.seed == src.ac_cloud.seed
        if len(committed) == 2:
            raise RuntimeError('injected late failure')

    with patch.object(weather, '_commit', fail_late):
        act('FX_BATCH', 'injected late failure')
    assert committed == [first.name, last.name]
    assert first.material_slots[0].link == 'DATA' and last.material_slots[0].link == 'OBJECT'
    result['rolled_back_bindings'] = len(committed)

    locked = cloud('Locked')
    partial = cloud('Lock light and wind')
    sequence = cloud('Sequence')
    sequence.data.is_sequence = True
    for group in weather.group_fields():
        setattr(locked.ac_cloud, 'lock_'+group, True)
    partial.ac_cloud.lock_light = partial.ac_cloud.lock_wind = True
    ctx.view_layer.update()
    select(src, first, last, locked, partial, sequence)
    unchanged = (peer, locked, sequence, src)
    original = [state(ob) for ob in unchanged]
    partial_tree = partial.ac_cloud.curve_tree
    partial_mat = material_state(partial)
    volumes = {o.name:o.data.session_uid for o in sc.objects if o.type == 'VOLUME'}
    objects = set(bpy.data.objects.keys())
    act('FX_BATCH')
    assert [state(ob) for ob in unchanged] == original
    assert partial.ac_cloud.seed == src.ac_cloud.seed and partial.ac_cloud.erosion == src.ac_cloud.erosion
    assert partial.ac_cloud.curve_tree == partial_tree and material_state(partial) == partial_mat
    assert set(bpy.data.objects.keys()) == objects
    assert volumes == {o.name:o.data.session_uid for o in sc.objects if o.type == 'VOLUME'}
    assert first.data == peer.data and first.active_material != peer.active_material
    assert first.material_slots[0].link == last.material_slots[0].link == 'OBJECT'
    assert len({o.ac_cloud.curve_tree.session_uid for o in (*targets, src, peer)}) == 4
    for ob in targets:
        p = ob.ac_cloud
        assert weather.copy_settings(p) == weather.copy_settings(src.ac_cloud)
        assert p.painted == addon.paint_signature(p)
        assert p.key == ob.name and p.snapshot == 'before' and not ob.data.filepath
        nodes = ob.active_material.node_tree.nodes
        assert nodes['AC16 Blend'].inputs[2].links[0].from_node.name == 'Artist'
        assert tuple(nodes['AC Color'].color_ramp.elements[0].color) == (.75, .25, .5, 1)
    result.update(batch=True, locks=True, skipped_sequence=True, shared_volume=True,
                  independent_curves=True, artist_ramp=True, artist_link=True)

    select(first)
    act('LOOK_TOGGLE')
    assert first.active_material.node_tree.nodes['AC BakedEm'].inputs[0].links[0].from_node.name == 'Artist'
    act('FX_PASTE')
    assert weather.copy_settings(first.ac_cloud) == weather.copy_settings(src.ac_cloud)
    act('ART_盛夏积云')
    assert first.ac_cloud.art == '盛夏积云' and first.ac_cloud.light_mode == 'HYBRID'
    assert first.visible_shadow and first.ac_cloud.curve_tree is None
    assert first.ac_cloud.painted == addon.paint_signature(first.ac_cloud)
    assert [state(ob) for ob in unchanged] == original
    select(sc.objects['Cube'])
    act('FX_PASTE')
    assert weather.copy_settings(sc.ac_cloud) == weather.copy_settings(src.ac_cloud)
    assert sc.ac_cloud.curve_tree != src.ac_cloud.curve_tree
    result.update(paste=True, preset=True, scene_defaults=True, restored_artist_link=True)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
    assert args.report.is_absolute() and not args.report.exists()
    assert not args.baseline or addon.bl_info['version'] == (1, 9, 0)
    addon.register()
    try:
        with patch.object(addon.device, 'Driver', side_effect=AssertionError('unexpected CUDA')):
            checks = check(args.baseline)
    finally:
        addon.unregister()
    report = dict(status='REPRODUCED' if args.baseline else 'PASS', blender=bpy.app.version_string,
                  version=addon.bl_info['version'], checks=checks)
    with args.report.open('x', encoding='utf8') as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print('SYNC', report)
