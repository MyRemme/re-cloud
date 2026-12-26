"""Run in factory Blender, same grid and settings for all releases."""
import sys,json,time,tempfile,hashlib,statistics
from pathlib import Path
import bpy,openvdb as v,numpy as np
here=Path(__file__).resolve().parent
import zipfile
release='1.3.0' if '--baseline' in sys.argv else '1.4.0'
install=tempfile.TemporaryDirectory()
prefix='Aurelia_Clouds_' if release=='1.3.0' else 're-cloud-'
with zipfile.ZipFile(here.parents[1]/f'{prefix}{release}.zip') as src:src.extractall(install.name)
sys.path.insert(0,install.name)
import aurelia_clouds as a
a.register()
p=bpy.context.scene.ac_cloud
dev=a.device.Driver()
stats={}
with tempfile.TemporaryDirectory() as tmp:
    for mode in (['static','wind'] if hasattr(p,'weather_on') else ['static']):
        if mode=='wind':
            p.weather_on=True
            p.animate=True
        for level in (96,160,256,320):
            times=[]
            p.quality='256'
            from types import SimpleNamespace
            for i in range(9):
                d={k:getattr(p,k) for k in a.live.Preview.fields+a.E.NOISE_FIELDS+a.E.LIGHT_FIELDS}
                if mode=='wind':d['weather']=a.weather.capture(p,None,bpy.context.scene,i+1)
                d['preview']=str(level)
                plan=a.E.plan(SimpleNamespace(**d),None,True)
                t=time.perf_counter()
                path,_=a.E.bake(plan,Path(tmp),True,True,lambda:dev)
                times.append(round(1000*(time.perf_counter()-t),2))
            grids,_=v.readAll(str(path))
            sig={}
            for grid in grids:
                arr=np.empty(plan[0]['dims'],np.float32)
                grid.copyToArray(arr)
                sig[grid.name]=hashlib.sha256(arr.tobytes()).hexdigest()
            stats[mode+str(level)]=dict(ms=statistics.median(times[1:]),runs=times,hash=sig,dims=plan[0]['dims'])
            print(mode,level,times,flush=True)
dev.close()
(here/('bench_'+''.join(map(str,a.bl_info['version']))+'.json')).write_text(json.dumps(stats,indent=2))
a.unregister()
install.cleanup()
