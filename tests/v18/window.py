"""Blender GUI side of verify_window.py. Observe one cold relight via POST_PIXEL."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import traceback

import bpy
from bpy_extras.view3d_utils import location_3d_to_region_2d

here = Path(__file__).resolve().parent
base = Path(sys.argv[sys.argv.index('--')+1]).resolve()
out = base/'window'
tmp = Path(os.environ['TEMP']).resolve()
assert not bpy.app.background and not bpy.data.filepath and tmp.parent == out
assert '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
assert Path(bpy.utils.user_resource('CONFIG')).resolve().is_relative_to(tmp)
sys.dont_write_bytecode = True
sys.path[:0] = [str(base/'addon'), str(here)]
import aurelia_clouds as addon
import bench

assert Path(addon.__file__).resolve().is_relative_to(base/'addon')
meta = json.loads((base/'run.json').read_bytes())
reference = json.loads((base/'instances16'/'grids.json').read_bytes())
assert list(addon.bl_info['version']) == meta['version']
assert reference['rotation'] == [list(pose) for pose in bench.angles]
assert (reference['preview'], reference['seed']) == (bench.level, bench.seed)

ctx = bpy.context
preview = addon.live.preview
report = dict(status='FAIL', case='instances16', trials=1, cache='cold',
              blender=bpy.app.version_string, version=list(addon.bl_info['version']),
              archive_sha256=meta['sha256'], clock='perf_counter_ns',
              scope='Solid viewport POST_PIXEL after attachment. No display scanout or shading comparison.',
              rotation=bench.angles, seed=bench.seed, preview=bench.level,
              warmup_draws=0, visible_centers=0, draws=[], first_draw_ns=None, stable_draw_ns=None,
              first_draw_ms=None, stable_draw_ms=None)


def observe():
    window = ctx.window_manager.windows[0]
    area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    space = area.spaces.active
    yield .4
    for value in ('PRESS', 'RELEASE'):
        window.event_simulate(type='ESC', value=value)
    yield .4
    with ctx.temp_override(window=window, area=area, region=region):
        sun, clouds = bench.scene(addon, 'instances16', tmp)
        ctx.scene.ac_cloud.folder = str(tmp/'cold')
        ctx.scene.objects['Cube'].hide_set(True)
        ctx.preferences.view.smooth_view = 0
        space.shading.type = 'SOLID'
        space.show_gizmo = False
        space.overlay.show_floor = space.overlay.show_ortho_grid = False
        space.overlay.show_axis_x = space.overlay.show_axis_y = False
        assert bpy.ops.view3d.view_axis(type='TOP') == {'FINISHED'}
        assert bpy.ops.view3d.view_all() == {'FINISHED'}
    assert bench.check(addon, sun, clouds) == reference['initial']
    assert all(reference['initial'][o.name]['key'] != reference['final'][o.name]['key'] for o in clouds)
    report.update(initial_match=True, mode=space.shading.type, viewport=[region.width, region.height])
    dg = ctx.evaluated_depsgraph_get()
    targets = [(o, reference['final'][o.name]['key']) for o in clouds]

    def attached(drawn=False):
        count = 0
        for ob, key in targets:
            p = ob.ac_cloud
            if p.key != key or p.preview_level != bench.level:
                continue
            if drawn:
                # A changed property alone is insufficient. Confirm the evaluated
                # object used for this draw has the corresponding VDB attached.
                volume = ob.evaluated_get(dg).data
                if volume.filepath != ob.data.filepath or key not in volume.filepath:
                    continue
            count += 1
        return count

    def visible(ob):
        point = location_3d_to_region_2d(region, space.region_3d, ob.matrix_world.translation)
        return (point is not None and 0 <= point.x < region.width and 0 <= point.y < region.height
                and ob.visible_get(view_layer=ctx.view_layer, viewport=space))

    def after_draw():
        if ctx.window != window or ctx.area != area or ctx.region != region:
            return
        now = bench.clock()
        try:
            if 'start_ns' not in report:
                report['warmup_draws'] += 1
                report['visible_centers'] = sum(visible(o) for o in clouds)
                return
            count = attached(drawn=True)
            if report['draws'] and count == report['draws'][-1]['attached']:
                return
            elapsed = bench.ms(now-report['start_ns'])
            report['draws'].append(dict(t_ns=now, ms=elapsed, attached=count))
            if count and report['first_draw_ns'] is None:
                report.update(first_draw_ns=now, first_draw_ms=elapsed, first_draw_count=count)
            if count == len(clouds) and report['stable_draw_ns'] is None:
                report.update(stable_draw_ns=now, stable_draw_ms=elapsed,
                              visible_centers=sum(visible(o) for o in clouds))
        except Exception:
            report['draw_error'] = traceback.format_exc()

    try:
        callback = bpy.types.SpaceView3D.draw_handler_add(after_draw, (), 'WINDOW', 'POST_PIXEL')
    except (AttributeError, RuntimeError, TypeError) as exc:
        callback = None
        report['limitation'] = f'POST_PIXEL unavailable: {exc}'
    try:
        area.tag_redraw()
        # Give the registered preview timer time to observe the initial light.
        yield 2.
        assert ctx.active_object == sun and ctx.scene.ac_live and not ctx.scene.ac_adaptive
        assert not preview.job and not preview.pending and preview.proc is None
        assert not attached() and not any((tmp/'cold').glob('*.vdb'))
        assert bpy.app.timers.is_registered(preview.callback)
        report['timer_registered'] = True
        if report['warmup_draws']:
            assert report['visible_centers'] == len(clouds), report
        report['start_ns'] = bench.clock()
        bench.spin(sun, bench.angles[1])
        # Do not force redraws, advance the preview queue or drive the worker.
        # Timer observations are separate from post-draw timestamps.
        while True:
            yield .02
            assert 'draw_error' not in report, report.get('draw_error')
            assert not preview.failure and not preview.message.startswith('预览失败'), preview.message
            assert bpy.app.timers.is_registered(preview.callback) and ctx.active_object == sun
            count = attached()
            now = bench.clock()
            if count:
                report.setdefault('first_observed_ns', now)
            if count == len(clouds) and not preview.job and not preview.pending:
                report.setdefault('all_observed_ns', now)
                if report['stable_draw_ns'] or callback is None:
                    break
                if now-report['all_observed_ns'] > 3_000_000_000:
                    report['limitation'] = 'No POST_PIXEL with all evaluated target volumes within three seconds'
                    break
    finally:
        if callback is not None:
            bpy.types.SpaceView3D.draw_handler_remove(callback, 'WINDOW')

    for key in ('first_observed', 'all_observed'):
        report[key+'_ms'] = bench.ms(report[key+'_ns']-report['start_ns'])
    final = bench.check(addon, sun, clouds)
    assert final == reference['final'], 'T13 target grids or recipes differ'
    assert all(Path(bpy.path.abspath(o.data.filepath)).resolve().parent == tmp/'cold' for o in clouds)
    report.update(final=final, grids_match=True, levels=[o.ac_cloud.preview_level for o in clouds])
    if 'limitation' in report:
        report['status'] = 'LIMITED'
        return
    assert report['visible_centers'] == len(clouds)
    screen = out/'viewport.png'
    with ctx.temp_override(window=window, area=area, region=region):
        assert bpy.ops.screen.screenshot(filepath=str(screen), check_existing=False) == {'FINISHED'}
    assert screen.stat().st_size > 12000
    report.update(status='PASS', screenshot_sha256=hashlib.sha256(screen.read_bytes()).hexdigest())


def step():
    try:
        if time.monotonic() > deadline:
            raise TimeoutError(preview.message)
        return next(steps)
    except StopIteration:
        pass
    except BaseException:
        report.update(status='FAIL', error=traceback.format_exc())
        print(report['error'], flush=True)
    finally:
        if 'error' in report:
            steps.close()
    (out/'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
    addon.unregister()

    def close():
        bpy.ops.wm.quit_blender()
    bpy.app.timers.register(close, first_interval=.4)


addon.register()
ctx.preferences.view.show_splash = False
deadline = time.monotonic()+135
steps = observe()
bpy.app.timers.register(step, first_interval=.6)
