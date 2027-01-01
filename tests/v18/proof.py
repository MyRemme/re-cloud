"""blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v18/proof.py -- INPUT_BLEND OUTPUT_PNG"""
import hashlib
import json
from pathlib import Path
import sys

import bpy
from mathutils import Vector
import numpy as np


WIDTH, HEIGHT = 640, 360
VIEW = Vector((-.16, 1., -.48)).normalized()
SKY = ((.32, .53, .78, 1.), (.025, .105, .32, 1.))


def signature(path):
    stat = path.stat()
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return dict(bytes=stat.st_size, mtime_ns=stat.st_mtime_ns, sha256=digest)


def matrix(ob):
    return [list(row) for row in ob.matrix_world]


def frame_clouds(sc):
    # Project all eight corners in camera coordinates, including each placement
    # of a shared Volume. Use the saved playhead for native VDB sequences.
    rotation = VIEW.to_track_quat('-Z', 'Y')
    inverse = rotation.inverted()
    clouds, files, corners = {}, {}, []
    dg = bpy.context.evaluated_depsgraph_get()
    for original in sorted(sc.objects, key=lambda o: o.name):
        if original.type != 'VOLUME':
            continue
        ob = original.evaluated_get(dg)
        grids = ob.data.grids
        grids.load()
        names = sorted(g.name for g in grids)
        if grids.error_message or not names or not ob.active_material:
            raise ValueError(f'{ob.name}: missing grids or material {grids.error_message}')
        path = Path(bpy.path.abspath(grids.frame_filepath, library=ob.data.library)).resolve()
        if path not in files:
            files[path] = signature(path)
        clouds[ob.name] = dict(vdb=str(path), grids=names, material=ob.active_material.name,
                               matrix=matrix(ob), sequence=ob.data.is_sequence)
        corners.extend(inverse @ (ob.matrix_world @ Vector(corner)) for corner in ob.bound_box)
    if not clouds:
        raise ValueError('No Volume objects in the saved scene')
    points = np.asarray(corners, dtype=np.float64)
    low, high = points.min(axis=0), points.max(axis=0)
    width, height, depth = high-low
    scale = 1.10*max(width, height*WIDTH/HEIGHT)
    if not np.isfinite(points).all() or scale <= 0:
        raise ValueError('Invalid world bounds for volumes')
    data = bpy.data.cameras.new('Proof')
    data.type = 'ORTHO'
    data.ortho_scale = scale
    data.clip_start, data.clip_end = .001*scale, 2*scale+depth
    cam = bpy.data.objects.new('Proof', data)
    sc.collection.objects.link(cam)
    center = (low+high)*.5
    cam.location = rotation @ Vector((center[0], center[1], high[2]+scale))
    cam.rotation_mode = 'QUATERNION'
    cam.rotation_quaternion = rotation
    sc.camera = cam
    bpy.context.view_layer.update()
    return clouds, files, dict(matrix=matrix(cam), ortho_scale=data.ortho_scale,
                               clip=[data.clip_start, data.clip_end], direction=list(VIEW))


def setup(sc):
    # Keep the benchmark sun, including its initial/final rotation. The only
    # geometry in the proof is the original set of volumes with native materials.
    suns = {}
    for ob in sc.objects:
        if ob.type == 'LIGHT' and ob.data.type == 'SUN' and not ob.hide_render:
            suns[ob.name] = dict(matrix=matrix(ob), energy=ob.data.energy,
                                 angle=ob.data.angle, color=list(ob.data.color))
        else:
            ob.hide_render = ob.type != 'VOLUME'
    sc.world = bpy.data.worlds.new('Proof Sky')
    tree = sc.world.node_tree
    tree.nodes.clear()
    coords = tree.nodes.new('ShaderNodeTexCoord')
    split = tree.nodes.new('ShaderNodeSeparateXYZ')
    sky = tree.nodes.new('ShaderNodeValToRGB')
    for element, color in zip(sky.color_ramp.elements, SKY):
        element.color = color
    bg = tree.nodes.new('ShaderNodeBackground')
    out = tree.nodes.new('ShaderNodeOutputWorld')
    # Window coordinates vary vertically even with parallel orthographic rays.
    tree.links.new(coords.outputs['Window'], split.inputs[0])
    tree.links.new(split.outputs['Y'], sky.inputs['Fac'])
    tree.links.new(sky.outputs['Color'], bg.inputs['Color'])
    tree.links.new(bg.outputs[0], out.inputs['Surface'])
    render = sc.render
    render.engine = 'CYCLES'
    render.use_compositing = render.use_sequencer = render.use_border = False
    render.use_motion_blur = render.film_transparent = render.use_multiview = False
    render.resolution_x, render.resolution_y, render.resolution_percentage = WIDTH, HEIGHT, 100
    render.pixel_aspect_x = render.pixel_aspect_y = 1.
    render.dither_intensity = 0.
    render.use_stamp = False
    render.image_settings.file_format = 'PNG'
    render.image_settings.color_mode = 'RGB'
    render.image_settings.color_depth = '8'
    sc.display_settings.display_device = 'sRGB'
    view = sc.view_settings
    view.view_transform, view.look = 'AgX', 'AgX - Medium High Contrast'
    view.exposure, view.gamma = 0., 1.
    view.use_curve_mapping = view.use_white_balance = False
    cycles = sc.cycles
    cycles.device = 'CPU'
    cycles.samples, cycles.seed, cycles.time_limit = 8, 13, 0.
    cycles.use_adaptive_sampling = cycles.use_animated_seed = cycles.use_denoising = False
    cycles.volume_step_rate, cycles.volume_max_steps, cycles.volume_bounces = .8, 2048, 1
    bpy.context.view_layer.update()
    return dict(engine=render.engine, device=cycles.device, resolution=[WIDTH, HEIGHT],
                samples=cycles.samples, seed=cycles.seed, adaptive=cycles.use_adaptive_sampling,
                denoise=cycles.use_denoising, volume_step_rate=cycles.volume_step_rate,
                volume_max_steps=cycles.volume_max_steps, volume_bounces=cycles.volume_bounces,
                transform=view.view_transform, look=view.look, exposure=view.exposure,
                sky=SKY, suns=suns)


def measure(path):
    # Compare actual RGB8 pixels, excluding variable PNG metadata. Blender
    # returns rows bottom-up, so flip to conventional top-down order first.
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        image.colorspace_settings.name = 'Non-Color'
        if tuple(image.size) != (WIDTH, HEIGHT):
            raise ValueError(f'Unexpected PNG dimensions {tuple(image.size)}')
        raw = np.empty(WIDTH*HEIGHT*4, dtype=np.float32)
        image.pixels.foreach_get(raw)
        rgb = np.rint(raw.reshape(HEIGHT, WIDTH, 4)[::-1, :, :3]*255).astype(np.uint8)
    finally:
        bpy.data.images.remove(image)
    luma = rgb @ np.array([.2126, .7152, .0722])
    # Empty sky margins provide a reference for each row of the gradient.
    background = np.median(rgb[:, :8], axis=1, keepdims=True)
    mask = np.max(np.abs(rgb-background), axis=2) > 4
    if mask.mean() < .0005:
        raise ValueError('No visible cloud against the sky')
    return dict(rgb_sha256=hashlib.sha256(rgb.tobytes()).hexdigest(),
                luma_mean=float(luma.mean()), luma_std=float(luma.std()),
                luma_min=float(luma.min()), luma_max=float(luma.max()),
                luma_p01_p50_p99=np.percentile(luma, [1, 50, 99]).tolist(),
                foreground_fraction=float(mask.mean()), foreground_luma_mean=float(luma[mask].mean()))


def main():
    if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
        raise RuntimeError('Use a fresh background Blender with --factory-startup')
    args = sys.argv[sys.argv.index('--')+1:]
    source, output = (Path(arg).resolve() for arg in args[:2])
    if source.suffix.lower() != '.blend' or output.suffix != '.png':
        raise ValueError('Expected INPUT_BLEND OUTPUT_PNG')
    original = signature(source)
    if bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False) != {'FINISHED'}:
        raise RuntimeError(f'Could not open {source}')
    sc = bpy.context.scene
    if len(args) == 3:
        sc.frame_set(int(args[2]))
    settings = setup(sc)
    clouds, files, camera = frame_clouds(sc)
    output.parent.mkdir(parents=True, exist_ok=True)
    sidecar = output.with_suffix('.json')
    for dest in (output, sidecar):
        if dest.exists() and any(dest.samefile(p) for p in (source, *files)):
            raise ValueError(f'Output aliases an input file: {dest}')
    sc.render.filepath = str(output)
    if bpy.ops.render.render(write_still=True) != {'FINISHED'}:
        raise RuntimeError('Cycles failed to render the proof')
    pixels = measure(output)
    if signature(source) != original or any(signature(path) != stamp for path, stamp in files.items()):
        raise RuntimeError('The blend file or a rendered VDB changed')
    report = dict(status='PASS', blender=bpy.app.version_string, source=str(source), blend=original,
                  frame=sc.frame_current, subframe=sc.frame_subframe, settings=settings, camera=camera,
                  objects=len(clouds), volumes=clouds, vdb={str(k):v for k,v in files.items()},
                  inputs_unchanged=True, png_sha256=signature(output)['sha256'], **pixels)
    sidecar.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
    print('PROOF PASS', output, len(clouds), pixels['rgb_sha256'], flush=True)


if __name__ == '__main__':
    main()
