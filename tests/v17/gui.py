"""Blender side of verify_gui.py. Use only in the launcher's disposable factory profiles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
import traceback
import zipfile

import bpy

here = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
run = Path(os.environ['RE_CLOUD_GUI_RUN']).resolve()
tmp = Path(os.environ['TEMP']).resolve()
assert '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
assert run.parent == Path(os.environ['RE_CLOUD_GUI_PARENT']).resolve() and tmp.parent == run
for kind in ('CONFIG', 'SCRIPTS'):
    assert Path(bpy.utils.user_resource(kind)).resolve().is_relative_to(tmp)
ctx = bpy.context
sc = ctx.scene
args = sys.argv[sys.argv.index('--')+1:]
FPS, FPS_BASE = 30, 1.001


def save(name, data):
    (run/name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_state():
    # Include unlinked IDs, not just visible objects or the active scene's children.
    return (ctx.scene.session_uid, ctx.object.session_uid, sorted(o.session_uid for o in ctx.selected_objects),
            sc.frame_start, sc.frame_end, sc.frame_current, sc.frame_subframe, sc.render.fps, sc.render.fps_base,
            tuple(sorted((item.session_uid, item.name) for item in ids) for ids in
                  (bpy.data.scenes, bpy.data.collections, bpy.data.objects, bpy.data.volumes)),
            [(sorted(o.session_uid for o in c.objects), sorted(child.session_uid for child in c.children))
             for c in (sc.collection, *bpy.data.collections)])


def native():
    assert bpy.app.background and 'aurelia_clouds' not in sys.modules
    assert not hasattr(bpy.types.Object, 'ac_cloud')
    report = json.loads((run/'gui_report.json').read_bytes())
    package = run/report['handoff']
    assert Path(bpy.data.filepath).resolve() == package/'Clouds.blend'
    assert len(bpy.data.scenes) == 1 and not bpy.data.libraries
    assert sc.render.fps == FPS and abs(sc.render.fps_base-FPS_BASE) < 1e-6
    ob, = (o for o in sc.objects if o.type == 'VOLUME')
    assert not ob.parent and set(bpy.data.objects) == set(sc.objects) == {ob}
    assert set(bpy.data.volumes) == {ob.data}
    assert ob.active_material and ob.data.filepath.startswith('//') and ob.data.is_sequence
    assert (sc.frame_start, sc.frame_end, ob.data.frame_start, ob.data.frame_duration) == (1, 5, 1, 5)
    frames = []
    for frame in range(1, 6):
        sc.frame_set(frame)
        grids = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data.grids
        grids.load()
        assert not grids.error_message and {g.name for g in grids} == {'density', 'sunlight'}
        path = Path(bpy.path.abspath(grids.frame_filepath)).resolve()
        assert path.is_relative_to(package/'CloudBakes') and path.name == f'Cloud_{frame:05d}.vdb'
        assert sha(path) == report['source_sha256'][path.name]
        frames.append(frame)
    save('native.json', dict(blender=bpy.app.version_string, frames=frames, without_addon=True,
                             fps=sc.render.fps, fps_base=round(sc.render.fps_base, 6),
                             frame_range=[sc.frame_start, sc.frame_end], scenes=len(bpy.data.scenes),
                             linked_libraries=len(bpy.data.libraries), objects=len(bpy.data.objects),
                             relative_path=ob.data.filepath))


def observe_panel(self, context):
    """Count successful original draws in Blender before any extra widgets are attached."""
    try:
        original_draw(self, context)
        if not report['test_expanded']:
            report['original_draws'] += 1
            ob = addon.cloud(context)
            if ob and ob.data.is_sequence and not addon.sequence.job.active:
                report['original_sequence_draws'] += 1
    except Exception:
        # Blender can log a draw exception without failing the script.
        report['panel_failure'] = traceback.format_exc()
        raise


class Expanded:
    """Expose the existing handoff panel's contents on the test layout."""
    def __init__(self, layout):
        self.layout = layout

    def panel(self, *args, **kwargs):
        return self.layout.row(), self.layout.box()


def widgets(self, context):
    # Keep the real panel and prepend its two 1.7 sections together for review.
    actions = []

    def button(row, code, *args, **kwargs):
        addon.btn(row, code, *args, **kwargs)
        actions.append(code)

    try:
        self.layout.label(text=package.VERSION_TEXT+' 验收 · 测试展开布局', icon='INFO')
        addon.versions.draw(self.layout, addon.cloud(context), button)
        addon.handoff.draw(Expanded(self.layout), context.scene, button)
        report['draw_calls'] += 1
        report['ui_actions'] = actions
    except Exception:
        report['widget_failure'] = traceback.format_exc()


def exercise():
    window = ctx.window_manager.windows[0]
    area = next(ar for ar in window.screen.areas if ar.type == 'VIEW_3D')
    region = next(r for r in area.regions if r.type == 'UI')
    viewport = next(r for r in area.regions if r.type == 'WINDOW')
    space = area.spaces.active
    space.shading.type = 'SOLID'
    space.show_region_ui = True
    space.overlay.show_overlays = False
    ctx.preferences.view.language = 'zh_HANS'
    ctx.preferences.view.use_translate_interface = True
    yield .5
    for value in ('PRESS', 'RELEASE'):
        window.event_simulate(type='ESC', value=value)
    yield .4
    region.active_panel_category = 're-cloud'
    area.tag_redraw()
    yield .6
    report['panel'] = region.active_panel_category
    assert report['panel'] == 're-cloud'

    def override():
        return ctx.temp_override(window=window, area=area, region=viewport)

    def capture(filename):
        screen = run/filename
        with override():
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=2)
            assert bpy.ops.screen.screenshot(filepath=str(screen), check_existing=False) == {'FINISHED'}
        assert screen.stat().st_size > 12000
        return sha(screen)

    def act(code):
        with override():
            assert bpy.ops.aurelia.cloud(action=code) == {'FINISHED'}, code
        report['actions'].append(code)
        area.tag_redraw()
        ctx.view_layer.update()

    def finish(code):
        job = addon.sequence.job
        act(code)
        assert job.active and bpy.app.timers.is_registered(job.callback)
        # Only the add-on's own application timer advances the job.
        while job.active:
            yield .08
        assert job.worker.proc is None and not bpy.app.timers.is_registered(job.callback)
        assert job.n == 5 and ob.data.is_sequence and ob.data.frame_duration == 5, job.status
        assert Path(bpy.path.abspath(ob.data.filepath)).resolve().parent == job.dest
        assert ob.get('ac_last_take') == job.dest.name and sc.frame_current == 3
        report['jobs'].append(dict(action=code, name=job.dest.name, frames=job.n,
                                   hits=job.hits, status=job.status, timer=True))
        return job.dest

    def listing(current):
        act('SEQ_VERSIONS')
        rows = addon.versions._listing[2]
        assert len(rows) == 2 and {r['name'] for r in rows} == {first.name, second.name}
        assert all(r['status'] == 'COMPLETE' and r['count'] == 5 and not r['missing'] for r in rows)
        assert [r['name'] for r in rows if r['current']] == [current.name]
        report['current_versions'].append(current.name)

    sc.ac_live = False
    sc.render.fps, sc.render.fps_base = FPS, FPS_BASE
    sc.ac_cloud.folder = str(tmp/'验收缓存')
    sc.ac_cloud.preview = '96'
    delivery = tmp/'交接'
    delivery.mkdir()
    sc.ac_handoff_folder = str(delivery)
    act('NEW')
    ob = ctx.object
    sc.objects['Cube'].hide_set(True)
    act('ART_盛夏积云')
    p = ob.ac_cloud
    p.begin, p.end, p.seq_res, p.seq_sample = 1, 5, '64', 'FIXED'
    p.weather_on = p.animate = p.resume = True
    report.update(resolution=int(p.seq_res), sample=p.seq_sample, art=p.art,
                  cache=Path(sc.ac_cloud.folder).name, shading=space.shading.type)
    sc.frame_set(3)
    first = yield from finish('SEQ_START')
    p.resume = False
    second = yield from finish('SEQ_START')
    assert second.name.startswith(first.name+'_') and first.parent == second.parent
    listing(second)
    signature = {f: (f.stat().st_mtime_ns, sha(f)) for d in (first, second) for f in d.iterdir()}
    assert (yield from finish('SEQ_VERSION_'+first.name)) == first
    listing(first)
    original = source_state()
    act('HANDOFF_CHECK')
    assert source_state() == original
    report['check'] = sc.ac_handoff_summary.splitlines()
    assert report['check'][0].startswith('1 朵云 · 6 个文件 · ') and report['check'][1] == '外部文件 6 · 缺失 0'
    with override():
        bpy.ops.view3d.view_selected(use_all_regions=False)
    area.tag_redraw()
    yield 1.
    report['original_sha256'] = capture('Sidebar.png')
    assert 'panel_failure' not in report and report['original_sequence_draws'], report
    report['test_expanded'] = True
    addon.AC_PT_main.prepend(widgets)
    try:
        area.tag_redraw()
        yield 1.
        report['screenshot_sha256'] = capture('Blender.png')
        assert 'widget_failure' not in report and report['draw_calls'], report
        assert set(report['ui_actions']) == {'SEQ_VERSIONS', 'SEQ_VERSION_'+first.name,
                                            'SEQ_VERSION_'+second.name, 'HANDOFF_CHECK', 'HANDOFF_COPY'}
    finally:
        addon.AC_PT_main.remove(widgets)

    act('HANDOFF_COPY')
    assert source_state() == original
    prefix, dest = sc.ac_handoff_summary.splitlines()
    dest = Path(dest).resolve()
    assert prefix == '已交接至' and dest.parent == delivery and (dest/'Clouds.blend').is_file()
    assert {p.name for p in dest.iterdir()} == {'Clouds.blend', 'handoff.json', 'CloudBakes'}
    info = json.loads((dest/'handoff.json').read_bytes())
    copied = {f.name:sha(f) for f in (dest/'CloudBakes').rglob('*') if f.is_file()}
    assert info['count'] == 1 and len(copied) == 6
    assert copied == {f.name:sha(f) for f in first.iterdir()}
    assert info['blake2b_256'] == {
        f.relative_to(dest).as_posix(): hashlib.blake2b(f.read_bytes(), digest_size=32).hexdigest()
        for f in dest.rglob('*') if f.is_file() and f.name != 'handoff.json'}
    assert all((f.stat().st_mtime_ns, sha(f)) == prior for f, prior in signature.items())
    assert not bpy.data.filepath and ctx.object == ob and sc.frame_current == 3
    # Relocate the package before opening it without any of the original paths.
    sample = run/'sample'
    shutil.copytree(dest, sample, copy_function=shutil.copyfile)
    assert all(sha(sample/f.relative_to(dest)) == sha(f) for f in dest.rglob('*') if f.is_file())
    report.update(handoff=sample.name, exported=dest.name, source_sha256=copied,
                  source_unchanged=True, source_collections_unchanged=True, status='GUI_PASS')


def step():
    try:
        if time.monotonic() >= deadline:
            raise TimeoutError(addon.sequence.job.status)
        return next(steps)
    except StopIteration:
        pass
    except BaseException:
        report['error'] = traceback.format_exc()
        print(report['error'], flush=True)
    save('gui_report.json', report)
    addon.unregister()

    def close():
        bpy.ops.wm.quit_blender()
    bpy.app.timers.register(close, first_interval=.4)


if args == ['--native']:
    native()
else:
    assert not bpy.app.background and not bpy.data.filepath and '--enable-event-simulate' in sys.argv
    sys.path.insert(0, str(here.parent))
    import package

    parser = argparse.ArgumentParser()
    package.add_arguments(parser)
    target = package.candidate(parser.parse_args(args))
    with zipfile.ZipFile(target.archive) as z:
        z.extractall(tmp/'source')
    sys.path.insert(0, str(tmp/'source'))
    import aurelia_clouds as addon

    assert Path(addon.__file__).resolve().is_relative_to(tmp/'source')
    package.require_version(addon.bl_info['version'], addon.__file__)
    report = dict(**target.report(), blender=bpy.app.version_string, status='FAIL',
                  runtime_version=list(addon.bl_info['version']), actions=[], jobs=[],
                  current_versions=[], test_expanded=False, draw_calls=0,
                  original_draws=0, original_sequence_draws=0)
    original_draw = addon.AC_PT_main.draw
    addon.AC_PT_main.draw = observe_panel
    addon.register()
    ctx.preferences.view.show_splash = False
    deadline = time.monotonic()+240
    steps = exercise()
    bpy.app.timers.register(step, first_interval=.6)
