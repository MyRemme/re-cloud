"""Read the 252-frame migration sample in a factory Blender process without re-cloud.

Run after verifying handoff.json with tools/verify_handoff.py. Pass the extracted
sample folder after Blender's -- delimiter. This test never edits the sample.
"""
import hashlib
import json
from pathlib import Path
import sys

import bpy


def read_sample(root):
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object, 'ac_cloud')
    index = json.loads((root/'handoff.json').read_bytes())['blake2b_256']
    bpy.ops.wm.open_mainfile(filepath=str(root/'Clouds.blend'), load_ui=True, use_scripts=False)
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object, 'ac_cloud')
    scene = bpy.context.scene
    assert not bpy.data.libraries and len(bpy.data.scenes) == 1
    assert (scene.frame_start, scene.frame_end) == (100, 351)
    ob, = [o for o in scene.objects if o.type == 'VOLUME']
    assert ob.data.filepath.startswith('//') and ob.data.is_sequence
    manifest, = (root/'CloudBakes').rglob('sequence.json')
    seen = set()
    for frame in range(100, 353):
        scene.frame_set(frame)
        grids = ob.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.grids
        grids.load()
        assert not grids.error_message and {g.name for g in grids} == {'density', 'sunlight'}, frame
        path = Path(bpy.path.abspath(grids.frame_filepath)).resolve()
        assert path == manifest.parent/f'Cloud_{(frame-100)%252+1:05d}.vdb', (frame, path)
        digest = hashlib.blake2b(path.read_bytes(), digest_size=32).hexdigest()
        assert digest == index[path.relative_to(root).as_posix()], (frame, path)
        seen.add(path)
    assert len(seen) == 252
    return dict(status='PASS', blender=bpy.app.version_string, frames=len(seen),
                first=100, last=351, repeat=352, plugin_enabled=False, linked_libraries=0,
                verified_grids=['density', 'sunlight'])


if __name__ == '__main__':
    if not bpy.app.background or bpy.data.filepath or '--factory-startup' not in sys.argv:
        raise RuntimeError('Use Blender -b --factory-startup with no .blend file')
    directory, = sys.argv[sys.argv.index('--')+1:]
    result = read_sample(Path(directory).resolve(strict=True))
    output = Path(__file__).resolve().with_name('native_report.json')
    output.write_text(json.dumps(result, indent=2)+'\n', encoding='utf8')
    print('NATIVE PASS', result, flush=True)
