"""Verify forced-take cancellation, save/reopen and recovery in factory Blender."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Run with Blender -b --factory-startup and no .blend file')

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx = bpy.context
job = addon.sequence.job


def act(code):
    return addon.run(ctx, code)


def bake(resume, limit=5):
    ctx.object.ac_cloud.resume = resume
    act('SEQ_START')
    deadline = time.monotonic() + 60
    while job.active and (limit == 5 or job.n < limit):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.004)
    assert job.n == limit, job.status
    if limit < 5:
        act('SEQ_CANCEL')
        assert not ctx.object.data.is_sequence
        assert not (job.dest/'sequence.json').exists()
    else:
        assert ctx.object.data.is_sequence, job.status
    assert not job.active and job.worker.proc is None
    return job.dest


def load(directory):
    act('SEQ_LOAD')
    assert ctx.object.data.is_sequence and job.hits == 5 and job.dest == directory, job.status
    assert Path(bpy.path.abspath(ctx.object.data.filepath)).resolve().parent == directory
    act('PREVIEW')
    return job.hits


def signature(directory):
    return {p.name:(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in directory.iterdir() if p.name.startswith('Cloud_') or p.name == 'sequence.json'}


def reject_missing_manifest(directory):
    """A complete older base still exists. Never silently load that in place of the chosen take."""
    data = ctx.object.data
    path = directory/'sequence.json'
    saved = path.rename(directory/'sequence.json.bak')
    try:
        try:
            act('SEQ_LOAD')
        except ValueError as exc:
            assert '未找到完整序列' in str(exc), str(exc)
        else:
            raise AssertionError(f'Missing manifest in {directory.name} loaded {job.dest.name} instead')
        assert not job.active and job.worker.proc is None and ctx.object.data == data
        assert job.dest == directory and ctx.object.get('ac_last_take') == directory.name
        assert 'ac_pending_take' not in ctx.object
    finally:
        saved.rename(path)


def check(work, mode):
    sc = ctx.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(work)
    sc.ac_cloud.preview = '96'
    addon.select(ctx, sc.objects['Cube'])
    act('MODEL' if mode == 'DEFORM' else 'NEW')
    act('ART_盛夏积云')
    p = ctx.object.ac_cloud
    p.begin, p.end, p.seq_res, p.seq_sample = 1, 5, '96', mode
    first = bake(True)
    original = signature(first)
    act('PREVIEW')
    if mode == 'FIXED':
        # Legacy base directories were never recorded on the object.
        del ctx.object['ac_last_take']
        del ctx.object['ac_last_take_confirmed']
        load(first)
    second = bake(False, limit=2)
    partial = signature(second)
    assert first != second and len(partial) >= 2
    if mode == 'FIXED':
        # Older builds recorded the interrupted suffix as the most recent take.
        ctx.object['ac_last_take'] = second.name
        del ctx.object['ac_last_take_confirmed']
        del ctx.object['ac_pending_take']
    p.resume = True
    scene = work/'cancelled.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(scene))
    bpy.ops.wm.open_mainfile(filepath=str(scene), load_ui=False, use_scripts=False)
    report = dict(load_hits=load(first))
    assert ctx.object.get('ac_pending_take') == second.name
    assert bake(True) == second and job.hits >= len(partial)
    completed = signature(second)
    assert partial.items() <= completed.items()
    report['resumed_hits'] = job.hits
    act('PREVIEW')
    scene = work/'complete.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(scene))
    bpy.ops.wm.open_mainfile(filepath=str(scene), load_ui=False, use_scripts=False)
    assert ctx.object.get('ac_last_take_confirmed')
    reject_missing_manifest(second)
    report['missing_manifest_rejected'] = True
    if mode != 'FIXED':
        del ctx.object['ac_last_take_confirmed']
        assert ctx.object.get('ac_sample_take') == second.name
        reject_missing_manifest(second)
        report['legacy_sample_damage_rejected'] = True
    load(second)

    # Fail after writing the frames, before publishing the next forced take.
    with patch.object(addon.take, 'publish', side_effect=OSError('test publish failure')):
        try:
            bake(False)
        except OSError as exc:
            assert str(exc) == 'test publish failure'
        else:
            raise AssertionError('Publication failure was ignored')
    third = job.dest
    assert not job.active and not ctx.object.data.is_sequence and third not in (first,second)
    assert not (third/'sequence.json').exists()
    if mode == 'SCENE':
        # Old sampled projects still have a successful, non-base ac_sample_take.
        ctx.object['ac_last_take'] = third.name
        del ctx.object['ac_last_take_confirmed']
        del ctx.object['ac_pending_take']
    load(second)
    assert bake(True) == third and job.hits == 5
    report['after_failure_hits'] = job.hits
    act('PREVIEW')
    load(third)
    assert ctx.object.get('ac_last_take') == third.name and 'ac_pending_take' not in ctx.object
    if mode == 'FIXED':
        with patch.object(addon.sequence.uuid, 'uuid4', return_value=SimpleNamespace(hex=second.name[-8:])):
            try:
                bake(False)
            except FileExistsError:
                assert not job.active and ctx.object.get('ac_last_take') == third.name
            else:
                raise AssertionError('Forced take reused an existing directory')
    assert signature(first) == original and signature(second) == completed
    return report


results = {}
addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-takes-') as tmp:
        for mode in ('FIXED','SCENE','DEFORM'):
            results[mode] = check(Path(tmp)/mode, mode)
finally:
    addon.unregister()

results['status'] = 'PASS'
(here/'take_recovery_report.json').write_text(json.dumps(results,indent=2),encoding='utf8')
print('TAKE RECOVERY PASS', results, flush=True)
