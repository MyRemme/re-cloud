"""Factory Blender child. Keep all independent validation outside each span."""
from contextlib import chdir
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

import bpy
import numpy as np
import openvdb

clock = time.perf_counter_ns
ctx = bpy.context


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,allow_nan=False).encode()).hexdigest()


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def save(path, record):
    with path.open('x',encoding='utf8') as stream:
        json.dump(record,stream,ensure_ascii=False,indent=2,allow_nan=False)


def geometry(mesh):
    mesh.calc_loop_triangles()
    verts,tri = a.geometry.buffers(mesh)
    h = hashlib.sha256(verts)
    h.update(tri)
    return dict(vertices=len(verts),triangles=len(tri),sha256=h.hexdigest())


def fixture(device):
    sc = ctx.scene
    sc.ac_live = sc.ac_adaptive = sc.ac_hide_source = False
    sc.ac_device_index = device
    assert sc.ac_device_index == device
    sc.ac_cloud.folder = str(work/'setup')
    sc.ac_cloud.preview, sc.ac_cloud.seed, sc.ac_cloud.force = '96',13,False
    bpy.ops.mesh.primitive_monkey_add(size=4.)
    src = ctx.object
    sub = src.modifiers.new('Sub','SUBSURF')
    sub.levels = sub.render_levels = 3
    ctx.view_layer.update()
    a.run(ctx,'MODEL')
    ob = ctx.object
    p = ob.ac_cloud
    assert p.source == src and p.outline and not p.weather_on and not p.booleans
    p.follow_sun = p.auto_follow = False
    p.preview, p.quality = '224','384'
    p.warp_on, p.warp_gain, p.inflate = True,1.,0.
    ctx.view_layer.update()
    sc.ac_cloud.folder = str(work/'vdb')
    initial = dict(source=geometry(src.data), outline=geometry(p.outline),
                   camera=[list(row) for row in sc.camera.matrix_world], lens=sc.camera.data.lens)
    assert initial['outline']['sha256'] == p.outline['ac_hash']
    assert initial['outline']['triangles'] > 30000 and p.seed == 13
    return src,ob,initial


def controls(p):
    names = a.live.Preview.fields+a.E.NOISE_FIELDS+a.E.MESH_FIELDS+a.E.LIGHT_FIELDS
    return {name:getattr(p,name) for name in names}


def decode(path, key, dims):
    # Hash dense C-order float32 values in slabs to bound host scratch memory.
    result = dict(dims=dims)
    with chdir(path.parent):
        grids,_ = openvdb.readAll(path.name)
        assert sorted(g.name for g in grids) == ['density','sunlight']
        for g in grids:
            assert g['recipe'] == key and isinstance(g,openvdb.FloatGrid)
            assert g.gridClass == openvdb.GridClass.FOG_VOLUME and g.saveFloatAsHalf
            lo,hi = g.evalActiveVoxelBoundingBox()
            assert all(0 <= x <= y < n for x,y,n in zip(lo,hi,dims,strict=True))
            basis = [list(g.transform.indexToWorld(ijk)) for ijk in
                     ((0,0,0),(1,0,0),(0,1,0),(0,0,1))]
            assert np.isfinite(basis).all() and g.activeVoxelCount() > 0
            h = hashlib.sha256()
            peak = 0.
            for start in range(0,dims[0],32):
                slab = np.zeros((min(32,dims[0]-start),*dims[1:]),np.float32)
                g.copyToArray(slab,ijk=(start,0,0))
                assert np.isfinite(slab).all()
                peak = max(peak,float(slab.max()))
                h.update(slab)
            assert peak > 0
            result[g.name] = dict(active=int(g.activeVoxelCount()),bounds=[list(lo),list(hi)],
                                  basis=basis,peak=peak,sha256=h.hexdigest())
    assert result['density']['basis'] == result['sunlight']['basis']
    return result


def request(ob, pv, probe, label, level, seed):
    """Time only a real synchronous BAKE or one final-quality worker request."""
    p = ob.ac_cloud
    p.quality, p.warp_seed = str(level),seed
    assert p.warp_seed == seed and p.warp_on and p.warp_gain == 1.
    times = {}
    if probe:
        probe.begin()
    times['start'] = clock()
    if pv is None:
        a.run(ctx,'BAKE')
        times['attached'] = clock()
        info = dict(hit=a.E.LAST_STATS['cache_hit'],relight=a.E.LAST_STATS['relight_only'],
                    sdf_hit=a.E.LAST_STATS['sdf_hit'],key=p.key)
        pid = os.getpid()
    else:
        # The RNA preview enum ends at 224. Real high refinement overrides
        # the outgoing request, without changing p.preview.
        values = controls(p)
        values['preview'] = str(level)
        pv.submit(label,values,a.controls(ob),a.folder(ctx.scene),p)
        times['submitted'] = clock()
        pid = pv.proc.pid
        delay = .012
        while True:
            time.sleep(delay)
            done = pv.receive()
            if done is not None:
                break
            assert clock()-times['start'] < 180_000_000_000, label
            delay = .009 if time.monotonic()-pv.last_used < .2 else .016
        times['received'] = clock()
        token,info = done
        assert token == label and 'error' not in info, info.get('error')
        assert info['device_index'] == ctx.scene.ac_device_index
        times['attach_start'] = clock()
        a.assign_volume(ctx,ob,True,Path(info['path']),info['dims'],info['key'],automatic=True)
        times['attached'] = clock()
    if probe:
        probe.finish()
    ctx.view_layer.update()
    times['updated'] = clock()
    volume = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
    grids = volume.grids
    grids.load()
    times['end'] = clock()
    assert not grids.error_message and sorted(g.name for g in grids) == ['density','sunlight']
    assert volume.filepath == ob.data.filepath and not volume.is_sequence
    assert not info['hit'] and not info['relight'] and info['key'] == p.key
    assert p.snapshot == a.snapshot(ob)
    assert (p.stage,p.preview_level) == (('BAKED',0) if pv is None else ('PREVIEW',level))
    return dict(label=label, ns=times, pid=pid, seed=seed, sdf_hit=info['sdf_hit'],
                key=p.key, disk_hit=info['hit'], relight=info['relight'])


def exercise(src, ob, source, pv, probe, repeats):
    p = ob.ac_cloud
    grids, keys, seen = {}, {}, set()
    outlines = {}
    reference = controls(p)
    timed_sdf = None
    worker_pid = None

    def sample(phase, index, level, seed, hit):
        nonlocal timed_sdf, worker_pid
        label = f'{phase}-{index:03d}'
        row = request(ob,pv,probe,label,level,seed)
        row.update(phase=phase,index=index)
        try:
            assert row['sdf_hit'] is hit, label
            worker_pid = worker_pid or row['pid']
            assert worker_pid == row['pid']
            # The two paths must match the same independent 384 BAKE plan.
            model,_,key = a.E.plan(p,a.controls(ob),False,a.geometry.packet(p))
            assert key == p.key and key not in seen and max(model['dims']) == level
            seen.add(key)
            sdf_key = [model['mesh'],model['dims'],model['pitch'],model['band'],
                       bool(model['baked_shell']),model['shell']]
            row.update(sdf_key=sdf_key,dims=model['dims'])
            assert model['mesh'] == p.outline['ac_hash']
            if phase in ('warm','noise'):
                assert controls(p) == dict(reference,warp_seed=seed)
                timed_sdf = timed_sdf or sdf_key
                assert sdf_key == timed_sdf
            if pv is not None:
                packet = pv.root/'outline.npz'
                marker = pv.root/'outline.tag'
                assert marker.read_text(encoding='utf8') == p.outline['ac_hash']
                stamp = [packet.stat().st_mtime_ns,sha(packet),marker.stat().st_mtime_ns]
                assert stamp == outlines.setdefault(model['mesh'],stamp)
                row['outline'] = stamp
            path = Path(bpy.path.abspath(ob.data.filepath)).resolve()
            assert path.parent == work/'vdb' and path.stem.endswith(key)
            row.update(file=path.name,size=path.stat().st_size,file_sha256=sha(path))
            fields = decode(path,key,model['dims'])
            row['grids'] = grids[label] = fields
            keys[label] = key
        finally:
            with (out/'rows.jsonl').open('a',encoding='utf8') as stream:
                stream.write(json.dumps(row,separators=(',',':'),allow_nan=False)+'\n')
        print(label,'SDF hit' if hit else 'SDF miss',key,flush=True)
        return row

    sample('warm',0,384,100,False)
    sample('warm',1,384,101,True)
    for i in range(1,repeats+1):
        sample('noise',i,384,101+i,True)
    for field in ('density','sunlight'):
        assert len({g[field]['sha256'] for g in grids.values()}) == repeats+2
    # Exercise both resolutions in the same cache, including a return to 384.
    small = sample('dual',0,256,800,False)
    large = sample('dual',1,384,801,True)
    small2 = sample('dual',2,256,802,True)
    assert small['sdf_key'] == small2['sdf_key'] != timed_sdf == large['sdf_key']
    assert sum(math.prod(x['dims'])*4 for x in (small,large)) <= a.E._SDF_CACHE_MAX_BYTES
    p.inflate = 2.5
    inflated = sample('inflate',0,384,801,False)
    assert inflated['sdf_key'][0] == timed_sdf[0] and inflated['sdf_key'] != timed_sdf
    p.inflate = 0.
    # Edit an independent copy. Neither the original source nor the frozen
    # outline supplied to the comparison is edited in place.
    modified = src.copy()
    modified.data = src.data.copy()
    ctx.scene.collection.objects.link(modified)
    for vertex in modified.data.vertices:
        vertex.co.z += .25*math.sin(1.4*vertex.co.x)
    modified.data.update()
    p.source = modified
    ctx.view_layer.update()
    a.recapture_silent(ctx,ob)
    assert p.outline['ac_hash'] != source['outline']['sha256']
    deformed = sample('deform',0,384,801,False)
    again = sample('deform',1,384,803,True)
    assert deformed['sdf_key'][0] != timed_sdf[0] and again['sdf_key'] == deformed['sdf_key']
    for name in ('density','sunlight'):
        assert len({r['grids'][name]['sha256'] for r in (large,inflated,deformed,again)}) == 4
    assert geometry(src.data) == source['source']
    if pv is not None:
        assert len(outlines) == 2
    for row in (small,large,small2,inflated,deformed,again):
        assert sha(work/'vdb'/row['file']) == row['file_sha256']
    save(out/'grids.json',grids)
    return dict(grid_values_sha256=digest(grids),recipes_sha256=digest(keys),
                fixture=dict(model='Suzanne',subdivision=3,controls=reference,noise='warp_seed',
                             level=384,dual=[256,384,256],deformed=geometry(p.outline)))


def main():
    global a, work, out
    if not __debug__ or not bpy.app.background or bpy.data.filepath:
        raise RuntimeError('Use run.py in a fresh factory-startup process')
    assert '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
    path,mode,lane,count,index = sys.argv[sys.argv.index('--')+1:]
    work = Path(path).resolve()
    out = work.parent
    assert mode in ('plain','trace') and lane in ('sync','worker')
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Scene,'ac_cloud')
    sys.path.insert(0,str(work))
    import aurelia_clouds as a
    assert Path(a.__file__).resolve() == work/'aurelia_clouds'/'__init__.py'
    a.register()
    pv = None
    probe = None
    try:
        src,ob,source = fixture(int(index))
        adapter = a.device.adapters()[int(index)]
        if lane == 'worker':
            pv = a.live.Preview()
        elif mode == 'trace':
            from aurelia_clouds import worker_trace as probe
            probe.install(a.E,a.device.Driver,openvdb)
            probe.wrap(a,'assign_volume','attach')
        result = exercise(src,ob,source,pv,probe,int(count))
        result.update(status='PASS', blender=bpy.app.version_string, version=a.bl_info['version'],
                      adapter=adapter, source=source, ptx_sha256=sha(work/'aurelia_clouds'/'cumulus.ptx'))
        save(out/'result.json',result)
    finally:
        if probe:
            probe.save()
        if pv:
            child = pv.proc
            pv.stop()
            if child is not None:
                assert child.poll() == 0, 'worker terminated without a clean exit'
        a.live.preview.stop()
        a.unregister()


if __name__ == '__main__':
    main()
