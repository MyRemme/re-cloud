"""Photograph the factory Blender window and the real Ember controls on Windows.

python -B tools/pv/interface.py NEW_OUTPUT --blender BLENDER
No saved preferences, studio edits, custom panels or composited screen elements.
"""
import argparse
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile

sys.dont_write_bytecode = True
script = Path(__file__).resolve()
sys.path.insert(0, str(script.parent))
import camera


def panel_rows(rgb, left, width):
    """Locate the native EEVEE and 1:1 rows to account for display scaling."""
    import numpy as np
    r, g, b = rgb[:, left+width//20:left+width*88//100, :3].transpose(2, 0, 1)
    blue = ((b > 1.30*r) & (b > 1.12*g) & (b > .10)).mean(axis=1)
    # Exclude the window header and viewport controls above the sidebar.
    rows = np.flatnonzero((blue > .16) & (np.arange(len(blue)) >= 100))
    bands = [run for run in np.split(rows, np.flatnonzero(np.diff(rows) > 1)+1) if len(run) >= 8]
    assert len(bands) >= 2, 'EEVEE and close-up rows were not visible'
    top, tile = [float(band.mean()) for band in bands[:2]]
    pitch = tile - top
    assert 17 <= pitch <= 45 and 5.8 < top/pitch < 8, (top, pitch)
    return top, pitch, blue


def take(tmp, addon, report):
    import bpy
    import numpy as np
    ctx = bpy.context
    prefs = ctx.preferences.view
    prefs.show_splash = False
    prefs.language = 'zh_HANS'
    prefs.use_translate_interface = True
    prefs.use_translate_tooltips = True
    prefs.smooth_view = 0
    win = ctx.window_manager.windows[0]
    area = max((a for a in win.screen.areas if a.type == 'VIEW_3D'), key=lambda a: a.width)
    regions = {r.type: r for r in area.regions}
    ui, view = regions['UI'], regions['WINDOW']
    space = area.spaces.active
    space.show_region_ui = True
    space.show_region_toolbar = space.show_gizmo = space.overlay.show_overlays = False
    space.region_3d.view_perspective = 'CAMERA'
    space.shading.type = 'SOLID'
    sc = ctx.scene
    sc.ac_live, sc.ac_look_selection = False, True
    sc.render.engine = 'BLENDER_EEVEE'
    sc.eevee.volumetric_tile_size = '1'
    sc.eevee.volumetric_samples = 64
    sc.eevee.taa_samples = sc.eevee.taa_render_samples = 256
    yield .6
    for value in ('PRESS', 'RELEASE'):
        win.event_simulate(type='ESC', value=value)
    yield .4
    ui.active_panel_category = 're-cloud'
    area.tag_redraw()
    yield .5
    assert ui.active_panel_category == 're-cloud' and ui.width > 160
    report.update(panel=ui.active_panel_category, title=addon.AC_PT_main.bl_label,
                  window=[win.width, win.height], sidebar=[ui.x, ui.y, ui.width, ui.height])
    available = ui.x - view.x
    frame_width = min(available - 32, (view.height - 40)*16/9)
    assert frame_width > 640
    space.region_3d.view_camera_zoom = 50*(math.sqrt(4*frame_width/max(view.width, view.height))-math.sqrt(2))
    space.region_3d.view_camera_offset = ((view.width-available)/(4*frame_width), 0)

    def override():
        return ctx.temp_override(window=win, area=area, region=view)

    def screen(file):
        with override():
            if space.shading.type == 'SOLID':
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=2)
            assert bpy.ops.screen.screenshot(filepath=str(file), check_existing=False) == {'FINISHED'}

    def decode(file):
        image = bpy.data.images.load(str(file), check_existing=False)
        try:
            assert list(image.size) == report['window']
            pixels = np.empty(win.width*win.height*4, dtype=np.float32)
            image.pixels.foreach_get(pixels)
            return pixels.reshape(win.height, win.width, 4)[::-1, :, :3]
        finally:
            bpy.data.images.remove(image)

    clouds = [o for o in sc.objects if o.type == 'VOLUME']
    active = ctx.object
    assert len(clouds) == 16 and active in clouds
    volumes = {o.data for o in clouds}
    assert {Path(bpy.path.abspath(v.filepath)).resolve() for v in volumes} == set((tmp/'CloudBakes').glob('*.vdb'))
    for v in volumes:
        v.grids.load()
        assert not v.grids.error_message and {g.name for g in v.grids} == {'density', 'sunlight'}
    with override():
        for o in list(ctx.selected_objects):
            o.select_set(False)
        for o in clouds:
            o.select_set(True)
        ctx.view_layer.objects.active = active
        active.ac_cloud.look_fast = False
        ctx.view_layer.update()
        fixed = camera.shot(sc, clouds)
        assert bpy.ops.aurelia.cloud(action='LOOK_EMBER') == {'FINISHED'}
    area.tag_redraw()
    yield .7
    # A real click on the disclosure arrow only. Neither the panel class nor
    # its layout is replaced. No window events are sent to the user's desktop.
    probe = tmp/'probe.png'
    screen(probe)
    top, pitch, _ = panel_rows(decode(probe), ui.x, ui.width)
    x, y = ui.x + round(1.5*pitch), win.height - round(top + 8*pitch)
    report['disclosure'] = [x, y]
    win.event_simulate(type='MOUSEMOVE', value='NOTHING', x=x, y=y)
    yield .12
    for value in ('PRESS', 'RELEASE'):
        win.event_simulate(type='LEFTMOUSE', value=value, x=x, y=y)
        yield .15
    win.event_simulate(type='MOUSEMOVE', value='NOTHING', x=view.x+80, y=view.y+60)
    yield .5
    space.shading.use_scene_world_render = space.shading.use_scene_lights_render = True
    space.shading.type = 'RENDERED'
    area.tag_redraw()
    first = None
    for label, level in [('default', 0.), ('enhanced', .8)]:
        if level:
            with override():
                for o in clouds:
                    o.ac_cloud.look_detail = level
                assert bpy.ops.aurelia.cloud(action='LOOK_SYNC') == {'FINISHED'}
                ctx.view_layer.update()
            area.tag_redraw()
        # Loading a screenshot as a Blender image can trigger a new draw.
        # Let the viewport accumulate, then capture both probes before opening either.
        control = tmp/'control.png'
        for attempt in range(4):
            yield 42.
            screen(control)
            yield 1.5
            screen(probe)
            previous = decode(control)[win.height//4:win.height*3//4:2, view.x+available//10:ui.x-available//10:2].copy()
            rgb = decode(probe)
            crop = rgb[win.height//4:win.height*3//4:2, view.x+available//10:ui.x-available//10:2].copy()
            colored = float(np.mean(np.ptp(crop, axis=2) > .025))
            drift = float(np.abs(crop - previous).mean())
            change = float(np.abs(crop - first).mean()) if first is not None else 0.
            print(label, attempt, 'drift', drift, 'change', change, flush=True)
            if colored > .55 and drift < .001 and (not level or change > .0005):
                break
        else:
            raise AssertionError((label, 'Viewport not settled', colored, drift, change))
        if first is None:
            first = crop
        assert camera.shot(sc, clouds) == fixed and ui.active_panel_category == 're-cloud'
        for o in clouds:
            p = o.ac_cloud
            assert p.look_on and not p.look_fast and p.look_style == 'EMBER'
            assert abs(p.look_detail-level) < 1e-6 and p.painted == addon.paint_signature(p)
        top, pitch, blue = panel_rows(rgb, ui.x, ui.width)
        # Measure the selected preset, enabled toggle and actual detail slider
        # in the captured pixels, independently of the RNA values just checked.
        def fill(row):
            return float(blue[round(top+(row-.24)*pitch):round(top+(row+.24)*pitch)].mean())
        preset, toggle, slider = map(fill, (10.2, 12.2, 17.2))
        image = tmp.parent/f'Ember_{label}.png'
        shutil.copyfile(probe, image)
        report['captures'][label] = dict(detail=level, sha256=camera.sha(image), attempts=attempt+1,
            colored=colored, drift=drift, change=change, preset=preset, toggle=toggle, slider=slider)
        assert preset > .25 and toggle > .60 and abs(slider-level) < .22, report['captures'][label]
    report.update(scene=fixed, viewport_samples=sc.eevee.taa_samples, status='PASS')


def worker(tmp):
    import bpy
    assert not bpy.app.background and '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
    assert '--enable-event-simulate' in sys.argv and Path(bpy.data.filepath).resolve() == tmp/'Ember_base.blend'
    assert Path(bpy.utils.user_resource('CONFIG')).resolve() == tmp/'CONFIG'
    assert Path(os.environ['TEMP']).resolve() == tmp
    sys.path.insert(0, str(tmp))
    import aurelia_clouds as addon
    assert Path(addon.__file__).resolve().is_relative_to(tmp) and addon.bl_info['version'] == (2, 0, 1)
    addon.register()
    report = dict(status='FAIL', blender=bpy.app.version_string, build=bpy.app.build_hash.decode(),
                  archive=camera.archive_sha, version=list(addon.bl_info['version']), captures={})
    deadline = time.monotonic()+425
    steps = take(tmp, addon, report)

    def close():
        bpy.ops.wm.quit_blender('EXEC_DEFAULT')

    def step():
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError('Ember window')
            return next(steps)
        except StopIteration:
            pass
        except BaseException:
            report.update(status='FAIL', error=traceback.format_exc())
            print(report['error'], flush=True)
        try:
            if report['status'] != 'PASS' and (tmp/'probe.png').is_file():
                (tmp/'probe.png').replace(tmp.parent/'failed.png')
            for area in bpy.context.window_manager.windows[0].screen.areas:
                if area.type == 'VIEW_3D':
                    area.spaces.active.shading.type = 'SOLID'
                    area.tag_redraw()
            camera.write(tmp.parent/'window.json', report)
            addon.unregister()
        finally:
            bpy.app.timers.register(close, first_interval=.6)

    bpy.app.timers.register(step, first_interval=.6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--blender', required=True)
    parser.add_argument('--source', type=Path, default=camera.repo/'releases/qa16/1.6.3/work-eevee/Studio16')
    parser.add_argument('--archive', type=Path, default=camera.repo/'re-cloud-2.0.1.zip')
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('Requires Windows STARTUPINFO / SW_HIDE')
    source, out = args.source.resolve(strict=True), args.output.resolve()
    blender = Path(shutil.which(args.blender) or args.blender).resolve(strict=True)
    assert not out.is_relative_to(source) and camera.sha(args.archive) == camera.archive_sha
    inputs = camera.snapshot(source, 'Ember')
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=out) as folder:
        tmp = Path(folder)
        (tmp/'CloudBakes').mkdir()
        for file in inputs:
            shutil.copy2(source/file, tmp/file)
        assert camera.snapshot(tmp, 'Ember') == inputs
        with zipfile.ZipFile(args.archive) as z:
            z.extractall(tmp)
        env = dict(os.environ, TEMP=folder, TMP=folder, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        for key in ('RESOURCES', 'SCRIPTS', 'CONFIG', 'EXTENSIONS', 'DATAFILES'):
            (tmp/key).mkdir()
            env['BLENDER_USER_'+key] = str(tmp/key)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        cmd = [str(blender), '--factory-startup', '--disable-autoexec', '--enable-event-simulate',
               '--window-geometry', '0', '20', '1920', '1080', str(tmp/'Ember_base.blend'),
               '--python-exit-code', '1', '--python', str(script), '--', folder]
        try:
            with (out/'window.log').open('xb') as log:
                subprocess.run(cmd, cwd=tmp, env=env, startupinfo=startup, stdout=log,
                               stderr=subprocess.STDOUT, check=True, timeout=450)
        finally:
            assert camera.snapshot(source, 'Ember') == inputs and camera.sha(args.archive) == camera.archive_sha
            assert camera.snapshot(tmp, 'Ember') == inputs
    report = camera.read(out/'window.json')
    assert report['status'] == 'PASS' and report['archive'] == camera.archive_sha, report
    for label in ('default', 'enhanced'):
        digest = camera.png(out/f'Ember_{label}.png', dict(resolution=report['window']))
        assert digest == report['captures'][label]['sha256']
    camera.write(out/'report.json', dict(report, inputs=inputs, source_unchanged=True,
                                         script=camera.sha(script), camera=camera.sha(Path(camera.__file__))))
    print('Review both Ember screenshots in', out)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    if '--python' in sys.argv and '--' in sys.argv:
        worker(Path(sys.argv[sys.argv.index('--')+1]).resolve())
    else:
        main()
