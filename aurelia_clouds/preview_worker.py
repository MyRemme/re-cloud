"""Runs outside Blender with its bundled Python. Never imports bpy."""
import json
import os
import sys
import time
import types
from contextlib import chdir
from pathlib import Path


def read_mesh(root):
    import numpy as np
    with np.load(root/'outline.npz', allow_pickle=False) as f:
        base = f['verts'], f['tri']
        count = int(f['op_count'][0]) if 'op_count' in f else 0
        if not count:
            return base
        meta = json.loads((root/'outline_ops.json').read_text(encoding='utf8'))
        if len(meta) != count:
            raise ValueError('布尔轮廓数据不完整，请重读轮廓')
        ops = [dict(verts=f[f'op_{i}_verts'], tri=f[f'op_{i}_tri'], **item) for i,item in enumerate(meta)]
        return dict(base=base, ops=ops)


def worker_request(job, solve):
    # Blender.exe uses UTF-8, but its bundled python.exe can use a legacy
    # ANSI code page for OpenVDB filenames. Only this isolated single-job
    # child enters the Unicode directory, passing ASCII basenames to VDB.
    dest = Path(job['folder'])
    if os.name != 'nt' or (str(dest).isascii() and len(str(dest)) <= 210):
        return solve(job)
    if not job.get('verify') and 'batch' not in job:
        dest.mkdir(parents=True, exist_ok=True)
    with chdir(dest):
        result = solve(dict(job, folder='.'))
    if 'path' in result:
        result['path'] = str(dest/result['path'])
    return result


def write_pending(tmp, result):
    # The parent may just have returned the preceding reply to this slot.
    # A transient sharing violation must not kill the persistent worker.
    payload = json.dumps(result)
    for delay in (0., .01, .03, .1, .25):
        if delay:
            time.sleep(delay)
        try:
            tmp.write_text(payload, encoding='utf8')
            return
        except PermissionError:
            if delay == .25:
                raise


def main():
    dlls = os.add_dll_directory(str(Path(sys.prefix).parents[1]))
    pkg = types.ModuleType('aurelia_worker')
    pkg.__path__ = [str(Path(__file__).resolve().parent)]
    sys.modules[pkg.__name__] = pkg
    import openvdb  # Keep cold-start outside the reported bake time.
    from aurelia_worker import engine, take
    from aurelia_worker.device import Driver
    device = last_mesh = mesh_id = None
    init_time = 0.
    root = Path(sys.argv[1]).resolve()
    # Each process owns one CUDA context and one buffer pool for its lifetime.
    device_index = int(sys.argv[2]) if len(sys.argv)>2 else 0

    def acquire(*, preview=False):
        nonlocal device, init_time
        if device is None:
            t = time.perf_counter()
            device = Driver(device_index=device_index, preview_pool=preview)
            init_time += time.perf_counter()-t
        return device

    def solve(job):
        nonlocal init_time, mesh_id, last_mesh
        if 'batch' in job:
            return take.verify_batch(job)
        args = types.SimpleNamespace(**job['controls'])
        mesh = None
        if job.get('mesh'):
            if mesh_id != job['mesh']:
                last_mesh = read_mesh(root)
                mesh_id = job['mesh']
            mesh = last_mesh
        init_time = 0.
        t0 = time.perf_counter()
        frame = job.get('sequence')
        still = job.get('still', False)
        recipe = engine.plan(args, job['handles'], not still, mesh)
        if frame:
            path, hit, info, stamp = take.process_frame(job, recipe, acquire)
        else:
            path, hit = engine.bake(recipe, Path(job['folder']), not still,
                                    refresh=job.get('refresh', False),
                                    device_factory=lambda: acquire(preview=not still))
        elapsed = max(0., time.perf_counter()-t0-init_time)
        result = dict(path=str(path), hit=hit, reuses=device.reuses if device else 0,
                      device_index=None if hit else device.device_index,
                      relight=bool(engine.LAST_STATS.get('relight_only', False)),
                      sdf_hit=bool(engine.LAST_STATS.get('sdf_hit', False)),
                      key=recipe[2], dims=recipe[0]['dims'], elapsed=round(elapsed, 6))
        if frame:
            result.update(record=info, stamp=stamp)
        return result

    for command in sys.stdin.buffer:
        if command.strip() != b'preview':
            break
        try:
            job = json.loads((root/'request.json').read_text(encoding='utf8'))
            result = worker_request(job, solve)
        except Exception as exc:
            result = {'error':str(exc) or type(exc).__name__}
            if device is not None:
                try:device.close()
                except Exception:pass
                device = None
        tmp = root/'pending'
        write_pending(tmp, result)
        for delay in (0., .01, .03, .1, .25):
            if delay:
                time.sleep(delay)
            try:
                tmp.replace(root/'done.json')
                break
            except PermissionError:
                if delay == .25:
                    raise
    if device is not None:
        device.close()


if __name__=='__main__':
    main()
