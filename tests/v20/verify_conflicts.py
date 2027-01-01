"""Run in factory Blender, next to the extracted add-on. No CUDA or rendering.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 \
    --python tests/v20/verify_conflicts.py -- --report ABSOLUTE_JSON [--baseline]
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy
import openvdb


if not __debug__ or not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use factory background Blender without an input file or -O')
sys.dont_write_bytecode = True
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
import aurelia_clouds as addon
from aurelia_clouds import batch, handoff, take

assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
ctx = bpy.context


def write_frame(path, key, value):
    grids = []
    for name in ('density', 'sunlight'):
        grid = openvdb.FloatGrid()
        grid.name = name
        grid['recipe'] = key
        grid.getAccessor().setValueOn((0, 0, 0), value)
        grids.append(grid)
    openvdb.write(str(path), grids=grids)
    assert take.valid_frame(path, key)
    return take.record(path, key)


def fixture(directory):
    directory.mkdir()
    still = directory/('Cloud_'+('a'*20)+'.vdb')
    write_frame(still, 'a'*20, 1.)
    seq = directory/('f'*20)
    seq.mkdir()
    rows = [write_frame(seq/take.frame_name(i), str(i)*20, i*.25) for i in range(1, 4)]
    spec = dict(start=1, count=3, loop=False, dims=[8, 8, 8], mode='FIXED', key=seq.name)
    take.publish(seq, spec, rows)
    return still, seq, rows


def fingerprint(directory):
    return {p.relative_to(directory): (p.stat().st_mtime_ns, take.digest(p))
            for p in directory.rglob('*') if p.is_file()}


def native_cloud(scene, name):
    ob = bpy.data.objects.new(name, bpy.data.volumes.new(name))
    scene.collection.objects.link(ob)
    ob.ac_cloud.is_cloud = True
    return ob


def configure(ob, path, key, sequence=False):
    ob.ac_cloud.key = key
    ob.ac_cloud.stage = 'SEQUENCE' if sequence else 'BAKED'
    vol = ob.data
    vol.filepath = str(path)
    vol.is_sequence = sequence
    if sequence:
        vol.frame_start, vol.frame_duration, vol.frame_offset = 1, 3, 0
        vol.sequence_mode = 'EXTEND'


def check_delivery(dest, multi, expected, split, still_frame):
    report = json.loads((dest/('batch.json' if multi else 'handoff.json')).read_bytes())
    checks = report['blake2b_256']
    assets = {k for k in checks if k.startswith('CloudBakes/')}
    assert len(assets) == len(expected)
    assert sorted(checks[k] for k in assets) == sorted(take.digest(p) for p in expected)
    assert report['bytes'] == sum(p.stat().st_size for p in expected)
    assert all((dest/k).is_file() and take.digest(dest/k) == v for k,v in checks.items())
    assert {f.relative_to(dest).as_posix() for f in (dest/'CloudBakes').rglob('*') if f.is_file()} == assets
    if len(expected) > 1:
        manifest, = (dest/k for k in assets if k.endswith('/sequence.json'))
        assert {p.parent for p in (dest/k for k in assets)} == {manifest.parent}
        _, rows = take.inspect_manifest(manifest.parent)
        assert len(rows) == 3
        for i, row in enumerate(rows, 1):
            assert take.valid_frame(manifest.parent/take.frame_name(i), row['key'], row)
    if not multi:
        assert report['count'] == 2 and checks.keys()-assets == {'Clouds.blend'}
        return
    assert report['status'] == 'PASS' and report['unique_files'] == len(assets)
    assert report['copied'] == len(assets) and report['reused'] == 0
    shots = report['shots']
    assert len(shots) == (2 if split else 1) and sum(r['count'] for r in shots) == 2
    assert {r['project'] for r in shots} == checks.keys()-assets
    assert all(r['status'] == 'PASS' and set(r['files']) <= assets for r in shots)
    if split:
        single, full = sorted(shots, key=lambda r:len(r['files']))
        assert set(full['files']) == assets and len(single['files']) == 1
        shared = single['files'][0]
        assert Path(shared).name == still_frame.name and checks[shared] == take.digest(still_frame)
        assert report['saved_bytes'] == still_frame.stat().st_size


def trial(dest, ordered, expected, *, multi, split, outcome, still_frame):
    # Blender's selection order is not guaranteed. Give the actual single-shot
    # API a context with a deterministic selected_objects list. Batch exports
    # sort real scene/object names, set explicitly in run() below.
    context = SimpleNamespace(scene=ctx.scene, view_layer=ctx.view_layer, selected_objects=ordered)
    errors = []
    if multi:
        try:
            batch._plan(ctx)
        except ValueError as exc:
            errors.append(str(exc))
        export = lambda: batch.export(ctx, dest)
    else:
        info = handoff.inspect(context, dest)
        assert not info['missing'], info
        errors = info['errors']
        export = lambda: handoff.export(context, dest)
    assert bool(errors) == (outcome == 'rejected'), (dest.name, errors, outcome)
    if errors:
        assert any('配方' in msg for msg in errors), errors
    try:
        export()
    except ValueError as exc:
        assert not dest.exists() and '配方' in str(exc), (dest.name, exc)
        if outcome == 'rejected':
            assert not batch.partial(dest).exists(), 'Conflict reached a writer'
        else:
            assert outcome == 'late_failure' and '网格或配方校验失败' in str(exc), (dest.name, exc)
    else:
        assert outcome in ('shared', 'wrongly_accepted'), (dest.name, outcome)
        check_delivery(dest, multi, expected, split, still_frame)
    return outcome


def run(directory, baseline):
    scene = ctx.scene
    scene.ac_live = False
    scene.ac_batch_include = True
    source = directory/'source'
    still, seq, rows = fixture(source)
    before = fingerprint(source)
    first = native_cloud(scene, 'A')
    second = native_cloud(scene, 'B')
    frame = seq/take.frame_name(1)
    cases = {}
    extra = None
    try:
        for kind in ('static', 'mixed', 'split'):
            split = kind == 'split'
            if split:
                extra = bpy.data.scenes.new('Second')
                extra.ac_live = False
                extra.ac_batch_include = True
                extra.collection.objects.link(second)
                scene.collection.objects.unlink(second)
            expected = [still] if kind == 'static' else sorted(seq.iterdir())
            for conflict in (True, False):
                if kind == 'static':
                    configure(first, still, 'a'*20)
                    configure(second, still, ('b' if conflict else 'a')*20)
                else:
                    # Also exercise a non-first frame for valid cross-scene reuse.
                    index = 2 if split else 1
                    frame = seq/take.frame_name(index)
                    configure(first, frame, 'b'*20 if conflict else rows[index-1]['key'])
                    configure(second, seq/take.frame_name(1), seq.name, sequence=True)
                for reverse in (False, True):
                    ordered = [second, first] if reverse else [first, second]
                    for i, ob in enumerate(ordered):
                        ob.name = f'{i} Cloud {ob.data.name}'
                    if split:
                        scene.name, extra.name = ('2 A', '1 B') if reverse else ('1 A', '2 B')
                    ctx.view_layer.update()
                    for multi in ((True,) if split else (False, True)):
                        label = '_'.join([kind, 'conflict' if conflict else 'compatible',
                                          'BA' if reverse else 'AB', 'batch' if multi else 'single'])
                        outcome = 'rejected' if conflict else 'shared'
                        if baseline and split:
                            # 1.9 rejects even an identical frame used by two different shots.
                            outcome = 'rejected'
                        elif baseline and conflict:
                            outcome = 'late_failure' if kind == 'static' and reverse else 'wrongly_accepted'
                        cases[label] = trial(directory/label, ordered, expected, multi=multi, split=split,
                                             outcome=outcome, still_frame=frame)
                        assert fingerprint(source) == before, label
    finally:
        for ob in (first, second):
            volume = ob.data
            bpy.data.objects.remove(ob, do_unlink=True)
            bpy.data.volumes.remove(volume)
        if extra:
            bpy.data.scenes.remove(extra)
    assert len(cases) == 20
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    if not args.report.is_absolute():
        parser.error('--report must be an absolute path')
    version = tuple(addon.bl_info['version'])
    if args.baseline:
        assert version == (1, 9, 0), version
    data = dict(status='FAIL', blender=bpy.app.version_string, version=list(version),
                baseline=args.baseline, handoff_sha256=hashlib.sha256(Path(handoff.__file__).read_bytes()).hexdigest())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    try:
        addon.register()
        try:
            with tempfile.TemporaryDirectory(prefix='re-cloud-conflicts-') as folder:
                cases = run(Path(folder), args.baseline)
        finally:
            addon.unregister()
        data.update(status='PASS', cases=cases, source_unchanged=True,
                    reproduced=args.baseline, conflicts_blocked=not args.baseline)
    except Exception as exc:
        data['error'] = str(exc)
        raise
    finally:
        args.report.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    print('HANDOFF CONFLICTS PASS', len(cases), 'baseline' if args.baseline else 'candidate', flush=True)


if __name__ == '__main__':
    main()
