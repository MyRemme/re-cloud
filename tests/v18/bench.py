"""Measure real preview callbacks in factory Blender, respecting their requested delay."""
import hashlib
import json
from pathlib import Path
import sys
import time

import bpy
import numpy as np
import openvdb

clock = time.perf_counter_ns
here = Path(__file__).resolve().parent
ctx = bpy.context
angles = ((.92, -.21, .14), (.92, -.21, 1.24))
level = 160
seed = 13


def ms(ns):
    return round(ns / 1e6, 4)


def spin(sun, pose):
    sun.rotation_euler = pose
    ctx.view_layer.update()


def scene(a, case, directory):
    sc = ctx.scene
    sc.ac_live = sc.ac_adaptive = False
    sc.ac_cloud.preview = str(level)
    sc.ac_cloud.folder = str(directory/'initial')
    sc.ac_cloud.seed = seed
    sun = bpy.data.objects['Light']
    sun.data.type = 'SUN'
    sun.data.energy = 2.
    sc.ac_sun = sun
    sc.camera = None
    bpy.data.objects['Cube'].hide_render = True
    spin(sun, angles[0])
    if case == 'sea30':
        sc.ac_cloud.sea_weather = 'sunset_gold'
        sc.ac_cloud.sea_seed = seed
        sc.ac_cloud.sea_count = 30
        a.run(ctx, 'SEA_GENERATE')
        clouds = sorted((ob for ob in sc.objects if ob.type == 'VOLUME'), key=lambda o:o.name)
        assert len(clouds) == 30
    else:
        a.run(ctx, 'NEW')
        ob = ctx.object
        ob.ac_cloud.seed = seed
        clouds = [ob]
        if case == 'instances16':
            for i in range(15):
                copy = ob.copy()
                sc.collection.objects.link(copy)
                clouds.append(copy)
            for i, cloud in enumerate(clouds):
                cloud.location = ((i%4-1.5)*22, (i//4-1.5)*20, (i%3-1)*3)
    # Prepare one valid, fixed-resolution starting file per distinct initial recipe.
    ctx.view_layer.update()
    prototypes = {}
    for ob in clouds:
        p = ob.ac_cloud
        p.follow_sun = True
        p.preview = str(level)
        a.live.preview._sync_sun(ob, sun)
        recipe = a.engine.plan(p, a.controls(ob), True)
        if recipe[2] not in prototypes:
            a.generate(ctx, ob, True)
            prototypes[recipe[2]] = ob
        else:
            master = prototypes[recipe[2]]
            ob.data = master.data
            for prop in ('key','stage','label','preview_level','snapshot','painted'):
                setattr(p, prop, getattr(master.ac_cloud, prop))
        assert p.key == recipe[2] and p.snapshot == a.snapshot(ob)
    a.select(ctx, sun)
    ctx.view_layer.update()
    if case == 'instances16':
        assert len(prototypes) == 1 and len({o.data.session_uid for o in clouds}) == 1
    sc.ac_live = True
    return sun, clouds


def field_hashes(path, key):
    grids, _ = openvdb.readAll(str(path))
    assert len(grids) == 2 and {g.name for g in grids} == {'density','sunlight'}
    data = {}
    for grid in grids:
        assert grid['recipe'] == key and grid.activeVoxelCount() > 0
        lo, hi = grid.evalActiveVoxelBoundingBox()
        values = np.zeros(tuple(b-a+1 for a,b in zip(lo,hi)), dtype=np.float32)
        grid.copyToArray(values, ijk=lo)
        assert np.isfinite(values).all() and values.max() > 0
        digest = hashlib.sha256(repr((lo,hi,grid.transform.voxelSize(),
                                      grid.transform.indexToWorld((0,0,0)))).encode())
        digest.update(values)
        data[grid.name] = digest.hexdigest()
    return data


def check(a, sun, clouds):
    # Compare actual voxel values, avoiding VDB container IDs and file timestamps.
    result, paths = {}, {}
    for ob in clouds:
        p = ob.ac_cloud
        assert p.snapshot == a.snapshot(ob) and p.preview_level == level
        az, el = a.live.sun_angles(ob, sun)
        assert abs(az-p.azimuth) < .001 and abs(el-p.elevation) < .001
        recipe = a.engine.plan(p, a.controls(ob), True)
        assert p.key == recipe[2] and ob.active_material
        path = Path(bpy.path.abspath(ob.data.filepath)).resolve()
        assert path.stem.startswith('Preview_'+p.key)
        if path not in paths:
            paths[path] = field_hashes(path, p.key)
        result[ob.name] = dict(key=p.key, seed=p.seed, profile=p.profile, **paths[path])
    return result


def reset(sun, snapshot):
    spin(sun, angles[0])
    for ob, volume, attrs in snapshot:
        old = ob.data
        ob.data = volume
        if old != volume and not old.users:
            material = old.materials[0] if old.materials else None
            bpy.data.volumes.remove(old)
            if material and not material.users:
                bpy.data.materials.remove(material)
        for prop, value in attrs.items():
            setattr(ob.ac_cloud, prop, value)
    ctx.view_layer.update()


def save(path):
    assert not path.exists()
    assert bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True, relative_remap=False,
                                        compress=True) == {'FINISHED'}


def trial(a, sun, clouds, mode, index):
    pv = a.live.preview
    assert not pv.job and not pv.pending and ctx.active_object == sun
    applied = []
    replies = []
    poll_count = 0
    work_ns = sleep_ns = apply_ns = 0
    receive, assign, submit = pv.receive, a.assign_volume, pv.submit
    requests = []
    old = {o.session_uid:o.ac_cloud.key for o in clouds}

    def observe_submit(*args, **kwargs):
        requests.append(clock())
        return submit(*args, **kwargs)

    def observe_reply():
        done = receive()
        if done:
            result = done[1]
            assert 'error' not in result, result
            replies.append((clock(), result))
        return done

    def observe_assign(context, ob, *args, **kwargs):
        nonlocal apply_ns
        t = clock()
        result = assign(context, ob, *args, **kwargs)
        if ob.session_uid in old and ob.ac_cloud.key != old[ob.session_uid]:
            grids = ob.data.grids
            assert not grids.error_message and {g.name for g in grids} == {'density','sunlight'}
            applied.append(ob.session_uid)
        apply_ns += clock()-t
        return result

    pv.receive, a.assign_volume, pv.submit = observe_reply, observe_assign, observe_submit
    first = None
    try:
        start = clock()
        spin(sun, angles[1])
        while True:
            t = clock()
            delay = pv.poll()
            poll_count += 1
            assert not pv.failure and not pv.message.startswith('预览失败'), pv.message
            if applied and first is None or len(applied) >= len(clouds):
                ctx.view_layer.update()
                now = clock()
                if first is None:
                    first = now
                if len(applied) >= len(clouds):
                    end = now
                    work_ns += end-t
                    break
            before = clock()
            work_ns += before-t
            assert before-start < 90e9, (pv.message, len(applied))
            time.sleep(delay)
            sleep_ns += clock()-before
    finally:
        pv.receive, a.assign_volume, pv.submit = receive, assign, submit
    assert sorted(applied) == sorted(old) and not pv.job and not pv.pending
    assert len(replies) == len(requests) and requests
    hits = sum(int(r['hit']) for _,r in replies)
    assert (hits == len(replies)) == (mode == 'hit'), (mode,hits,len(replies))
    return dict(index=index, mode=mode, start_ns=start, end_ns=end, first_ms=ms(first-start),
                stable_ms=ms(end-start), reused=hits, requests=len(requests), applied=len(applied),
                first_submit_ms=ms(requests[0]-start), wait_ms=ms(sleep_ns), poll_ms=ms(work_ns),
                assign_ms=ms(apply_ns), polls=poll_count,
                response_ms=ms(sum(t-req for req,(t,_) in zip(requests,replies))),
                worker_calc_ms=round(sum(r['elapsed'] for _,r in replies)*1000,4),
                relights=sum(int(r.get('relight', False)) for _,r in replies))


def preview(a, case, directory, repeats, emit):
    sc = ctx.scene
    sun, clouds = scene(a, case, directory)
    pv = a.live.preview
    attrs = ('azimuth','elevation','key','stage','label','preview_level','snapshot','painted')
    original = [(ob,ob.data,{k:getattr(ob.ac_cloud,k) for k in attrs}) for ob in clouds]
    for ob, volume, _ in original:
        volume.use_fake_user = True
    before = check(a, sun, clouds)
    save(directory/'initial.blend')
    reference = None
    for index in range(repeats+1):
        pv.stop()
        pv.tracking = pv.last_cloud = None
        dest = directory/f'pair-{index:02d}'
        assert not dest.exists()
        sc.ac_cloud.folder = str(dest)
        for mode in ('cold','hit'):
            reset(sun, original)
            assert (pv.proc is None) == (mode == 'cold')
            assert all(ob.ac_cloud.snapshot == a.snapshot(ob) for ob in clouds)
            # Let the regular callback observe the starting pose even on cache hits.
            for _ in clouds:
                pv.poll()
                assert not pv.job and not pv.failure
            row = trial(a, sun, clouds, mode, index)
            output = check(a, sun, clouds)
            if reference is None:
                reference = output
                assert all(before[k]['sunlight'] != v['sunlight'] for k,v in output.items())
                (directory/'grids.json').write_text(json.dumps(dict(initial=before, final=output,
                    rotation=angles, preview=level, seed=seed), indent=2, ensure_ascii=False),encoding='utf8')
            assert reference == output, 'Grid or recipe mismatch'
            files = {p.name:(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest())
                     for p in dest.glob('*.vdb')}
            assert len(files) == len({r['key'] for r in reference.values()})
            if mode == 'cold':
                baseline = files
            else:
                assert files == baseline
            if index == 1:
                save(directory/(mode+'.blend'))
            emit(dict(case=case, **row, unique=len(files), grids_match=True))
    pv.stop()


def main():
    base, name, count = sys.argv[sys.argv.index('--')+1:]
    directory = Path(base).resolve()/name
    assert directory.is_dir() and not bpy.data.filepath and bpy.app.background
    assert '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
    sys.path[:0] = [str(directory.parent/'addon'), str(here)]
    import aurelia_clouds as addon
    assert Path(addon.__file__).resolve().is_relative_to(directory.parent/'addon')
    print('BENCH', name, addon.bl_info['version'], bpy.app.version_string, flush=True)
    def emit(row):
        with (directory/'trials.jsonl').open('a',encoding='utf8') as stream:
            stream.write(json.dumps(row,ensure_ascii=False)+'\n')
        print(name, row['index'], row['mode'], row['first_ms'],row['stable_ms'],flush=True)
    addon.register()
    try:
        if name == 'sequence48':
            import bench_sequence
            bench_sequence.run(addon, directory, int(count), emit)
        else:
            preview(addon, name, directory, int(count), emit)
    finally:
        addon.live.preview.stop()
        addon.sequence.job.stop()
        addon.unregister()


if __name__ == '__main__':
    main()
