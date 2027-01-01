"""Exercise Blender layer recall and generation with an in-process, tiny VDB fixture."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bpy
import openvdb

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
import aurelia_clouds as addon

ctx = bpy.context


def fixture(path):
    grids = []
    for name in ('density', 'sunlight'):
        grid = openvdb.FloatGrid()
        grid.name = name
        grid.getAccessor().setValueOn((0, 0, 0), .5)
        grids.append(grid)
    openvdb.write(str(path), grids=grids)


def layers():
    return [c for c in ctx.scene.collection.children_recursive if c.get('ac_cloud_sea')]


def members(col):
    return sorted((ob.session_uid, ob.parent.session_uid, ob.data.session_uid, ob.data.filepath,
                   ob.active_material.session_uid, tuple(map(tuple, ob.matrix_world)),
                   tuple(ob.active_material.node_tree.nodes['AC Color'].color_ramp.elements[0].color))
                  for ob in col.objects if ob.type == 'VOLUME')


def state():
    p = ctx.scene.ac_cloud
    keys = addon.art_recipe.LAYER + ('sea_path', 'sea_avoid_obj', 'sea_replace', 'lock_shape', 'lock_wind')
    return ([(k, getattr(p, k), p.is_property_set(k)) for k in keys],
            [(c.session_uid, c.get('ac_settings'), members(c)) for c in layers()],
            ctx.object, sorted(ob.name for ob in ctx.selected_objects))


def act(code, reject=None):
    before = state() if reject else None
    try:
        result = bpy.ops.aurelia.cloud(action=code)
    except RuntimeError as exc:
        if not reject or reject not in str(exc):
            raise
    else:
        assert result == ({'CANCELLED'} if reject else {'FINISHED'}), (code, result)
    ctx.view_layer.update()
    if reject:
        assert state() == before, 'Rejected layer recall changed the scene'


def check(directory, old):
    sc = ctx.scene
    sc.ac_live = False
    p = sc.ac_cloud
    p.folder = str(directory)
    p.sea_layer, p.sea_count, p.sea_height, p.sea_seed = 4, 4, 33, 123
    p.sea_path = p.sea_avoid_obj = sc.objects['Cube']
    assert p.sea_replace and 'UNDO' in addon.AC_OT_action.bl_options
    act('SEA_GENERATE')
    initial, = layers()
    initial_id = initial.session_uid
    saved = json.loads(initial['ac_settings'])
    assert saved['sea_replace'] is True
    mat = next(o for o in initial.objects if o.type == 'VOLUME').active_material
    mat.node_tree.nodes['AC Color'].color_ramp.elements[0].color = (.75, .25, .5, 1)
    original = members(initial)
    assert len(original) == 4
    p.sea_replace, p.sea_height, p.sea_path, p.sea_avoid_obj = False, -3, None, None
    act('SEA_READ')
    assert p.sea_height == 33 and p.sea_path == p.sea_avoid_obj == sc.objects['Cube']
    assert p.sea_replace == old
    assert members(initial) == original
    p.sea_height = 47
    act('SEA_GENERATE')
    retained = [c for c in layers() if c.session_uid == initial_id]
    assert bool(retained) != old and len(layers()) == (1 if old else 2)
    result = dict(replace_after_read=p.sea_replace, groups_after_generate=len(layers()),
                  first_layer_retained=bool(retained), native_references=True)
    if old:
        # 1.9 silently re-enabled replacement and discarded the edited material.
        assert mat_is_gone(original[0][4])
        return result
    assert members(retained[0]) == original
    latest, = [c for c in layers() if c.session_uid != initial_id]
    assert len(members(latest)) == 4
    p.sea_replace, p.sea_height = True, -1
    act('SEA_READ')
    assert p.sea_height == 47 and p.sea_replace
    result.update(latest_snapshot=True, user_material_preserved=True, explicit_replace_preserved=True)

    p.sea_replace = False
    p.lock_shape = True
    p.sea_height = 25
    act('SEA_READ', '锁定')
    p.sea_height, p.sea_path = 47, None
    act('SEA_READ', '锁定')
    p.sea_path = sc.objects['Cube']
    p.lock_wind, p.sea_speed = True, 3.5
    act('SEA_READ', '锁定')
    p.lock_wind = False
    act('SEA_READ')
    assert p.sea_speed == saved['sea_speed'] and p.lock_shape and not p.sea_replace
    p.lock_shape = False
    result.update(lock_shape=True, lock_references=True, lock_wind=True, unlocked_group=True)

    raw = latest['ac_settings']
    valid = json.loads(raw)
    p.sea_height = 0
    for name, change, reason in (
            ('invalid_enum', dict(sea_shape_far='invalid-profile'), '无效'),
            ('range', dict(sea_scale_max=.25, sea_scale_min=1), '缩放'),
            ('wrong_layer', dict(sea_layer=5), '图层编号'),
            ('missing_object', dict(sea_avoid_obj='MissingTerrain'), '缺失'),
            ('unknown', dict(sea_custom='x'), '未知字段')):
        latest['ac_settings'] = json.dumps(valid | change)
        act('SEA_READ', reason)
        result[name] = True
    latest['ac_settings'] = '{"sea_height": 1, ' + raw[1:]
    act('SEA_READ', '重复')
    latest['ac_settings'] = raw
    p.sea_path = None
    write = addon.art_recipe._write

    def fail_after_write(*args):
        write(*args)
        assert p.sea_height == 47 and p.sea_path == sc.objects['Cube']
        raise RuntimeError('injected layer failure')

    with patch.object(addon.art_recipe, '_write', fail_after_write):
        act('SEA_READ', 'injected layer failure')
    act('SEA_READ')
    assert p.sea_height == 47 and not p.sea_replace and members(initial) == original
    assert p.sea_path == sc.objects['Cube']
    result.update(duplicate_field=True, rollback=True, recovery=True)
    return result


def mat_is_gone(uid):
    return all(mat.session_uid != uid for mat in bpy.data.materials)


def ranges(directory, probe_raw):
    sc, p = ctx.scene, ctx.scene.ac_cloud
    sc.ac_live = False
    p.folder = str(directory)
    p.sea_layer, p.sea_count, p.sea_replace = 9, 4, False
    p.sea_path = p.sea_avoid_obj = None
    raw = dict(sea_scale_min=2., sea_scale_max=1., sea_lod_near=150., sea_lod_mid=100.)
    effective = dict(raw, sea_scale_min=1., sea_scale_max=2., sea_lod_mid=155.)

    def current():
        return {key: getattr(p, key) for key in raw}

    for key, value in raw.items():
        setattr(p, key, value)
    act('SEA_GENERATE')
    col, = [c for c in layers() if c.get('ac_layer') == 9]
    assert current() == raw and len(members(col)) == 4
    saved = json.loads(col['ac_settings'])
    actual = {key: saved[key] for key in raw}
    if probe_raw:
        assert actual == raw
        act('SEA_READ', '最小缩放')
        col['ac_settings'] = json.dumps(saved | dict(sea_scale_min=1., sea_scale_max=2.))
        act('SEA_READ', '中景距离')
        return dict(raw_snapshot=actual, scale_read_rejected=True, lod_read_rejected=True)

    assert actual == effective and col['ac_settings_version'] == 2
    act('SEA_READ')
    assert current() == effective and not p.sea_replace
    # A malformed current snapshot must not be mistaken for an old one.
    col['ac_settings'] = json.dumps(saved | raw)
    act('SEA_READ', '最小缩放')
    del col['ac_settings_version']
    legacy = col['ac_settings']
    p.sea_scale_min, p.sea_scale_max, p.sea_lod_near, p.sea_lod_mid = .5, .75, 30., 60.
    act('SEA_READ')
    assert current() == effective and col['ac_settings'] == legacy and not p.sea_replace
    for bad in (dict(sea_scale_min=6.), dict(sea_scale_max=.01), dict(sea_lod_mid=9.),
                dict(sea_lod_near='150'), dict(sea_scale_max=True), dict(sea_lod_mid=float('nan'))):
        col['ac_settings'] = json.dumps(saved | raw | bad)
        act('SEA_READ', '无效')
    col['ac_settings'] = legacy
    for index, change in enumerate((raw, dict(sea_lod_mid=100.))):
        values = {k: saved[k] for k in addon.art_recipe.LAYER}
        path = directory/f'bad-range-{index}.json'
        path.write_text(json.dumps(dict(format='re-cloud.art', version=1, kind='LAYER',
                                        values=values | change)), encoding='utf8')
        before = state()
        try:
            addon.art_recipe.import_file(ctx, path, 'LAYER')
        except ValueError as exc:
            assert ('最小缩放', '中景距离')[index] in str(exc), exc
        else:
            raise AssertionError('External JSON used the native migration path')
        assert state() == before
    return dict(effective_ranges=actual, generation_preserved_inputs=True, legacy_read=True,
                invalid_legacy_rejected=6, external_rejected=2, current_strict=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--baseline', action='store_true')
    mode.add_argument('--probe-raw', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
    assert args.report.is_absolute() and not args.report.exists()
    assert not args.baseline or addon.bl_info['version'] == (1, 9, 0)
    addon.register()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            vdb = Path(tmp)/'云海.vdb'
            fixture(vdb)
            before = vdb.read_bytes(), vdb.stat().st_mtime_ns
            with patch.object(addon.cloudsea.engine, 'bake', return_value=(vdb, True)), \
                    patch.object(addon.device, 'Driver', side_effect=AssertionError('unexpected CUDA')):
                checks = {} if args.probe_raw else check(Path(tmp), args.baseline)
                if not args.baseline:
                    checks.update(ranges(Path(tmp), args.probe_raw))
            assert before == (vdb.read_bytes(), vdb.stat().st_mtime_ns)
            checks['vdb_unchanged'] = True
    finally:
        addon.unregister()
    report = dict(status='REPRODUCED' if args.baseline or args.probe_raw else 'PASS', blender=bpy.app.version_string,
                  version=addon.bl_info['version'], checks=checks, bake='local OpenVDB fixture')
    with args.report.open('x', encoding='utf8') as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print('LAYERS', report)
