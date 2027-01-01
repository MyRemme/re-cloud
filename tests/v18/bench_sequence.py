"""48-frame sequence benchmark for an isolated Blender process with the add-on registered."""
import hashlib
import json
from pathlib import Path
import tempfile
import time

import bpy


COUNT = 48
ART = '盛夏积云'
INITIAL_DELAY = .020  # Sequence._schedule's first_interval. Background mode registers no timer.


def _native(ctx, ob, expected):
    grids = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data.grids
    grids.load()
    assert not grids.error_message and sorted(g.name for g in grids) == ['density', 'sunlight']
    assert Path(bpy.path.abspath(grids.frame_filepath)).resolve() == expected


def _verify(addon, dest, spec):
    """Outside the timed interval, check every digest, both grids and both recipe tags."""
    manifest = dest/'sequence.json'
    records = addon.take.read_manifest(dest, spec)
    assert len(records) == COUNT and max(spec['dims']) == 64
    stamps = [manifest.stat().st_mtime_ns]
    for number, item in enumerate(records, 1):
        path = dest/addon.take.frame_name(number)
        assert addon.take.valid_frame(path, item['key'], item), path
        stamps.append(path.stat().st_mtime_ns)
    # OpenVDB headers can differ between independent writes. Compare all frame
    # recipes across cold runs and the exact checksummed manifest across hits.
    recipes = ''.join(item['key'] for item in records)
    return (hashlib.sha256(recipes.encode('ascii')).hexdigest(),
            hashlib.sha256(manifest.read_bytes()).hexdigest(), stamps)


def _measure(addon, ob, cache, mode, index):
    ctx = bpy.context
    job = addon.sequence.job
    ctx.scene.ac_cloud.folder = str(cache)
    assert not job.active and job.worker.proc is None and addon.live.preview.proc is None
    assert ctx.scene.frame_current == 1 and not ob.data.is_sequence
    assert ob.ac_cloud.resume and ob.ac_cloud.seq_sample == 'FIXED'
    hit = mode == 'hit'
    if hit:
        manifest, = (cache/'Sequences').glob('*/sequence.json')
        assert (manifest.parent/addon.take.frame_name(1)).is_file()
    else:
        assert not any(cache.iterdir())

    # SEQ_START is the same operation in both cases. SEQ_LOAD has a separate
    # blocking background loop and would measure a different user action.
    start = time.perf_counter_ns()
    addon.run(ctx, 'SEQ_START')
    worker = job.worker.proc
    assert job.active and worker is not None and worker.poll() is None
    first = job.dest/addon.take.frame_name(1)
    file_ns = start if hit else None
    reply_ns = None
    delay = INITIAL_DELAY
    polls = 0
    while job.active:
        assert not ob.data.is_sequence, 'Early attachment requires a new first-visible measurement'
        assert time.perf_counter_ns()-start < 180_000_000_000, job.status
        time.sleep(delay)
        # engine.bake publishes the validated file by atomic rename. Report the
        # first observation at the timer cadence, not the time of the rename.
        if file_ns is None and first.is_file():
            file_ns = time.perf_counter_ns()
        delay = job.tick()
        polls += 1
        if job.n and reply_ns is None:
            reply_ns = time.perf_counter_ns()
            if file_ns is None:
                assert first.is_file()
                file_ns = reply_ns
    finish = time.perf_counter_ns()
    assert ob.data.is_sequence and ob.data.frame_duration == job.n == COUNT, job.status
    assert job.hits == (COUNT if hit else 0) and job.dest.parent == cache/'Sequences'
    assert worker.poll() is not None and job.worker.proc is None
    # Attachment and worker shutdown occur in a single main-thread callback.
    # The first native read of the new scene volume is also the stable result.
    ctx.view_layer.update()
    _native(ctx, ob, first)
    end = time.perf_counter_ns()
    elapsed = (end-start)/1e6
    evidence = _verify(addon, job.dest, job.spec)
    row = dict(case='sequence48', mode=mode, index=index, start_ns=start, end_ns=end,
               first_ms=elapsed, stable_ms=elapsed, first_file_ms=(file_ns-start)/1e6,
               first_reply_ms=(reply_ns-start)/1e6, finish_poll_ms=(finish-start)/1e6,
               reused=job.hits, frames=job.n, poll_count=polls, worker_pid=worker.pid,
               bytes=job.written, recipe_sha256=evidence[0], manifest_sha256=evidence[1])
    return row, evidence


def _save(addon, directory, baseline):
    ctx = bpy.context
    dest = addon.sequence.job.dest
    sample = directory/'sequence48.blend'
    ctx.scene.ac_cloud.folder = '//CloudBakes/'
    ctx.object.data.filepath = '//' + (dest/addon.take.frame_name(1)).relative_to(directory).as_posix()
    assert bpy.ops.wm.save_as_mainfile(filepath=str(sample), relative_remap=False) == {'FINISHED'}
    assert bpy.ops.wm.open_mainfile(filepath=str(sample), load_ui=False, use_scripts=False) == {'FINISHED'}
    ob = ctx.object
    assert ob.data.filepath.startswith('//') and ob.data.is_sequence and ob.data.frame_duration == COUNT
    assert ob.ac_cloud.art == ART and ob.ac_cloud.seed == 13 and not ctx.scene.ac_live
    spec = addon.sequence.describe(ctx, ob)
    assert Path(spec['folder']) == dest and _verify(addon, dest, spec) == baseline
    for frame in (1, COUNT//2, COUNT, COUNT+1):
        ctx.scene.frame_set(frame)
        _native(ctx, ob, dest/addon.take.frame_name((frame-1) % COUNT+1))
    ctx.scene.frame_set(1)
    return sample.name


def run(addon, directory, repeats, emit):
    """Emit index 0 warmups and repeats timed pairs. Retain just the shared hit sequence."""
    assert bpy.app.background and not bpy.data.filepath and repeats > 0
    assert directory.is_absolute()
    assert {f.name for f in directory.iterdir()} <= {'run.log', 'memory.csv'}
    directory = directory.resolve()
    shared = directory/'CloudBakes'
    shared.mkdir()
    ctx = bpy.context
    sc = ctx.scene
    sc.ac_live = False
    sc.frame_start, sc.frame_end = 1, COUNT
    sc.render.fps, sc.render.fps_base = 24, 1.
    sc.frame_set(1)
    rows = []
    with tempfile.TemporaryDirectory(dir=directory, prefix='preview-') as preview:
        sc.ac_cloud.folder = preview
        sc.ac_cloud.preview, sc.ac_cloud.seed = '96', 13
        addon.run(ctx, 'ART_'+ART)
        sc.ac_cloud.begin, sc.ac_cloud.end = 1, COUNT
        addon.run(ctx, 'NEW')
        ob = ctx.object
        p = ob.ac_cloud
        p.seq_sample, p.seq_res, p.resume = 'FIXED', '64', True
        assert p.seed == 13 and p.art == ART and p.loop and p.animate

        def reset():
            # Release the old volume and give every measurement the same
            # cached single-frame starting point, including cache-hit runs.
            sc.ac_cloud.folder = preview
            addon.run(ctx, 'PREVIEW')
            ctx.view_layer.update()

        def record(row):
            rows.append(row.copy())
            emit(row)

        try:
            row, baseline = _measure(addon, ob, shared, 'cold', 0)
            record(row)
            for index in range(repeats+1):
                if index:
                    reset()
                    with tempfile.TemporaryDirectory(dir=directory, prefix='cold-') as tmp:
                        row, evidence = _measure(addon, ob, Path(tmp), 'cold', index)
                        assert evidence[0] == baseline[0]
                        record(row)
                        reset()
                else:
                    reset()
                row, evidence = _measure(addon, ob, shared, 'hit', index)
                assert evidence == baseline, 'Cache hit rewrote the shared sequence'
                record(row)
        finally:
            addon.sequence.job.stop()
    sample = _save(addon, directory, baseline)
    report = dict(status='PASS', sample=sample, art=ART, seed=13, resolution=64, frames=COUNT,
                  fps=24, sampling='FIXED', operation='SEQ_START', repeats=repeats, runs=rows)
    (directory/'sequence48.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
