"""Make a self-contained animated lighting/wind example in a separate directory."""
import json
import sys
import time
from pathlib import Path

import bpy
from mathutils import Vector

here=Path(__file__).resolve().parent
root=here.parents[1]
sys.path.insert(0,str(root))
import aurelia_clouds as a

dest=Path(sys.argv[sys.argv.index('--output')+1]).resolve() if '--output' in sys.argv else root/'Studio15'
target=dest/'Timeline.blend'
if target.exists():
    raise FileExistsError('当前示例已存在。可用 --output 指定新的生成目录。')
template=root/'Studio14'/'Summer.blend'
if not template.is_file():
    raise FileNotFoundError('请先运行 tests/v14/showcases.py -- --only Summer')
dest.mkdir(exist_ok=True,parents=True)
a.register()
bpy.ops.wm.open_mainfile(filepath=str(template),load_ui=False,use_scripts=False)
ctx=bpy.context
sc=ctx.scene
sc.ac_live=False
ob=ctx.object
assert ob.type=='VOLUME' and ob.ac_cloud.is_cloud and ob.data.is_sequence
copies=[o for o in sc.objects if o!=ob and o.data==ob.data]
assert len(copies)==6
p=ob.ac_cloud
p.seq_sample='SCENE'
p.begin=sc.frame_start=1
p.end=sc.frame_end=96
p.seq_res='256'
p.loop=True
p.follow_sun=True
p.palette='high'
p.gain=1.0
p.roll=1.1
p.swirl=.16
sc.render.fps=24
sc.render.fps_base=1
sc.ac_cloud.folder=str(dest/'CloudBakes')
sun=sc.ac_sun=next(o for o in sc.objects if o.type=='LIGHT' and o.data.type=='SUN')
sun.rotation_mode='QUATERNION'
sun.name='日照方向 · 逐帧采样'
a.run(ctx,'FX_ADD')
region=p.regions[0]
region.kind='风场'
region.soft=.85
region.amount=1.65
region.direction=.1
target_obj=region.target
target_obj.name='阵风范围 · 逐帧采样'
target_obj.empty_display_size=p.width*.27
for f,axis,x,y,light in [
    (1, (-.93,.20,.48), -7,0,.91),
    (25,(-.14,-.30,.92),0,-1.2,.68),
    (49,(.93,.20,.48),7,0,.91),
    (73,(.03,.71,.85),0,1.2,.99),
    (97,(-.93,.20,.48),-7,0,.91),
]:
    # The sun has no roll. Use the shortest arc from +Z so quaternion signs
    # stay continuous across the full circuit, including the final quarter.
    sun.rotation_quaternion=Vector((0,0,1)).rotation_difference(Vector(axis).normalized())
    sun.keyframe_insert(data_path='rotation_quaternion',frame=f)
    target_obj.location=(x,y,.4)
    target_obj.keyframe_insert(data_path='location',frame=f)
    p.light=light
    p.keyframe_insert(data_path='light',frame=f)
ob.name='逐影流云 · 主云'
sc.frame_set(1)
ctx.view_layer.update()
a.run(ctx,'SEQ_START')
j=a.sequence.job
start=time.monotonic()
while j.active:
    assert time.monotonic()-start<300
    j.poll(ctx)
    time.sleep(.003)
assert ob.data.is_sequence and ob.data.frame_duration==96 and j.n==96,j.status
assert sc.frame_current==1
old=copies[0].data
for bg in copies:
    bg.data=ob.data
    bg.ac_cloud.is_cloud=False
if not old.users:bpy.data.volumes.remove(old)
assert ob.data.users==7
ob.data.filepath='//'+(j.dest/a.sequence.frame_name(1)).relative_to(dest).as_posix()
sc.ac_cloud.folder='//CloudBakes/'
sc.render.filepath='//Frames/Timeline_'
sc.render.resolution_x=960
sc.render.resolution_y=540
sc.render.resolution_percentage=100
sc.cycles.samples=16
sc.eevee.volumetric_tile_size='2'
a.select(ctx,ob)
ctx.preferences.filepaths.save_version=0
bpy.ops.wm.save_as_mainfile(filepath=str(target),relative_remap=False)
(here/'demo_report.json').write_text(json.dumps(dict(status='PASS',volume_users=ob.data.users,
    seed=p.seed,seconds=round(time.monotonic()-start,3),frames=j.n,bytes=j.written,mode=p.seq_sample),indent=2))
print('DEMO PASS',target,j.status,flush=True)
a.unregister()
