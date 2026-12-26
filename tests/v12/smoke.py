import sys,bpy,time,json,os
from pathlib import Path
t=Path(__file__).resolve().parent
r=t.parents[1]
if '--installed' in sys.argv:sys.path.insert(0,str(Path(os.environ['APPDATA'])/'Blender Foundation/Blender/5.2/scripts/addons'))
else:sys.path.insert(0,str(r))
import aurelia_clouds as a
a.register()
ctx=bpy.context;sc=ctx.scene
sc.ac_cloud.folder=str(t/'cache')
def act(code):
    s=time.monotonic()
    assert bpy.ops.aurelia.cloud(action=code)=={'FINISHED'}
    ctx.view_layer.update()
    print('OP',code,round(time.monotonic()-s,3),flush=True)
act('NEW')
print('new',ctx.object.ac_cloud.snapshot)
bpy.ops.mesh.primitive_torus_add(major_radius=4,minor_radius=1.15)
src=ctx.object
act('MODEL')
o=ctx.object;p=o.ac_cloud
print('mesh',o.name,p.outline,p.source,p.mesh_span,p.surface,o.dimensions)
p.quality='256'
act('BAKE');act('EXPORT')
act('RECAPTURE')
act('VISIBILITY')
bpy.ops.mesh.primitive_plane_add()
act('MODEL');print(ctx.object.ac_cloud.surface)
a.unregister()
