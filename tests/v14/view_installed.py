import bpy, sys, os, json, traceback, time, zipfile
from pathlib import Path
report=Path(__file__).with_name('installed_view.json')
data={'pid':os.getpid(),'scene':bpy.data.filepath}
def save():
    report.write_text(json.dumps(data,ensure_ascii=False,indent=2), encoding='utf8')
def launch():
    ctx=bpy.context
    win=ctx.window_manager.windows[0]
    area=max((ar for ar in win.screen.areas if ar.type=='VIEW_3D'),key=lambda ar:ar.width*ar.height)
    sp=area.spaces.active
    sc=win.scene
    region=next(r for r in area.regions if r.type=='WINDOW')
    sidebar=next(r for r in area.regions if r.type=='UI')
    a=sys.modules.get('aurelia_clouds')
    root=Path(os.environ['APPDATA'])/'Blender Foundation/Blender/5.2/scripts/addons'
    data.update(version=list(a.bl_info['version']),addon_file=a.__file__,
        enabled='aurelia_clouds' in ctx.preferences.addons and hasattr(bpy.types.Object,'ac_cloud'))
    assert data['enabled'] and data['version']==[1,4,0]
    assert Path(a.__file__).resolve()==(root/'aurelia_clouds/__init__.py').resolve()
    with zipfile.ZipFile(Path(bpy.data.filepath).parents[1]/'re_cloud_1.4.0.zip') as z:
        assert all((root/n).read_bytes()==z.read(n) for n in z.namelist())
        data['verified_files']=len(z.namelist())
    ob=ctx.view_layer.objects.active
    assert ob.type=='VOLUME' and ob.data.is_sequence and ob.data.frame_duration==48
    data.update(cloud=ob.name,frames=ob.data.frame_duration)
    sp.show_region_ui=True
    sp.overlay.show_overlays=False
    sp.region_3d.view_perspective='CAMERA'
    sp.region_3d.view_camera_offset=(0.,0.)
    sp.region_3d.view_camera_zoom=18
    sc.render.engine='BLENDER_EEVEE'
    sc.eevee.volumetric_tile_size='2'
    sp.shading.use_scene_world_render=True
    sp.shading.use_scene_lights_render=True
    sp.shading.type='RENDERED'
    area.tag_redraw()
    save()
    yield .8
    try:sidebar.active_panel_category='re_cloud'
    except Exception as e:data['sidebar_note']=str(e)
    yield .8
    if not win.screen.is_animation_playing:
        with ctx.temp_override(window=win,area=area,region=region):
            bpy.ops.screen.animation_play()
    data.update(engine=sc.render.engine,mode=sp.shading.type,view=sp.region_3d.view_perspective,tab=sidebar.active_panel_category)
    data['samples']=[]
    for i in range(6):
        yield .37
        vol=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
        vol.grids.load()
        data['samples'].append([sc.frame_current,Path(vol.grids.frame_filepath).name,sorted(g.name for g in vol.grids)])
        data['playing']=win.screen.is_animation_playing
        save()
        if len(set(s[1] for s in data['samples']))>1:break
    data['ready']=data['playing'] and len(set(s[1] for s in data['samples']))>1 and all(s[2]==['density','sunlight'] for s in data['samples'])
    save()
steps=launch()
def tick():
    try:return next(steps)
    except StopIteration:return None
    except Exception:
        data['error']=traceback.format_exc()
        save()
        return None
bpy.app.timers.register(tick,first_interval=.6)
