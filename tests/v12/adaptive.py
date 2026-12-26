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
pv=a.live.preview
def advance(test,limit=14):
    t0=time.monotonic(); track=[]
    while time.monotonic()-t0<limit:
        pause=pv.poll()
        ctx.view_layer.update()
        if not track or track[-1][0]!=p.preview_level:
            track.append([p.preview_level,round(time.monotonic()-t0,3)])
        if test():
            print('TIMELINE',track,flush=True)
            return track
        time.sleep(pause)
    raise RuntimeError((pv.job,pv.message,pv.failure))
def refine():
    return advance(lambda:p.preview_level==int(sc.ac_refine) and a.snapshot(o)==p.snapshot)
bpy.ops.mesh.primitive_torus_add(major_radius=4,minor_radius=1.17,rotation=(1.35,.2,0))
src=ctx.object;act('MODEL');o=ctx.object;p=o.ac_cloud
refine()
p.warp_gain=.63
track=refine()
assert [v[0] for v in track][-3:][1:]==[160,320]
p.billow_seed=88
for i in range(15):
    p.cell_gain=1.+i*.04
    pv.poll();time.sleep(.04)
refine()
from types import SimpleNamespace
args=SimpleNamespace(**{k:getattr(p,k) for k in pv.fields+a.E.NOISE_FIELDS+a.E.MESH_FIELDS})
args.preview='320'
assert p.key==a.E.plan(args,None,True,a.geometry.packet(p))[2]
p.quality='256';p.micro_scale=1.3;pv.poll()
act('BAKE')
path=o.data.filepath
for i in range(12):pv.poll();time.sleep(.05)
assert o.data.filepath==path and p.stage=='BAKED'
sc.ac_adaptive=False
p.cell_on=False
advance(lambda:p.snapshot==a.snapshot(o))
assert p.preview_level==160
sc.ac_adaptive=True
p.surface='SHELL'
refine()
act('NOISE_RESET');assert p.cell_on and p.warp_gain==1
act('NEW');o=ctx.object;p=o.ac_cloud
assert not p.outline
act('EDIT');h=a.handles(o)[0];a.select(ctx,h)
for i in range(6):
    h.location.z+=.13
    pv.poll();time.sleep(.03)
refine()
assert ctx.object==h
act('RESET');act('BAKE')
a.unregister()
print('ADAPT_PASS')
