"""Exercise batch boundaries, resume, playback, and worker faults with real VDBs."""
import json
import sys
import tempfile
import time
from pathlib import Path

import bpy

here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a

ctx=bpy.context
sc=ctx.scene
j=a.sequence.job
act=lambda code:a.run(ctx,code)
report={}


def finish(limit=None):
    deadline=time.monotonic()+120
    while j.active and (limit is None or j.n<limit):
        assert time.monotonic()<deadline,j.status
        j.poll(ctx)
        if not j.indexing:time.sleep(.003)
    print(j.status,flush=True)


def run(tmp):
    sc.ac_live=False
    sc.ac_cloud.preview='96'
    sc.ac_cloud.folder=str(tmp)
    act('NEW')
    ob=ctx.object
    p=ob.ac_cloud
    cwd=Path.cwd()
    p.seed=13
    sc.ac_live=True
    sc.ac_adaptive=False
    deadline=time.monotonic()+30
    while p.snapshot!=a.snapshot(ob):
        assert time.monotonic()<deadline,a.live.preview.message
        a.live.preview.poll()
        time.sleep(.015)
    a.live.preview.stop()
    sc.ac_live=False
    assert Path(ob.data.filepath).is_relative_to(tmp)
    p.quality='256'
    act('SEQ_STILL')
    finish()
    assert p.stage=='BAKED' and a._baked_vdb_valid(ob,p) and Path.cwd()==cwd
    report['unicode_live_still']=True
    act('ART_盛夏积云')
    act('FX_GRAPH')
    act('FX_ADD')
    r=p.regions[0].target
    for f,x in ((100,-6),(226,6),(352,-6)):
        r.location.x=x
        r.keyframe_insert('location',frame=f)
    p.seq_sample='SCENE'
    p.seq_res='64'
    p.begin,p.end=100,351
    sc.frame_set(44,subframe=.875)
    act('SEQ_START')
    # Force disk spill in the test without needing a 10,000-frame sequence.
    j.samples.stream.rollover()
    stream=j.samples.stream
    finish(20)
    partial=j.dest
    act('SEQ_CANCEL')
    assert stream.closed and j.samples is None and not j.worker.proc
    assert (sc.frame_current,sc.frame_subframe)==(44,.875)
    act('SEQ_START')
    finish()
    assert j.dest==partial and j.n==252 and j.hits>=20 and ob.data.is_sequence
    report['cancel_hits']=j.hits
    for frame in (99,100,131,132,351,352):
        sc.frame_set(frame)
        ev=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
        ev.grids.load()
        assert sorted(g.name for g in ev.grids)==['density','sunlight']
        assert Path(ev.grids.frame_filepath).name==a.sequence.frame_name((frame-100)%252+1)
    report['frames']=j.n
    act('PREVIEW')
    initial=ob.data
    files=[partial/a.sequence.frame_name(i+1) for i in range(252)]
    times=[f.stat().st_mtime_ns for f in files]
    bad=(0,30,31,32,63,64,129,250,251)
    for i in bad:
        if i%3==0:
            files[i].unlink()
        elif i%3==1:
            files[i].write_bytes(files[i].read_bytes()[:128])
        else:
            files[i].write_bytes(files[1].read_bytes())
    try:act('SEQ_LOAD')
    except ValueError as exc:assert '100' in str(exc)
    else:raise AssertionError('broken sequence accepted')
    assert ob.data==initial and all(files[i].stat().st_mtime_ns==t for i,t in enumerate(times) if i not in bad)
    act('SEQ_START')
    finish()
    assert j.hits==252-len(bad) and ob.data.is_sequence,j.status
    assert all(files[i].stat().st_mtime_ns==t for i,t in enumerate(times) if i not in bad)
    report['untouched']=j.hits
    report['repaired']=len(bad)
    act('PREVIEW')
    act('SEQ_LOAD')
    assert j.hits==252 and ob.data.is_sequence
    report['verified']=j.hits
    act('PREVIEW')
    # Prevent loading a frame that disappeared after the worker checked it.
    initial=ob.data
    j.start(ctx,ob,loading=True)
    finish(limit=32)
    files[0].unlink()
    try:finish()
    except ValueError as exc:assert 'Cloud_00001' in str(exc)
    else:raise AssertionError('late deletion accepted')
    assert not j.active and j.worker.proc is None and ob.data==initial
    report['late_deletion']=True
    act('SEQ_START')
    finish()
    assert j.hits==251
    act('PREVIEW')
    # Close our own isolated worker and verify the next job can start cleanly.
    initial=ob.data
    p.seed+=1
    act('SEQ_START')
    finish(1)
    proc=j.worker.proc
    proc.terminate()
    proc.wait(timeout=10)
    try:finish()
    except (RuntimeError,OSError):pass
    else:raise AssertionError('worker failure ignored')
    assert not j.active and j.worker.proc is None and j.samples is None and ob.data==initial
    p.seed-=1
    act('SEQ_LOAD')
    assert ob.data.is_sequence and j.hits==252
    report['after_worker_exit']=True
    assert Path.cwd()==cwd
    report['status']='PASS'


a.register()
try:
    with tempfile.TemporaryDirectory(prefix='re_cloud_动画_') as td:run(Path(td))
finally:
    a.unregister()
(here/'long_report.json').write_text(json.dumps(report,indent=2))
print('LONG PASS',report)
