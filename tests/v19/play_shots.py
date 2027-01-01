"""Check every frame of the 5.2.2 two-shot delivery in a factory Blender, without the add-on."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zipfile

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'tools'))
from verify_handoff import verify


def shot(root, item, spec):
    start, end, count, lens = spec
    project = root/item['project']
    assert bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False, use_scripts=False) == {'FINISHED'}
    scene = bpy.context.scene
    assert len(bpy.data.scenes) == 1 and not bpy.data.libraries
    assert not hasattr(bpy.types.Object, 'ac_cloud') and 'aurelia_clouds' not in sys.modules
    assert (scene.frame_start, scene.frame_end) == (start, end) == (item['start'], item['end'])
    assert scene.render.fps == item['fps'] and abs(scene.render.fps_base-item['fps_base']) < 1e-6
    assert scene.camera.data.lens == lens
    volumes = [o for o in scene.objects if o.type == 'VOLUME']
    assert len(volumes) == count == item['count'] and sum(o.data.is_sequence for o in volumes) == 1
    frames = []
    for frame in range(start, end+1):
        scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        for ob in volumes:
            assert ob.active_material and ob.data.filepath.startswith('//')
            grids = ob.evaluated_get(graph).data.grids
            grids.load()
            assert not grids.error_message and sorted(g.name for g in grids) == ['density', 'sunlight']
            current = Path(bpy.path.abspath(grids.frame_filepath)).resolve().relative_to(root)
            assert current.as_posix() in item['files']
            if ob.data.is_sequence:
                assert current.name == f'Cloud_{frame-6:05d}.vdb'
                frames.append(current.as_posix())
            else:
                assert current.parts[:2] == ('CloudBakes', 'Stills')
    return dict(name=item['name'], project=item['project'], start=start, end=end, objects=count,
                lens=lens, sequence_frames=frames, volume_reads=count*(end-start+1))


def run(archive, expected):
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert digest == expected
    with tempfile.TemporaryDirectory(prefix='re-cloud-接收-') as folder, zipfile.ZipFile(archive) as z:
        root = Path(folder).resolve()
        z.extractall(root)
        before = {p: p.stat().st_mtime_ns for p in root.rglob('*') if p.is_file()}
        assert verify(root) == (10, 5728956)
        data = json.loads((root/'batch.json').read_bytes())
        rows = [shot(root, item, spec) for item, spec in
                zip(data['shots'], [(7, 11, 2, 38), (8, 10, 3, 58)], strict=True)]
        assert rows[0]['sequence_frames'][1:4] == rows[1]['sequence_frames']
        assert verify(root) == (10, 5728956)
        assert {p: p.stat().st_mtime_ns for p in root.rglob('*') if p.is_file()} == before
        bpy.ops.wm.read_factory_settings(use_empty=True)
    return dict(status='PASS', blender=bpy.app.version_string, without_addon=True, shots=rows,
                archive=archive.name, sha256=digest, delivery_unchanged=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    result = run(args.archive, args.sha256)
    with args.report.open('x', encoding='utf8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print('NATIVE SHOTS PASS', result['blender'], result['sha256'])
