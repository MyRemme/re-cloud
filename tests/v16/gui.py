"""Blender UI smoke test. Only run in the dedicated, isolated factory instance."""
from pathlib import Path
import json
import os
import sys
import time
import traceback
import zipfile

import bpy

here=Path(__file__).resolve().parent
root=here.parents[1]
test=Path(os.environ['RE_CLOUD_GUI_ROOT']).resolve()
assert not bpy.app.background and test.is_relative_to(root/'releases'/'qa16')
assert Path(bpy.utils.user_resource('CONFIG')).resolve().is_relative_to(test)
assert Path(bpy.data.filepath).resolve()==root/'Studio16/Ember.blend'
with zipfile.ZipFile(root/'re-cloud-1.6.0.zip') as z:
    z.extractall(test/'source')
sys.path.insert(0,str(test/'source'))
import aurelia_clouds as a
a.register()
assert Path(a.__file__).resolve().is_relative_to(test)
ctx=bpy.context
sc=ctx.scene
ctx.preferences.view.show_splash=False
assert not sc.ac_live
report={'draw_calls':0,'real_layout':False,'frames':[]}
output=test/'screen.png'
deadline=time.monotonic()+65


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
    yield 12.
    with ctx.temp_override(window=window,area=area,region=viewport):
        assert bpy.ops.screen.screenshot(filepath=str(output),check_existing=False)=={'FINISHED'}
    yield .25
    assert output.exists() and output.stat().st_size>12000
    report.update(status='PASS',title=a.AC_PT_main.bl_label,icons=len(a._previews))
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
    bpy.ops.wm.quit_blender()
bpy.app.timers.register(step,first_interval=.6)
