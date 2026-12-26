"""Reload portable examples without the addon. Validate timelines and optionally render a reel."""
from pathlib import Path
import sys,json,bpy,hashlib
here=Path(__file__).resolve().parent
dest=here.parents[1]/'Studio14'
result={}
for idx,name in enumerate(('Summer','Tower','Ribbon')):
    bpy.ops.wm.open_mainfile(filepath=str(dest/(name+'.blend')),load_ui=False,use_scripts=False)
    ctx=bpy.context
    sc=ctx.scene
    clouds=[ob for ob in sc.objects if ob.type=='VOLUME']
    assert len({o.data for o in clouds})==1
    ob=clouds[0]
    assert ob.data.is_sequence and ob.data.filepath.startswith('//')
    state=[]
    for i in range(1,49):
        sc.frame_set(i)
        v=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
        v.grids.load()
        path=Path(bpy.path.abspath(v.grids.frame_filepath)).resolve()
        assert path.is_relative_to(dest) and path.name==f'Cloud_{i:05d}.vdb'
        assert sorted(g.name for g in v.grids)==['density','sunlight']
        state.append(path.stat().st_size)
    assert len(set(state))>40
    result[name]=dict(frames=len(state),objects=len(clouds),unique_vdb_per_frame=1,portable=True)
    print(name,result[name],flush=True)
    if '--render' in sys.argv:
        gpu=ctx.preferences.addons['cycles'].preferences
        gpu.compute_device_type='CUDA'
        gpu.get_devices()
        for d in gpu.devices:d.use=d.type=='CUDA'
        sc.cycles.device='GPU'
        sc.cycles.samples=5
        sc.cycles.use_denoising=True
        sc.render.resolution_x=768
        sc.render.resolution_y=432
        sc.render.use_persistent_data=True
        sc.render.image_settings.file_format='PNG'
        sc.render.image_settings.color_mode='RGB'
        sc.render.filepath=str(here/'reel'/f'{idx}_####')
        bpy.ops.render.render(animation=True)
(here/'playback_report.json').write_text(json.dumps(result,indent=2))
