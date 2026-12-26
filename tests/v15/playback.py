"""Check native playback with the add-on disabled. Render only when asked."""
import json
import math
import sys
from pathlib import Path

import bpy
import openvdb as v

here=Path(__file__).resolve().parent
root=here.parents[1]
dest=Path(sys.argv[sys.argv.index('--output')+1]).resolve() if '--output' in sys.argv else root/'Studio15'
bpy.ops.wm.open_mainfile(filepath=str(dest/'Timeline.blend'),load_ui=False,use_scripts=False)
ctx=bpy.context
sc=ctx.scene
ob=ctx.object
assert not hasattr(ob,'ac_cloud')
assert ob.data.is_sequence and ob.data.users==7 and ob.data.filepath.startswith('//')
assert ob.data.frame_duration==96 and ob.data.sequence_mode=='REPEAT'
keys=set()
directions=[]
sun=next(o for o in sc.objects if o.type=='LIGHT' and o.data.type=='SUN')
for i in range(1,98):
    sc.frame_set(i)
    directions.append(sun.matrix_world.col[2].to_3d().normalized())
    ev=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
    ev.grids.load()
    assert {g.name for g in ev.grids}=={'density','sunlight'} and not ev.grids.error_message
    file=Path(bpy.path.abspath(ev.grids.frame_filepath)).resolve()
    assert file.is_relative_to(dest) and file.name==f'Cloud_{(i-1)%96+1:05d}.vdb'
    meta=v.readAllGridMetadata(str(file))
    assert meta[0]['recipe']==meta[1]['recipe']
    keys.add(meta[0]['recipe'])
assert len(keys)==96
max_step=max(math.degrees(a.angle(b)) for a,b in zip(directions,directions[1:]))
assert max_step<6. and (directions[0]-directions[-1]).length<1e-5,max_step
(here/'playback_report.json').write_text(json.dumps(dict(status='PASS',frames=len(keys),users=ob.data.users,
                                                          repeat=True,max_sun_angle=max_step),indent=2))
print('PLAYBACK PASS',len(keys),flush=True)
if '--render' in sys.argv or '--stills' in sys.argv:
    gpu=ctx.preferences.addons['cycles'].preferences
    gpu.compute_device_type='CUDA'
    gpu.get_devices()
    for d in gpu.devices:d.use=d.type=='CUDA'
    sc.render.engine='CYCLES'
    sc.cycles.device='GPU'
    sc.cycles.use_denoising=True
    sc.cycles.samples=8 if '--render' in sys.argv else 16
    sc.render.use_persistent_data=True
    sc.render.image_settings.file_format='PNG'
    sc.render.image_settings.color_mode='RGB'
    if '--render' in sys.argv:
        sc.render.filepath=str(dest/'renders'/'frame_####')
        bpy.ops.render.render(animation=True)
    else:
        for f in (1,25,49,73):
            sc.frame_set(f)
            sc.render.filepath=str(dest/'stills'/f'frame_{f:04d}.png')
            bpy.ops.render.render(write_still=True)
