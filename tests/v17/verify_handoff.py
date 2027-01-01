"""Create a portable handoff in a temporary cache and open it in factory Blender."""
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Run with Blender -b --factory-startup and no .blend file')

here = Path(__file__).resolve().parent
ctx = bpy.context
FRAMES = (7, 9, 11)
FPS, FPS_BASE = 30, 1.001


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def signature(root):
    return {p:(p.stat().st_mtime_ns, digest(p)) for p in root.rglob('*') if p.is_file()}


def matrix(ob):
    return [v for row in ob.matrix_world for v in row]


def material(ob):
    tree = ob.active_material.node_tree
    nodes = sorted((n.name, n.bl_idname) for n in tree.nodes)
    links = sorted((l.from_node.name, l.from_socket.name, l.to_node.name, l.to_socket.name) for l in tree.links)
    ramps = sorted((n.name, [(e.position, tuple(e.color)) for e in n.color_ramp.elements])
                   for n in tree.nodes if n.type == 'VALTORGB')
    return hashlib.sha256(repr((nodes, links, ramps)).encode()).hexdigest()


def timing(volume):
    if not volume.is_sequence:
        return None
    return [volume.frame_start, volume.frame_duration, volume.frame_offset, volume.sequence_mode]


def native(directory):
    assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object,'ac_cloud')
    expected = json.loads((directory.parent/'expected.json').read_bytes())
    bpy.ops.wm.open_mainfile(filepath=str(directory/'Clouds.blend'), load_ui=True, use_scripts=False)
    assert not hasattr(bpy.types.Object,'ac_cloud')
    assert len(bpy.data.scenes) == 1 and not bpy.data.libraries
    assert (ctx.scene.frame_start, ctx.scene.frame_end) == (FRAMES[0], FRAMES[-1])
    assert ctx.scene.render.fps == FPS and abs(ctx.scene.render.fps_base-FPS_BASE) < 1e-6
    volumes = [o for o in ctx.scene.objects if o.type == 'VOLUME']
    assert len(volumes) == len(expected) == 3
    anchor, = (o for o in ctx.scene.objects if o.type == 'EMPTY')
    assert not anchor.parent and anchor.data is None and len(anchor.children) == 1
    assert set(bpy.data.objects) == set(ctx.scene.objects) == {anchor, *volumes}
    assert set(bpy.data.volumes) == {o.data for o in volumes}
    for frame in FRAMES:
        ctx.scene.frame_set(frame)
        dg = ctx.evaluated_depsgraph_get()
        for ob, item in zip(sorted(volumes, key=lambda o:o.matrix_world.translation.x), expected):
            assert ob.parent == (anchor if item['sheared'] else None)
            assert max(abs(a-b) for a,b in zip(matrix(ob), item['matrix'])) < 1e-5, ob.name
            assert material(ob) == item['material'] and timing(ob.data) == item['timing'], ob.name
            assert ob.data.filepath.startswith('//'), ob.data.filepath
            grids = ob.evaluated_get(dg).data.grids
            grids.load()
            assert not grids.error_message and {g.name for g in grids} == {'density','sunlight'}
            path = Path(bpy.path.abspath(grids.frame_filepath)).resolve()
            assert path.is_relative_to(directory/'CloudBakes') and digest(path) == item['frames'][str(frame)]
    print('NATIVE HANDOFF PASS', len(volumes), FRAMES, flush=True)


def state():
    return (bpy.data.filepath, ctx.scene.session_uid, ctx.scene.frame_current, ctx.scene.frame_subframe,
            ctx.scene.frame_start, ctx.scene.frame_end, ctx.scene.render.fps, ctx.scene.render.fps_base,
            tuple(sorted((item.session_uid, item.name) for item in ids) for ids in
                  (bpy.data.scenes, bpy.data.collections, bpy.data.objects, bpy.data.volumes)),
            [(sorted(o.session_uid for o in c.objects), sorted(child.session_uid for child in c.children))
             for c in (ctx.scene.collection, *bpy.data.collections)],
            ctx.object.session_uid, sorted(o.session_uid for o in ctx.selected_objects),
            sorted((o.session_uid, o.data.session_uid, o.data.filepath, o.active_material.session_uid,
                    material(o), timing(o.data), matrix(o)) for o in ctx.scene.objects if o.type == 'VOLUME'))


def create_cloud(seed):
    addon.select(ctx, ctx.scene.objects['Cube'])
    ctx.scene.ac_cloud.seed = seed
    addon.run(ctx,'NEW')
    return ctx.object


def setup(cache):
    sc = ctx.scene
    sc.ac_live = False
    sc.render.fps, sc.render.fps_base = FPS, FPS_BASE
    sc.ac_cloud.folder = str(cache)
    sc.ac_cloud.preview = '96'
    for seed in (3, 5):
        still = create_cloud(seed)
        still.ac_cloud.quality = '256'
        addon.run(ctx,'BAKE')
    addon.run(ctx,'LOOK_AZURE')
    shared = still.copy()
    sc.collection.objects.link(shared)
    shared.location = (12, -4, 2)
    shared.scale = (1.2, .8, 1.1)
    shared.material_slots[0].link = 'OBJECT'
    shared.active_material = still.active_material.copy()
    addon.select(ctx, shared)
    addon.run(ctx,'LOOK_JADE')
    assert material(shared) != material(still)
    # A rotated child under nonuniform scale has shear. Decomposing the matrix
    # into a single object's location, rotation and scale cannot preserve it.
    parent = sc.objects['Cube']
    parent.location, parent.rotation_euler = (-9, -3, 4), (.1, .2, .3)
    parent.scale = (2, .5, 1)
    still.parent = parent
    still.location = (-1, 2, 1)
    still.rotation_euler.z = .7854
    seq = create_cloud(7)
    addon.run(ctx,'ART_盛夏积云')
    p = seq.ac_cloud
    p.begin, p.end, p.seq_res, p.loop = FRAMES[0], FRAMES[-1], '64', False
    sc.frame_set(9, subframe=.375)
    addon.run(ctx,'SEQ_START')
    job = addon.sequence.job
    deadline = time.monotonic()+60
    while job.active:
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.004)
    assert seq.data.is_sequence and seq.data.sequence_mode == 'EXTEND', job.status
    addon.run(ctx,'LOOK_LILAC')
    still.select_set(True)
    shared.select_set(True)
    ctx.view_layer.update()
    assert len(ctx.selected_objects) == 3 and shared.data == still.data
    single = Path(bpy.path.abspath(still.data.filepath)).resolve()
    frames = [job.dest/f'Cloud_{i:05d}.vdb' for i in range(1,6)]
    expected = []
    for ob in sorted(ctx.selected_objects, key=lambda o:o.matrix_world.translation.x):
        files = {f:digest(frames[f-FRAMES[0]] if ob == seq else single) for f in FRAMES}
        expected.append(dict(matrix=matrix(ob), material=material(ob), timing=timing(ob.data), frames=files,
                             sheared=ob == still))
    return expected, [single,*frames,job.dest/'sequence.json']


@contextmanager
def damaged(path, corrupt=False):
    saved = path.rename(path.with_suffix('.backup'))
    try:
        if corrupt:
            data = bytearray(saved.read_bytes())
            data[len(data)//2] ^= 1
            path.write_bytes(data)
        yield
    finally:
        saved.replace(path)


def reject(dest):
    before = state()
    existing = signature(dest) if dest.exists() else None
    try:
        addon.handoff.export(ctx, dest)
    except (ValueError, RuntimeError, OSError) as exc:
        assert str(exc)
    else:
        raise AssertionError('Invalid handoff succeeded')
    assert state() == before
    if existing is None:
        assert not dest.exists()
    else:
        assert dest.is_dir() and signature(dest) == existing


def check_legacy(files, root):
    # 1.4 lacks per-frame hashes. Use the old manifest shape and validate against
    # the original FIXED recipe, not a grid's own metadata.
    manifest = files[-1]
    meta = json.loads(manifest.read_bytes())
    old = {k:meta[k] for k in ('key','start','count','loop','dims','bytes')}
    dest = root/'旧序列'
    with damaged(manifest):
        manifest.write_text(json.dumps(old), encoding='utf8')
        with damaged(files[4]):
            shutil.copyfile(files[3], files[4])
            reject(dest)
        p = ctx.object.ac_cloud
        seed = p.seed
        try:
            p.seed += 1
            reject(dest)
        finally:
            p.seed = seed
        before = state()
        addon.handoff.export(ctx, dest)
        assert state() == before
        assert (dest/'Clouds.blend').is_file()
        assert Counter(digest(p) for p in (dest/'CloudBakes').rglob('*.vdb')) == Counter(map(digest, files[:-1]))


def check(root):
    cache = root/'外部缓存'
    expected, files = setup(cache)
    total = sum(p.stat().st_size for p in files)
    before = state()
    assert not bpy.data.filepath
    initial = addon.handoff.inspect(ctx)
    assert initial['count'] == 3 and initial['bytes'] == total and not initial['missing'], initial
    assert state() == before
    source = root/'制作'/'原始.blend'
    source.parent.mkdir()
    bpy.ops.wm.save_as_mainfile(filepath=str(source))
    dest = root/'交付 初稿'
    before = state()
    original = signature(cache)
    project = (source.stat().st_mtime_ns, digest(source))
    report = addon.handoff.inspect(ctx, dest)
    assert report['count'] == 3 and report['bytes'] == total, report
    assert report['external'] and not report['missing'] and not report['errors'], report
    assert all(isinstance(row, str) for row in report['external'])
    occupied = root/'已有内容'
    occupied.mkdir()
    reject(occupied)
    (occupied/'existing.txt').write_text('keep', encoding='utf8')
    reject(occupied)
    with damaged(files[4]):
        missing = addon.handoff.inspect(ctx, dest)['missing']
        assert missing and all(isinstance(s, str) for s in missing)
        reject(dest)
    with damaged(files[4], corrupt=True):
        reject(dest)
    nodes = ctx.object.active_material.node_tree.nodes
    external = nodes.new('ShaderNodeTexCoord')
    try:
        external.object = ctx.scene.objects['Cube']
        assert addon.handoff.inspect(ctx, dest)['errors']
        reject(dest)
    finally:
        nodes.remove(external)
    check_legacy(files, root)
    result = addon.handoff.export(ctx, dest)
    assert isinstance(result, dict) and state() == before
    assert signature(cache) == original and (source.stat().st_mtime_ns,digest(source)) == project
    assert (dest/'Clouds.blend').is_file() and json.loads((dest/'handoff.json').read_bytes()) == result
    assert {p.name for p in dest.iterdir()} == {'Clouds.blend', 'handoff.json', 'CloudBakes'}
    copied = [p for p in (dest/'CloudBakes').rglob('*') if p.suffix == '.vdb' or p.name == 'sequence.json']
    assert Counter(map(digest, copied)) == Counter(map(digest, files)), 'Missing, extra or changed VDB/manifest'
    assert result['blake2b_256'] == {
        p.relative_to(dest).as_posix():hashlib.blake2b(p.read_bytes(),digest_size=32).hexdigest()
        for p in [*copied,dest/'Clouds.blend']}
    moved = root/'另一台机器'/'云与光 交接'
    shutil.copytree(dest, moved)
    (moved.parent/'expected.json').write_text(json.dumps(expected), encoding='utf8')
    proc = subprocess.run([bpy.app.binary_path,'-b','--factory-startup','--disable-autoexec','--python-exit-code','1',
                           '--python',str(Path(__file__).resolve()),'--','--native',str(moved)],
                          timeout=90, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(proc.stdout.decode('utf8',errors='replace'), flush=True)
    proc.check_returncode()
    assert b'NATIVE HANDOFF PASS' in proc.stdout and b'Library file, loading empty scene' not in proc.stdout
    return dict(status='PASS', count=report['count'], bytes=total, files=len(copied), native_frames=FRAMES,
                fps=FPS, fps_base=FPS_BASE, frame_range=[FRAMES[0], FRAMES[-1]], transform_parents=1,
                source_collections_unchanged=True, native_scenes=1, linked_libraries=0,
                shared=True, source_unchanged=True, shear=True, legacy=True,
                rejected=['empty_directory','existing','missing','same_size_damage',
                          'external_shader_object','legacy_swapped_frame','legacy_changed_recipe'])


if '--native' in sys.argv:
    native(Path(sys.argv[-1]).resolve())
else:
    sys.path.insert(0, str(here.parents[1]))
    import aurelia_clouds as addon
    addon.register()
    try:
        with tempfile.TemporaryDirectory(prefix='re-cloud-handoff-') as tmp:
            result = check(Path(tmp))
    finally:
        addon.unregister()
    (here/'handoff_report.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print('HANDOFF PASS', result, flush=True)
