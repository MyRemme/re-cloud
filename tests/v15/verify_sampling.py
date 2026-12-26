"""Timeline inputs, VDB fields, resume, invalidation and frame restoration in factory Blender."""
import hashlib
import json
import math
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import bpy
import numpy as np
import openvdb as v

here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a

ctx=bpy.context
sc=ctx.scene
act=lambda code:a.run(ctx,code)
j=a.sequence.job
checks={}

def passed(case,value=True):
    checks[case]=value
    print('PASS',case,value,flush=True)

def cursor():
    return (sc.frame_current,sc.frame_subframe,sc.frame_start,sc.frame_end,
            ctx.view_layer.objects.active.name,tuple(sorted(o.name for o in ctx.selected_objects)))

def finish(limit=None):
    was=cursor()
    deadline=time.monotonic()+60
    while j.active and (limit is None or j.n<limit):
        assert time.monotonic()<deadline,j.status
        j.poll(ctx)
        assert cursor()==was,(cursor(),was)
        if not j.indexing:time.sleep(.003)

def key(obj,prop,frame,value):
    setattr(obj,prop,value)
    obj.keyframe_insert(data_path=prop,frame=frame)

def shot():
    act('SEQ_START')
    finish()
    assert ctx.object.data.is_sequence and not j.active,j.status
    return j.dest

def signature(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def grids(path):
    return {g.name:g for g in v.readAll(str(path))[0]}

def arrays(path,dims):
    out={}
    for name,grid in grids(path).items():
        arr=np.empty(dims,np.float32)
        grid.copyToArray(arr)
        out[name]=arr
    return out

def profile(tmp):
    act('NEW')
    ob=ctx.object
    p=ob.ac_cloud
    assert p.seq_sample=='FIXED'
    act('ART_盛夏积云')
    act('FX_ADD')
    act('FX_WIND')
    act('EDIT')
    p.seq_sample='SCENE'
    p.begin,p.end=4,11
    p.seq_res='96'
    p.loop=False
    sun=sc.ac_sun=bpy.data.objects['Light']
    sun.data.type='SUN'
    p.follow_sun=True
    region=p.regions[0]
    region.kind='消散'
    region.amount=.85
    handle=a.handles(ob)[0]
    loc=handle.location.copy()
    for frame,ratio in ((4,0.),(11,1.)):
        key(p,'density',frame,.64+ratio)
        key(p,'shear',frame,.05+.18*ratio)
        key(region.target,'location',frame,(-6+12*ratio,0,0))
        key(p.wind_object,'rotation_euler',frame,(0,math.pi/2,ratio))
        key(sun,'rotation_euler',frame,(.7,.6,ratio*2.))
        key(handle,'location',frame,(loc.x,loc.y,loc.z+ratio))
    sc.frame_set(20,subframe=.375)
    start=cursor()
    before=ob.data
    act('SEQ_START')
    act('SEQ_CANCEL')
    assert cursor()==start and ob.data==before and not j.active and j.samples is None
    passed('cancel_sampling')
    act('SEQ_START')
    finish(limit=3)
    partial=j.dest
    assert j.n==3 and not (partial/'sequence.json').exists()
    act('SEQ_CANCEL')
    assert cursor()==start and ob.data==before and not j.active and j.worker.proc is None
    folder=shot()
    assert folder==partial and j.hits>=3 and cursor()==start
    assert ob.data.frame_start==4 and ob.data.frame_duration==8 and ob.data.sequence_mode=='EXTEND'
    passed('resume_sampled',j.hits)
    records=json.loads((folder/'sequence.json').read_text())['frames']
    old_hashes=[]
    for n in range(8):
        frame=4+n
        sc.frame_set(frame)
        params={k:getattr(p,k) for k in a.live.Preview.fields+a.E.NOISE_FIELDS+a.E.MESH_FIELDS+a.E.LIGHT_FIELDS}
        direction=(ob.matrix_world.to_3x3().inverted() @ sun.matrix_world.col[2].to_3d()).normalized()
        params.update(preview='96',weather=a.weather.capture(p,ob,sc),azimuth=math.atan2(direction.y,direction.x),
                      elevation=math.asin(direction.z))
        # Compare against the unrounded quaternion-derived sun direction used for baking.
        assert np.allclose(a.live.sun_angles(ob,sun),(params['azimuth'],params['elevation']),atol=1e-6)
        params['azimuth'],params['elevation']=a.live.sun_angles(ob,sun)
        recipe=a.E.plan(SimpleNamespace(**params),a.controls(ob),True)
        file=folder/a.sequence.frame_name(n+1)
        assert records[n]['key']==recipe[2],(frame,records[n]['key'],recipe[2])
        assert hashlib.blake2b(file.read_bytes(),digest_size=32).hexdigest()==records[n]['blake2b']
        old_hashes.append(signature(file))
        ref,_=a.E.bake(recipe,tmp/'reference',True)
        want=arrays(ref,recipe[0]['dims'])
        got=arrays(file,recipe[0]['dims'])
        assert set(got)=={'density','sunlight'} and all(np.array_equal(got[k],want[k]) for k in got)
        if n in (0,7):
            assert abs(p.density-(.64 if n==0 else 1.64))<1e-5
        ev=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
        ev.grids.load()
        assert Path(ev.grids.frame_filepath).name==file.name
    passed('sampled_matches_direct_fields',len(old_hashes))
    sc.frame_set(20,subframe=.375)
    act('PREVIEW')
    act('SEQ_LOAD')
    assert j.dest==folder and j.hits==8 and cursor()==start
    passed('sampled_loading')
    act('PREVIEW')
    # An isolated changed key should only recompute one frame.
    for frame in (4,5,6,7,8,9,10,11):
        key(p,'light',frame,p.light)
    sc.frame_set(20,subframe=.375)
    key(p,'light',8,.24)
    sc.frame_set(20,subframe=.375)
    try:act('SEQ_LOAD')
    except ValueError:pass
    else:raise AssertionError('stale take accepted after keyframe edit')
    changed=shot()
    assert changed!=folder and j.hits==7,(j.status,folder,changed)
    assert old_hashes==[signature(folder/a.sequence.frame_name(n+1)) for n in range(8)]
    assert cursor()==start
    passed('one_changed_key_preserves_old_take',j.hits)
    act('PREVIEW')
    original=ob.data
    p.seed+=1
    act('SEQ_START')
    finish(limit=2)
    p.seed+=1
    finish()
    assert ob.data==original and '未替换' in j.status,j.status
    passed('changed_during_bake')
    act('SEQ_START')
    finish(limit=2)
    sc.frame_set(6,subframe=.25)
    finish()
    assert ob.data.is_sequence and (sc.frame_current,sc.frame_subframe)==(6,.25),j.status
    passed('scrub_during_bake')
    sc.frame_set(20,subframe=.375)
    act('PREVIEW')
    source=ob.data
    key(p,'end',4,11)
    key(p,'end',7,15)
    sc.frame_set(20,subframe=.375)
    try:shot()
    except ValueError as exc:print('EXPECTED',str(exc))
    else:raise AssertionError('animated end frame accepted')
    assert not j.active and j.samples is None and cursor()==start and ob.data==source
    passed('restore_after_sampling_error')

def model(tmp):
    cube=bpy.data.objects['Cube']
    sc.ac_hide_source=True
    a.select(ctx,cube)
    act('MODEL')
    ob=ctx.object
    p=ob.ac_cloud
    act('FX_MOTION')
    p.seq_sample='DEFORM'
    p.begin,p.end,p.seq_res=2,6,'96'
    p.wind_speed=p.drift=p.rise=p.roll=p.growth=p.fade=0.
    p.stretch=p.shear=p.gust=p.swirl=0.
    p.turbulence=.2
    p.fidelity=1
    p.loop=False
    p.follow_sun=False
    cube.shape_key_add(name='Basis')
    shape=cube.shape_key_add(name='Taper')
    for vtx in shape.data:
        if vtx.co.z>0:
            vtx.co.z+=1.5
            vtx.co.x*=.45
    bevel=cube.modifiers.new('Animated bevel','BEVEL')
    bevel.segments=3
    bpy.ops.mesh.primitive_cube_add(size=.9)
    operand=ctx.object
    a.select(ctx,ob)
    p.bool_add_obj=operand
    act('BOOL_ADD')
    p.booleans[0].op='SUBTRACT'
    for frame,ratio in ((2,0.),(6,1.)):
        key(shape,'value',frame,ratio)
        key(bevel,'width',frame,.02+.14*ratio)
        key(cube,'location',frame,(8*ratio,0,0))
        key(operand,'location',frame,(8*ratio-.4+ratio,0,.3))
    sc.frame_set(13,subframe=.625)
    before=cursor()
    outline=p.outline
    boolean=p.booleans[0].outline
    old_matrix=ob.matrix_world.copy()
    was_meshes=len(bpy.data.meshes)
    assert '当前帧' in act('SEQ_ESTIMATE')
    folder=shot()
    assert cursor()==before
    assert p.outline==outline and p.booleans[0].outline==boolean and old_matrix==ob.matrix_world
    assert len(bpy.data.meshes)==was_meshes
    assert a.geometry.is_hidden(cube,ctx.view_layer)
    bounds=[]
    for n in range(5):
        grid=grids(folder/a.sequence.frame_name(n+1))['density']
        lo,hi=grid.evalActiveVoxelBoundingBox()
        lo=np.array(grid.transform.indexToWorld(lo))
        hi=np.array(grid.transform.indexToWorld(hi))
        bounds.append((lo,hi))
    print('model bounds',bounds)
    assert bounds[-1][0][0]-bounds[0][0][0]>7.5
    assert bounds[-1][1][2]-bounds[0][1][2]>1.2
    assert all(1.5<hi[0]-lo[0]<2.5 for lo,hi in bounds)
    passed('shape_keys_translation_modifiers',len(bounds))
    act('PREVIEW')
    assert shot()==folder and j.hits==5
    passed('deformed_cache_reuse')
    act('PREVIEW')
    p.booleans[0].enabled=False
    assert shot()!=folder and j.hits==0
    for n in (1,3,5):
        current=grids(j.dest/a.sequence.frame_name(n))['density']
        old=grids(folder/a.sequence.frame_name(n))['density']
        assert current.activeVoxelCount()>old.activeVoxelCount()
    passed('animated_boolean')
    act('PREVIEW')
    original=ob.data
    p.source=None
    try:act('SEQ_START')
    except ValueError:pass
    else:raise AssertionError('missing source accepted')
    assert cursor()==before and ob.data==original and not j.active
    passed('missing_source')

a.register()
try:
    with tempfile.TemporaryDirectory() as td:
        tmp=Path(td)
        sc.ac_cloud.folder=td
        sc.ac_cloud.preview='96'
        sc.ac_live=False
        profile(tmp)
        model(tmp)
finally:
    a.unregister()
(here/'sampling_report.json').write_text(json.dumps(checks,indent=2))
print('SAMPLING PASS',len(checks))
