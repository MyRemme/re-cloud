"""Exercise the packaged solver and child process inside factory Blender."""
import sys,time,tempfile,json,hashlib
from pathlib import Path
import bpy,numpy as np,openvdb as v
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a
a.register()
ctx=bpy.context
sc=ctx.scene
act=lambda code:a.run(ctx,code)
j=a.sequence.job
def wait(limit):
    deadline=time.monotonic()+90
    while j.active and j.n<limit:
        assert time.monotonic()<deadline,'timeout'
        j.poll(ctx)
        time.sleep(.003)
    print(j.n,j.status,j.reuses,flush=True)

def signature(path):
    grids,_=v.readAll(str(path))
    return {g.name:(g['recipe'],g.activeVoxelCount(),tuple(g.transform.indexToWorld((0,0,0)))) for g in grids}
stats={}
with tempfile.TemporaryDirectory() as tmp:
    sc.ac_cloud.folder=tmp
    act('NEW')
    ob=ctx.object
    p=ob.ac_cloud
    act('ART_盛夏积云')
    p.seq_res='96'
    p.begin=7
    p.end=256
    p.loop=True
    act('SEQ_ESTIMATE')
    act('SEQ_START')
    wait(8)
    dest=j.dest
    assert j.n==8
    act('SEQ_CANCEL')
    assert not j.active and j.worker.proc is None
    print('Cancelled OK')
    t=time.monotonic()
    act('SEQ_START')
    wait(251)
    assert j.n==250 and j.hits>=8 and not j.active and j.reuses>500
    stats.update(count=j.n,resumed=j.hits,time=round(time.monotonic()-t,3),pool_hits=j.reuses,bytes=j.written)
    assert ob.data.is_sequence and ob.data.frame_start==7 and ob.data.frame_duration==250
    assert ob.data.sequence_mode=='REPEAT'
    seen=[]
    for frame in [7,8,130,256,257]:
        sc.frame_set(frame)
        ctx.view_layer.update()
        ev=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
        ev.grids.load()
        print('Frame',frame,ev.grids.frame_filepath,ev.grids.error_message,flush=True)
        assert len(ev.grids)==2 and not ev.grids.error_message
        seen.append(Path(bpy.path.abspath(ev.grids.frame_filepath)).name)
    assert seen==[a.sequence.frame_name(i) for i in (1,2,124,250,1)]
    stats['playback']=seen
    assert len(set(signature(path)['density'][0] for path in dest.glob('*.vdb')))==250
    assert a.weather.capture(p,ob,sc,7)==a.weather.capture(p,ob,sc,257)
    act('PREVIEW')
    act('SEQ_LOAD')
    assert ob.data.is_sequence
    p.wind_speed+=.1
    assert Path(a.sequence.describe(ctx,ob)['folder'])!=dest
    stats['status']='PASS'
    print(stats)
    (here/'animation_report.json').write_text(json.dumps(stats,indent=2))
    ob.data.grids.unload()
    bpy.data.objects.remove(ob,do_unlink=True)
a.unregister()
