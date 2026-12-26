"""Isolated GUI smoke test. Exits only this factory instance."""
import sys,bpy,json,time,traceback,tempfile
from pathlib import Path
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a
a.register()
ctx=bpy.context
sc=ctx.scene
temp=tempfile.TemporaryDirectory()
sc.ac_cloud.folder=temp.name
sc.ac_cloud.preview='96'
report={}
# Exercise all collapsible region bodies even when factory prefs start them closed.
class Expanded:
    def __init__(self,layout):self.layout=layout
    def panel(self,*_,**kw):return self.layout.row(),self.layout.box()
def check_widgets(self,context):
    ob=a.cloud(context)
    if not ob or not ob.ac_cloud.curve_tree:return
    try:
        a.weather.draw_art(Expanded(self.layout),context.scene.ac_cloud,ob.ac_cloud,a.btn)
        a.weather.draw_weather(Expanded(self.layout),ob.ac_cloud,ob,a.btn)
        report["graph_widgets"]=True
    except Exception:report["widget_error"]=traceback.format_exc()
a.AC_PT_main.append(check_widgets)
def trial():
    win=ctx.window_manager.windows[0]
    area=next(x for x in win.screen.areas if x.type=='VIEW_3D')
    reg=next(x for x in area.regions if x.type=='UI')
    window=next(x for x in area.regions if x.type=='WINDOW')
    def run(code):
        with ctx.temp_override(window=win,area=area,region=window):
            assert bpy.ops.aurelia.cloud(action=code)=={'FINISHED'}
        ctx.view_layer.update()
    area.spaces.active.show_region_ui=True
    yield .4
    reg.active_panel_category='re-cloud'
    sc.ac_open_sea=True
    run('NEW')
    run('ART_盛夏积云')
    run('FX_GRAPH')
    run('FX_ADD')
    ob=ctx.object
    p=ob.ac_cloud
    p.end=24
    p.seq_res='96'
    sc.frame_end=24
    sc.ac_refine='256'
    yield .5
    run('FX_LIVE')
    seen=set()
    for i in range(24):
        yield .13
        seen.add(p.key)
    report['live_grids']=len(seen)
    assert len(seen)>1,a.live.preview.message
    if win.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=True)
    run('SEQ_START')
    for i in range(120):
        yield .1
        if not a.sequence.job.active:break
    assert ob.data.is_sequence,a.sequence.job.status
    report['sequence']=a.sequence.job.status
    run('PREVIEW')
    p.quality='256'
    run('SEQ_STILL')
    for i in range(120):
        yield .1
        if not a.sequence.job.active:break
    assert p.stage=='BAKED',a.sequence.job.status
    report['still']=a.sequence.job.status
    report['tab']=reg.active_panel_category
    report['status']='PASS'
it=trial()
def tick():
    try:return next(it)
    except StopIteration:pass
    except Exception:report['error']=traceback.format_exc()
    (here/'gui_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(report,flush=True)
    a.AC_PT_main.remove(check_widgets)
    a.unregister()
    temp.cleanup()
    bpy.ops.wm.quit_blender()
bpy.app.timers.register(tick,first_interval=.7)
