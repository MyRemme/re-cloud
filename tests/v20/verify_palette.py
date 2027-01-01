"""Check AUTO palette changes on real Blender shaders, without a VDB bake or CUDA."""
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


def cloud(name, profile, *, palette='AUTO', look=True, model=False, edited=False):
    vol = bpy.data.volumes.new(name)
    ob = bpy.data.objects.new(name, vol)
    ctx.scene.collection.objects.link(ob)
    p = ob.ac_cloud
    p.is_cloud, p.stage, p.key, p.snapshot = True, 'BAKED', name, 'original'
    p.profile, p.palette, p.light_mode = profile, palette, 'HYBRID'
    if model:
        p.outline = ctx.scene.objects['Cube'].data
    p.edited = edited
    if look:
        addon.atmosphere.preset(p, 'EMBER')
        p.look_mix = .75
    vol.materials.append(addon.material.make(p))
    p.painted = addon.paint_signature(p)
    return ob


def select(active, *others):
    ctx.view_layer.update()
    addon.select(ctx, active)
    for item in others:
        item.select_set(True)
    ctx.view_layer.update()
    assert ctx.object == active and set(ctx.selected_objects) == {active, *others}


def act(code):
    assert bpy.ops.aurelia.cloud(action=code) == {'FINISHED'}
    ctx.view_layer.update()


def colors(ob):
    # AUTO is deliberately not part of the oracle. Use an explicit palette
    # reference and inspect both paths of the actual hybrid shader.
    nodes = ob.active_material.node_tree.nodes
    stops = tuple((e.position, tuple(e.color)) for e in nodes['AC Color'].color_ramp.elements)
    assert len(stops) == 7
    return stops, tuple(nodes['AC Principled'].inputs['Color'].default_value)


def binding(ob):
    return (ob.data.session_uid, ob.active_material.session_uid, ob.material_slots[0].link,
            ob.visible_shadow, colors(ob))


def shape(ob):
    p = ob.ac_cloud
    return p.profile, p.width, p.depth, p.height


def check(unlock):
    ctx.scene.ac_live = False
    gold = colors(cloud('Gold reference', 'Peak_0', palette='gold'))
    high = colors(cloud('High reference', 'Peak_0', palette='high'))
    assert gold[0] != high[0] and gold[1] != high[1]
    src = cloud('Source', 'Summit_1')
    p = src.ac_cloud
    p.width, p.depth, p.height, p.seed = 31., 1.25, 1.5, 941
    cross = cloud('Gold to high', 'Peak_0')
    same = cloud('High to high', 'Crown_0')
    locked = cloud('Locked light', 'Peak_0')
    fixed = cloud('Locked shape', 'Peak_0')
    model = cloud('Captured outline', 'Peak_0', model=True)
    edited = cloud('Edited shape', 'Peak_0', edited=True)
    locked.ac_cloud.lock_light = True
    fixed.ac_cloud.lock_shape = True
    assert colors(src) == colors(same) == high and colors(cross) == colors(locked) == gold
    assert src.ac_cloud.painted == cross.ac_cloud.painted  # Both say AUTO, same gain and look.
    # Simulate an artist customizing an existing high-altitude ramp. A
    # profile change within that palette must leave the material untouched.
    same.active_material.node_tree.nodes['AC Color'].color_ramp.elements[0].color = (.75, .25, .5, 1.)
    assert colors(same) != high
    peer = cross.copy()
    peer.name = 'Unselected instance'
    ctx.scene.collection.objects.link(peer)
    targets = (cross, same, locked, fixed, model, edited)
    select(src, *targets)
    untouched = (src, peer, same, locked, fixed, model, edited)
    before = [binding(ob) for ob in untouched]
    shapes = [shape(ob) for ob in (fixed, model, edited)]
    clouds = (src, peer, *targets)
    original = [(ob.data.session_uid, ob.data.filepath, ob.ac_cloud.key, ob.ac_cloud.snapshot) for ob in clouds]
    assert cross.data == peer.data and binding(cross) == binding(peer)
    act('FX_BATCH')
    assert [(ob.data.session_uid, ob.data.filepath, ob.ac_cloud.key, ob.ac_cloud.snapshot)
            for ob in clouds] == original
    assert all(ob.ac_cloud.palette == 'AUTO' for ob in clouds)
    assert shape(cross) == shape(same) == shape(locked) == shape(src)
    assert colors(cross) == high and cross.active_material != src.active_material
    assert cross.data == peer.data and cross.active_material != peer.active_material
    assert cross.material_slots[0].link == 'OBJECT' and peer.material_slots[0].link == 'DATA'
    assert peer.ac_cloud.profile == 'Peak_0' and colors(peer) == gold
    assert [binding(ob) for ob in untouched] == before
    assert [shape(ob) for ob in (fixed, model, edited)] == shapes
    assert fixed.ac_cloud.seed != p.seed and model.ac_cloud.seed == edited.ac_cloud.seed == p.seed
    assert locked.ac_cloud.lock_light and colors(locked) == gold
    assert cross.ac_cloud.painted == addon.paint_signature(cross.ac_cloud)
    result = dict(cross_palette='Peak_0 gold -> Summit_1 high', same_palette='Crown_0 high -> Summit_1 high',
                  artist_ramp_preserved=True, hybrid_albedo=True, isolated_instance=True,
                  light_lock=True, shape_lock=True, model_dimensions=True, edited_dimensions=True,
                  volume_bindings_preserved=True)

    if unlock:
        # The shape has already moved to Summit_1. The first unlocked sync
        # should now bring its retained gold shader into line with the source.
        locked.ac_cloud.lock_light = False
        select(src, locked)
        act('FX_BATCH')
        assert shape(locked) == shape(src) and locked.ac_cloud.palette == 'AUTO'
        expected = gold if unlock == 'probe' else high
        assert colors(locked) == expected, 'Unexpected palette after unlocking and syncing again'
        result['stale_after_unlock'] = colors(locked) == gold

    # Also exercise clipboard paste without an atmospheric look and the
    # special leeward mapping used by Aurora, Shoal and Gulf profiles.
    leeward = colors(cloud('Leeward reference', 'Peak_0', palette='leeward', look=False))
    wind = cloud('Aurora', 'Aurora_0', look=False)
    dst = cloud('Clipboard target', 'Peak_0', look=False)
    assert colors(wind) == leeward and colors(dst) == gold != leeward
    select(wind)
    act('FX_COPY')
    select(dst)
    act('FX_PASTE')
    assert dst.ac_cloud.palette == 'AUTO' and dst.ac_cloud.profile == 'Aurora_0'
    assert colors(dst) == leeward and dst.ac_cloud.painted == addon.paint_signature(dst.ac_cloud)
    result['paste_no_look'] = 'Peak_0 gold -> Aurora_0 leeward'
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--probe-unlock', dest='unlock', action='store_const', const='probe')
    mode.add_argument('--check-unlock', dest='unlock', action='store_const', const='check')
    parser.set_defaults(unlock='check')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
    assert args.report.is_absolute() and not args.report.exists()
    addon.register()
    try:
        with patch.object(addon.device, 'Driver', side_effect=AssertionError('unexpected CUDA')), \
                patch.object(addon.E, 'bake', side_effect=AssertionError('unexpected VDB bake')):
            checks = check(args.unlock)
    finally:
        addon.unregister()
    report = dict(status='REPRODUCED' if args.unlock == 'probe' else 'PASS', blender=bpy.app.version_string,
                  version=addon.bl_info['version'], checks=checks, unlock=args.unlock)
    with args.report.open('x', encoding='utf8') as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print('PALETTE', report, flush=True)
