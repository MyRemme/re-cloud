"""Blender UI smoke test. Only run in the dedicated, isolated factory instance."""
import argparse
import hashlib
from pathlib import Path
import json
import os
import sys
import time
import traceback
import zipfile

import bpy
import openvdb
import numpy as np

here=Path(__file__).resolve().parent
root=here.parents[1]
sys.path.insert(0,str(here.parent))
import package

parser=argparse.ArgumentParser(description=__doc__)
package.add_arguments(parser)
target=package.candidate(parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else []))
test=Path(os.environ['RE_CLOUD_GUI_ROOT']).resolve()
assert not bpy.app.background and test.is_relative_to(root/'releases'/'qa16')
assert Path(bpy.utils.user_resource('CONFIG')).resolve().is_relative_to(test)
assert Path(bpy.data.filepath).resolve()==root/'Studio16/Ember.blend'
with zipfile.ZipFile(target.archive) as z:
    z.extractall(test/'source')
sys.path.insert(0,str(test/'source'))
import aurelia_clouds as a
package.require_version(a.bl_info['version'],a.__file__)
a.register()
assert Path(a.__file__).resolve().is_relative_to(test)
ctx=bpy.context
sc=ctx.scene
ctx.preferences.view.show_splash=False
assert not sc.ac_live
report=dict(**target.report(),runtime_version=list(a.bl_info['version']),draw_calls=0,real_layout=False,frames=[])
output=test/'screen.png'
deadline=time.monotonic()+100


class Expanded:
    """Force an additional expanded box below the regular UI for RNA validation."""
    def __init__(self,layout):
        self.layout=layout
    def panel(self,*args,**kwargs):
        return self.layout.row(),self.layout.box()


def widgets(self,context):
    try:
        ob=a.cloud(context)
        if ob:
            a.atmosphere.draw(Expanded(self.layout),context.scene,ob.ac_cloud,ob,a.btn)
            report['real_layout']=True
            report['draw_calls']+=1
    except Exception:
        report['widget_failure']=traceback.format_exc()


def viewport_ready():
    # The last presented frame may still be the gray Solid preview, especially
    # in a hidden window while EEVEE compiles its first shaders.
    image=bpy.data.images.load(str(output),check_existing=False)
    try:
        width,height=image.size
        pixels=np.empty(width*height*4,dtype=np.float32)
        image.pixels.foreach_get(pixels)
        view=pixels.reshape(height,width,4)[height//3:2*height//3,width//4:width//2,:3]
        report['colored_fraction']=float(np.mean(np.ptp(view,axis=2)>.025))
        return report['colored_fraction']>.25
    finally:
        bpy.data.images.remove(image)


def run():
    window=ctx.window_manager.windows[0]
    area=next(ar for ar in window.screen.areas if ar.type=='VIEW_3D')
    region=next(r for r in area.regions if r.type=='UI')
    viewport=next(r for r in area.regions if r.type=='WINDOW')
    space=area.spaces.active
    space.show_region_ui=True
    space.overlay.show_overlays=False
    space.region_3d.view_perspective='CAMERA'
    ctx.preferences.view.language='zh_HANS'
    ctx.preferences.view.use_translate_interface=True
    ctx.preferences.view.use_translate_tooltips=True
    yield .5
    window.event_simulate(type='ESC',value='PRESS')
    window.event_simulate(type='ESC',value='RELEASE')
    yield .4
    region.active_panel_category='re-cloud'
    area.tag_redraw()
    yield .6
    report['panel']=region.active_panel_category
    assert report['panel']=='re-cloud'
    def act(code):
        with ctx.temp_override(window=window,area=area,region=viewport):
            assert bpy.ops.aurelia.cloud(action=code)=={'FINISHED'}
        area.tag_redraw()
        ctx.view_layer.update()
        report['frames'].append(code)
    a.AC_PT_main.append(widgets)
    for code in ('LOOK_TOGGLE','LOOK_EMBER','LOOK_QUALITY','LOOK_QUALITY','LOOK_SYNC'):
        act(code)
        yield .25
    a.AC_PT_main.remove(widgets)
    assert report['real_layout'] and 'widget_failure' not in report,report
    assert ctx.object.ac_cloud.look_on and not ctx.object.ac_cloud.look_fast
    assert all(o.active_material.name.startswith('re-cloud · ') for o in sc.objects if o.type=='VOLUME')
    # Exercise the real confirmation dialog with a synthetic, disposable VDB.
    # Cancel via Blender's own event queue. The study folder is never a cleanup target.
    cache = test/'temp'/'cache'
    cache.mkdir()
    key = 'a' * 20
    preview = cache/f'Preview_{key}.vdb'
    grids = []
    for name in ('density','sunlight'):
        grid = openvdb.FloatGrid()
        grid.name = name
        grid['recipe'] = key
        grid.getAccessor().setValueOn((0,0,0),1.)
        grids.append(grid)
    openvdb.write(str(preview),grids=grids)
    del grid, grids
    old = sc.ac_cloud.folder
    sc.ac_cloud.folder = str(cache)
    with ctx.temp_override(window=window,area=area,region=viewport):
        assert bpy.ops.aurelia.cloud('INVOKE_DEFAULT',action='CACHE_CLEAN')=={'RUNNING_MODAL'}
    yield .5
    window.event_simulate(type='ESC',value='PRESS')
    window.event_simulate(type='ESC',value='RELEASE')
    yield .4
    assert preview.exists() and '可清理预览 1' in sc.ac_cache_summary
    report['cache_cancel_preserved'] = True
    sc.ac_cloud.folder = old
    # Expand the new panel in the known 1540 x 970 factory QA layout.
    if window.width==1540 and window.height==970:
        x,y=region.x+44,window.height-303
        print('UI GEOMETRY',window.width,window.height,region.x,region.y,region.width,x,y,flush=True)
        window.event_simulate(type='MOUSEMOVE',value='NOTHING',x=x,y=y)
        yield .1
        window.event_simulate(type='LEFTMOUSE',value='PRESS',x=x,y=y)
        yield .1
        window.event_simulate(type='LEFTMOUSE',value='RELEASE',x=x,y=y)
        yield .5
    # Capture the unmodified add-on UI with the real rendered viewport.
    sc.render.engine='BLENDER_EEVEE'
    sc.eevee.taa_samples=64
    sc.eevee.volumetric_tile_size='1'
    space.shading.type='RENDERED'
    space.region_3d.view_camera_zoom=17.
    space.region_3d.view_camera_offset=(.064,0.)
    area.tag_redraw()
    try:
        for attempt in range(12):
            yield 4.
            with ctx.temp_override(window=window,area=area,region=viewport):
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
                assert bpy.ops.screen.screenshot(filepath=str(output),check_existing=False)=={'FINISHED'}
            if output.is_file() and output.stat().st_size>12000 and viewport_ready():
                break
        else:
            raise AssertionError('Rendered viewport did not replace the Solid preview')
    finally:
        space.shading.type='SOLID'
        area.tag_redraw()
        with ctx.temp_override(window=window,area=area,region=viewport):
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
    yield 1.
    report.update(status='PASS',title=a.AC_PT_main.bl_label,icons=len(a._previews),
                  screenshot_sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    print('GUI PASS',report,flush=True)


it=run()
def step():
    try:
        assert time.monotonic()<deadline
        return next(it)
    except StopIteration:
        pass
    except BaseException:
        report['error']=traceback.format_exc()
        print(report['error'],flush=True)
    (test/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    a.unregister()
    def close():
        bpy.ops.wm.quit_blender()
    bpy.app.timers.register(close,first_interval=.5)
bpy.app.timers.register(step,first_interval=.6)
