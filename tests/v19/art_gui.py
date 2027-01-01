"""Blender side of verify_art_gui.py. Only run in its temporary GUI profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import traceback
import zipfile

import bpy

sys.dont_write_bytecode = True
here = Path(__file__).resolve().parent
workspace = Path(os.environ['RE_CLOUD_ART_TEST']).resolve()
out = workspace.parent
assert not bpy.app.background and '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
assert '--enable-event-simulate' in sys.argv and Path(bpy.data.filepath).resolve() == workspace/'旧工程.blend'
assert Path(bpy.utils.user_resource('CONFIG')).resolve() == workspace/'window'/'config'
sys.path.insert(0, str(here.parent))
import package

parser = argparse.ArgumentParser()
package.add_arguments(parser)
target = package.candidate(parser.parse_args(sys.argv[sys.argv.index('--')+1:]))
with zipfile.ZipFile(target.archive) as archive:
    archive.extractall(workspace/'candidate')
sys.path.insert(0, str(workspace/'candidate'))
import aurelia_clouds as addon

assert Path(addon.__file__).resolve().is_relative_to(workspace/'candidate')
package.require_version(addon.bl_info['version'], addon.__file__)
ctx = bpy.context
recipe = addon.art_recipe
panel = recipe.AC_PT_recipe
report = dict(**target.report(), blender=bpy.app.version_string, status='FAIL', trials={},
              draw_calls=0, test_expanded=True, panel_id=panel.bl_idname, fixture='1.8.1 synthetic VDB')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def regions():
    win = ctx.window_manager.windows[0]
    area = next(a for a in win.screen.areas if a.type == 'VIEW_3D')
    return win, area, {r.type:r for r in area.regions}


def override(region='WINDOW'):
    win, area, parts = regions()
    return ctx.temp_override(window=win, area=area, region=parts[region])


def snapshot():
    # Undo replaces RNA objects. Resolve every ID afresh and compare content,
    # including sharing, artist links and grade stops, without pointer values.
    sc = ctx.scene
    p = sc.ac_cloud
    clouds = {}
    for ob in sc.objects:
        if ob.type != 'VOLUME':
            continue
        mat = ob.active_material
        tree = mat.node_tree
        clouds[ob.name] = dict(volume=ob.data.name, path=ob.data.filepath,
            material=mat.name, slot=ob.material_slots[0].link, painted=ob.ac_cloud.painted,
            look=recipe._settings(ob.ac_cloud, 'LOOK'), locked=ob.ac_cloud.lock_light,
            ramps={n.name:[(s.position, list(s.color)) for s in n.color_ramp.elements]
                   for n in tree.nodes if n.type == 'VALTORGB'},
            links=sorted((e.from_node.name, e.from_socket.identifier, e.to_node.name,
                          e.to_socket.identifier) for e in tree.links))
    return dict(active=ctx.object.name, selected=sorted(ob.name for ob in ctx.selected_objects),
                clouds=clouds, layer=recipe._settings(p, 'LAYER'), default=recipe._settings(p, 'LOOK'),
                replace=p.sea_replace, guide=getattr(p.sea_path, 'name', None),
                avoid=getattr(p.sea_avoid_obj, 'name', None))


def digest(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def verify_change(before, after, kind, values):
    if kind == 'LAYER':
        assert before['layer'] != values and after == dict(before, layer=values)
        return
    assert after == dict(before, clouds=after['clouds'])
    for name, old in before['clouds'].items():
        new = after['clouds'][name]
        if name in ('Target', 'Selected', 'ObjectSlot'):
            assert new['look'] == values != old['look']
            assert new['volume'] == old['volume'] and new['path'] == old['path']
            assert new['slot'] == 'OBJECT' and new['material'] != old['material']
            assert 'AC16 Grade' in new['ramps'] and new['ramps']['AC Color'] == old['ramps']['AC Color']
            assert any(link[0] == 'Artist' and link[2] == 'AC16 Blend' for link in new['links'])
        else:
            assert old == new, name
    assert after['clouds']['Target']['material'] == after['clouds']['Selected']['material']


def exercise():
    assert not ctx.scene.ac_live and 'UNDO' in recipe.AC_OT_recipe_import.bl_options
    win, area, _ = regions()
    ctx.preferences.view.show_splash = False
    ctx.preferences.view.language = 'zh_HANS'
    ctx.preferences.view.use_translate_interface = True
    ctx.preferences.view.smooth_view = 0
    ctx.preferences.edit.use_global_undo = True
    space = area.spaces.active
    space.shading.type = 'SOLID'
    space.show_region_ui = True
    yield .5
    for value in ('PRESS', 'RELEASE'):
        win.event_simulate(type='ESC', value=value)
    yield .4
    paths = {'LOOK':out/'光色.json', 'LAYER':out/'图层.json'}
    with override():
        sc = ctx.scene
        addon.select(ctx, sc.objects['Source'])
        for kind, path in paths.items():
            assert bpy.ops.aurelia.recipe_export(kind=kind, filepath=str(path)) == {'FINISHED'}
        # Spread the seven synthetic volumes for a readable undo fixture.
        for i, ob in enumerate(o for o in sc.objects if o.type == 'VOLUME'):
            ob.location = ((i % 4)*2.5, (i // 4)*2.5, 0)
        for name in ('Cube', 'Camera', 'Light'):
            sc.objects[name].hide_set(True)
        addon.select(ctx, sc.objects['Target'])
        for name in ('Selected', 'ObjectSlot', 'Locked', 'Physical'):
            sc.objects[name].select_set(True)
        sc.ac_look_selection = True
        p = sc.ac_cloud
        p.sea_layer, p.sea_count, p.sea_motion = 2, 4, False
        p.sea_avoid_obj, p.sea_path, p.sea_replace = sc.objects['Cube'], None, False
        ctx.view_layer.update()
        bpy.ops.view3d.view_axis(type='TOP')
        bpy.ops.view3d.view_all()
        # Anchor the direct fixture edits once. Each subsequent undo step
        # must come from the import operator's own UNDO support.
        assert bpy.ops.ed.undo_push(message='配方导入前') == {'FINISHED'}
    yield .3
    for kind, path in paths.items():
        before = snapshot()
        trial = report['trials'][kind] = dict(file=path.name, sha256=sha(path), before=digest(before))
        with override():
            assert bpy.ops.aurelia.recipe_import('EXEC_DEFAULT', True, kind=kind,
                                                 filepath=str(path)) == {'FINISHED'}
        yield .35
        applied = snapshot()
        trial['applied'] = digest(applied)
        verify_change(before, applied, kind, json.loads(path.read_bytes())['values'])
        for action, expected in (('undo', before), ('redo', applied)):
            with override():
                op = getattr(bpy.ops.ed, action)
                assert op.poll() and op() == {'FINISHED'}, (kind, action)
            yield .4
            observed = snapshot()
            trial[action] = digest(observed)
            assert observed == expected, (kind, action, [k for k in expected if expected[k] != observed[k]])
        print(kind, 'UNDO + REDO PASS', flush=True)

    _, area, parts = regions()
    area.spaces.active.show_region_ui = True
    yield .3
    parts['UI'].active_panel_category = 're-cloud'
    area.tag_redraw()
    yield .7
    report['panel'] = parts['UI'].active_panel_category
    assert report['panel'] == 're-cloud'
    # The registered child panel follows the full original main panel.
    with override('UI'):
        if bpy.ops.view2d.scroll_down.poll():
            for _ in range(12):
                bpy.ops.view2d.scroll_down(page=True)
        else:
            win, _, _ = regions()
            x, y = parts['UI'].x+32, parts['UI'].y+120
            win.event_simulate(type='MOUSEMOVE', value='NOTHING', x=x, y=y)
            for _ in range(12):
                win.event_simulate(type='PAGE_DOWN', value='PRESS', x=x, y=y)
                win.event_simulate(type='PAGE_DOWN', value='RELEASE', x=x, y=y)
    area.tag_redraw()
    yield .6
    image = out/'Blender.png'
    with override():
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=2)
        assert bpy.ops.screen.screenshot(filepath=str(image), check_existing=False) == {'FINISHED'}
    assert report['draw_calls'] and image.stat().st_size > 12000
    report.update(status='GUI_PASS', screenshot_sha256=sha(image))


def note(self, context):
    self.layout.label(text='验收 · 测试展开布局', icon='INFO')
    report['draw_calls'] += 1


def step():
    try:
        if time.monotonic() >= deadline:
            raise TimeoutError('Art recipe window test timed out')
        return next(steps)
    except StopIteration:
        pass
    except BaseException:
        report.update(status='FAIL', error=traceback.format_exc())
        print(report['error'], flush=True)
    (out/'gui_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    panel.remove(note)
    addon.unregister()

    def close():
        bpy.ops.wm.quit_blender()
    bpy.app.timers.register(close, first_interval=.5)


# Change the initial collapsed state only in this disposable process.
panel.bl_options = set()
addon.register()
panel.append(note)
deadline = time.monotonic()+80
steps = exercise()
bpy.app.timers.register(step, first_interval=.6, persistent=True)
