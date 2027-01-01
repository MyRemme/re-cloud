"""Comprehensive verification suite for Aurelia Clouds 1.3.0 (Blender 5.2.2 LTS).

Run via:
  blender.exe -b --factory-startup --disable-autoexec --python-exit-code 1 --python verify_v13.py
  (pass `-- --installed` to test against %APPDATA% installed addon)

Supports `--standalone-check <blend_path> <render_out_png> <json_out>` for addon-free asset checks.
"""
import importlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path


# ---------------------------------------------------------------------------
# Cycles GPU helper (MANDATORY: OPTIX -> CUDA -> CPU with CPU unchecked on GPU)
# ---------------------------------------------------------------------------
def render_cycles_gpu(scene, filepath: Path, samples: int = 12, res=(320, 240)):
    import bpy

    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x = res[0]
    scene.render.resolution_y = res[1]
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(filepath)

    prefs = bpy.context.preferences.addons["cycles"].preferences
    tried = []
    for backend in ("OPTIX", "CUDA", "CPU"):
        try:
            if backend in ("OPTIX", "CUDA"):
                prefs.compute_device_type = backend
                prefs.get_devices()
                matched = [d for d in prefs.devices if d.type == backend]
                if not matched:
                    tried.append((backend, "no_device"))
                    continue
                for d in prefs.devices:
                    d.use = (d.type == backend)
                scene.cycles.device = "GPU"
            else:
                prefs.compute_device_type = "NONE"
                scene.cycles.device = "CPU"
                scene.render.threads_mode = "FIXED"
                scene.render.threads = max(1, (os.cpu_count() or 4) // 2)
            t0 = time.perf_counter()
            bpy.ops.render.render(write_still=True)
            dt = round(time.perf_counter() - t0, 3)
            tried.append((backend, "ok"))
            return backend, dt, tried
        except Exception as exc:
            tried.append((backend, f"{type(exc).__name__}: {str(exc)[:140]}"))
    raise RuntimeError(f"All Cycles render backends failed: {tried}")


def image_stats(png_path: Path):
    import bpy
    import numpy as np

    img = bpy.data.images.load(str(png_path), check_existing=False)
    try:
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
        rgb = px.reshape(-1, 4)[:, :3]
        return rgb.copy(), {
            "mean_rgb": [round(float(x), 5) for x in rgb.mean(axis=0)],
            "mean_luma": round(float(rgb.mean()), 5),
            "max_rgb": [round(float(x), 4) for x in rgb.max(axis=0)],
            "non_black": int((rgb.max(axis=1) > 0.02).sum()),
            "total_pixels": int(rgb.shape[0]),
        }
    finally:
        bpy.data.images.remove(img)


# ---------------------------------------------------------------------------
# Mode 1: Addon-free standalone exported asset verification subprocess
# ---------------------------------------------------------------------------
def run_standalone_check(blend_path: str, render_png: str, json_out: str):
    import bpy

    res = {"addon_loaded": "aurelia_clouds" in sys.modules, "blend_path": blend_path, "ok": False, "errors": []}
    try:
        assert not res["addon_loaded"], "aurelia_clouds must NOT be loaded in standalone check"
        bpy.ops.wm.open_mainfile(filepath=blend_path)
        bpy.context.view_layer.update()

        vol_objs = [o for o in bpy.data.objects if o.type == "VOLUME"]
        assert len(vol_objs) >= 1, f"Expected >=1 VOLUME object, got {len(vol_objs)}"
        ob = vol_objs[0]
        res["object_name"] = ob.name
        res["asset_marked"] = ob.asset_data is not None
        res["asset_description"] = ob.asset_data.description if ob.asset_data else ""
        res["mesh_datablocks_count"] = len(bpy.data.meshes)
        assert len(bpy.data.meshes) == 0, f"Leaked outline/boolean meshes in standalone export: {[m.name for m in bpy.data.meshes]}"

        vdb_abs = Path(bpy.path.abspath(ob.data.filepath))
        res["vdb_raw"] = ob.data.filepath
        res["vdb_exists"] = vdb_abs.is_file()
        assert res["vdb_exists"], f"Missing VDB: {vdb_abs}"

        ob.data.grids.load()
        res["grids"] = sorted(g.name for g in ob.data.grids)
        assert res["grids"] == ["density", "sunlight"]
        dims = [round(float(x), 4) for x in ob.dimensions]
        res["dimensions"] = dims
        assert all(d > 0.05 for d in dims)

        mat = ob.active_material
        assert mat is not None and mat.node_tree is not None
        nodes = mat.node_tree.nodes
        res["material_name"] = mat.name
        res["has_ac_color"] = nodes.get("AC Color") is not None
        res["has_ac_mode_mix"] = nodes.get("AC ModeMix") is not None
        assert res["has_ac_color"] and res["has_ac_mode_mix"]

        sc = bpy.context.scene
        if ob.name not in sc.collection.objects:
            sc.collection.objects.link(ob)
        cam = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam"))
        sc.collection.objects.link(cam)
        sc.camera = cam
        cam.location = (0.0, -max(dims) * 2.2, 0.0)
        cam.rotation_euler = (math.pi / 2.0, 0.0, 0.0)
        if sc.world is None:
            sc.world = bpy.data.worlds.new("World")
        sc.world.use_nodes = True
        bg = next((n for n in sc.world.node_tree.nodes if n.type == "BACKGROUND"), None)
        if bg:
            bg.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
            bg.inputs[1].default_value = 0.0

        backend, dt, tried = render_cycles_gpu(sc, Path(render_png), samples=12, res=(320, 240))
        _, stats = image_stats(Path(render_png))
        res["cycles_backend"] = backend
        res["render_s"] = dt
        res["render_stats"] = stats
        assert stats["non_black"] > 200, f"Standalone render blank: {stats}"
        res["ok"] = True
    except Exception as exc:
        res["errors"].append(f"{type(exc).__name__}: {exc}")
        res["traceback"] = traceback.format_exc()

    Path(json_out).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf8")
    print("STANDALONE_V13", json.dumps(res, ensure_ascii=False), flush=True)
    if not res["ok"]:
        sys.exit(1)


if "--standalone-check" in sys.argv:
    idx = sys.argv.index("--standalone-check")
    run_standalone_check(sys.argv[idx + 1], sys.argv[idx + 2], sys.argv[idx + 3])
    sys.exit(0)


# ---------------------------------------------------------------------------
# Mode 2: Full Aurelia Clouds 1.3.0 verification suite
# ---------------------------------------------------------------------------
import bpy
import numpy as np
import openvdb as vdb
from mathutils import Vector

TEST_DIR = Path(__file__).resolve().parent
REPO_ROOT = TEST_DIR.parents[1]
INSTALLED = "--installed" in sys.argv
INSTALLED_ADDONS = Path(os.environ["APPDATA"]) / "Blender Foundation" / "Blender" / "5.2" / "scripts" / "addons"
CACHE_DIR = TEST_DIR / ("verify_v13_cache_installed" if INSTALLED else "verify_v13_cache")
REPORT_PATH = TEST_DIR / ("verify_v13_installed_report.json" if INSTALLED else "verify_v13_report.json")

if INSTALLED:
    sys.path.insert(0, str(INSTALLED_ADDONS))
elif str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import aurelia_clouds as a
LOADED_FILE = Path(a.__file__).resolve()
if INSTALLED:
    assert str(LOADED_FILE).lower().startswith(str(INSTALLED_ADDONS.resolve()).lower()), f"Not APPDATA: {LOADED_FILE}"
assert a.bl_info["version"] == (1, 3, 0), f"Expected (1, 3, 0), got {a.bl_info}"
print(f"LOADED_V13 installed={INSTALLED} version={a.bl_info['version']} file={LOADED_FILE}", flush=True)


# ---- VDB helpers ----
def read_vdb(path: Path):
    grids, _ = vdb.readAll(str(path))
    by_name = {g.name: g for g in grids}
    assert set(by_name.keys()) == {"density", "sunlight"}, f"Unexpected grids: {list(by_name)}"
    return by_name


def grid_stats(grid):
    lo, hi = grid.evalActiveVoxelBoundingBox()
    dims = tuple(hi[i] - lo[i] + 1 for i in range(3))
    arr = np.zeros(dims, dtype=np.float32)
    grid.copyToArray(arr, ijk=lo)
    vx = tuple(float(x) for x in grid.transform.voxelSize())
    voxel_vol = vx[0] * vx[1] * vx[2]
    wlo = tuple(float(x) for x in grid.transform.indexToWorld(lo))
    whi = tuple(float(x) for x in grid.transform.indexToWorld(hi))
    active = int(grid.activeVoxelCount())
    return {
        "active": active,
        "world_vol": round(active * voxel_vol, 4),
        "voxel_size": tuple(round(x, 6) for x in vx),
        "ijk_lo": tuple(int(x) for x in lo),
        "ijk_hi": tuple(int(x) for x in hi),
        "dims": dims,
        "world_extent": tuple(round(whi[i] - wlo[i], 5) for i in range(3)),
        "min": float(arr.min()),
        "max": float(arr.max()),
        "sum": float(arr.sum()),
        "integrated_mass": round(float(arr.sum()) * voxel_vol, 4),
        "recipe": str(grid["recipe"]),
    }


def diff_grids(g1, g2):
    lo1, hi1 = g1.evalActiveVoxelBoundingBox()
    lo2, hi2 = g2.evalActiveVoxelBoundingBox()
    lo = tuple(min(lo1[i], lo2[i]) for i in range(3))
    hi = tuple(max(hi1[i], hi2[i]) for i in range(3))
    shape = tuple(hi[i] - lo[i] + 1 for i in range(3))
    a1 = np.zeros(shape, dtype=np.float32)
    a2 = np.zeros(shape, dtype=np.float32)
    g1.copyToArray(a1, ijk=lo)
    g2.copyToArray(a2, ijk=lo)
    d = np.abs(a2 - a1)
    return {
        "l1_sum": float(d.sum()),
        "linf_max": float(d.max()),
        "changed_voxels": int((d > 1e-5).sum()),
        "active_delta": int(g2.activeVoxelCount()) - int(g1.activeVoxelCount()),
    }


def diff_vdb(p1: Path, p2: Path):
    g1 = read_vdb(p1)
    g2 = read_vdb(p2)
    return {
        "density": diff_grids(g1["density"], g2["density"]),
        "sunlight": diff_grids(g1["sunlight"], g2["sunlight"]),
    }


def clear_scene():
    ctx = bpy.context
    sc = ctx.scene
    for col in list(bpy.data.collections):
        if col.get("ac_cloud_sea"):
            for o in list(col.objects):
                bpy.data.objects.remove(o, do_unlink=True)
            bpy.data.collections.remove(col)
    for o in list(sc.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    for m in list(bpy.data.meshes):
        if m.users == 0:
            bpy.data.meshes.remove(m)
    for v in list(bpy.data.volumes):
        if v.users == 0:
            bpy.data.volumes.remove(v)
    for mat in list(bpy.data.materials):
        if mat.users == 0:
            bpy.data.materials.remove(mat)
    sc.ac_sun = None
    ctx.view_layer.update()


def act(code: str, expect_ok: bool = True):
    t0 = time.perf_counter()
    err = ""
    try:
        res = bpy.ops.aurelia.cloud(action=code)
    except RuntimeError as exc:
        if expect_ok:
            raise
        res = {"CANCELLED"}
        err = str(exc).strip()
    bpy.context.view_layer.update()
    dt = time.perf_counter() - t0
    if expect_ok:
        assert res == {"FINISHED"}, f"Action {code} returned {res}"
        return res, dt
    return res, dt, err


def mesh_fingerprint(mesh):
    import hashlib
    verts = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    mesh.vertices.foreach_get("co", verts.ravel())
    return (len(mesh.vertices), len(mesh.edges), len(mesh.polygons), hashlib.sha256(verts.tobytes()).hexdigest())


def poll_until(pv, cond, ob, limit=25.0):
    t0 = time.monotonic()
    timeline = []
    messages = []
    p = ob.ac_cloud
    while time.monotonic() - t0 < limit:
        pause = pv.poll()
        bpy.context.view_layer.update()
        if pv.message and (not messages or messages[-1] != pv.message):
            messages.append(pv.message)
        entry = (int(p.preview_level), str(p.key), round(time.monotonic() - t0, 3))
        if not timeline or (timeline[-1][0] != entry[0] or timeline[-1][1] != entry[1]):
            timeline.append(entry)
        if cond():
            return timeline, messages, round(time.monotonic() - t0, 3)
        time.sleep(min(pause, 0.02))
    raise RuntimeError(f"Timeout waiting for preview: job={pv.job} msg={pv.message} fail={pv.failure} tl={timeline}")


RESULTS = []


def run_check(section: str, name: str, fn):
    print(f"\n--- [{section}] {name} ---", flush=True)
    t0 = time.perf_counter()
    try:
        details = fn()
        dt = round(time.perf_counter() - t0, 3)
        RESULTS.append({"section": section, "name": name, "status": "PASS", "time_s": dt, "details": details})
        print(f"PASS [{section}] {name} ({dt}s)", flush=True)
    except Exception as exc:
        dt = round(time.perf_counter() - t0, 3)
        tb = traceback.format_exc()
        RESULTS.append({
            "section": section, "name": name, "status": "FAIL", "time_s": dt,
            "error": f"{type(exc).__name__}: {exc}", "traceback": tb,
        })
        print(f"FAIL [{section}] {name} ({dt}s): {exc}\n{tb}", flush=True)


# ===========================================================================
# SECTION A: Lighting System & Split Cache
# ===========================================================================
def test_a1_five_optical_params_and_split_cache():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "lighting")
    sc.ac_cloud.profile = "Peak_0"
    sc.ac_cloud.force = False
    a.E._sdf_cache.clear()
    a.E._density_cache.clear()

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"
    _, t_cold = act("BAKE")
    assert a.E.LAST_STATS["relight_only"] is False and a.E.LAST_STATS["cache_hit"] is False
    base_path = Path(bpy.path.abspath(ob.data.filepath))
    base_key = p.key

    # Test all 5 optical params + bottom_shadow lift + azimuth shift
    edits = [
        ("silver_lining_2.2", "silver_lining", 2.2),
        ("multi_scatter_2.2", "multi_scatter", 2.2),
        ("translucency_2.2", "translucency", 2.2),
        ("sky_fill_2.2", "sky_fill", 2.2),
        ("bottom_shadow_2.2", "bottom_shadow", 2.2),
        ("bottom_shadow_0.2", "bottom_shadow", 0.2),
        ("azimuth_shift", "azimuth", p.azimuth + 0.9),
    ]
    relight_metrics = {}
    relight_times = []
    for tag, field, val in edits:
        # Reset light fields back to baseline first
        for lf in a.E.LIGHT_FIELDS:
            setattr(p, lf, 1.0)
        p.azimuth = math.atan2(0.686, 0.483)
        setattr(p, field, val)
        _, dt = act("BAKE")
        assert a.E.LAST_STATS["relight_only"] is True, f"{tag} did NOT hit _density_cache! stats={a.E.LAST_STATS}"
        assert a.E.LAST_STATS["cache_hit"] is False
        mod_path = Path(bpy.path.abspath(ob.data.filepath))
        df = diff_vdb(base_path, mod_path)
        assert df["density"]["linf_max"] == 0.0, f"{tag} altered density! {df['density']}"
        assert df["sunlight"]["l1_sum"] > 0 and df["sunlight"]["changed_voxels"] > 1000, f"{tag} zero sunlight delta: {df['sunlight']}"
        relight_times.append(dt)
        relight_metrics[tag] = {
            "key": p.key,
            "relight_s": round(dt, 4),
            "density_linf": df["density"]["linf_max"],
            "sunlight_l1": round(df["sunlight"]["l1_sum"], 2),
            "sunlight_linf": round(df["sunlight"]["linf_max"], 5),
            "sunlight_changed": df["sunlight"]["changed_voxels"],
        }

    # Verify force=True bypasses _density_cache
    sc.ac_cloud.force = True
    act("BAKE")
    sc.ac_cloud.force = False
    assert a.E.LAST_STATS["relight_only"] is False, "force=True should bypass _density_cache"

    # Verify changing density/noise param does NOT falsely hit _density_cache
    p.warp_gain = 1.25
    act("BAKE")
    assert a.E.LAST_STATS["relight_only"] is False, "Noise edit must NOT hit _density_cache!"

    # Verify split-cache relight on a MODEL cloud (Torus @ 256)
    bpy.ops.mesh.primitive_torus_add(major_radius=4.0, minor_radius=1.15)
    act("MODEL")
    mob = bpy.context.object
    mp = mob.ac_cloud
    mp.quality = "256"
    _, mt_cold = act("BAKE")
    mbase_path = Path(bpy.path.abspath(mob.data.filepath))
    mp.silver_lining = 2.1
    mp.bottom_shadow = 1.9
    _, mt_relight = act("BAKE")
    assert a.E.LAST_STATS["relight_only"] is True
    mdf = diff_vdb(mbase_path, Path(bpy.path.abspath(mob.data.filepath)))
    assert mdf["density"]["linf_max"] == 0.0 and mdf["sunlight"]["l1_sum"] > 0

    return {
        "preset_cold_s": round(t_cold, 4),
        "preset_relight_avg_s": round(sum(relight_times) / len(relight_times), 4),
        "preset_relight_speedup": round(t_cold / max(sum(relight_times) / len(relight_times), 1e-4), 2),
        "edits": relight_metrics,
        "force_bypass_ok": True,
        "noise_edit_cache_miss_ok": True,
        "model_cold_s": round(mt_cold, 4),
        "model_relight_s": round(mt_relight, 4),
        "model_density_linf": mdf["density"]["linf_max"],
        "model_sunlight_l1": round(mdf["sunlight"]["l1_sum"], 2),
    }


def test_a2_live_fast_relight_and_follow_sun():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(CACHE_DIR / "live_relight")
    sc.ac_cloud.force = False
    sc.ac_live = True
    sc.ac_adaptive = True
    sc.ac_refine = "256"
    pv = a.live.preview
    pv.stop()

    bpy.ops.mesh.primitive_torus_add(major_radius=3.8, minor_radius=1.1)
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    _, _, t_init = poll_until(pv, lambda: p.preview_level == 256 and a.snapshot(ob) == p.snapshot, ob)
    base_path = Path(bpy.path.abspath(ob.data.filepath))

    # Lighting-only edit -> MUST stay at 256 (NO drop to 80!) and surface '快速重算光照'
    p.silver_lining = 2.15
    p.sky_fill = 1.85
    tl_rl, msgs_rl, t_rl = poll_until(pv, lambda: a.snapshot(ob) == p.snapshot and p.preview_level == 256, ob)
    levels_rl = [e[0] for e in tl_rl]
    assert all(lv >= 256 for lv in levels_rl), f"Fast relight dropped resolution below 256! {tl_rl}"
    assert any("快速重算光照" in m for m in msgs_rl), f"Missing fast relight status message: {msgs_rl}"
    df_rl = diff_vdb(base_path, Path(bpy.path.abspath(ob.data.filepath)))
    assert df_rl["density"]["linf_max"] == 0.0 and df_rl["sunlight"]["l1_sum"] > 0

    # Test real-time follow_sun on Sun Lamp rotation
    sun_ob = bpy.data.objects.new("FollowSun", bpy.data.lights.new("FollowSun", type="SUN"))
    sc.collection.objects.link(sun_ob)
    sun_ob.rotation_euler = (math.radians(55), math.radians(10), math.radians(30))
    bpy.context.view_layer.update()
    sc.ac_sun = sun_ob
    p.follow_sun = True

    tl_sun1, msgs_sun1, t_sun1 = poll_until(pv, lambda: a.snapshot(ob) == p.snapshot and p.preview_level == 256, ob)
    az1, el1 = p.azimuth, p.elevation
    expected_dir1 = (ob.matrix_world.to_3x3().inverted_safe() @ (sun_ob.matrix_world.to_quaternion() @ Vector((0, 0, 1)))).normalized()
    exp_az1 = math.atan2(expected_dir1.y, expected_dir1.x)
    exp_el1 = math.asin(max(-1.0, min(1.0, expected_dir1.z)))
    assert abs(math.atan2(math.sin(az1 - exp_az1), math.cos(az1 - exp_az1))) < 2e-3
    assert abs(el1 - exp_el1) < 2e-3

    # Rotate sun WHILE SUN LAMP IS SELECTED (testing #30 P0 #2 real-world workflow!)
    a.select(bpy.context, sun_ob)
    assert bpy.context.active_object == sun_ob
    sun_ob.rotation_euler = (math.radians(25), math.radians(-20), math.radians(160))
    bpy.context.view_layer.update()
    path_sun1 = Path(bpy.path.abspath(ob.data.filepath))
    # Poll while sun_ob stays selected!
    pv.poll()
    assert abs(p.azimuth - az1) > 0.1 or abs(p.elevation - el1) > 0.1, "follow_sun did not sync while Sun Lamp was selected!"
    tl_sun2, msgs_sun2, t_sun2 = poll_until(pv, lambda: a.snapshot(ob) == p.snapshot and p.preview_level == 256, ob)
    assert all(e[0] >= 256 for e in tl_sun2), f"follow_sun relight dropped resolution: {tl_sun2}"
    df_sun = diff_vdb(path_sun1, Path(bpy.path.abspath(ob.data.filepath)))
    assert df_sun["density"]["linf_max"] == 0.0 and df_sun["sunlight"]["l1_sum"] > 0

    pv.stop()
    return {
        "init_256_s": t_init,
        "relight_256_s": t_rl,
        "relight_levels": levels_rl,
        "relight_messages": msgs_rl,
        "relight_sunlight_l1": round(df_rl["sunlight"]["l1_sum"], 2),
        "follow_sun_1_s": t_sun1,
        "follow_sun_2_while_sun_selected_s": t_sun2,
        "follow_sun_levels": [e[0] for e in tl_sun2],
        "follow_sun_sunlight_l1": round(df_sun["sunlight"]["l1_sum"], 2),
    }


def test_a3_three_light_modes_and_cycles_renders():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "light_modes")
    sc.ac_cloud.profile = "Peak_0"

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"
    act("BAKE")
    vdb_path = Path(bpy.path.abspath(ob.data.filepath))
    vdb_mtime = vdb_path.stat().st_mtime_ns
    vdb_key = p.key

    # Setup camera, black world, and controllable Sun Lamp
    cam = bpy.data.objects.new("ModeCam", bpy.data.cameras.new("ModeCam"))
    sc.collection.objects.link(cam)
    sc.camera = cam
    cam.location = (0.0, -24.0, 1.0)
    cam.rotation_euler = (math.pi / 2.0, 0.0, 0.0)
    if sc.world is None:
        sc.world = bpy.data.worlds.new("World")
    sc.world.use_nodes = True
    bg = next(n for n in sc.world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
    bg.inputs[1].default_value = 0.0

    sun_data = bpy.data.lights.new("SceneSun", type="SUN")
    sun_ob = bpy.data.objects.new("SceneSun", sun_data)
    sc.collection.objects.link(sun_ob)
    sun_ob.rotation_euler = (math.radians(45), 0.0, math.radians(30))
    sun_data.energy = 0.0

    # Verify zero-rebake live paint switching across all 3 modes
    mix_node = ob.active_material.node_tree.nodes["AC ModeMix"]
    princ_node = ob.active_material.node_tree.nodes["AC Principled"]

    renders_dir = TEST_DIR / "renders"
    renders_dir.mkdir(exist_ok=True)
    render_summary = {}

    def do_render(tag):
        out_png = renders_dir / f"mode_{tag}.png"
        backend, dt, _ = render_cycles_gpu(sc, out_png, samples=12, res=(256, 160))
        rgb, st = image_stats(out_png)
        render_summary[tag] = {"backend": backend, "s": dt, **st}
        return rgb, st

    # 1. BAKED (no scene light; visible_shadow stays False for BAKED speed)
    p.light_mode = "BAKED"
    act("COLOR")
    assert ob.visible_shadow is False, "BAKED mode should keep visible_shadow=False"
    assert abs(mix_node.inputs[0].default_value - 0.0) < 1e-5
    assert Path(bpy.path.abspath(ob.data.filepath)) == vdb_path and vdb_path.stat().st_mtime_ns == vdb_mtime and p.key == vdb_key
    rgb_baked, st_baked = do_render("baked_nolight")
    assert st_baked["non_black"] > 500

    # 2. PHYSICAL (visible_shadow MUST be True for Cycles self-shadowing!)
    p.light_mode = "PHYSICAL"
    p.anisotropy = 0.65
    act("COLOR")
    assert ob.visible_shadow is True, "PHYSICAL mode MUST enable visible_shadow=True for self-shadowing!"
    assert abs(mix_node.inputs[0].default_value - 1.0) < 1e-5
    assert abs(princ_node.inputs["Anisotropy"].default_value - 0.65) < 1e-4
    assert Path(bpy.path.abspath(ob.data.filepath)) == vdb_path and p.key == vdb_key

    sun_data.energy = 0.0
    rgb_phys_0, st_phys_0 = do_render("physical_sun0")
    sun_data.energy = 15.0
    sun_ob.rotation_euler = (math.radians(55), 0.0, math.radians(-30))
    rgb_phys_front, st_phys_front = do_render("physical_sun15_front")
    sun_ob.rotation_euler = (math.radians(-65), 0.0, math.radians(150))
    rgb_phys_back, st_phys_back = do_render("physical_sun15_back")

    assert st_phys_0["mean_luma"] < 0.005, f"PHYSICAL with 0 light should be dark, got {st_phys_0}"
    assert st_phys_front["mean_luma"] > st_phys_0["mean_luma"] + 0.01 and st_phys_front["non_black"] > 500, (
        f"PHYSICAL did not react to scene sun! {st_phys_0} vs {st_phys_front}"
    )
    phys_dir_l1 = float(np.abs(rgb_phys_front - rgb_phys_back).mean())
    assert phys_dir_l1 > 0.01, f"PHYSICAL did not react strongly to sun direction (self-shadowing?): L1={phys_dir_l1}"

    # 3. HYBRID (visible_shadow MUST be True; visible at sun=0, brightens at sun=15)
    p.light_mode = "HYBRID"
    p.hybrid_mix = 0.50
    act("COLOR")
    assert ob.visible_shadow is True, "HYBRID mode MUST enable visible_shadow=True!"
    assert abs(mix_node.inputs[0].default_value - 0.50) < 1e-5
    assert Path(bpy.path.abspath(ob.data.filepath)) == vdb_path and p.key == vdb_key

    sun_data.energy = 0.0
    _, st_hyb_0 = do_render("hybrid_sun0")
    sun_data.energy = 15.0
    sun_ob.rotation_euler = (math.radians(55), 0.0, math.radians(-30))
    _, st_hyb_15 = do_render("hybrid_sun15")

    assert st_hyb_0["non_black"] > 500 and st_hyb_0["mean_luma"] > 0.01, f"HYBRID baked component missing at sun=0: {st_hyb_0}"
    assert st_hyb_15["mean_luma"] > st_hyb_0["mean_luma"] + 0.005, f"HYBRID physical component did not brighten with sun=15: {st_hyb_0} vs {st_hyb_15}"

    # 4. Legacy 1.2.0 material auto-upgrade: exact name preserved (no .001) & zero orphan (#30 P1 #4)
    leg_mat = bpy.data.materials.new("Legacy12Cloud")
    leg_mat.use_nodes = True
    leg_mat.node_tree.nodes.clear()
    ramp = leg_mat.node_tree.nodes.new("ShaderNodeValToRGB")
    ramp.name = "AC Color"
    for pos in (0.18, 0.342, 0.514, 0.693, 0.808):
        ramp.color_ramp.elements.new(pos)
    ob.active_material = leg_mat
    p.light_mode = "HYBRID"
    act("COLOR")
    assert ob.active_material.node_tree.nodes.get("AC ModeMix") is not None, "Legacy material failed to auto-upgrade!"
    assert ob.active_material.name == "Legacy12Cloud", f"Legacy material upgrade added suffix: {ob.active_material.name}"
    assert not any(m.users == 0 and m.name.startswith("Legacy12Cloud") for m in bpy.data.materials), "Orphan legacy material leaked!"

    return {
        "zero_rebake_across_modes": True,
        "visible_shadow_sync_ok": True,
        "physical_dir_l1": round(phys_dir_l1, 5),
        "legacy_material_upgrade_clean_name_ok": True,
        "renders": render_summary,
    }


def test_a4_five_light_presets():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "light_presets")
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud

    expected_ids = ("noon", "sunrise", "sunset", "storm", "dream_pink")
    assert tuple(a.presets.LIGHT_PRESETS.keys()) == expected_ids
    applied = {}
    for pid in expected_ids:
        p.light_preset = pid
        act("LIGHT_PRESET_APPLY")
        spec = a.presets.LIGHT_PRESETS[pid]["fields"]
        for k, v in spec.items():
            cur = getattr(p, k)
            if isinstance(v, float):
                assert abs(cur - v) < 1e-3, f"Light preset {pid}.{k}: {cur} != {v}"
            else:
                assert cur == v, f"Light preset {pid}.{k}: {cur} != {v}"
        ramp_top = tuple(round(float(c), 4) for c in ob.active_material.node_tree.nodes["AC Color"].color_ramp.elements[-1].color[:3])
        applied[pid] = {"palette": p.palette, "light_mode": p.light_mode, "ramp_top": ramp_top}
    return {"presets_verified": len(applied), "details": applied}


# ===========================================================================
# SECTION B: Model Cloud Booleans & auto_follow
# ===========================================================================
def test_b1_booleans_all_5_ops_worker_export_deleted():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_hide_source = False
    bdir = CACHE_DIR / "booleans"
    if bdir.exists():
        shutil.rmtree(bdir)
    sc.ac_cloud.folder = str(bdir)

    # Base closed cube + overlapping sphere operand
    bpy.ops.mesh.primitive_cube_add(size=4.0, location=(0.0, 0.0, 0.0))
    cube = bpy.context.object
    cube.name = "BoolBaseCube"
    cube_fp0 = mesh_fingerprint(cube.data)

    bpy.ops.mesh.primitive_uv_sphere_add(radius=1.6, location=(1.8, 0.0, 0.0))
    sphere = bpy.context.object
    sphere.name = "BoolOpSphere"
    sphere_fp0 = mesh_fingerprint(sphere.data)

    a.select(bpy.context, cube)
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"
    act("BAKE")
    base_st = grid_stats(read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"])

    # BOOL_ADD
    p.bool_add_obj = sphere
    act("BOOL_ADD")
    assert len(p.booleans) == 1 and p.booleans[0].obj == sphere and p.booleans[0].outline is not None
    it = p.booleans[0]

    # Sweep all 5 ops + MASK w=0 and MASK w=2
    op_stats = {}
    cases = [
        ("UNION", "UNION", 8.0, 1.0),
        ("SMOOTH_UNION", "SMOOTH_UNION", 14.0, 1.0),
        ("SUBTRACT", "SUBTRACT", 8.0, 1.0),
        ("INTERSECT", "INTERSECT", 8.0, 1.0),
        ("MASK_w0", "MASK", 8.0, 0.0),
        ("MASK_w2", "MASK", 8.0, 2.0),
    ]
    for tag, op_name, sm, wt in cases:
        it.op = op_name
        it.smooth = sm
        it.weight = wt
        act("BAKE")
        st = grid_stats(read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"])
        op_stats[tag] = {
            "key": p.key,
            "active": st["active"],
            "world_vol": st["world_vol"],
            "world_vol_pct_vs_base": round((st["world_vol"] - base_st["world_vol"]) / base_st["world_vol"] * 100.0, 2),
            "mass_pct_vs_base": round((st["integrated_mass"] - base_st["integrated_mass"]) / base_st["integrated_mass"] * 100.0, 2),
            "world_extent": st["world_extent"],
        }

    # Compare physical world-space volume & extent (UNION/SMOOTH_UNION expand span so pitch coarsens at fixed 256!)
    assert op_stats["UNION"]["world_vol"] > base_st["world_vol"], f"UNION did not increase world volume: {op_stats['UNION']} vs {base_st}"
    assert op_stats["UNION"]["world_extent"][0] > base_st["world_extent"][0] + 0.5
    assert op_stats["SMOOTH_UNION"]["world_vol"] > base_st["world_vol"] and op_stats["SMOOTH_UNION"]["key"] != op_stats["UNION"]["key"]
    assert op_stats["SUBTRACT"]["world_vol"] < base_st["world_vol"]
    assert 0 < op_stats["INTERSECT"]["world_vol"] < base_st["world_vol"]
    assert op_stats["MASK_w0"]["mass_pct_vs_base"] < -5.0
    assert op_stats["MASK_w2"]["mass_pct_vs_base"] > 5.0

    # Verify both base and boolean source meshes untouched!
    assert mesh_fingerprint(cube.data) == cube_fp0, "Base mesh mutated!"
    assert mesh_fingerprint(sphere.data) == sphere_fp0, "Boolean operand mesh mutated!"

    # BOOL_RECAPTURE after moving operand
    it.op = "UNION"
    hash_before = str(it.outline["ac_hash"])
    sphere.location.x = 2.3
    bpy.context.view_layer.update()
    act("BOOL_RECAPTURE")
    hash_after = str(it.outline["ac_hash"])
    assert hash_after != hash_before, "BOOL_RECAPTURE did not update operand outline hash"

    # preview_worker boolean round-trip (fixed 160)
    sc.ac_live = True
    sc.ac_adaptive = False
    p.preview = "160"
    pv = a.live.preview
    pv.stop()
    _, _, t_worker = poll_until(pv, lambda: a.snapshot(ob) == p.snapshot, ob)
    ops_json = pv.root / "outline_ops.json"
    assert ops_json.is_file(), "preview_worker did not receive outline_ops.json"
    expected_worker_key = a.E.plan(p, None, True, a.geometry.packet(p))[2]
    assert p.key == expected_worker_key, f"Worker boolean key {p.key} != in-proc {expected_worker_key}"
    pv.stop()
    sc.ac_live = False

    # Standalone EXPORT on boolean cloud + addon-free check
    p.quality = "256"
    act("BAKE")
    act("EXPORT")
    assets_dir = bdir / "Assets"
    blend_file = sorted(assets_dir.glob("*.blend"))[-1]
    render_png = TEST_DIR / "renders" / "bool_standalone.png"
    render_png.parent.mkdir(exist_ok=True)
    sub_json = TEST_DIR / "verify_v13_bool_standalone.json"
    proc = subprocess.run(
        [bpy.app.binary_path, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
         "--python", str(Path(__file__).resolve()), "--", "--standalone-check",
         str(blend_file), str(render_png), str(sub_json)],
        capture_output=True, text=True, timeout=90,
    )
    assert proc.returncode == 0, f"Boolean standalone check failed:\n{proc.stdout}\n{proc.stderr}"
    sub_res = json.loads(sub_json.read_text(encoding="utf8"))
    assert sub_res["ok"] is True

    # Deleted boolean source object graceful handling + BOOL_REMOVE
    bpy.data.objects.remove(sphere, do_unlink=True)
    bpy.context.view_layer.update()
    assert p.booleans[0].obj is None and p.booleans[0].outline is not None
    act("BAKE")  # Must still succeed from preserved outline!
    res_recap, _, err_recap = act("BOOL_RECAPTURE", expect_ok=False)
    assert res_recap == {"CANCELLED"}
    old_outline_name = p.booleans[0].outline.name
    act("BOOL_REMOVE")
    assert len(p.booleans) == 0 and old_outline_name not in bpy.data.meshes

    # SHELL base (Plane) + SMOOTH_UNION boolean operand (also tests #30 P1 #6 baked_shell + SMOOTH_UNION)
    bpy.ops.mesh.primitive_plane_add(size=6.0)
    plane = bpy.context.object
    bpy.ops.mesh.primitive_uv_sphere_add(radius=1.2, location=(0.0, 0.0, 1.0))
    sp2 = bpy.context.object
    a.select(bpy.context, plane)
    act("MODEL")
    pcloud = bpy.context.object
    assert pcloud.ac_cloud.surface == "SHELL"
    pcloud.ac_cloud.bool_add_obj = sp2
    act("BOOL_ADD")
    pcloud.ac_cloud.booleans[0].op = "SMOOTH_UNION"
    pcloud.ac_cloud.booleans[0].smooth = 12.0
    pcloud.ac_cloud.quality = "256"
    act("BAKE")
    shell_union_active = grid_stats(read_vdb(Path(bpy.path.abspath(pcloud.data.filepath)))["density"])["active"]
    assert shell_union_active > 10000

    return {
        "base_world_vol": base_st["world_vol"],
        "ops": op_stats,
        "sources_untouched": True,
        "bool_recapture_ok": True,
        "worker_boolean_parity_s": t_worker,
        "standalone_export": sub_res,
        "deleted_bool_bake_ok": True,
        "deleted_bool_recapture_cancel": err_recap,
        "bool_remove_orphan_cleaned": True,
        "shell_plus_smooth_union_active": shell_union_active,
    }


def test_b2_auto_follow_debounced():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(CACHE_DIR / "auto_follow")
    sc.ac_hide_source = False
    sc.ac_live = True
    sc.ac_adaptive = False
    pv = a.live.preview
    pv.stop()

    bpy.ops.object.text_add(rotation=(math.pi / 2.0, 0.0, 0.0))
    txt = bpy.context.object
    txt.name = "FollowText"
    txt.data.body = "CLOUD"
    txt.data.align_x = "CENTER"
    txt.data.align_y = "CENTER"
    txt.data.size = 4.0
    txt.data.extrude = 0.4
    txt.data.bevel_depth = 0.06
    bpy.context.view_layer.update()

    bpy.ops.mesh.primitive_uv_sphere_add(radius=1.2, location=(4.0, 0.0, 0.0))
    sp = bpy.context.object
    sp.name = "FollowBoolSphere"

    a.select(bpy.context, txt)
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.preview = "160"
    p.bool_add_obj = sp
    act("BOOL_ADD")
    p.auto_follow = True

    # Settle initial state & baseline signatures
    poll_until(pv, lambda: a.snapshot(ob) == p.snapshot, ob)
    h_txt0 = str(p.outline["ac_hash"])
    k0 = p.key

    # Edit 1: Select 3D Text source directly (#30 P0 #2!) and change body -> debounced auto_follow recaptures!
    a.select(bpy.context, txt)
    assert bpy.context.active_object == txt
    txt.data.body = "SKY"
    bpy.context.view_layer.update()
    _, _, t_txt = poll_until(
        pv,
        lambda: str(p.outline["ac_hash"]) != h_txt0 and a.snapshot(ob) == p.snapshot,
        ob,
        limit=12.0,
    )
    h_txt1 = str(p.outline["ac_hash"])
    h_bool_after_edit1 = str(p.booleans[0].outline["ac_hash"])
    k1 = p.key
    assert k1 != k0

    # Edit 2: Select Boolean Sphere directly (#30 P0 #2!) and move it -> debounced auto_follow recaptures!
    a.select(bpy.context, sp)
    assert bpy.context.active_object == sp
    sp.location.x += 1.6
    bpy.context.view_layer.update()
    _, _, t_bool = poll_until(
        pv,
        lambda: str(p.booleans[0].outline["ac_hash"]) != h_bool_after_edit1 and a.snapshot(ob) == p.snapshot,
        ob,
        limit=12.0,
    )
    h_bool1 = str(p.booleans[0].outline["ac_hash"])
    k2 = p.key
    assert k2 != k1

    # Edit 3 (#30 P1 #6): In-bbox vertex tweak on a subdivided mesh updates source_signature!
    sig_before_v = a.geometry.source_signature(bpy.context, p)
    # Move an interior vertex (y=0.6667, z=0.9978) inward without expanding its outer bbox
    sp.data.vertices[2].co.y *= 0.85
    sp.data.update()
    bpy.context.view_layer.update()
    sig_after_v = a.geometry.source_signature(bpy.context, p)
    in_bbox_sig_changed = (sig_after_v != sig_before_v)
    assert in_bbox_sig_changed, "source_signature did not detect in-bbox vertex edit (#30 P1 #6)!"
    # Let that edit settle too before no-loop check
    poll_until(pv, lambda: str(p.booleans[0].outline["ac_hash"]) != h_bool1 and a.snapshot(ob) == p.snapshot, ob, limit=12.0)
    h_bool2 = str(p.booleans[0].outline["ac_hash"])
    k3 = p.key

    # Stability check: poll 15 times over ~0.6s -> must NOT loop or trigger another job!
    for _ in range(15):
        pv.poll()
        time.sleep(0.04)
    assert str(p.outline["ac_hash"]) == h_txt1 and str(p.booleans[0].outline["ac_hash"]) == h_bool2
    assert p.key == k3 and pv.job is None, "auto_follow kept re-triggering in a loop!"

    pv.stop()
    return {
        "text_edit_while_source_selected_s": t_txt,
        "bool_move_while_bool_selected_s": t_bool,
        "in_bbox_vertex_sig_detected": in_bbox_sig_changed,
        "settled_without_looping": True,
    }


# ===========================================================================
# SECTION C: Cloud Sea Generator
# ===========================================================================
def test_c1_cloud_sea_7_weathers_lod_avoidance_clear():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "cloud_sea")

    # Place camera & floating island obstacle
    cam = bpy.data.objects.new("SeaCam", bpy.data.cameras.new("SeaCam"))
    sc.collection.objects.link(cam)
    sc.camera = cam
    cam.location = (0.0, -90.0, 25.0)
    cam.rotation_euler = (math.radians(82), 0.0, 0.0)

    bpy.ops.mesh.primitive_cube_add(size=24.0, location=(0.0, 0.0, 0.0))
    island = bpy.context.object
    island.name = "FloatingIsland"
    bpy.context.view_layer.update()

    # Compute island world AABB
    corners = [island.matrix_world @ Vector(c) for c in island.bound_box]
    iso_min = Vector((min(v.x for v in corners), min(v.y for v in corners), min(v.z for v in corners)))
    iso_max = Vector((max(v.x for v in corners), max(v.y for v in corners), max(v.z for v in corners)))

    sp = sc.ac_cloud
    sp.sea_area = 220.0
    sp.sea_count = 24
    sp.sea_avoid_obj = island
    sp.sea_avoid_margin = 14.0
    sp.sea_camera_avoid = 22.0
    sp.sea_replace = True
    sp.sea_seed = 7

    weathers = tuple(a.cloudsea.WEATHER_PRESETS.keys())
    assert len(weathers) == 7
    weather_results = {}

    for w in weathers:
        sp.sea_weather = w
        act("SEA_DEFAULTS")
        sp.sea_height = 0.0  # Keep Z intersecting island for a true avoidance stress test!
        _, dt = act("SEA_GENERATE")

        sea_cols = [c for c in bpy.data.collections if c.get("ac_cloud_sea")]
        assert len(sea_cols) == 1, f"Expected 1 sea collection with sea_replace=True, got {len(sea_cols)}"
        col = sea_cols[0]
        clouds = [o for o in col.objects if o.type == "VOLUME"]
        assert len(clouds) == 24, f"{w}: expected 24 clouds, got {len(clouds)}"

        unique_vols = {o.data for o in clouds}
        assert len(unique_vols) <= 8, f"{w}: unique volumes {len(unique_vols)} > 8 VRAM budget!"
        assert len(unique_vols) < len(clouds), f"{w}: expected shared volume instancing!"

        # Check terrain/island avoidance & camera clearance
        island_overlaps = 0
        cam_violations = 0
        min_cam_dist = 1e9
        for o in clouds:
            loc = o.matrix_world.translation
            # Check center not inside island AABB + margin (on XY when Z overlaps island band)
            if (iso_min.x - 12.0 <= loc.x <= iso_max.x + 12.0
                    and iso_min.y - 12.0 <= loc.y <= iso_max.y + 12.0
                    and iso_min.z - 12.0 <= loc.z <= iso_max.z + 12.0):
                island_overlaps += 1
            cd = (loc - cam.matrix_world.translation).length
            min_cam_dist = min(min_cam_dist, cd)
            if cd < sp.sea_camera_avoid - 1e-3:
                cam_violations += 1
            # Every generated cloud must be a valid editable cloud datablock
            assert o.ac_cloud.is_cloud and o.ac_cloud.stage == "BAKED" and o.ac_cloud.key
            # #30 P0 #1: HYBRID weather clouds MUST have visible_shadow=True; BAKED -> False
            want_shadow = (a.cloudsea.WEATHER_PRESETS[w]["light_mode"] != "BAKED")
            assert o.visible_shadow is want_shadow, f"{w}: visible_shadow={o.visible_shadow}, expected {want_shadow}"
        assert island_overlaps == 0, f"{w}: {island_overlaps} clouds overlapped island AABB!"
        assert cam_violations == 0, f"{w}: {cam_violations} clouds violated camera clearance ({min_cam_dist:.2f}m)!"

        weather_results[w] = {
            "time_s": round(dt, 3),
            "clouds": len(clouds),
            "unique_volumes": len(unique_vols),
            "island_overlaps": island_overlaps,
            "min_cam_dist_m": round(min_cam_dist, 2),
            "visible_shadow": clouds[0].visible_shadow,
        }

    # #30 P1 #2: Exporting a Cloud Sea LOD cloud directly without rebaking MUST succeed!
    sea_cols = [c for c in bpy.data.collections if c.get("ac_cloud_sea")]
    sample_sea_cloud = [o for o in sea_cols[0].objects if o.type == "VOLUME"][0]
    a.select(bpy.context, sample_sea_cloud)
    act("EXPORT")
    sea_exported = len(list((CACHE_DIR / "cloud_sea" / "Assets").glob("*.blend"))) >= 1
    assert sea_exported, "Failed to export Cloud Sea LOD cloud directly!"

    # Test SEA_CLEAR removes all sea collections, objects, and orphan volumes
    act("SEA_CLEAR")
    remaining_cols = [c for c in bpy.data.collections if c.get("ac_cloud_sea")]
    remaining_vols = [v for v in bpy.data.volumes]
    assert len(remaining_cols) == 0, f"Remaining sea collections: {remaining_cols}"
    assert len(remaining_vols) == 0, f"Orphan volumes leaked after SEA_CLEAR: {[v.name for v in remaining_vols]}"

    return {
        "weathers_tested": len(weather_results),
        "all_within_8_unique_bakes": True,
        "cloud_sea_direct_export_ok": sea_exported,
        "sea_clear_zero_orphans": True,
        "weathers": weather_results,
    }


# ===========================================================================
# SECTION D: Tier 1 Polish
# ===========================================================================
def test_d1_noise_presets_and_user_recipes():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "noise_presets")
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.preview = "96"

    # 1. All 6 built-in noise presets
    expected_ids = ("default", "cumulonimbus", "stylized", "cirrus", "broken", "sculpted")
    assert tuple(a.presets.NOISE_PRESETS.keys()) == expected_ids
    keys = set()
    builtin_stats = {}
    for pid in expected_ids:
        p.noise_preset = pid
        act("NOISE_PRESET_APPLY")
        spec = a.presets.NOISE_PRESETS[pid]["fields"]
        for k, v in spec.items():
            cur = getattr(p, k)
            if isinstance(v, float):
                assert abs(cur - v) < 1e-4, f"{pid}.{k}: {cur} != {v}"
            else:
                assert cur == v, f"{pid}.{k}: {cur} != {v}"
        act("PREVIEW")
        st = grid_stats(read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"])
        assert st["active"] > 0
        keys.add(p.key)
        builtin_stats[pid] = {"key": p.key, "active": st["active"]}
    assert len(keys) == 6, "Built-in noise presets collided!"

    # 2. Isolated custom user recipe Save -> Reset -> Load -> Delete (never touches user %LOCALAPPDATA%)
    tmp_store = CACHE_DIR / "isolated_user_presets.json"
    if tmp_store.exists():
        tmp_store.unlink()
    orig_store_fn = a.presets.default_store_path
    a.presets.default_store_path = lambda: tmp_store
    try:
        p.warp_gain = 1.77
        p.billow_scale = 2.4
        p.edge_seed = 99
        p.micro_on = False
        p.octaves = 6
        p.roughness = 1.18
        p.erosion = 1.44
        p.turbulence = 1.33
        p.user_preset_name = "VerifyRecipe13"
        act("NOISE_USER_SAVE")
        assert tmp_store.is_file()

        act("NOISE_RESET")
        p.erosion = 1.0
        p.turbulence = 1.0
        assert abs(p.warp_gain - 1.0) < 1e-5 and p.micro_on is True

        p.user_preset = "user::VerifyRecipe13"
        act("NOISE_USER_LOAD")
        assert abs(p.warp_gain - 1.77) < 1e-4
        assert abs(p.billow_scale - 2.4) < 1e-4
        assert p.edge_seed == 99 and p.micro_on is False
        assert p.octaves == 6 and abs(p.roughness - 1.18) < 1e-4
        assert abs(p.erosion - 1.44) < 1e-4 and abs(p.turbulence - 1.33) < 1e-4

        p.user_preset = "user::VerifyRecipe13"
        act("NOISE_USER_DELETE")
        assert a.presets.load_user_presets(tmp_store) == {}
        assert a.presets.user_preset_items(tmp_store) == [("NONE", "暂无自定义配方", "")]
    finally:
        a.presets.default_store_path = orig_store_fn

    return {"builtin_6_unique_keys": True, "builtin": builtin_stats, "user_save_load_delete_ok": True}


def test_d2_cache_manager_safety():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    cdir = CACHE_DIR / "cache_mgr_test"
    if cdir.exists():
        shutil.rmtree(cdir)
    cdir.mkdir(parents=True)
    sc.ac_cloud.folder = str(cdir)

    # Active baked cloud + active preview cloud
    act("NEW")
    ob_bake = bpy.context.object
    ob_bake.ac_cloud.quality = "256"
    act("BAKE")
    baked_file = Path(bpy.path.abspath(ob_bake.data.filepath))
    assert baked_file.name.startswith("Cloud_")

    sc.ac_cloud.profile = "Peak_1"
    sc.ac_cloud.preview = "96"
    act("NEW")
    ob_prev = bpy.context.object
    active_prev_file = Path(bpy.path.abspath(ob_prev.data.filepath))
    assert active_prev_file.name.startswith("Preview_")

    # Force-refresh variants of a real preview retain the original grid recipes.
    stale1 = cdir / f"Preview_{ob_prev.ac_cloud.key}_abcd0123.vdb"
    stale2 = cdir / f"Preview_{ob_prev.ac_cloud.key}_abcd4567.vdb"
    for stale in (stale1, stale2):
        shutil.copyfile(active_prev_file, stale)
    external = cdir / "Preview_stale_0001.vdb"
    external.write_bytes(b"0" * 4096)
    assets_dir = cdir / "Assets"
    assets_dir.mkdir(exist_ok=True)
    asset_vdb = assets_dir / "Preview_exported_asset.vdb"
    asset_vdb.write_bytes(b"1" * 2048)

    # CACHE_SCAN
    act("CACHE_SCAN")
    scan_before = a.cache_mgr.scan_cache(cdir, bpy.data)
    assert sc.ac_cache_summary and "可清理" in sc.ac_cache_summary
    assert scan_before["bake_count"] == 1
    assert scan_before["unreferenced_preview_count"] >= 2

    # CACHE_CLEAN (also verify #30 P1 #5: stops active live preview worker before deleting!)
    a.live.preview.start()
    assert a.live.preview.proc is not None
    act("CACHE_CLEAN")
    worker_stopped_on_clean = a.live.preview.proc is None
    assert worker_stopped_on_clean, "CACHE_CLEAN did not stop active preview worker (#30 P1 #5)!"
    assert not stale1.exists() and not stale2.exists(), "Stale unreferenced previews were NOT deleted!"
    if a.bl_info["version"] >= (1, 6, 2):
        assert external.is_file(), "Unknown preview was deleted!"
    assert baked_file.is_file(), "Baked Cloud_*.vdb was erroneously deleted!"
    assert active_prev_file.is_file(), "Active scene Preview_*.vdb was erroneously deleted!"
    assert asset_vdb.is_file(), "Assets/ VDB was erroneously deleted!"

    scan_after = a.cache_mgr.scan_cache(cdir, bpy.data)
    assert scan_after["unreferenced_preview_count"] == 0 and scan_after["bake_count"] == 1

    return {
        "scan_before": scan_before,
        "scan_after": scan_after,
        "summary_after": sc.ac_cache_summary,
        "worker_stopped_on_clean": worker_stopped_on_clean,
        "preserved_bake_active_assets": True,
    }


def test_d3_dynamic_margin_anti_clipping():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "anti_clip")
    sc.ac_cloud.profile = "Peak_0"

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"
    plan_base = a.E.plan(p, None, False)
    act("BAKE")
    st_base = grid_stats(read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"])

    # Push ALL 6 layer gains + erosion to extreme 2.5
    for layer in a.E.LAYERS:
        setattr(p, f"{layer}_gain", 2.5)
    p.erosion = 2.5
    plan_ext = a.E.plan(p, None, False)
    assert plan_ext[0]["cutoff"] > plan_base[0]["cutoff"] * 2.0, f"Cutoff did not expand: {plan_base[0]['cutoff']} vs {plan_ext[0]['cutoff']}"
    act("BAKE")
    g_ext = read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"]
    st_ext = grid_stats(g_ext)
    assert st_ext["active"] > 10000
    assert st_ext["world_extent"][0] > st_base["world_extent"][0], (
        f"World extent did not expand for extreme gains: {st_base['world_extent']} vs {st_ext['world_extent']}"
    )
    # Check outer grid boundary faces are smoothly zeroed (no hard box clipping!)
    dims = plan_ext[0]["dims"]
    full = np.zeros(dims, dtype=np.float32)
    g_ext.copyToArray(full, ijk=(0, 0, 0))
    border_max = float(max(
        full[0, :, :].max(), full[-1, :, :].max(),
        full[:, 0, :].max(), full[:, -1, :].max(),
        full[:, :, 0].max(), full[:, :, -1].max(),
    ))
    assert border_max == 0.0, f"Hard VDB boundary clipping detected! border_max={border_max}"

    # Also test extreme gains on a MODEL cloud
    bpy.ops.mesh.primitive_torus_add(major_radius=3.5, minor_radius=1.0)
    act("MODEL")
    mob = bpy.context.object
    mp = mob.ac_cloud
    mp.quality = "256"
    mplan_base = a.E.plan(mp, None, False, a.geometry.packet(mp))
    for layer in a.E.LAYERS:
        setattr(mp, f"{layer}_gain", 2.5)
    mp.erosion = 2.5
    mplan_ext = a.E.plan(mp, None, False, a.geometry.packet(mp))
    assert mplan_ext[0]["band"] > mplan_base[0]["band"] and mplan_ext[0]["cutoff"] > mplan_base[0]["cutoff"]
    act("BAKE")
    mst_ext = grid_stats(read_vdb(Path(bpy.path.abspath(mob.data.filepath)))["density"])
    assert mst_ext["active"] > 10000

    return {
        "preset_base_cutoff": round(plan_base[0]["cutoff"], 2),
        "preset_ext_cutoff": round(plan_ext[0]["cutoff"], 2),
        "preset_base_extent": st_base["world_extent"],
        "preset_ext_extent": st_ext["world_extent"],
        "preset_border_max": border_max,
        "model_base_band": round(mplan_base[0]["band"], 2),
        "model_ext_band": round(mplan_ext[0]["band"], 2),
        "model_ext_active": mst_ext["active"],
    }


def test_d4_hot_reload_cleanliness():
    target_path = str(INSTALLED_ADDONS if INSTALLED else REPO_ROOT)
    cache_sub = str(CACHE_DIR / "hot_reload")
    script = "\n".join([
        "import importlib, sys, bpy",
        f"sys.path.insert(0, r'{target_path}')",
        "import aurelia_clouds as a",
        "a.register()",
        "assert a.bl_info['version'] == (1, 3, 0)",
        "a.live.preview.start()",
        "assert a.live.preview.proc is not None",
        "# Case 1: Standard Blender reload cycle (unregister -> reload -> register)",
        "a.unregister()",
        "assert a.live.preview.proc is None",
        "a = importlib.reload(a)",
        "a.register()",
        "# Case 2: Second reload cycle with active worker (tests live.unregister() + icon cleanup)",
        "a.live.preview.start()",
        "old_proc = a.live.preview.proc",
        "a.unregister()",
        "assert old_proc.poll() is not None, 'unregister did not stop worker!'",
        "a = importlib.reload(a)",
        "a.register()",
        "# Case 3: Console reload while worker active -> stops old worker cleanly before re-registering",
        "a.live.preview.start()",
        "old_proc2 = a.live.preview.proc",
        "old_classes = list(a.classes)",
        "a = importlib.reload(a)",
        "assert old_proc2.poll() is not None, 'Hot reload did not stop old worker!'",
        "assert a.live.preview.proc is None",
        "for c in reversed(old_classes):",
        "    try: bpy.utils.unregister_class(c)",
        "    except Exception: pass",
        "a.register()",
        f"bpy.context.scene.ac_cloud.folder = r'{cache_sub}'",
        "assert bpy.ops.aurelia.cloud(action='NEW') == {'FINISHED'}",
        "bpy.context.object.ac_cloud.quality = '256'",
        "assert bpy.ops.aurelia.cloud(action='BAKE') == {'FINISHED'}",
        "a.unregister()",
        "assert a.live.preview.proc is None and a.live.preview.temp is None",
        "print('HOT_RELOAD_VERIFIED', a.bl_info['version'])",
    ])
    proc = subprocess.run(
        [bpy.app.binary_path, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
         "--python-expr", script],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0 and "HOT_RELOAD_VERIFIED" in proc.stdout, (
        f"Hot reload check failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return {"hot_reload_verified": True, "old_worker_reaped": True, "post_reload_bake_ok": True}


def main():
    if CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    a.register()
    try:
        run_check("A_Light", "five_optical_params_and_split_cache", test_a1_five_optical_params_and_split_cache)
        run_check("A_Light", "live_fast_relight_and_follow_sun", test_a2_live_fast_relight_and_follow_sun)
        run_check("A_Light", "three_light_modes_and_cycles_renders", test_a3_three_light_modes_and_cycles_renders)
        run_check("A_Light", "five_light_presets", test_a4_five_light_presets)
        run_check("B_Bool", "booleans_all_5_ops_worker_export_deleted", test_b1_booleans_all_5_ops_worker_export_deleted)
        run_check("B_Bool", "auto_follow_debounced", test_b2_auto_follow_debounced)
        run_check("C_Sea", "cloud_sea_7_weathers_lod_avoidance_clear", test_c1_cloud_sea_7_weathers_lod_avoidance_clear)
        run_check("D_Polish", "noise_presets_and_user_recipes", test_d1_noise_presets_and_user_recipes)
        run_check("D_Polish", "cache_manager_safety", test_d2_cache_manager_safety)
        run_check("D_Polish", "dynamic_margin_anti_clipping", test_d3_dynamic_margin_anti_clipping)
        run_check("D_Polish", "hot_reload_cleanliness", test_d4_hot_reload_cleanliness)
    finally:
        a.unregister()
        cleaned = (a.live.preview.proc is None and a.live.preview.temp is None)
        RESULTS.append({
            "section": "D_Polish",
            "name": "final_unregister_cleanup",
            "status": "PASS" if cleaned else "FAIL",
            "time_s": 0.0,
            "details": {"proc_is_none": a.live.preview.proc is None, "temp_is_none": a.live.preview.temp is None},
        })

    passed = sum(1 for r in RESULTS if r["status"] == "PASS")
    failed = sum(1 for r in RESULTS if r["status"] == "FAIL")
    summary = {
        "installed": INSTALLED,
        "addon_file": str(LOADED_FILE),
        "addon_version": list(a.bl_info["version"]),
        "passed": passed,
        "failed": failed,
        "total": len(RESULTS),
        "results": RESULTS,
    }
    REPORT_PATH.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8")
    print(f"\n=== VERIFY_V13 SUMMARY: {passed}/{len(RESULTS)} PASS, {failed} FAIL ===", flush=True)
    if failed:
        for r in RESULTS:
            if r["status"] == "FAIL":
                print(f"  FAILED: [{r['section']}] {r['name']} -> {r.get('error')}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
