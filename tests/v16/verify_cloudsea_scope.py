"""Verify clear and replacement on disposable, real Blender cloud seas."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import aurelia_clouds as addon

ctx = bpy.context
scene = ctx.scene
actions = ('SEA_CLEAR', 'SEA_GENERATE')
checks = {}


def passed(name, **details):
    checks[name] = details or True
    print('PASS', name, details, flush=True)


def act(code):
    result = addon.run(ctx, code)
    ctx.view_layer.update()
    return result


def layers():
    return [c for c in scene.collection.children_recursive if c.get('ac_cloud_sea')]


def generate(number=1):
    scene.ac_cloud.sea_layer = number
    act('SEA_GENERATE')
    layer, = [c for c in layers() if c['ac_layer'] == number]
    return layer


def state(collection):
    return sorted((ob.session_uid, ob.data.session_uid, ob.active_material.session_uid,
                   ob.parent.session_uid, tuple(map(tuple, ob.matrix_world)), ob.data.filepath)
                  for ob in collection.objects if ob.type == 'VOLUME')


def inventory():
    return tuple({item.session_uid for item in items}
                 for items in (bpy.data.collections, bpy.data.objects, bpy.data.volumes, bpy.data.materials))


def check_local_result(code):
    assert len(layers()) == int(code == 'SEA_GENERATE')
    if layers():
        assert len(state(layers()[0])) == 4
    act('SEA_CLEAR')


def linked_layer(code, instance):
    sea = generate()
    other = bpy.data.scenes.new('B')
    if instance:
        ref = bpy.data.objects.new('Instance', None)
        ref.instance_type = 'COLLECTION'
        ref.instance_collection = sea
        other.collection.objects.link(ref)
    else:
        other.collection.children.link(sea)
    ctx.view_layer.update()
    before = state(sea)
    assert len(before) == 4
    act(code)
    if instance:
        assert ref.instance_collection and state(ref.instance_collection) == before
    else:
        assert state(other) == before, (code, len(state(other)), 'clouds left in B')
    assert sea not in layers() and sea.get('ac_cloud_sea') and sea.get('ac_settings')
    check_local_result(code)
    passed(code + ('_instance' if instance else '_shared_layer'), shared_clouds=len(before))


def shared_parent():
    # Put an independent layer first to catch partial clears on a late conflict.
    generate(2)
    sea = generate()
    group = bpy.data.collections.new('Shared parent')
    scene.collection.children.link(group)
    inner = bpy.data.collections.new('Private-looking child')
    group.children.link(inner)
    inner.children.link(sea)
    scene.collection.children.unlink(sea)
    other = bpy.data.scenes.new('Parent user')
    other.collection.children.link(group)
    ctx.view_layer.update()
    before = state(other)
    data = inventory()
    for code in actions:
        with patch.object(addon.cloudsea.engine, 'bake', side_effect=AssertionError('late check')):
            try:
                act(code)
            except ValueError as exc:
                assert '共享' in str(exc) and sea.name in str(exc), exc
            else:
                raise AssertionError('expected shared parent rejection')
        assert inventory() == data and state(other) == before and len(layers()) == 2
    scene.collection.children.unlink(group)
    act('SEA_CLEAR')
    assert state(other) == before
    passed('shared_ancestor_rejected_before_bake', shared_clouds=len(before))


def shared_user_contents():
    sea = generate()
    artist = bpy.data.objects.new('Shared extra', None)
    sea.objects.link(artist)
    other = bpy.data.scenes.new('Extra user')
    other.collection.children.link(sea)
    ctx.view_layer.update()
    data = inventory()
    for code in actions:
        try:
            act(code)
        except ValueError as exc:
            assert '共享' in str(exc) and sea.name in str(exc)
        else:
            raise AssertionError('shared user contents must remain visible')
        assert inventory() == data and artist.name in scene.objects and artist.name in other.objects
    scene.collection.children.unlink(sea)
    passed('shared_user_contents_preserved')


def extra_users(code):
    sea = generate()
    artist = bpy.data.objects.new('Artist', None)
    sea.objects.link(artist)
    child = bpy.data.collections.new('Artist collection')
    sea.children.link(child)
    extra = bpy.data.collections.new('Other collection')
    scene.collection.children.link(extra)
    cloud = next(o for o in sea.objects if o.type == 'VOLUME')
    extra.objects.link(cloud)
    cloud.parent.location.x = 12
    ctx.view_layer.update()
    before = state(extra)
    act(code)
    assert state(extra) == before and cloud.name not in sea.objects
    assert artist.name in sea.objects and child.name in sea.children
    assert sea.name in scene.collection.children and 'ac_cloud_sea' not in sea
    check_local_result(code)
    passed(code + '_user_contents_and_other_links')


def terrain_reference(code):
    sea = generate()
    cloud = next(o for o in sea.objects if o.type == 'VOLUME')
    controller = cloud.parent
    controller.location.x = 12
    scene.ac_cloud.sea_avoid_obj = cloud
    ctx.view_layer.update()
    before = next(row for row in state(sea) if row[0] == cloud.session_uid)
    act(code)
    target = scene.ac_cloud.sea_avoid_obj
    assert target and target.session_uid == before[0], (code, 'lost terrain reference')
    assert target.name in scene.objects and controller.name in scene.objects
    assert state(sea) == [before] and len(sea.objects) == 2
    assert 'ac_cloud_sea' not in sea
    check_local_result(code)
    assert scene.ac_cloud.sea_avoid_obj == target and state(sea) == [before]
    scene.ac_cloud.sea_avoid_obj = None
    passed(code + '_scene_terrain_reference_and_controller')


def shared_terrain_reference():
    sea = generate()
    other = bpy.data.scenes.new('Shared terrain')
    other.collection.children.link(sea)
    cloud = next(o for o in sea.objects if o.type == 'VOLUME')
    scene.ac_cloud.sea_avoid_obj = cloud
    ctx.view_layer.update()
    before = state(sea)
    data = inventory()
    for code in actions:
        try:
            act(code)
        except ValueError as exc:
            assert '引用' in str(exc) and sea.name in str(exc)
        else:
            raise AssertionError('shared terrain would be detached from its scene')
        assert scene.ac_cloud.sea_avoid_obj == cloud and cloud.name in scene.objects
        assert inventory() == data and state(other) == before and layers() == [sea]
    scene.ac_cloud.sea_avoid_obj = None
    act('SEA_CLEAR')
    assert not layers() and state(other) == before
    passed('shared_terrain_reference_prevents_detach')


def replacement():
    initial = inventory()
    second = generate(2)
    before = state(second)
    first = generate()
    data = inventory()
    with patch.object(addon.cloudsea, '_populate_cloud_props', side_effect=RuntimeError('test error')):
        try:
            act('SEA_GENERATE')
        except RuntimeError as exc:
            assert str(exc) == 'test error'
        else:
            raise AssertionError('expected injected failure')
    assert inventory() == data and first in layers() and state(second) == before
    uid = first.session_uid
    assert generate().session_uid != uid and state(second) == before
    act('SEA_CLEAR')
    assert not layers() and inventory() == initial
    passed('independent_layers_and_failed_replacement_rollback')


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-sea-') as tmp:
        scene.ac_live = False
        scene.ac_cloud.folder = tmp
        scene.ac_cloud.sea_count = 4
        scene.ac_cloud.sea_replace = True
        for action in actions:
            linked_layer(action, False)
            linked_layer(action, True)
            extra_users(action)
            terrain_reference(action)
        shared_parent()
        shared_user_contents()
        shared_terrain_reference()
        replacement()
finally:
    addon.unregister()

report = dict(status='PASS', blender=bpy.app.version_string, checks=checks)
Path(__file__).with_name('cloudsea_scope_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
