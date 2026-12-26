"""Alternate release ZIPs on the same GPU. Call with system Python and blender.exe."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile
from types import SimpleNamespace

here=Path(__file__).resolve().parent
root=here.parents[1]


def run_in_blender(version, iteration):
    import bpy
    import numpy as np
    import openvdb as v
    with tempfile.TemporaryDirectory() as td:
        tmp=Path(td)
        archive=(root/'re-cloud-1.4.0.zip' if version=='1.4.0' else here/'fixtures/re_cloud_1.5.0.zip')
        with zipfile.ZipFile(archive) as z:z.extractall(tmp)
        sys.path.insert(0,td)
        import aurelia_clouds as a
        a.register()
        assert Path(a.__file__).resolve().is_relative_to(tmp)
        ctx=bpy.context
        sc=ctx.scene
        p=sc.ac_cloud
        sc.ac_live=False
        dev=a.device.Driver()
        stats={}
        try:
            for mode in ('static','wind'):
                p.weather_on=p.animate=(mode=='wind')
                for level in (96,160,256,320):
                    times=[]
                    for f in range(1,10):
                        data={k:getattr(p,k) for k in a.live.Preview.fields+a.E.NOISE_FIELDS+a.E.LIGHT_FIELDS}
                        data['weather']=a.weather.capture(p,None,sc,f)
                        data['preview']=str(level)
                        recipe=a.E.plan(SimpleNamespace(**data),None,True)
                        t=time.perf_counter()
                        path,_=a.E.bake(recipe,tmp,True,True,lambda:dev)
                        times.append(round(1000*(time.perf_counter()-t),3))
                    sig={}
                    for grid in v.readAll(str(path))[0]:
                        arr=np.empty(recipe[0]['dims'],np.float32)
                        grid.copyToArray(arr)
                        sig[grid.name]=hashlib.sha256(arr.tobytes()).hexdigest()
                    stats[mode+str(level)]=dict(runs=times,hash=sig,dims=recipe[0]['dims'])
        finally:
            dev.close()
        print('BAKE MEDIANS',version,{k:round(statistics.median(v['runs'][1:]),2) for k,v in stats.items()},flush=True)
        sc.ac_cloud.folder=str(tmp/'sequence')
        sc.ac_cloud.preview='96'
        a.run(ctx,'NEW')
        ob=ctx.object
        p=ob.ac_cloud
        p.begin,p.end=1,48
        p.seq_res='160'
        job=a.sequence.job
        modes=['FIXED','SCENE'] if hasattr(p,'seq_sample') else ['FIXED']
        for mode in modes:
            if hasattr(p,'seq_sample'):p.seq_sample=mode
            times=[]
            for repeat in (False,True):
                t=time.perf_counter()
                a.run(ctx,'SEQ_START')
                while job.active:
                    assert time.perf_counter()-t<120
                    job.poll(ctx)
                    time.sleep(.003)
                times.append(round(time.perf_counter()-t,3))
                assert job.hits==(48 if repeat else 0),(job.status,mode,repeat)
            hashes={k:hashlib.sha256() for k in ('density','sunlight')}
            for frame in sorted(job.dest.glob('Cloud_*.vdb')):
                for grid in v.readAll(str(frame))[0]:
                    arr=np.empty(job.spec['dims'],np.float32)
                    grid.copyToArray(arr)
                    h=hashes[grid.name]
                    h.update(arr.tobytes())
                    h.update(str(grid.transform.indexToWorld((0,0,0))).encode())
            stats[mode]=dict(runs=times,hash={k:v.hexdigest() for k,v in hashes.items()},dims=job.spec['dims'])
            print(version,mode,times,flush=True)
        (here/f'bench_{version}_{iteration}.json').write_text(json.dumps(stats,indent=2))
        a.unregister()


def summarize(pairs):
    def trials(ver):
        return [json.loads((here/f'bench_{ver}_{i}.json').read_bytes()) for i in range(1,2*pairs+1)]
    old,new=trials('1.4.0'),trials('1.5.0')
    results={}
    for k in new[0]:
        base='FIXED' if k=='SCENE' else k
        assert all(t[key]['hash']==old[0][base]['hash'] and t[key]['dims']==old[0][base]['dims']
                   for group,key in [(old,base),(new,k)] for t in group),k
        if k in ('FIXED','SCENE'):
            for i,label in enumerate(('fresh','reuse')):
                results[k+'_'+label]=[round(statistics.median(t[key]['runs'][i] for t in group),3)
                                      for group,key in [(old,base),(new,k)]]
        else:
            results[k]=[round(statistics.median(n for t in group for n in t[k]['runs'][1:]),2)
                        for group in (old,new)]
    print('ALL FIELDS IDENTICAL',results)
    (here/'performance_report.json').write_text(json.dumps(results,indent=2))


if __name__=='__main__':
    if 'bpy' in sys.modules:
        run_in_blender(*sys.argv[-2:])
    else:
        parser=argparse.ArgumentParser(description=__doc__)
        parser.add_argument('blender',nargs='?',default=os.environ.get('BLENDER_EXE','blender'))
        parser.add_argument('--pairs',type=int,default=1)
        parser.add_argument('--summary',action='store_true')
        args=parser.parse_args()
        if args.pairs<1:parser.error('Use one or more pairs of trials')
        if not args.summary:
            orders=[('1.4.0','1.5.0'),('1.5.0','1.4.0')]*args.pairs
            for i,versions in enumerate(orders,1):
                for ver in versions:
                    subprocess.run([args.blender,'-b','--factory-startup','--disable-autoexec','--python-exit-code','1',
                                    '--python',str(Path(__file__).resolve()),'--',ver,str(i)],check=True,timeout=300)
        summarize(args.pairs)
