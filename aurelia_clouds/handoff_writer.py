"""Isolated factory Blender process. Assemble a native scene from the staged collection."""
import json
from pathlib import Path
import sys

import bpy
from mathutils import Matrix


def configure_shot(scene, shot):
    scene.name = shot['name']
    scene.frame_end = shot['end']
    scene.frame_start = shot['start']
    scene.frame_current = scene.frame_start
    render = scene.render
    for name, value in shot['render'].items():
        setattr(render, name, value)
    camera = shot.get('camera')
    if camera:
        data = bpy.data.cameras.new(camera['name'])
        for name, value in camera['settings'].items():
            setattr(data, name, value)
        obj = bpy.data.objects.new(camera['name'], data)
        scene.collection.objects.link(obj)
        for name, value in camera['dof'].items():
            setattr(data.dof, name, value)
        matrix = Matrix(camera['matrix'])
        obj.matrix_world = matrix
        if any(abs(a-b)>1e-5 for row, base in zip(matrix, obj.matrix_basis) for a,b in zip(row,base)):
            anchor = bpy.data.objects.new('镜头 · 世界坐标', None)
            scene.collection.objects.link(anchor)
            obj.parent = anchor
            obj.matrix_basis = Matrix.Identity(4)
            obj.matrix_parent_inverse = matrix
        scene.camera = obj


def write(directory, fps, fps_base, shot=None):
    source = directory/'cloud-library.blend'
    project = directory/'Clouds.blend'
    if not bpy.app.background or bpy.data.filepath or project.exists():
        raise ValueError('交接进程需要独立的空白工程与新目录')
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = 'Clouds'
    scene.render.fps = fps
    scene.render.fps_base = fps_base
    factory_libraries = set(bpy.data.libraries)
    with bpy.data.libraries.load(str(source), link=False) as (library, output):
        if library.scenes or len(library.collections) != 1:
            raise ValueError('交接文件应只包含一个云集合')
        output.collections = library.collections
    collection, = output.collections
    scene.collection.children.link(collection)
    # Appending leaves a library record for the staging file itself even when
    # every appended data-block is local. Remove only that unused record.
    for lib in set(bpy.data.libraries) - factory_libraries:
        if Path(lib.filepath).resolve() != source or lib.users_id:
            raise ValueError('交接场景仍引用外部库 · '+lib.name)
        bpy.data.libraries.remove(lib)
    volumes = [ob.data for ob in scene.objects if ob.type == 'VOLUME']
    if not volumes:
        raise ValueError('交接文件缺少体积云')
    sequences = [v for v in volumes if v.is_sequence]
    if sequences:
        scene.frame_end = max(v.frame_start + v.frame_duration - 1 for v in sequences)
        scene.frame_start = min(v.frame_start for v in sequences)
        scene.frame_current = scene.frame_start
    if shot:
        configure_shot(scene, shot)
    cache_root = Path(shot['cache_root']) if shot else directory
    for volume in volumes:
        path = Path(bpy.path.abspath(volume.filepath, start=str(directory))).resolve()
        if (not path.is_relative_to(directory/'CloudBakes')
                or not (cache_root/path.relative_to(directory)).is_file()):
            raise ValueError('交接场景的 VDB 路径无效')
        volume.filepath = '//' + path.relative_to(directory).as_posix()
    bpy.context.preferences.filepaths.save_version = 0
    bpy.context.preferences.filepaths.file_preview_type = 'NONE'
    if bpy.ops.wm.save_as_mainfile(filepath=str(project), relative_remap=False, compress=True) != {'FINISHED'}:
        raise RuntimeError('无法保存交接工程')


if __name__ == '__main__':
    directory, fps, fps_base, shot = sys.argv[sys.argv.index('--')+1:]
    write(Path(directory).resolve(), int(fps), float(fps_base), json.loads(shot))
