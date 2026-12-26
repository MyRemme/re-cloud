"""Check rendered field differences, live worker, profile library, layout and shared USD-free VDBs."""
import sys,time,tempfile,json,hashlib,math
from pathlib import Path
import bpy,numpy as np,openvdb as v
from mathutils import Vector
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a
a.register()
ctx=bpy.context
sc=ctx.scene
sp=sc.ac_cloud
act=lambda code:a.run(ctx,code)
checks={}
tmp=tempfile.TemporaryDirectory()
sp.folder=tmp.name
sp.preview='96'
act('NEW')
ob=ctx.object
p=ob.ac_cloud
driver=a.device.Driver()
def field(frame=60):
    w=a.weather.capture(p,ob,sc,frame)
    recipe=a.E.plan(p,a.controls(ob),True,a.geometry.packet(p),w)
    path,_=a.E.bake(recipe,Path(tmp.name),True,device_factory=lambda:driver)
    grid=v.read(str(path),'density')
    arr=np.empty(recipe[0]['dims'],np.float32)
    grid.copyToArray(arr)
    assert arr.max()>0
    return arr,grid.transform.indexToWorld((0,0,0))
for name in a.weather.ART:
    act('ART_'+name)
    print(name,field()[0].max())
checks['art']=len(a.weather.ART)
act('ART_盛夏积云')
for name in a.weather.MOVES:
    p.motion=name
    act('FX_MOTION')
    x,origin=field(1)
    y,dest=field(89)
    assert origin!=dest or not np.array_equal(x,y),name
    if p.loop:assert np.array_equal(x,field(251)[0])
checks['motions']=len(a.weather.MOVES)
for key in a.weather.PROFILES:
    p.height_style=key
    act('FX_HEIGHT')
    field()
checks['profiles']=len(a.weather.PROFILES)
act('ART_盛夏积云')
baseline=field()[0]
act('FX_GRAPH')
mapping=p.curve_tree.nodes['密度'].mapping
mapping.curves[0].points.new(.42,.3)
mapping.update()
a0=field()[0]
assert (abs(a0-baseline)).sum()>0
points=a.weather.graph_points(p)
assert len(points[0])==6
act('FX_COPY')
act('FX_GRAPH')
assert not p.curve_tree
act('FX_PASTE')
assert len(a.weather.graph_points(p)[0])==6
assert np.allclose(field()[0],a0)
act('ART_盛夏积云')
checks['graph']=True
act('FX_ADD')
it=p.regions[0]
it.target.empty_display_size=p.width*.31
ctx.view_layer.update()
for kind in a.weather.KINDS:
    it.kind=kind
    it.amount=1.5
    arr,_=field()
    delta=float(abs(arr-baseline).sum()/baseline.sum())
    assert delta>0,kind
    checks[kind]=round(delta,6)
act('FX_REMOVE')
act('FX_WIND')
ctx.view_layer.update()
w=a.weather.capture(p,ob,sc)
p.wind_object.rotation_euler.z+=1.
ctx.view_layer.update()
assert a.weather.capture(p,ob,sc)['dir']!=w['dir']
checks['wind_controller']=True
act('FX_COPY')
p.height=.33
act('FX_PASTE')
assert p.height>1
p.lock_shape=True
act('FX_DICE')
assert p.height==1.25
act('FX_FAV')
assert p.art in sp.favorites
checks['locks_clipboard']=True
driver.close()
act('NEW')
ob.select_set(True)
act('FX_BATCH')
checks['batch']=True
preview=a.live.preview
sc.ac_refine='256'
for f in (4,14):
    sc.frame_set(f)
    start=time.monotonic()
    while time.monotonic()-start<12:
        preview.poll()
        if ctx.object.ac_cloud.snapshot==a.snapshot(ctx.object) and ctx.object.ac_cloud.preview_level==256:break
        time.sleep(.025)
    else:raise RuntimeError(preview.message)
preview.stop()
checks['live_scrub']=True
a.select(ctx,bpy.data.objects['Cube'])
act('MODEL')
model=ctx.object
model.ac_cloud.quality='256'
act('FX_MOTION')
act('FX_GRAPH')
act('SEQ_STILL')
j=a.sequence.job
start=time.monotonic()
while j.active and time.monotonic()-start<30:
    j.poll(ctx)
    time.sleep(.01)
assert model.ac_cloud.stage=='BAKED',j.status
assert a._baked_vdb_valid(model,model.ac_cloud)
checks['mesh_graph_background']=True
act('SEQ_STILL')
act('SEQ_CANCEL')
assert not j.active and j.worker.proc is None
checks['cancel_still']=True
sc.camera=None
sp.sea_count=12
sp.sea_thickness=0
sp.sea_height=3
sp.sea_motion=True
sp.sea_shape_near='Peak_1'
sp.sea_lod_near=200
sp.sea_lod_mid=300
bpy.ops.curve.primitive_bezier_circle_add(radius=42)
src=ctx.object
sp.sea_path=src
sp.sea_spread=0
def sea(mode,layer):
    sp.sea_distribution=mode
    sp.sea_layer=layer
    print(act('SEA_GENERATE'))
    col=next(c for c in sc.collection.children if c.get('ac_layer')==layer)
    vols=[o for o in col.objects if o.type=='VOLUME']
    assert len(vols)==12 and len({o.data for o in vols})<=8
    assert all(o.ac_cloud.profile=='Peak_1' for o in vols)
    return vols
vols=sea('曲线',1)
assert all(40<o.location.xy.length<44 for o in vols)
before=[tuple(o.location) for o in vols]
vols=sea('曲线',1)
assert [tuple(o.location) for o in vols]==before
a.select(ctx,vols[0])
act('SEA_LOCAL')
assert tuple(vols[0].location)!=before[0]
assert before[1:]==[tuple(o.location) for o in vols[1:]]
root=vols[0].parent
x=root.location.x
sc.frame_set(48)
assert abs(root.location.x-x)>.1
checks['path_layer_local_motion']=True
vols=sea('区域',2)
assert all(o.location.xy.length<43 for o in vols)
bpy.ops.mesh.primitive_plane_add(size=80,location=(0,0,9))
sp.sea_path=ctx.object
vols=sea('地表',3)
assert all(abs(o.location.z-12)<.01 for o in vols)
assert len([c for c in sc.collection.children if c.get('ac_layer')])==3
sp.sea_layer=1
act('SEA_READ')
assert sp.sea_distribution=='曲线' and sp.sea_path==src
checks['layer_recall']=True
checks['terrain_area']=True
sc.camera=bpy.data.objects['Camera']
sc.camera.location=(0,-60,20)
sc.camera.rotation_euler=(Vector((0,0,2))-sc.camera.location).to_track_quat('-Z','Y').to_euler()
ctx.view_layer.update()
sp.sea_frustum=True
vols=sea('自由',4)
from bpy_extras.object_utils import world_to_camera_view
hits=0
for o in vols:
    x,y,z=world_to_camera_view(sc,sc.camera,o.location)
    hits+=int(0<=x<=1 and 0<=y<=1 and z>0)
assert hits>=6,hits
checks['frustum_hits']=hits
act('SEA_CLEAR')
assert not any(c.get('ac_cloud_sea') for c in sc.collection.children)
a.unregister()
tmp.cleanup()
print(checks)
(here/'features_report.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf8')
