"""Runs outside Blender with its bundled Python. Never imports bpy."""
import json, os, sys, time, types
from pathlib import Path

def main():
    dlls=os.add_dll_directory(str(Path(sys.prefix).parents[1]))
    pkg=types.ModuleType('aurelia_worker')
    pkg.__path__=[str(Path(__file__).resolve().parent)]
    sys.modules[pkg.__name__]=pkg
    import openvdb  # Pre-import once at worker startup so cold-start doesn't pollute bake timing.
    from aurelia_worker import engine
    from aurelia_worker.device import Driver
    device=None
    init_time=0.
    def acquire():
        nonlocal device,init_time
        if device is None:
            t=time.perf_counter()
            device=Driver()
            init_time+=time.perf_counter()-t
        return device
    root=Path(sys.argv[1])
    last_mesh=None
    mesh_id=None
    for command in sys.stdin.buffer:
        if command.strip()!=b'preview':break
        try:
            job=json.loads((root/'request.json').read_text(encoding='utf8'))
            args=types.SimpleNamespace(**job['controls'])
            mesh=None
            if job.get('mesh') and mesh_id==job['mesh']:
                mesh=last_mesh
            elif job.get('mesh'):
                import numpy as np
                ops_path=root/'outline_ops.json'
                with np.load(root/'outline.npz',allow_pickle=False) as f:
                    base=(f['verts'],f['tri'])
                    if ops_path.exists() and 'op_count' in f and int(f['op_count'][0])>0:
                        ops_meta=json.loads(ops_path.read_text(encoding='utf8'))
                        count=min(int(f['op_count'][0]),len(ops_meta))
                        ops=[dict(verts=f[f'op_{i}_verts'],tri=f[f'op_{i}_tri'],**ops_meta[i]) for i in range(count)]
                        mesh=dict(base=base,ops=ops)
                    else:
                        mesh=base
                mesh_id,last_mesh=job['mesh'],mesh
            init_time=0.
            t0=time.perf_counter()
            frame=job.get('sequence')
            still=job.get('still',False)
            recipe=engine.plan(args,job['handles'],not still,mesh)
            folder=Path(job['folder'])
            path,hit=engine.bake(recipe,folder,not (frame or still),refresh=job.get('refresh',False),device_factory=acquire,
                                 sequence_file=folder/frame if frame else None)
            elapsed=max(0.,time.perf_counter()-t0-init_time)
            result=dict(path=str(path),hit=hit,reuses=device.reuses if device else 0,relight=bool(engine.LAST_STATS.get('relight_only',False)),
                sdf_hit=bool(engine.LAST_STATS.get('sdf_hit',False)),key=recipe[2],dims=recipe[0]['dims'],elapsed=round(elapsed,6))
        except Exception as exc:
            result={'error':str(exc) or type(exc).__name__}
            if device is not None:
                try:device.close()
                except Exception:pass
                device=None
        tmp=root/'pending'
        tmp.write_text(json.dumps(result),encoding='utf8')
        for delay in (0.,.01,.03,.1,.25):
            if delay:time.sleep(delay)
            try:
                tmp.replace(root/'done.json')
                break
            except PermissionError:
                if delay==.25:raise
    if device is not None:device.close()

if __name__=='__main__':
    main()
