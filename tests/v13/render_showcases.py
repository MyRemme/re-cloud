"""Render the three Aurelia Clouds 1.3.0 showcase scenes in Studio13/ using --installed.

Scenes:
  --bool   -> Studio13/Cloud_Bool.png   (.blend): Boolean sculpture (SUBTRACT portal + SMOOTH_UNION crown)
  --hybrid -> Studio13/Cloud_Hybrid.png (.blend): Sunset HYBRID lighting + Scene Sun Lamp silver-lining/self-shadow
  --sea    -> Studio13/Cloud_Sea.png    (.blend): sunset_gold Cloud Sea (24 clouds, 3-tier LOD) encircling Floating Island
"""
import json
import math
import os
import shutil
import sys
import time
from math import pi
from pathlib import Path

import bmesh
import bpy
from mathutils import Euler, Vector

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[1]
STUDIO_DIR = ROOT / "Studio13"
_ART_ENV = os.environ.get("AURELIA_ARTIFACT_DIR")
ARTIFACT_DIR = Path(_ART_ENV) if _ART_ENV else None

if "--installed" in sys.argv:
    sys.path.insert(0, str(Path(os.environ["APPDATA"]) / "Blender Foundation/Blender/5.2/scripts/addons"))
else:
    sys.path.insert(0, str(ROOT))

import aurelia_clouds as a


def act(code):
    t0 = time.monotonic()
    res = bpy.ops.aurelia.cloud(action=code)
    assert res == {"FINISHED"}, f"Operator {code} failed: {res}"
    bpy.context.view_layer.update()
    dt = round(time.monotonic() - t0, 3)
    print("OP", code, dt, flush=True)
    return dt


def clear_scene():
    sc = bpy.context.scene
    for o in list(sc.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    for col in list(sc.collection.children):
        sc.collection.children.unlink(col)
        if not col.users:
            bpy.data.collections.remove(col)


def setup_world(stops, strength=1.0, z_min=-0.38, z_max=0.32):
    """Smooth vertical gradient world without clamp banding."""
    sc = bpy.context.scene
    world = sc.world or bpy.data.worlds.new("AureliaWorld")
    sc.world = world
    world.use_nodes = True
    tr = world.node_tree
    tr.nodes.clear()
    out = tr.nodes.new("ShaderNodeOutputWorld")
    out.location = (520, 0)
    bg = tr.nodes.new("ShaderNodeBackground")
    bg.location = (260, 0)
    bg.inputs["Strength"].default_value = strength
    ramp = tr.nodes.new("ShaderNodeValToRGB")
    ramp.location = (-40, 0)
    ramp.color_ramp.interpolation = "B_SPLINE"
    elems = ramp.color_ramp.elements
    while len(elems) > 2:
        elems.remove(elems[-1])
    elems[0].position = stops[0][0]
    elems[0].color = stops[0][1]
    elems[1].position = stops[-1][0]
    elems[1].color = stops[-1][1]
    for pos, col in stops[1:-1]:
        e = elems.new(pos)
        e.color = col
    mapn = tr.nodes.new("ShaderNodeMapRange")
    mapn.location = (-280, 0)
    mapn.inputs[1].default_value = z_min
    mapn.inputs[2].default_value = z_max
    sep = tr.nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-480, 0)
    coord = tr.nodes.new("ShaderNodeTexCoord")
    coord.location = (-680, 0)
    tr.links.new(coord.outputs["Normal"], sep.inputs[0])
    tr.links.new(sep.outputs[2], mapn.inputs[0])
    tr.links.new(mapn.outputs[0], ramp.inputs[0])
    tr.links.new(ramp.outputs[0], bg.inputs[0])
    tr.links.new(bg.outputs[0], out.inputs[0])


def make_camera(loc, target, lens=48.0):
    sc = bpy.context.scene
    cam_data = bpy.data.cameras.new("PreviewCam")
    cam_data.lens = lens
    cam_data.clip_end = 2500.0
    cam = bpy.data.objects.new("云朵预览", cam_data)
    sc.collection.objects.link(cam)
    sc.camera = cam
    cam.location = Vector(loc)
    direction = Vector(target) - Vector(loc)
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return cam


def add_sun(name, rot_deg, energy=6.5, color=(1.0, 0.72, 0.42), angle_deg=2.2):
    sc = bpy.context.scene
    ld = bpy.data.lights.new(name, type="SUN")
    ld.energy = energy
    ld.color = color
    ld.angle = math.radians(angle_deg)
    sun = bpy.data.objects.new(name, ld)
    sc.collection.objects.link(sun)
    sun.location = (0.0, 0.0, 45.0)
    sun.rotation_euler = Euler(tuple(math.radians(v) for v in rot_deg), "XYZ")
    return sun


def configure_common_render(res_x=1280, res_y=768, samples=34, exposure=0.25, vol_bounces=4):
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.render.resolution_percentage = 100
    sc.render.resolution_x = res_x
    sc.render.resolution_y = res_y
    sc.cycles.samples = samples
    sc.cycles.preview_samples = 8
    sc.cycles.use_denoising = True
    sc.cycles.volume_bounces = vol_bounces
    sc.cycles.volume_max_steps = 512
    sc.cycles.volume_step_rate = 1.0
    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Medium High Contrast"
    sc.view_settings.exposure = exposure


def render_gpu(name):
    """Mandatory GPU Render Priority: OPTIX -> CUDA -> CPU (CPU unchecked on GPU)."""
    sc = bpy.context.scene
    out_png = STUDIO_DIR / f"{name}.png"
    sc.render.filepath = str(out_png)
    pref = bpy.context.preferences.addons["cycles"].preferences
    last_err = None
    for backend in ("OPTIX", "CUDA", "CPU"):
        try:
            if backend in ("OPTIX", "CUDA"):
                pref.compute_device_type = backend
                pref.get_devices()
                matched = [d for d in pref.devices if d.type == backend]
                if not matched:
                    continue
                for dev in pref.devices:
                    dev.use = (dev.type == backend)
                sc.cycles.device = "GPU"
            else:
                pref.compute_device_type = "NONE"
                sc.cycles.device = "CPU"
                sc.render.threads_mode = "FIXED"
                sc.render.threads = max(1, (os.cpu_count() or 4) // 2)
            t0 = time.monotonic()
            bpy.ops.render.render(write_still=True)
            sec = round(time.monotonic() - t0, 3)
            print("RENDER_OK", name, "backend=", backend, "device=", sc.cycles.device, "sec=", sec, flush=True)
            assert backend in ("OPTIX", "CUDA"), f"Expected GPU backend, fell back to {backend}"
            if ARTIFACT_DIR is not None:
                ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
                shutil.copy2(out_png, ARTIFACT_DIR / out_png.name)
            return {"backend": backend, "sec": sec, "png": str(out_png), "bytes": out_png.stat().st_size}
        except Exception as exc:
            last_err = exc
            print("RENDER_FALLBACK", name, backend, type(exc).__name__, str(exc).splitlines()[0][:140], flush=True)
    raise RuntimeError(f"All Cycles backends failed for {name}: {last_err}")


def save_blend(name):
    sc = bpy.context.scene
    sc.ac_cloud.folder = "//CloudBakes/"
    sc.render.filepath = f"//{name}.png"
    bpy.context.preferences.filepaths.save_version = 0
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                sp = area.spaces.active
                sp.region_3d.view_perspective = "CAMERA"
                sp.overlay.show_overlays = False
                sp.show_region_ui = True
    target = STUDIO_DIR / f"{name}.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(target), relative_remap=False)
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_as_mainfile(filepath=str(target))
    return str(target)


def build_floating_island():
    """Stylized rocky floating island + moss plateau + tiny sunlit pavilion silhouette."""
    sc = bpy.context.scene
    col = bpy.data.collections.new("浮岛场景")
    sc.collection.children.link(col)

    # 1. Stylized rocky underside + plateau top (single clean manifold mesh for sea_avoid_obj)
    mesh = bpy.data.meshes.new("Floating_Island_Mesh")
    bm = bmesh.new()
    rings = [
        (-16.5, 0.35, 0.0),
        (-13.2, 2.2, 0.45),
        (-9.4, 5.2, 0.85),
        (-5.2, 8.8, 1.15),
        (-1.4, 12.2, 1.25),
        (1.6, 13.4, 0.85),
        (3.4, 12.4, 0.45),
        (4.2, 9.6, 0.25),
    ]
    segs = 32
    ring_verts = []
    for r_idx, (z_val, rad, rough) in enumerate(rings):
        row = []
        for s in range(segs):
            ang = 2.0 * pi * s / segs
            wobble = (
                1.0
                + 0.12 * math.sin(3.0 * ang + r_idx * 0.7)
                + 0.07 * math.cos(5.0 * ang - r_idx * 1.1)
                + 0.04 * math.sin(7.0 * ang + r_idx * 1.9)
            )
            r_cur = rad * (1.0 + (wobble - 1.0) * (0.4 + 0.6 * min(1.0, rough)))
            z_cur = z_val + rough * 0.55 * math.sin(4.0 * ang + r_idx)
            row.append(bm.verts.new((r_cur * math.cos(ang), r_cur * math.sin(ang), z_cur)))
        ring_verts.append(row)

    for r_idx in range(len(ring_verts) - 1):
        a_row = ring_verts[r_idx]
        b_row = ring_verts[r_idx + 1]
        for s in range(segs):
            sn = (s + 1) % segs
            bm.faces.new((a_row[s], a_row[sn], b_row[sn], b_row[s]))

    # Cap bottom tip and raised plateau center
    bot_tip = bm.verts.new((0.0, 0.0, -17.8))
    top_ctr = bm.verts.new((0.0, 0.0, 5.2))
    for s in range(segs):
        sn = (s + 1) % segs
        bm.faces.new((bot_tip, ring_verts[0][sn], ring_verts[0][s]))
        bm.faces.new((top_ctr, ring_verts[-1][s], ring_verts[-1][sn]))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    for poly in mesh.polygons:
        poly.use_smooth = True

    island = bpy.data.objects.new("Floating_Island", mesh)
    col.objects.link(island)
    island.location = (0.0, 0.0, 0.0)

    # Procedural rock-to-moss-top shader using Normal.Z + Object.Z
    mat = bpy.data.materials.new("Mat_FloatingIsland")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.86
    geom = nt.nodes.new("ShaderNodeNewGeometry")
    sep_n = nt.nodes.new("ShaderNodeSeparateXYZ")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.52
    ramp.color_ramp.elements[0].color = (0.14, 0.13, 0.16, 1.0)  # Slate cliff rock
    e_mid = ramp.color_ramp.elements.new(0.68)
    e_mid.color = (0.28, 0.22, 0.18, 1.0)  # Warm cliff rim
    ramp.color_ramp.elements[1].position = 0.78
    ramp.color_ramp.elements[1].color = (0.24, 0.36, 0.18, 1.0)  # Sunlit moss grass
    nt.links.new(geom.outputs["Normal"], sep_n.inputs[0])
    nt.links.new(sep_n.outputs[2], ramp.inputs[0])
    nt.links.new(ramp.outputs[0], bsdf.inputs["Base Color"])
    nt.links.new(bsdf.outputs[0], out.inputs[0])
    island.data.materials.append(mat)

    # 2. Small stylized pavilion / pagoda silhouette on the plateau for scale & 《云上春庭》 charm
    pav_mesh = bpy.data.meshes.new("Pavilion_Mesh")
    bm2 = bmesh.new()
    # Base plinth
    bmesh.ops.create_cone(bm2, cap_ends=True, cap_tris=False, segments=8, radius1=3.0, radius2=2.7, depth=0.9)
    for v in bm2.verts:
        v.co.z += 5.2
    # Pillars & inner core
    res_core = bmesh.ops.create_cone(bm2, cap_ends=True, cap_tris=False, segments=8, radius1=1.65, radius2=1.55, depth=2.6)
    for v in res_core["verts"]:
        v.co.z += 6.9
    # Swept eaves roof
    res_roof1 = bmesh.ops.create_cone(bm2, cap_ends=True, cap_tris=False, segments=8, radius1=3.8, radius2=1.2, depth=1.6)
    for v in res_roof1["verts"]:
        v.co.z += 8.8
    # Upper spire roof
    res_roof2 = bmesh.ops.create_cone(bm2, cap_ends=True, cap_tris=False, segments=8, radius1=2.1, radius2=0.12, depth=2.0)
    for v in res_roof2["verts"]:
        v.co.z += 10.3
    bmesh.ops.recalc_face_normals(bm2, faces=bm2.faces)
    bm2.to_mesh(pav_mesh)
    bm2.free()
    pav = bpy.data.objects.new("云庭小亭", pav_mesh)
    col.objects.link(pav)
    pav.parent = island
    pmat = bpy.data.materials.new("Mat_Pavilion")
    pmat.use_nodes = True
    pbsdf = pmat.node_tree.nodes.get("Principled BSDF")
    pbsdf.inputs["Base Color"].default_value = (0.48, 0.22, 0.16, 1.0)
    pbsdf.inputs["Roughness"].default_value = 0.52
    pav.data.materials.append(pmat)

    # Warm glowing lantern orb inside pavilion
    lmesh = bpy.data.meshes.new("Lantern_Mesh")
    bm3 = bmesh.new()
    bmesh.ops.create_icosphere(bm3, subdivisions=2, radius=0.65)
    bm3.to_mesh(lmesh)
    bm3.free()
    lantern = bpy.data.objects.new("云庭灯火", lmesh)
    col.objects.link(lantern)
    lantern.parent = island
    lantern.location = (0.0, 0.0, 6.8)
    lmat = bpy.data.materials.new("Mat_Lantern")
    lmat.use_nodes = True
    lbsdf = lmat.node_tree.nodes.get("Principled BSDF")
    lbsdf.inputs["Base Color"].default_value = (1.0, 0.80, 0.42, 1.0)
    lbsdf.inputs["Emission Color"].default_value = (1.0, 0.72, 0.28, 1.0)
    lbsdf.inputs["Emission Strength"].default_value = 14.0
    lantern.data.materials.append(lmat)

    bpy.context.view_layer.update()
    return island


def build_bool_showcase():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(STUDIO_DIR / "CloudBakes")
    configure_common_render(res_x=1280, res_y=768, samples=34, exposure=0.35, vol_bounces=4)
    setup_world(
        [
            (0.0, (0.032, 0.125, 0.295, 1.0)),
            (0.55, (0.21, 0.37, 0.62, 1.0)),
            (1.0, (0.54, 0.69, 0.86, 1.0)),
        ],
        strength=1.0,
        z_min=-0.38,
        z_max=0.32,
    )

    # Base cloud arch body (rounded smooth cube with Subsurf -> auto SOLID)
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 0.0))
    base = bpy.context.object
    base.name = "Source · CloudArch"
    base.scale = (5.6, 2.35, 3.35)
    sub = base.modifiers.new("Subsurf", "SUBSURF")
    sub.levels = 3
    sub.render_levels = 3
    bpy.context.view_layer.update()

    # Boolean #1: SUBTRACT arched portal tunnel cleanly punching through Y
    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=1.95, depth=10.5, location=(0.0, 0.0, -0.35), rotation=(pi / 2, 0.0, 0.0))
    portal = bpy.context.object
    portal.name = "Bool · PortalCut"
    portal.scale = (1.08, 1.28, 1.0)

    # Boolean #2: SMOOTH_UNION crown puff fused smoothly onto top-left
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=2.15, location=(-1.45, 0.1, 3.15))
    crown1 = bpy.context.object
    crown1.name = "Bool · CrownLeft"
    crown1.scale = (1.18, 0.92, 0.96)

    # Boolean #3: SMOOTH_UNION crown puff fused smoothly onto top-right
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=1.75, location=(1.85, -0.15, 2.75))
    crown2 = bpy.context.object
    crown2.name = "Bool · CrownRight"
    crown2.scale = (1.12, 0.95, 0.92)
    bpy.context.view_layer.update()

    # Convert base to model cloud
    a.select(bpy.context, base)
    sc.ac_hide_source = True
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    assert p.surface == "SOLID", f"Expected auto SOLID on CloudArch, got {p.surface}"

    # Add the 3 boolean operands cleanly via BOOL_ADD
    for operand, op_kind, smooth_val in [
        (portal, "SUBTRACT", 8.0),
        (crown1, "SMOOTH_UNION", 13.0),
        (crown2, "SMOOTH_UNION", 12.0),
    ]:
        p.bool_add_obj = operand
        act("BOOL_ADD")
        item = p.booleans[-1]
        item.op = op_kind
        item.smooth = smooth_val
        a.geometry.visibility(operand, True)

    p.fidelity = 0.78
    p.quality = "384"
    p.palette = "gold"
    p.gain = 1.02
    p.silver_lining = 1.35
    p.multi_scatter = 1.18
    p.bottom_shadow = 1.15
    p.azimuth = math.radians(48.0)
    p.elevation = math.radians(34.0)
    act("BAKE")

    pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    mid = (
        Vector((min(v.x for v in pts), min(v.y for v in pts), min(v.z for v in pts)))
        + Vector((max(v.x for v in pts), max(v.y for v in pts), max(v.z for v in pts)))
    ) * 0.5
    make_camera((mid.x + 5.8, mid.y - 25.5, mid.z + 1.4), mid, lens=50.0)

    info = render_gpu("Cloud_Bool")
    blend = save_blend("Cloud_Bool")
    info.update({
        "blend": blend,
        "surface": p.surface,
        "booleans": [(it.obj.name if it.obj else "", it.op) for it in p.booleans],
        "label": p.label,
    })
    return info


def build_hybrid_showcase():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(STUDIO_DIR / "CloudBakes")
    configure_common_render(res_x=1280, res_y=768, samples=40, exposure=0.35, vol_bounces=6)
    setup_world(
        [
            (0.0, (0.025, 0.055, 0.165, 1.0)),
            (0.45, (0.16, 0.15, 0.30, 1.0)),
            (0.78, (0.55, 0.28, 0.22, 1.0)),
            (1.0, (0.88, 0.48, 0.20, 1.0)),
        ],
        strength=0.95,
        z_min=-0.38,
        z_max=0.30,
    )

    # Dramatic low sunset Sun Lamp creating blazing silver-lining rim & cloud-bottom self-shadowing
    sun = add_sun("Sun · SunsetRim", rot_deg=(76.0, 0.0, 148.0), energy=11.0, color=(1.0, 0.56, 0.24), angle_deg=2.0)
    sc.ac_sun = sun

    sc.ac_cloud.profile = "Peak_0"
    sc.ac_cloud.width = 24.0
    sc.ac_cloud.height = 1.18
    sc.ac_cloud.depth = 1.12
    sc.ac_cloud.seed = 17
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud

    p.light_preset = "sunset"
    act("LIGHT_PRESET_APPLY")
    p.light_mode = "HYBRID"
    p.hybrid_mix = 0.54
    p.anisotropy = 0.74
    p.silver_lining = 1.85
    p.multi_scatter = 1.38
    p.translucency = 1.35
    p.sky_fill = 0.78
    p.bottom_shadow = 1.50
    p.density = 1.18
    p.gain = 1.12
    p.follow_sun = True
    act("SUN")
    p.quality = "512"
    act("BAKE")
    assert ob.visible_shadow is True, "Expected visible_shadow=True in HYBRID mode!"

    pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    mid = (
        Vector((min(v.x for v in pts), min(v.y for v in pts), min(v.z for v in pts)))
        + Vector((max(v.x for v in pts), max(v.y for v in pts), max(v.z for v in pts)))
    ) * 0.5
    make_camera((mid.x + 2.5, mid.y - 34.0, mid.z - 1.2), (mid.x, mid.y, mid.z + 0.3), lens=50.0)

    info = render_gpu("Cloud_Hybrid")
    blend = save_blend("Cloud_Hybrid")
    info.update({
        "blend": blend,
        "light_mode": p.light_mode,
        "visible_shadow": bool(ob.visible_shadow),
        "follow_sun": bool(p.follow_sun),
        "label": p.label,
    })
    return info


def build_sea_showcase():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(STUDIO_DIR / "CloudBakes")
    configure_common_render(res_x=1280, res_y=720, samples=36, exposure=0.28, vol_bounces=4)
    setup_world(
        [
            (0.0, (0.032, 0.085, 0.22, 1.0)),
            (0.46, (0.20, 0.22, 0.36, 1.0)),
            (0.76, (0.62, 0.33, 0.25, 1.0)),
            (1.0, (0.94, 0.55, 0.26, 1.0)),
        ],
        strength=1.05,
        z_min=-0.42,
        z_max=0.30,
    )

    island = build_floating_island()
    sun = add_sun("Sun · CloudSea", rot_deg=(74.0, 0.0, 128.0), energy=6.8, color=(1.0, 0.66, 0.34), angle_deg=2.4)
    sc.ac_sun = sun

    # Elevated cinematic camera overlooking the floating island and sunset golden cloud sea
    make_camera((16.0, -76.0, 26.0), (0.0, 12.0, -1.5), lens=36.0)

    sp = sc.ac_cloud
    sp.sea_weather = "sunset_gold"
    act("SEA_DEFAULTS")
    sp.sea_area = 215.0
    sp.sea_height = -4.0
    sp.sea_thickness = 15.0
    sp.sea_count = 24
    sp.sea_cluster = 0.56
    sp.sea_wind = math.radians(18.0)
    sp.sea_seed = 42
    sp.sea_scale_min = 0.78
    sp.sea_scale_max = 1.62
    sp.sea_avoid_obj = island
    sp.sea_avoid_margin = 9.0
    sp.sea_camera_avoid = 20.0
    sp.sea_replace = True
    act("SEA_GENERATE")

    sea_objs = [o for o in sc.objects if o.type == "VOLUME" and o.get("ac_cloud_sea")]
    unique_vols = len({o.data for o in sea_objs})
    assert len(sea_objs) == 24, f"Expected 24 sea clouds, got {len(sea_objs)}"
    assert unique_vols <= 8, f"Expected <=8 unique VDBs, got {unique_vols}"

    info = render_gpu("Cloud_Sea")
    blend = save_blend("Cloud_Sea")
    info.update({
        "blend": blend,
        "weather": sp.sea_weather,
        "cloud_count": len(sea_objs),
        "unique_volumes": unique_vols,
    })
    return info


def main():
    STUDIO_DIR.mkdir(exist_ok=True)
    a.register()
    print("ADDON", a.__file__, a.bl_info["version"], flush=True)
    assert tuple(a.bl_info["version"]) == (1, 3, 0), f"Expected 1.3.0, got {a.bl_info['version']}"

    results = {}
    run_all = not any(flag in sys.argv for flag in ("--bool", "--hybrid", "--sea"))
    if run_all or "--bool" in sys.argv:
        results["Cloud_Bool"] = build_bool_showcase()
    if run_all or "--hybrid" in sys.argv:
        results["Cloud_Hybrid"] = build_hybrid_showcase()
    if run_all or "--sea" in sys.argv:
        results["Cloud_Sea"] = build_sea_showcase()

    out_json = TESTS_DIR / "showcases_report.json"
    out_json.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf8")
    print("SHOWCASES_DONE", json.dumps(results, ensure_ascii=False), flush=True)
    a.unregister()


if __name__ == "__main__":
    main()
