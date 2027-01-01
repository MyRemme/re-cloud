"""Factory Blender child of run.py. All extra VDB checks are OUTSIDE timings.

48 frames use the v18 fixed fixture and background tick cadence. Resume uses a
deterministic replay of the first 16 complete files without a manifest. Long
uses the v17 animated region, 252 frames and a genuine killed private worker.
It is correctness-only. No result here represents presentation in a GUI.
"""
from collections import Counter
from contextlib import ExitStack, chdir
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from unittest.mock import patch

import bpy
import numpy as np
import openvdb

clock = time.perf_counter_ns
ctx = bpy.context
ART = '盛夏积云'
RESPONSE_IO = ('exists','read_text','unlink','replace')


def save(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def stamp(path):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return path.stat().st_mtime_ns, digest


def signatures(folder):
    return {p.name:stamp(p) for p in folder.glob('Cloud_*.vdb')}


def native(ob, expected):
    grids = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data.grids
    grids.load()
    assert not grids.error_message and sorted(g.name for g in grids) == ['density','sunlight']
    assert Path(bpy.path.abspath(grids.frame_filepath)).resolve() == expected


def decoded(path, record, dims):
    assert path.stat().st_size == record['size']
    assert addon.take.valid_frame(path, record['key'], record), path.name
    with path.open('rb') as stream:
        assert hashlib.file_digest(stream, lambda:hashlib.blake2b(digest_size=32)).hexdigest() == record['blake2b']
    grids, _ = openvdb.readAll(str(path))
    assert sorted(g.name for g in grids) == ['density','sunlight']
    result = dict(recipe=record['key'])
    for grid in grids:
        assert isinstance(grid, openvdb.FloatGrid) and grid['recipe'] == record['key']
        assert grid.gridClass == openvdb.GridClass.FOG_VOLUME and grid.saveFloatAsHalf
        lo, hi = grid.evalActiveVoxelBoundingBox()
        assert all(0 <= a <= b < n for a,b,n in zip(lo,hi,dims,strict=True)), (path, lo, hi, dims)
        array = np.zeros(dims, np.float32)
        grid.copyToArray(array)
        assert np.isfinite(array).all() and array.max() > 0 and grid.activeVoxelCount() > 0
        basis = [list(grid.transform.indexToWorld(x)) for x in
                 [(0,0,0),(1,0,0),(0,1,0),(0,0,1)]]
        assert np.isfinite(basis).all()
        result[grid.name] = dict(sha256=hashlib.sha256(array.tobytes()).hexdigest(),
                                 active=int(grid.activeVoxelCount()), basis=basis)
    assert result['density']['basis'] == result['sunlight']['basis']
    return result


def validate(dest, spec, label):
    global reference
    records = addon.take.read_manifest(dest, spec)
    assert len(records) == spec['count'] and max(spec['dims']) == 64
    assert len(list(dest.glob('Cloud_*.vdb'))) == spec['count']
    # As in the worker, use just the ASCII basename with Windows OpenVDB.
    with chdir(dest):
        grids = [decoded(Path(addon.take.frame_name(i)), r, tuple(spec['dims'])) for i,r in enumerate(records, 1)]
    key = dict(mode=spec['mode'], key=spec['key'], dims=list(spec['dims']), frames=grids)
    if reference is None:
        reference = key
        save(out/'grids.json', key)
    elif key != reference:
        save(out/(label+'-mismatch.json'), key)
        raise AssertionError('Decoded grids, transforms or recipes changed: '+label)
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def install_trace(stack, prefix, trace):
    # Keep JSON payloads and pipe commands byte-identical to production.
    os.environ['RC_T29'] = str(out/(prefix+'-worker.json'))
    stack.callback(os.environ.pop, 'RC_T29')

    def hook(instance, method, stage):
        original = getattr(instance, method)

        def timed(*args, **kwargs):
            start = clock()
            result = original(*args, **kwargs)
            end = clock()
            if stage == 'dispatch':
                data = args[0]
                trace['send'].append([start, end, job.n, len(data.get('batch', ())) or 1])
            elif stage == 'receive' and result is not None:
                token, reply = result
                trace['receive'].append([start, end, token, reply.get('verified', int(reply.get('hit', False)))])
            else:
                trace['spans'].append([stage if stage != 'receive' else 'empty_poll', start, end])
            return result
        stack.enter_context(patch.object(instance, method, timed))

    hook(job, 'dispatch', 'dispatch')
    hook(job.worker, 'receive', 'receive')
    hook(job.worker, 'start', 'spawn')
    hook(job.worker, 'stop', 'stop')
    hook(addon.take, 'publish', 'manifest')
    hook(addon.take, 'ensure_files', 'ensure_files')
    hook(addon.sequence, 'attach', 'attach')
    # Diagnose long receives without changing the timing of production runs.
    # These are nested within successful and empty replies, not extra wall time.
    trace['response_io'] = []
    def watch(method):
        orig = getattr(Path, method)
        def timed(path,*args,**kwargs):
            if path.name != 'done.json' or path.parent != job.worker.root:
                return orig(path,*args,**kwargs)
            start = clock()
            try:
                return orig(path,*args,**kwargs)
            finally:
                trace['response_io'].append([method,start,clock()])
        stack.enter_context(patch.object(Path,method,timed))
    for method in RESPONSE_IO:
        watch(method)


def aggregate(prefix, trace, row):
    """Separate work and waits. The two processes overlap. Never sum all columns."""
    save(out/(prefix+'-main.json'), trace)
    worker = json.loads((out/(prefix+'-worker.json')).read_text(encoding='utf8'))
    assert worker['pid'] == row['pid']
    assert sum(s[3] for s in trace['send']) == row['frames']
    assert sum(r[3] for r in trace['receive']) == row['reused']
    row['messages'] = len(worker['requests'])
    ns, sizes, counts = Counter(), Counter(), Counter()
    for name, start, end in trace['spans']:
        ns['main_'+name] += end-start
    for number,(sent,req,received) in enumerate(zip(trace['send'],worker['requests'],trace['receive'],strict=True)):
        a,b,token,_ = sent
        c,d,reply,_ = received
        assert token == reply and a <= req['accepted'] <= req['parsed'] <= req['solved'] <= d
        assert req['solved'] <= req['published'] and b <= c
        if number:
            ns['next_send_gap'] += a-trace['receive'][number-1][1]
        ns['request_write_pipe'] += b-a
        # Cross-process handoffs can overlap by a few microseconds. Keep signed
        # raw boundaries and count only nonoverlapping gaps as wait intervals.
        ns['first_startup_wait' if not number else 'request_wait'] += max(0,req['accepted']-b)
        ns['request_read'] += req['parsed']-req['accepted']
        ns['response_write_rename'] += req['published']-req['solved']
        ns['await_poll'] += max(0,c-req['published'])
        ns['response_read_unlink'] += d-c
        last = req['parsed']
        for name, start, end, size in req['spans']:
            assert last <= start <= end <= req['solved'], (number,name)
            ns['worker_other'] += start-last
            ns[name] += end-start
            sizes[name] += size
            counts[name] += 1
            last = end
        ns['worker_other'] += req['solved']-last
    fresh = row['frames']-row['reused']
    assert counts['vdb_write'] == counts['vdb_rename'] == fresh
    assert counts['pack_density'] == counts['pack_sunlight'] == fresh
    assert counts['cuda_puffs'] + counts['cuda_weather_puffs'] == counts['cuda_illuminate'] == fresh
    assert counts['cuda_init'] == int(bool(fresh))
    assert counts['digest'] == row['frames']
    row['counts'] = dict(counts)
    row['copy_bytes'] = {k:sizes[k] for k in ('htod','dtoh')}
    assert bool(sizes['htod']) == bool(sizes['dtoh']) == bool(fresh)
    assert counts['htod'] == fresh*3 and counts['dtoh'] == fresh*2
    assert sizes['dtoh'] == fresh * math.prod(job.spec['dims']) * 8
    assert trace['ticks'] and len(trace['sleeps']) == len(trace['ticks'])
    ns['time_asleep'] = sum(b-a for a,b,_ in trace['sleeps'])
    ns['sleep_overshoot'] = sum(max(0, (b-a) - target*1e9) for a,b,target in trace['sleeps'])
    ns['last_tick'] = trace['ticks'][-1][1] - trace['ticks'][-1][0]
    for op in RESPONSE_IO:
        ns['response_'+op] = sum(b-a for name,a,b in trace['response_io'] if name==op)
    ns['next_send_gap'] += 0
    for optional in ('main_empty_poll', 'request_wait', 'main_manifest'):
        ns[optional] += 0
    row['ms'].update({k:v/1e6 for k,v in ns.items()})


def measure(ob, directory, case, index, reused):
    sc = ctx.scene
    sc.ac_cloud.folder = str(directory)
    assert not ob.data.is_sequence and sc.frame_current == 1 and sc.ac_device_index == device
    assert not job.active and job.worker.proc is None and addon.live.preview.proc is None
    assert ob.ac_cloud.seq_sample == 'FIXED' and ob.ac_cloud.resume
    prefix = f'{case}-{index:03d}'
    trace = dict(send=[], receive=[], spans=[], ticks=[], sleeps=[])
    with ExitStack() as stack:
        if mode == 'trace':
            install_trace(stack, prefix, trace)
        start = clock()
        addon.run(ctx, 'SEQ_START')
        submitted = clock()
        worker = job.worker.proc
        assert job.active and worker is not None
        first = job.dest/addon.take.frame_name(1)
        delay = .020
        polls = 0
        while job.active:
            assert not ob.data.is_sequence and clock()-start < 180_000_000_000, job.status
            if mode == 'trace':
                sleep_start = clock()
            time.sleep(delay)
            if mode == 'trace':
                tick = clock()
                trace['sleeps'].append([sleep_start, tick, delay])
            delay = job.tick()
            if mode == 'trace':
                trace['ticks'].append([tick,clock(),job.n,delay])
            polls += 1
        finish = clock()
        ctx.view_layer.update()
        updated = clock()
        native(ob, first)
        end = clock()
    assert job.n == ob.data.frame_duration == 48 and ob.data.is_sequence, job.status
    assert job.hits == reused and job.dest.parent == directory/'Sequences', job.status
    assert job.worker.proc is None
    if worker.poll() != 0:
        save(out/(prefix+'-shutdown.json'), dict(pid=worker.pid, returncode=worker.poll(), trace=trace))
        raise RuntimeError(f'{prefix}: unexpected worker shutdown {worker.poll()}')
    stages = dict(total=end-start, submit=submitted-start, finish_poll=finish-start,
                  final_view_update=updated-finish, native_read=end-updated)
    row = dict(case=case,index=index,start_ns=start,end_ns=end,frames=job.n,reused=job.hits,
               pid=worker.pid, polls=polls, bytes=job.written, ms={k:v/1e6 for k,v in stages.items()})
    try:
        if mode == 'trace':
            aggregate(prefix, trace, row)
        row['grids_sha256'] = validate(job.dest, job.spec, prefix)
        records = addon.take.read_manifest(job.dest, job.spec)
        row['reused_bytes'] = sum(r['size'] for r in records[:reused])
        row['written_bytes'] = sum(r['size'] for r in records[reused:])
        assert row['reused_bytes'] + row['written_bytes'] == row['bytes']
        row['manifest_sha256'] = stamp(job.dest/'sequence.json')[1]
    finally:
        with (out/'rows.jsonl').open('a', encoding='utf8') as stream:
            stream.write(json.dumps(row)+'\n')
    print(prefix, row['ms']['total'], 'ms', job.hits, 'hits', flush=True)
    return job.dest


def fixed(repeats):
    sc = ctx.scene
    sc.frame_start, sc.frame_end = 1,48
    sc.render.fps, sc.render.fps_base = 24,1.
    sc.frame_set(1)
    preview = work/'preview'
    sc.ac_cloud.folder = str(preview)
    sc.ac_cloud.preview, sc.ac_cloud.seed = '96',13
    addon.run(ctx, 'ART_'+ART)
    sc.ac_cloud.begin, sc.ac_cloud.end = 1,48
    addon.run(ctx, 'NEW')
    ob = ctx.object
    p = ob.ac_cloud
    p.seq_sample, p.seq_res, p.resume = 'FIXED','64',True
    assert p.seed == 13 and p.art == ART and p.loop and p.animate

    def reset():
        sc.ac_cloud.folder = str(preview)
        addon.run(ctx, 'PREVIEW')
        ctx.view_layer.update()
        assert not ob.data.is_sequence

    reset()
    source = signatures_preview(preview)
    for index in range(repeats+1):
        cache = work/f'full-{index:03d}'
        cache.mkdir()
        cold = measure(ob,cache,'cold',index,0)
        manifest = stamp(cold/'sequence.json')
        complete = signatures(cold)
        reset()
        assert measure(ob,cache,'hit',index,48) == cold
        assert stamp(cold/'sequence.json') == manifest and signatures(cold) == complete
        reset()
        replay = work/f'part-{index:03d}'
        dest = replay/'Sequences'/cold.name
        dest.mkdir(parents=True)
        for i in range(1,17):
            name = addon.take.frame_name(i)
            shutil.copy2(cold/name, dest/name)
        partial = signatures(dest)
        assert len(partial) == 16 and not (dest/'sequence.json').exists()
        assert measure(ob,replay,'resume',index,16) == dest
        assert partial.items() <= signatures(dest).items()
        assert stamp(cold/'sequence.json') == manifest and signatures(cold) == complete
        reset()
        assert signatures_preview(preview) == source
    return dict(fixture=dict(mode='FIXED', art=ART, seed=13, preview=96, res=64, start=1,
                             count=48, fps=24, replay_prefix=16, cold='empty take, new worker'))


def signatures_preview(folder):
    files = {p.relative_to(folder):stamp(p) for p in folder.rglob('*.vdb') if 'Sequences' not in p.parts}
    assert files
    return files


def poll_until(limit=None):
    deadline = time.monotonic()+600
    while job.active and (limit is None or job.n < limit):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        if not job.indexing:
            time.sleep(.003)


def long_recovery():
    # Match verify_migration.py. This case is intentionally not timed.
    sc = ctx.scene
    cache = work/'云缓存'
    sc.ac_cloud.folder = str(cache)
    sc.ac_cloud.preview = '96'
    addon.run(ctx, 'NEW')
    ob = ctx.object
    p = ob.ac_cloud
    p.seed = 13
    for action in ('ART_'+ART, 'FX_GRAPH', 'FX_ADD'):
        addon.run(ctx, action)
    target = p.regions[0].target
    motion = [(100,-6), (226,6), (352,-6)]
    for f,x in motion:
        target.location.x = x
        target.keyframe_insert('location', frame=f)
    p.seq_sample, p.seq_res, p.resume = 'SCENE','64',True
    p.begin,p.end = 100,351
    sc.frame_set(44, subframe=.875)
    assert p.loop and p.animate
    preview = ob.data
    source = signatures_preview(cache)
    addon.run(ctx, 'SEQ_START')
    poll_until(8)
    dest = job.dest
    assert job.active and dest.parent == cache/'Sequences'
    child = job.worker.proc
    assert child.poll() is None
    child.terminate()
    child.wait(timeout=10)
    try:
        poll_until()
    except (RuntimeError, OSError) as exc:
        assert str(exc)
    else:
        raise AssertionError('Worker exit ignored')
    assert not job.active and job.worker.proc is None and job.samples is None
    assert ob.data == preview and ob.get('ac_pending_take') == dest.name
    assert not (dest/'sequence.json').exists()
    partial = signatures(dest)
    assert 8 <= len(partial) < 252
    addon.run(ctx, 'SEQ_START')
    poll_until()
    assert job.dest == dest and job.n == 252 and job.hits == len(partial), job.status
    assert ob.data.is_sequence and 'ac_pending_take' not in ob
    assert (sc.frame_current,sc.frame_subframe) == (44,.875)
    validate(dest,job.spec,'resumed')
    original = signatures(dest)
    assert partial.items() <= original.items()
    addon.run(ctx,'PREVIEW')
    preview = ob.data
    assert not preview.is_sequence
    faults = {'missing':(1,33,130), 'short':(31,65,251), 'same_size':(32,64,252)}
    good = original.copy()
    for kind,indices in faults.items():
        for i in indices:
            path = dest/addon.take.frame_name(i)
            mtime, digest = good.pop(path.name)
            if kind == 'missing':
                path.unlink()
            elif kind == 'short':
                with path.open('r+b') as stream:
                    stream.truncate(128)
            else:
                data = bytearray(path.read_bytes())
                data[len(data)//2] ^= 1
                path.write_bytes(data)
                os.utime(path, ns=(path.stat().st_atime_ns,mtime))
                assert path.stat().st_size == len(data) and stamp(path)[0] == mtime
                assert stamp(path)[1] != digest
    before = signatures(dest)
    manifest = stamp(dest/'sequence.json')
    try:
        addon.run(ctx,'SEQ_LOAD')
    except ValueError as exc:
        assert '100' in str(exc), exc
    else:
        raise AssertionError('Damaged sequence attached')
    assert ob.data == preview and before == signatures(dest) and manifest == stamp(dest/'sequence.json')
    addon.run(ctx,'SEQ_START')
    poll_until()
    assert job.dest == dest and job.n == 252 and job.hits == len(good) == 243, job.status
    assert ob.data.is_sequence and good.items() <= signatures(dest).items()
    assert (sc.frame_current,sc.frame_subframe) == (44,.875)
    validate(dest,job.spec,'repaired')
    final = signatures(dest)
    addon.run(ctx,'PREVIEW')
    addon.run(ctx,'SEQ_LOAD')
    assert job.n == job.hits == 252 and job.dest == dest and ob.data.is_sequence, job.status
    frames = [100,226,351,352]
    for f in frames:
        sc.frame_set(f)
        native(ob,dest/addon.take.frame_name(1+(f-100)%252))
    sc.frame_set(44, subframe=.875)
    assert final == signatures(dest) and source.items() <= signatures_preview(cache).items()
    return dict(fixture=dict(mode='SCENE', art=ART, seed=13, preview=96, res=64,
                             start=100,count=252,motion=motion,fps=sc.render.fps/sc.render.fps_base),
                recovery=dict(worker_exit_code=child.returncode, preserved=len(partial),
                              faults=faults, untouched=len(good), repaired=9, rejected_bad_load=True,
                              verified_load=job.hits, native_frames=frames, decoded_twice=252))


def main():
    global addon, work, mode, device, out, job, reference
    if not __debug__ or not bpy.app.background or bpy.data.filepath or '--factory-startup' not in sys.argv:
        raise RuntimeError('Use run.py with a fresh factory-startup process')
    path, mode, count, index = sys.argv[sys.argv.index('--')+1:]
    work = Path(path).resolve()
    out = work.parent
    device = int(index)
    reference = None
    assert mode in ('plain','trace','long') and '--disable-autoexec' in sys.argv
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Scene,'ac_cloud')
    sys.path.insert(0,str(work))
    import aurelia_clouds as addon
    assert Path(addon.__file__).resolve() == work/'aurelia_clouds'/'__init__.py'
    addon.register()
    job = addon.sequence.job
    try:
        sc = ctx.scene
        sc.ac_live = False
        sc.ac_device_index = device
        assert sc.ac_device_index == device
        adapter = addon.device.adapters()[device]
        print('T29', mode, addon.bl_info['version'], bpy.app.version_string, adapter, flush=True)
        files = [work/'aurelia_clouds'/name for name in ('profiles.json', 'cumulus.ptx')]
        initial = [stamp(p) for p in files]
        camera = dict(matrix=[list(row) for row in sc.camera.matrix_world], lens=sc.camera.data.lens)
        result = long_recovery() if mode == 'long' else fixed(int(count))
        assert [stamp(p) for p in files] == initial
        assert camera == dict(matrix=[list(row) for row in sc.camera.matrix_world], lens=sc.camera.data.lens)
        result['fixture'].update(camera=camera, profiles_sha256=initial[0][1])
        # A kernel update can invalidate recipe keys. Keep them in grids.json
        # and compare them by default, but also compute an independent signal.
        values = dict(dims=reference['dims'], frames=[
            [r['density'],r['sunlight']] for r in reference['frames']])
        digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
        result.update(status='PASS', version=addon.bl_info['version'], adapter=adapter,
                      blender=bpy.app.version_string, ptx_sha256=initial[1][1],
                      grids_sha256=stamp(out/'grids.json')[1], grid_values_sha256=digest)
        save(out/'result.json',result)
    finally:
        addon.live.preview.stop()
        job.stop()
        addon.unregister()


if __name__ == '__main__':
    main()
