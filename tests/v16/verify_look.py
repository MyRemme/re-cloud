"""Blender RNA, VDB, material, instance, sequence and panel regression tests."""
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

import bpy

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0,str(root))
import aurelia_clouds as a

ctx = bpy.context
passed = []


def ok(key):
    passed.append(key)
    print('PASS',key,flush=True)


def act(code):
    return a.run(ctx,code)


def invalid(code):
    try:
        act(code)
    except ValueError as exc:
        return str(exc)
    raise AssertionError(code+' was accepted')


def controls(ob):
    a.select(ctx,ob)
    return ob.ac_cloud


def ids(obs):
    return len({o.data for o in obs}),len({o.active_material for o in obs})


def select(obs):
    a.select(ctx,obs[0])
    for ob in obs[1:]:
        ob.select_set(True)
    ctx.view_layer.update()


def state(td):
    return {p.relative_to(td).as_posix():(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest())
            for p in td.rglob('*.vdb')}


def finish():
    job = a.sequence.job
    deadline = time.monotonic()+50
    while job.active:
        assert time.monotonic()<deadline,job.status
        job.poll(ctx)
        time.sleep(.003)
    assert not job.worker.proc,job.status


def check_panel(*actions):
    # Use the headless layout double from the 1.5 UI regression test.
    test = here.parent/'v15'/'verify_ui.py'
    definitions = test.read_text(encoding='utf8')
    layout = definitions[definitions.index('class Layout:'):definitions.index('def wait():')]
    ns = dict(a=a,ctx=ctx,SimpleNamespace=SimpleNamespace)
    exec(compile(layout,str(test),'exec'),ns)
    return ns['draw'](*actions)


def material_state(ob):
    mat = ob.active_material
    tree = mat.node_tree
    marker = a.atmosphere.MARKER
    p = ob.ac_cloud
    return (ob.data, mat, mat.get(marker), p.painted, p.look_on, p.look_style, ob.visible_shadow,
            tuple((n.name,n.get(marker)) for n in tree.nodes),
            sorted((l.from_socket.as_pointer(),l.to_socket.as_pointer()) for l in tree.links),
            tuple(tuple(el.color) for el in tree.nodes['AC Color'].color_ramp.elements),
            tree.nodes['AC ModeMix'].inputs[0].default_value)


def duplicate_markers(td,ob,artist):
    p = ob.ac_cloud
    nodes = ob.active_material.node_tree.nodes
    before = state(td)
    for key in ('Grade','Air'):
        act('LOOK_EMBER')
        duplicate = nodes.new(nodes['AC16 '+key].bl_idname)
        duplicate[a.atmosphere.MARKER] = key
        saved = material_state(ob)
        for action in ('LOOK_AZURE','LOOK_TOGGLE'):
            message = invalid(action)
            assert '重复' in message and key in message,message
            assert material_state(ob)==saved
        p.look_mix = 0
        assert key in invalid('LOOK_UPDATE')
        assert material_state(ob)==saved
        p.look_mix = 1
        p.light_mode = 'PHYSICAL'
        assert key in invalid('COLOR')
        assert material_state(ob)==saved
        # A rejected repaint must not detach a shared instance or leak a VDB datablock.
        peer = ob.copy()
        ctx.scene.collection.objects.link(peer)
        counts = len(bpy.data.volumes),len(bpy.data.materials)
        for action in ('COLOR','PREVIEW'):
            assert key in invalid(action)
            assert material_state(ob)==saved
            assert counts==(len(bpy.data.volumes),len(bpy.data.materials))
        bpy.data.objects.remove(peer,do_unlink=True)
        p.light_mode = 'BAKED'
        nodes.remove(duplicate)
        act('LOOK_TOGGLE')
        assert not p.look_on and nodes['AC BakedEm'].inputs[0].links[0].from_node==artist
        assert not any(n.get(a.atmosphere.MARKER) for n in nodes)
    assert state(td)==before
    ok('duplicate_grade_and_air_block_disable_mix_zero_physical_and_rebake')


def damaged_targets(td,ob):
    before = state(td)
    act('LOOK_EMBER')
    def independent():
        dst = ob.copy()
        dst.data = ob.data.copy()
        dst.active_material = ob.active_material.copy()
        ctx.scene.collection.objects.link(dst)
        return dst
    broken,good = independent(),independent()
    nodes = broken.active_material.node_tree.nodes
    nodes.remove(nodes['AC16 Grade'])
    damaged = material_state(broken)
    select([ob,broken,good])
    act('LOOK_JADE')
    assert '跳过 1' in act('LOOK_SYNC')
    assert good.ac_cloud.look_style=='JADE' and material_state(broken)==damaged
    act('LOOK_TOGGLE')
    assert '跳过 1' in act('LOOK_SYNC')
    assert not good.ac_cloud.look_on and material_state(broken)==damaged
    controls(broken)
    act('LOOK_TOGGLE')
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['custom_link']
    assert not any(n.get(a.atmosphere.MARKER) for n in nodes)
    act('LOOK_AZURE')
    assert broken.ac_cloud.look_style=='AZURE' and state(td)==before
    controls(ob)
    ok('missing_grade_skipped_in_batch_and_recoverable_when_active')


def basics(td):
    sc = ctx.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(td)
    sc.ac_cloud.preview = '96'
    sc.ac_cloud.quality = '256'
    check_panel('LOOK_TOGGLE','LOOK_AZURE','LOOK_EMBER','LOOK_JADE','LOOK_LILAC')
    invalid('LOOK_SYNC')
    act('NEW')
    ob = ctx.object
    p = ob.ac_cloud
    nodes = ob.active_material.node_tree.nodes
    assert not p.look_on and len(nodes)==9
    legacy = repr((p.palette,p.gain))
    assert a.paint_signature(p)==legacy==p.painted
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC Color']
    base = state(td)
    assert base
    token = (ob.data,p.key,p.snapshot,a.snapshot(ob),p.stage)
    ok('legacy_default_and_empty_scene')
    original = nodes['AC Color'].color_ramp.elements[3]
    original.color = (.121,.22,.64,1)
    saved = tuple(original.color)
    artist = nodes.new('ShaderNodeVectorMath')
    artist.name = 'AC16 untouched'
    artist.operation = 'SCALE'
    tree = ob.active_material.node_tree
    tree.links.new(nodes['AC Color'].outputs[0],artist.inputs[0])
    tree.links.new(artist.outputs[0],nodes['AC BakedEm'].inputs[0])
    for style in a.atmosphere.STYLES:
        act('LOOK_'+style)
        assert p.look_style==style and p.look_on and p.painted==a.paint_signature(p)
        assert len(nodes)==10+len(a.atmosphere.KEYS)
        assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Air']
        assert nodes['AC BakedAbs'].inputs[1].links[0].from_node==nodes['AC Density']
        assert nodes['AC Principled'].inputs['Density'].links[0].from_node==nodes['AC Density']
        if style=='EMBER':
            assert p.haze_color[0]>1
        assert abs(nodes['AC16 Mist'].inputs[2].default_value-p.haze_start-p.haze_span)<1e-5
        assert tuple(nodes['AC16 HazeDelta'].inputs[0].default_value)==tuple(p.haze_color)
        assert token==(ob.data,p.key,p.snapshot,a.snapshot(ob),p.stage)
        assert saved==tuple(original.color)
    ok('four_styles_preserve_original_ramp_density_and_user_links')
    lay = check_panel('LOOK_QUALITY','LOOK_UPDATE','LOOK_SYNC')
    assert {'haze_color','haze_span','haze_start','look_peak','look_shadow'}.issubset(lay.props)
    act('LOOK_QUALITY')
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Grade']
    assert 'haze_color' not in check_panel('LOOK_QUALITY').props
    sig = a.paint_signature(p)
    p.haze_color = (2.5,.2,.01)
    assert sig==a.paint_signature(p)
    act('LOOK_QUALITY')
    assert p.haze_color[0]==2.5
    p.look_mix = .52
    p.haze_start = 3.25
    p.haze_span = 7.75
    act('LOOK_UPDATE')
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Blend']
    assert nodes['AC16 Mist'].inputs[2].default_value==11.
    p.look_mix = 1
    p.haze_amount = 0
    act('LOOK_UPDATE')
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Tone']
    p.look_shadow = 0
    act('LOOK_UPDATE')
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Grade']
    p.haze_amount = .81
    act('LOOK_UPDATE')
    assert nodes['AC16 HazeDelta'].inputs[1].links[0].from_node==nodes['AC16 Grade']
    ok('full_fast_partial_mix_and_bypass')
    for c in (.35,2.,1.,1.52,.36,1.93,.74,1.14)*3:
        p.look_contrast = c
        act('LOOK_UPDATE')
        stops = [s.position for s in nodes['AC16 Grade'].color_ramp.elements]
        assert len(stops)==7 and all(y>x+.0001 for x,y in zip(stops,stops[1:])),stops
    p.look_mix = 0
    act('LOOK_UPDATE')
    assert len(nodes)==10 and a.paint_signature(p)==legacy
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==artist
    for i in range(12):
        act('LOOK_AZURE')
        act('LOOK_TOGGLE')
    assert len(nodes)==10 and saved==tuple(original.color)
    assert nodes['AC BakedEm'].inputs[0].links[0].from_node==artist and state(td)==base
    ok('contrast_extremes_and_12_reversible_cycles_no_bake')
    artist.name = 'AC16 Grade'
    invalid('LOOK_EMBER')
    assert not p.look_on
    artist.name = 'custom_link'
    act('LOOK_EMBER')
    nodes.remove(nodes['AC16 Air'])
    invalid('LOOK_AZURE')
    act('LOOK_TOGGLE')
    assert len(nodes)==10 and nodes['AC BakedEm'].inputs[0].links[0].from_node==artist
    assert a.paint_signature(p)==legacy
    ok('name_collision_and_damaged_node_recovery')
    duplicate_markers(td,ob,artist)
    damaged_targets(td,ob)
    act('LOOK_EMBER')
    p.light_mode = 'PHYSICAL'
    act('COLOR')
    invalid('LOOK_JADE')
    assert len(nodes)==10 and nodes['AC ModeMix'].inputs[0].default_value==1.
    assert 'look_shadow' not in check_panel().props
    p.light_mode = 'HYBRID'
    p.hybrid_mix = .7
    act('COLOR')
    assert abs(nodes['AC ModeMix'].inputs[0].default_value-.3)<1e-6
    assert nodes.get('AC16 Grade') and ob.visible_shadow
    p.light_mode = 'BAKED'
    act('COLOR')
    ok('physical_exclusion_and_hybrid_mix')
    act('FX_COPY')
    data = json.loads(sc.ac_cloud.clipboard)
    assert data['haze_color']==list(p.haze_color)
    act('LOOK_JADE')
    p.lock_light = True
    act('FX_PASTE')
    assert p.look_style=='JADE'
    p.lock_light = False
    act('FX_PASTE')
    assert p.look_style=='EMBER'
    act('NEW')
    assert ctx.object.ac_cloud.look_style=='EMBER' and ctx.object.ac_cloud.look_on
    assert ctx.object.active_material.get(a.atmosphere.MARKER)
    ok('clipboard_lock_and_new_cloud_inheritance')
    controls(ob)
    act('BAKE')
    assert ob.data.grids.load() or len(ob.data.grids)==2
    assert ob.active_material.get(a.atmosphere.MARKER)
    base = state(td)
    sc.ac_live = True
    p.look_peak = 1.34
    a.live.preview.poll()
    assert not a.live.preview.pending and not a.live.preview.job
    assert p.painted==a.paint_signature(p)
    assert state(td)==base
    sc.ac_live = False
    ok('live_repaint_without_density_request')
    return ob


def instances(td,ob):
    sc = ctx.scene
    def duplicate(src,own_data=False):
        obj = src.copy()
        if own_data:
            obj.data = obj.data.copy()
        sc.collection.objects.link(obj)
        return obj
    others = [duplicate(ob) for _ in range(15)]
    clouds = [ob]+others
    assert ids(clouds)==(1,1)
    select(clouds)
    sc.ac_look_selection = True
    before = state(td)
    src = (ob.data,ob.active_material)
    act('LOOK_AZURE')
    assert ids(clouds)==(1,1) and (ob.data,ob.active_material)==src
    assert all(o.ac_cloud.look_style=='AZURE' for o in clouds)
    ok('sixteen_instances_one_volume_one_material')
    others[3].ac_cloud.lock_light = True
    select(clouds[:5])
    act('LOOK_LILAC')
    assert ids(clouds)==(2,2)
    assert ids(clouds[:4])==(1,1) and ids(clouds[4:])==(1,1)
    assert (clouds[4].data,clouds[4].active_material)==src
    assert all(o.ac_cloud.look_style=='LILAC' for o in clouds[:4])
    assert all(o.ac_cloud.look_style=='AZURE' for o in clouds[4:])
    ok('subset_isolated_once_lock_and_unselected_protected')
    others[3].ac_cloud.lock_light = False
    multi = [duplicate(ob,True) for _ in range(3)]
    select(clouds[:4]+multi)
    mat = ob.active_material
    act('LOOK_JADE')
    assert ids(clouds[:4]+multi)==(4,1) and ob.active_material==mat
    multi[0].ac_cloud.light_mode = 'PHYSICAL'
    a.repaint(multi[0])
    multi[1].ac_cloud.gain = .43
    multi[2].ac_cloud.haze_amount = .17
    select(clouds[:4]+multi)
    p = ob.ac_cloud
    p.look_shadow = .53
    message = act('LOOK_SYNC')
    assert '跳过 1' in message
    assert not multi[0].active_material.get(a.atmosphere.MARKER)
    assert multi[1].ac_cloud.gain<.44 and multi[1].active_material!=ob.active_material
    assert multi[2].ac_cloud.haze_amount==p.haze_amount
    assert multi[2].ac_cloud.look_shadow==p.look_shadow
    assert multi[2].active_material==ob.active_material
    assert state(td)==before
    ok('shared_material_per_signature_and_physical_skip')
    own = duplicate(ob)
    old = ob.active_material
    own.material_slots[0].link = 'OBJECT'
    own.active_material = old
    select([own])
    act('LOOK_EMBER')
    assert own.active_material!=old and own.data==ob.data
    assert ob.ac_cloud.look_style=='JADE'
    ok('object_material_slot_remains_local')
    sc.ac_look_selection = False
    controls(ob)
    act('LOOK_TOGGLE')
    assert ids(clouds[:4])==(2,2) and not ob.ac_cloud.look_on
    assert all(o.ac_cloud.look_on for o in clouds[1:])
    ok('single_instance_does_not_recolor_neighbors')


def sequence(td,ob):
    p = controls(ob)
    p.weather_on = True
    p.animate = True
    p.loop = True
    p.seq_res = '96'
    p.end = 5
    p.seq_sample = 'SCENE'
    act('LOOK_AZURE')
    act('SEQ_START')
    invalid('LOOK_EMBER')
    finish()
    assert ob.data.is_sequence and ob.active_material.get(a.atmosphere.MARKER)
    v = ob.data
    before = state(td)
    act('LOOK_LILAC')
    ctx.scene.ac_live = True
    p.haze_amount = .83
    a.live.preview.poll()
    assert ob.data==v and p.painted==a.paint_signature(p)
    ctx.scene.ac_live = False
    assert ob.data.frame_duration==5
    for i in (1,3,5,6):
        ctx.scene.frame_set(i)
        grids = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data.grids
        grids.load()
        assert {g.name for g in grids}=={'density','sunlight'}
        assert Path(grids.frame_filepath).name==a.sequence.frame_name(i if i<=5 else 1)
    assert before==state(td)
    act('PREVIEW')
    act('SEQ_LOAD')
    finish()
    assert a.sequence.job.hits==5 and ob.data.is_sequence
    assert ob.active_material.get(a.atmosphere.MARKER)
    ok('five_frame_sequence_and_live_material_reuse')


def sea(td):
    sc = ctx.scene
    sc.ac_live = False
    a.select(ctx,bpy.data.objects['Cube'])
    p = sc.ac_cloud
    p.sea_count = 30
    act('LOOK_JADE')
    act('SEA_GENERATE')
    obs = [o for o in sc.objects if o.type=='VOLUME' and any(c.get('ac_cloud_sea') for c in o.users_collection)]
    assert len(obs)==30
    original = ids(obs)
    assert original[0]<=8 and original[1]==1
    assert all(o.ac_cloud.look_style=='JADE' and o.ac_cloud.look_on for o in obs)
    assert all(o.ac_cloud.painted==a.paint_signature(o.ac_cloud) for o in obs)
    before = state(td)
    select(obs)
    sc.ac_look_selection = True
    act('LOOK_AZURE')
    assert ids(obs)==original and state(td)==before
    assert all(o.ac_cloud.look_style=='AZURE' for o in obs)
    ok('cloud_sea_inheritance_and_shared_prototypes')
    act('LOOK_TOGGLE')
    assert ids(obs)==original
    assert not obs[0].active_material.get(a.atmosphere.MARKER)
    ok('cloud_sea_rollback')
    def counts():
        return tuple(len(seq) for seq in (bpy.data.objects,bpy.data.volumes,bpy.data.materials,bpy.data.collections))
    original = counts()
    populate = a.cloudsea._populate_cloud_props
    def fault(**kwargs):
        populate(**kwargs)
        raise RuntimeError('test metadata error')
    a.cloudsea._populate_cloud_props = fault
    try:
        act('SEA_GENERATE')
    except RuntimeError as exc:
        assert str(exc)=='test metadata error'
    else:
        raise AssertionError('expected a controlled failure')
    finally:
        a.cloudsea._populate_cloud_props = populate
    assert counts()==original and all(o.name in sc.objects for o in obs)
    ok('failed_replacement_preserves_layer_and_removes_orphans')


a.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud_天光_') as temp:
        directory = Path(temp)
        source = basics(directory)
        instances(directory,source)
        sequence(directory,source)
        sea(directory)
finally:
    a.unregister()
importlib.reload(a)
a.register()
try:
    assert hasattr(bpy.types.Scene,'ac_look_selection')
    assert len(a.atmosphere.STYLES)==4
    ok('reload')
finally:
    a.unregister()
assert not hasattr(bpy.types.Scene,'ac_look_selection')
(here/'look_report.json').write_text(json.dumps(passed,indent=2))
print('LOOK PASS',len(passed),flush=True)
