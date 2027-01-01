"""Reproduce a valid sequence.json replacement with unchanged numbered VDBs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bpy
import openvdb

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root), str(root/'tools')]
import aurelia_clouds as addon
from aurelia_clouds import handoff, batch, take
import verify_handoff as reader

ctx = bpy.context


def fingerprint(folder):
    return {p.relative_to(folder):(take.digest(p), p.stat().st_mtime_ns)
            for p in folder.rglob('*') if p.is_file()}


def fixture(folder):
    folder.mkdir()
    spec = dict(key='f'*20, start=1, count=2, dims=[8]*3, loop=False, mode='FIXED')
    rows = []
    for i in (1, 2):
        path = folder/take.frame_name(i)
        grids = []
        for name in ('density', 'sunlight'):
            grid = openvdb.FloatGrid()
            grid.name, grid['recipe'] = name, str(i)*20
            grid.getAccessor().setValueOn((0, 0, 0), .25*i)
            grids.append(grid)
        openvdb.write(str(path), grids=grids)
        rows.append(take.record(path, str(i)*20))
        volume = bpy.data.volumes.new(path.stem)
        volume.filepath = str(path)
        volume.is_sequence = i == 1
        volume.frame_start, volume.frame_duration, volume.frame_offset = 1, 2, 0
        ob = bpy.data.objects.new('Sequence' if i == 1 else 'Still', volume)
        ctx.scene.collection.objects.link(ob)
        ob.ac_cloud.is_cloud = True
        ob.ac_cloud.key = spec['key'] if i == 1 else rows[-1]['key']
    take.publish(folder, spec, rows)
    ctx.view_layer.update()
    addon.select(ctx, ctx.scene.objects['Still'])
    ctx.scene.objects['Sequence'].select_set(True)


def interrupt(folder, dest, export, when, old):
    manifest = folder/'sequence.json'
    backup = folder/'original.saved'
    spec, rows = take.inspect_manifest(folder)
    target = '_copy' if when == 'copy' else '_write_project'
    original = getattr(handoff, target)

    def inject(*args, **kwargs):
        if not backup.exists() and (when == 'write' or args[0] == manifest):
            info = manifest.stat()
            manifest.rename(backup)
            take.publish(folder, dict(spec, key='e'*20), rows)
            os.utime(manifest, ns=(info.st_atime_ns, info.st_mtime_ns))
            assert manifest.stat().st_size == info.st_size
            assert take.inspect_manifest(folder) == (dict(spec, key='e'*20), rows)
        return original(*args, **kwargs)

    try:
        with patch.object(handoff, target, inject):
            export(ctx, dest)
    except ValueError as exc:
        assert not old and '清单' in str(exc) and not dest.exists(), str(exc)
        if export == batch.export:
            checkpoint = json.loads((batch.partial(dest)/'batch.json').read_bytes())
            assert checkpoint['status'] == 'INTERRUPTED'
    else:
        assert old
        delivered, = (dest/'CloudBakes').rglob('sequence.json')
        actual, frames = take.inspect_manifest(delivered.parent)
        assert frames == rows and actual['key'] == ('e'*20 if when == 'copy' else spec['key'])
        assert delivered.parent.name.endswith(spec['key'])
    finally:
        assert backup.exists(), 'replacement was not injected'
        backup.replace(manifest)
    return ('wrong_key' if when == 'copy' else 'changed_source') if old else 'rejected'


def run(tmp, old):
    ctx.scene.ac_live = False
    folder = tmp/'source'
    fixture(folder)
    before, checks = fingerprint(folder), {}
    for name, export in (('single', handoff.export), ('batch', batch.export)):
        if name == 'batch':
            other = bpy.data.scenes.new('2 Sequence')
            ctx.scene.name = '1 Still'
            other.ac_batch_include = ctx.scene.ac_batch_include = True
            ob = ctx.scene.objects['Sequence']
            other.collection.objects.link(ob)
            ctx.scene.collection.objects.unlink(ob)
        dest = tmp/name
        report = export(ctx, dest)
        saved = fingerprint(dest)
        count, size = reader.verify(dest)
        assert count == (4 if name == 'single' else 5) and size == report['bytes']
        if name == 'batch':
            assert [len(r['files']) for r in report['shots']] == [1, 3]
        checks[name+'_reader'] = count
        try:
            export(ctx, dest)
        except ValueError as exc:
            assert '已存在' in str(exc)
        else:
            raise AssertionError('overwrote an existing delivery')
        for when in ('copy', 'write'):
            checks[name+'_'+when] = interrupt(folder, tmp/(name+when), export, when, old)
            assert fingerprint(folder) == before and fingerprint(dest) == saved
        checks[name+'_protected'] = True
    return checks


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    assert __debug__ and bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert args.report.is_absolute() and not args.report.exists()
    assert Path(addon.__file__).resolve().parent == root/'aurelia_clouds'
    assert Path(reader.__file__).resolve() == root/'tools'/'verify_handoff.py'
    hashes = {m.__name__:hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
              for m in (handoff, batch, reader)}
    if args.baseline:
        assert hashes[handoff.__name__] == 'b418eab39f68e9b47959bcdf9e36a75727bbae3473de4c153b79f665f782b579'
        assert hashes[batch.__name__] == '9bbe8af76dea2d9c6ed5633d1db472c944ea130c74b308a292f614a354cb8f90'
    addon.register()
    try:
        with tempfile.TemporaryDirectory() as directory:
            checks = run(Path(directory), args.baseline)
    finally:
        addon.unregister()
    report = dict(status='REPRODUCED' if args.baseline else 'PASS', blender=bpy.app.version_string,
                  version=addon.bl_info['version'], checks=checks, sha256=hashes)
    with args.report.open('x', encoding='utf8') as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print('RECEIPT', report)
