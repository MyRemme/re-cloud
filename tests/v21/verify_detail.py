"""Factory Blender T27 checks. No render, VDB generation, preview process or CUDA."""
import argparse
from contextlib import ExitStack
import json
import math
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bpy

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
import aurelia_clouds as addon

ctx = bpy.context
sky = addon.atmosphere
# These are the original wire format and node markers, independent of the
# current exporter's field list. All fixture values are representable in RNA.
legacy = dict(look_on=True, look_style='JADE', look_mix=.75, look_fast=False,
              look_shadow=.375, look_contrast=1.125, look_peak=1.25,
              haze_amount=.75, haze_start=24., haze_span=160., haze_color=[1.25,.25,.5])
keys = {'Grade','Coordinates','Height','Shade','Tone','Eye','Mist','HazeDelta','Air','Delta','Blend'}
marker = 'ac_tone_v16'
artist_color = (.75, .125, .5, 1.)


def settings(p):
    return {k:list(p.haze_color) if k == 'haze_color' else getattr(p,k) for k in sky.FIELDS}


def cloud(name, mode='BAKED'):
    volume = bpy.data.volumes.new(name)
    ob = bpy.data.objects.new(name, volume)
    ctx.scene.collection.objects.link(ob)
    p = ob.ac_cloud
    p.is_cloud, p.stage, p.palette, p.light_mode = True, 'PREVIEW', 'gold', mode
    p.key = addon.engine.plan(p, None, True)[2]
    p.snapshot = addon.snapshot(ob)
    mat = addon.material.make(p)
    volume.materials.append(mat)
    tree = mat.node_tree
    tree.nodes['AC Color'].color_ramp.elements[0].color = artist_color
    # Same RGB, different sockets. Restoring by appearance is insufficient.
    for label in ('Same color', 'Artist'):
        node = tree.nodes.new('ShaderNodeRGB')
        node.name = label
        node.outputs[0].default_value = artist_color
    tree.links.new(node.outputs[0], tree.nodes['AC BakedEm'].inputs[0])
    p.painted = addon.paint_signature(p)
    return ob


def select(first, *others):
    addon.select(ctx, first)
    for ob in others:
        ob.select_set(True)
    ctx.view_layer.update()
    assert ctx.object == first


def ramp(node):
    return tuple((s.position, tuple(s.color)) for s in node.color_ramp.elements)


def graph(ob):
    mat = ob.active_material
    tree = mat.node_tree
    nodes = tree.nodes
    return (mat.get(marker), tuple(sorted((n.name, n.bl_idname, n.get(marker)) for n in nodes)),
            sorted((e.from_node.name, e.from_socket.identifier, e.to_node.name,
                    e.to_socket.identifier) for e in tree.links),
            sorted((n.name, ramp(n)) for n in nodes if n.type == 'VALTORGB'),
            sorted((n.name, tuple(i.default_value for i in n.inputs[1:5]))
                   for n in nodes if n.type == 'MAP_RANGE'),
            tuple(nodes['Artist'].outputs[0].default_value),
            nodes['AC ModeMix'].inputs[0].default_value,
            tuple(nodes['AC Principled'].inputs['Color'].default_value))


def binding(ob):
    p = ob.ac_cloud
    return (settings(p), p.painted, p.key, p.snapshot, ob.data.filepath, ob.data.session_uid,
            ob.material_slots[0].link, ob.active_material.session_uid, graph(ob),
            tuple(p.is_property_set(k) for k in sky.FIELDS))


def scene_state():
    return (settings(ctx.scene.ac_cloud),
            {o.name:binding(o) for o in ctx.scene.objects if o.type == 'VOLUME'},
            sorted((m.session_uid,m.users) for m in bpy.data.materials),
            sorted((v.session_uid,v.users) for v in bpy.data.volumes))


def invoke(op, *, reject=False, **kw):
    before = scene_state() if reject else None
    try:
        result = op(**kw)
    except RuntimeError as error:
        if not reject or not str(error):
            raise
    else:
        assert result == ({'CANCELLED'} if reject else {'FINISHED'}), (kw, result)
    ctx.view_layer.update()
    if reject:
        assert before == scene_state(), f'Rejected operation mutated scene: {kw}'


def look(code, reject=False):
    invoke(bpy.ops.aurelia.cloud, action='LOOK_'+code, reject=reject)


def save(path, kind='LOOK'):
    invoke(bpy.ops.aurelia.recipe_export, filepath=str(path), kind=kind)
    return json.loads(path.read_bytes())


def load(path, *, reject=False, kind='LOOK'):
    invoke(bpy.ops.aurelia.recipe_import, filepath=str(path), kind=kind, reject=reject)


def managed(ob, enabled=True):
    mat = ob.active_material
    tree = mat.node_tree
    nodes = tree.nodes
    labels = [n.get(marker) for n in nodes if marker in n]
    assert bool(mat.get(marker)) == enabled
    assert sorted(labels) == (sorted(keys) if enabled else [])
    assert ramp(nodes['AC Color'])[0][1] == artist_color
    socket = nodes['AC16 Blend'].inputs[2] if enabled else nodes['AC BakedEm'].inputs[0]
    assert socket.links[0].from_socket == nodes['Artist'].outputs[0]
    p = ob.ac_cloud
    assert p.painted == addon.paint_signature(p)
    assert p.key == addon.engine.plan(p,None,True)[2] and p.snapshot == addon.snapshot(ob)
    assert not ob.data.filepath
    return nodes


def sample(ob, detail):
    p = ob.ac_cloud
    p.look_detail = detail
    look('UPDATE')
    nodes = managed(ob)
    grade = ramp(nodes['AC16 Grade'])
    assert len(grade) == 7 and all(a[0] < b[0] for a,b in zip(grade, grade[1:]))
    assert all(math.isfinite(v) for _, color in grade for v in color)
    mist = nodes['AC16 Mist']
    assert mist.interpolation_type == 'SMOOTHSTEP' and mist.clamp
    start, end, low, high = [s.default_value for s in mist.inputs[1:5]]
    assert low == 0 and high == p.haze_amount and end == p.haze_start+p.haze_span
    assert tuple(nodes['AC16 HazeDelta'].inputs[0].default_value) == tuple(p.haze_color)
    t = (p.haze_start+.5*p.haze_span-start)/(end-start)
    assert 0 < t < 1
    return grade, dict(strength=detail, mid_haze=high*t*t*(3-2*t), lit_rgb_sum=sum(grade[4][1][:3]))


def check_material():
    ob = cloud('Artist volume', 'HYBRID')
    select(ob)
    p = ob.ac_cloud
    prop = p.bl_rna.properties['look_detail']
    assert (prop.hard_min, prop.hard_max, prop.default, p.look_detail) == (0,1,0,0)
    assert not p.is_property_set('look_detail')
    p.look_detail = -1
    assert p.look_detail == 0
    p.look_detail = 2
    assert p.look_detail == 1
    p.property_unset('look_detail')
    original = graph(ob)
    mat = ob.active_material
    count = len(mat.node_tree.nodes)
    styles = {}
    for style in ('EMBER','AZURE','LILAC','JADE'):
        look(style)
        assert p.look_detail == 0 and p.look_on and not p.look_fast
        old = (style, p.look_mix, p.look_contrast, p.look_peak, p.look_shadow, p.haze_amount,
               p.haze_start, p.haze_span, tuple(p.haze_color))
        assert sky.signature(p) == old
        assert p.painted == addon.base_paint_signature(p)+'|'+repr(old)
        assert len(mat.node_tree.nodes) == count+len(keys)
        zero = graph(ob)
        token = p.painted
        samples = [sample(ob, strength) for strength in (0,.5,1)]
        assert ob.active_material == mat and p.painted != token
        assert len(mat.node_tree.nodes) == count+len(keys)
        assert all(row[0][0] == samples[0][0][0] and row[0][-1] == samples[0][0][-1] for row in samples)
        a,b,c = [info for _,info in samples]
        assert a['mid_haze'] > b['mid_haze'] > c['mid_haze']
        assert a['lit_rgb_sum'] < b['lit_rgb_sum'] < c['lit_rgb_sum']
        assert samples[0][0][4][0]-samples[0][0][2][0] > samples[2][0][4][0]-samples[2][0][2][0]
        styles[style] = [a,b,c]
        look('QUALITY')
        assert p.look_fast and p.look_detail == 1 and sky.signature(p) == old[:4]
        nodes = managed(ob)
        assert nodes['AC BakedEm'].inputs[0].links[0].from_node == nodes['AC16 Grade']
        assert ramp(nodes['AC16 Grade']) == samples[0][0]
        fast = graph(ob)
        p.look_detail = 0
        look('UPDATE')
        assert graph(ob) == fast and sky.signature(p) == old[:4]
        look('QUALITY')
        assert not p.look_fast and graph(ob) == zero and p.painted == token
        p.haze_amount = 0
        look('UPDATE')
        assert sky.signature(p) == old[:5]
        p.look_detail = 1
        look('UPDATE')
        assert sky.signature(p) != old[:5] and ramp(managed(ob)['AC16 Grade']) == samples[-1][0]
        look('TOGGLE')
        assert not p.look_on and not sky.signature(p) and graph(ob) == original
        managed(ob, False)
        p.look_detail = 0
    return styles


def check_recipes(folder):
    source = cloud('Recipe')
    p = source.ac_cloud
    select(source)
    v1 = dict(format='re-cloud.art', kind='LOOK', version=1, values=legacy)
    first, second = folder/'旧配方.json', folder/'层次.json'
    first.write_text(json.dumps(v1),encoding='utf8')
    load(first)
    assert settings(p) == dict(legacy, look_detail=0)
    assert save(folder/'原样.json') == v1
    managed(source)
    zero = graph(source)
    p.look_detail = .625
    look('UPDATE')
    enhanced = graph(source)
    assert enhanced != zero
    v2 = save(second)
    assert v2 == dict(v1,version=2,values=dict(legacy,look_detail=.625))
    load(first)
    assert p.look_detail == 0 and graph(source) == zero
    assert save(folder/'恢复.json') == v1
    load(second)
    assert settings(p) == v2['values'] and graph(source) == enhanced
    assert save(folder/'往返.json') == v2
    layer = save(folder/'图层.json', 'LAYER')
    assert layer['version'] == 1 and 'look_detail' not in layer['values']
    candidate = folder/'输入.json'

    def feed(data, reject=True):
        candidate.write_text(json.dumps(data), encoding='utf8')
        load(candidate, kind=data['kind'], reject=reject)

    for n in (0,1):
        feed(dict(v2,values=dict(legacy,look_detail=n)), reject=False)
        assert p.look_detail == n
        assert save(folder/f'端点{n}.json')['version'] == (2 if n else 1)
    invalid = (-.1, 1.1, -1e-50, 1.000000001, float('nan'), float('inf'), True, '0.25', [.5], None)
    for value in invalid:
        feed(dict(v2,values=dict(legacy,look_detail=value)))
    for bad in (dict(v2,version=1), dict(v1,version=2), dict(v2,version=3),
                dict(v2,values=dict(v2['values'],gain=2)), dict(layer,version=2)):
        feed(bad)
    load(second)
    assert addon.weather.copy_settings(p)['look_detail'] == p.look_detail
    select(ctx.scene.objects['Cube'])
    load(second)
    assert settings(ctx.scene.ac_cloud) == v2['values']
    load(first)
    assert settings(ctx.scene.ac_cloud) == dict(legacy,look_detail=0)
    return source, second, dict(v1_fields=len(legacy), v2_fields=len(v2['values']),
                                rejected=len(invalid)+5, endpoints=[0,1], layer_version=layer['version'],
                                defaults_reset=True, material_reset=True)


def check_selection(source, recipe):
    sc = ctx.scene
    physical = cloud('Physical', 'PHYSICAL')
    q = physical.ac_cloud
    sky.preset(q,'AZURE')
    q.look_detail = 1
    physical_base = binding(physical)
    assert not sky.signature(q)
    sky.paint(physical.active_material, q)
    assert binding(physical) == physical_base
    assert managed(physical,False)['AC ModeMix'].inputs[0].default_value == 1
    select(physical)
    look('UPDATE', reject=True)
    load(recipe,reject=True)
    target = cloud('Shared')

    def copy(name):
        ob = target.copy()
        ob.name = name
        sc.collection.objects.link(ob)
        return ob

    peer, locked, other = copy('Selected'), copy('Locked'), copy('Unselected')
    locked.ac_cloud.lock_light = True
    ctx.view_layer.update()
    select(locked)
    load(recipe, reject=True)
    sc.ac_look_selection = True
    select(target, peer, locked, physical)
    unchanged = (source, locked, other, physical)
    original = [binding(o) for o in unchanged]
    assert peer.data == target.data == locked.data == other.data
    load(recipe)
    assert target.active_material == peer.active_material != other.active_material
    assert peer.data == target.data == other.data
    for ob in (target, peer):
        assert settings(ob.ac_cloud) == settings(source.ac_cloud)
        managed(ob)
    assert original == [binding(o) for o in unchanged]
    look('TOGGLE')
    for ob in (target, peer):
        managed(ob,False)
    assert original == [binding(o) for o in unchanged]
    select(source, target, peer, locked, physical)
    look('SYNC')
    for ob in (target,peer):
        assert settings(ob.ac_cloud) == settings(source.ac_cloud)
        managed(ob)
    assert original == [binding(o) for o in unchanged]
    # Exercise a real strength change on one user of a shared Volume.
    select(other)
    look('EMBER')
    other.ac_cloud.look_detail = .5
    look('UPDATE')
    managed(other)
    assert binding(locked) == original[1] and binding(physical) == original[3]
    return dict(shared_import=True, sync=True, isolated_update=True, locked=True, physical_bypass=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--report',type=Path,required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
    assert args.report.is_absolute() and not args.report.exists()
    assert set(sky.FIELDS) == set(legacy) | {'look_detail'} and set(sky.KEYS) == keys
    addon.register()
    try:
        ctx.scene.ac_live = False
        with ExitStack() as stack:
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='re-cloud-detail-')))
            guards = [stack.enter_context(patch.object(obj,attr,side_effect=AssertionError(attr)))
                      for obj,attr in ((addon.device,'Driver'), (addon.engine,'bake'), (addon.live.preview,'start'))]
            styles = check_material()
            source, recipe, recipes = check_recipes(folder)
            sharing = check_selection(source, recipe)
            for guard in guards:
                guard.assert_not_called()
    finally:
        addon.unregister()
    report = dict(status='PASS', blender=bpy.app.version_string, version=addon.bl_info['version'],
                  checks=dict(styles=styles, managed_nodes=len(keys), recipes=recipes, selection=sharing,
                              original_link=True, fast_bypass=True, gpu=False))
    with args.report.open('x',encoding='utf8') as stream:
        json.dump(report,stream,indent=2,ensure_ascii=False)
    print('DETAIL',report)


if __name__ == '__main__':
    main()
