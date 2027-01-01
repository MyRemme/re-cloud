"""Edit a previously checked frame while a new sequence batch is in flight."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import bpy

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx = bpy.context
job = addon.sequence.job


def advance(n=None):
    deadline = time.monotonic()+120
    while job.active and (n is None or job.n < n):
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.003)


def check(tmp, old):
    sc = ctx.scene
    sc.ac_live = False
    sc.ac_cloud.folder = tmp
    sc.ac_cloud.preview = '96'
    addon.run(ctx, 'NEW')
    ob = ctx.object
    p = ob.ac_cloud
    p.weather_on = p.animate = True
    p.begin, p.end, p.seq_res, p.seq_sample, p.resume = 1, 33, '64', 'FIXED', True
    job.start(ctx, ob)
    advance()
    dest = job.dest
    manifest = dest/'sequence.json'
    frame = dest/addon.take.frame_name(2)
    assert job.n == 33 and manifest.is_file()
    original = manifest.read_bytes()
    results = {}
    for kind, loading in [('checked_frame', True), ('replaced_file', False), ('manifest', True)]:
        addon.run(ctx, 'PREVIEW')
        previous = ob.data
        job.start(ctx, ob, loading=loading)
        advance(32)
        assert job.active and job.n == 32 and job.hits == 32
        path = manifest if kind == 'manifest' else frame
        saved = path.read_bytes()
        stat = path.stat()
        bad = bytearray(saved)
        bad[-1] ^= 1
        if kind == 'replaced_file':
            other = dest/'swapped.tmp'
            other.write_bytes(bad)
            os.utime(other, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            os.replace(other, path)
            assert path.stat().st_ino != stat.st_ino
        else:
            path.write_bytes(bad)
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2000000000))
        try:
            try:
                advance()
            except ValueError as exc:
                assert not old and ('改写' in str(exc) or '变更' in str(exc)), str(exc)
            assert not job.active and not job.worker.proc
            attached = previous != ob.data and ob.data.is_sequence
            results[kind] = dict(attached=attached, hits=job.hits, message=job.status)
            assert attached == old, results
            assert path.read_bytes() == bad
            if not old:
                assert ob.data == previous
        finally:
            path.write_bytes(saved)
    assert manifest.read_bytes() == original
    job.start(ctx, ob, loading=True)
    advance()
    assert job.hits == 33 and ob.data.is_sequence
    results['unchanged_hits'] = job.hits
    addon.run(ctx, 'PREVIEW')
    previous = ob.data
    p.resume = False
    job.start(ctx, ob)
    advance(2)
    fresh = job.dest
    assert fresh != dest
    early = fresh/addon.take.frame_name(1)
    before = early.stat()
    os.utime(early, ns=(before.st_atime_ns, before.st_mtime_ns+2000000000))
    try:
        advance()
    except ValueError as exc:
        assert not old and '改写' in str(exc), str(exc)
    results['changed_during_bake'] = dict(published=(fresh/'sequence.json').exists(), attached=ob.data != previous)
    assert results['changed_during_bake'] == dict(published=old, attached=old)
    assert len(list(fresh.glob('Cloud_*.vdb'))) == 33
    assert manifest.read_bytes() == original
    if not old:
        p.resume = True
        job.start(ctx, ob)
        advance()
        assert job.hits == 33 and job.dest == fresh and ob.data.is_sequence
        results['recovered_hits'] = job.hits
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    addon.register()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            checks = check(tmp, args.baseline)
    finally:
        job.stop()
        addon.unregister()
    report = dict(status='REPRODUCED' if args.baseline else 'PASS', blender=bpy.app.version_string,
                  version=addon.bl_info['version'], checks=checks)
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
    print('SEQUENCE', report)
