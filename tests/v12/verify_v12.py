"""Comprehensive verification suite for Aurelia Clouds 1.2.0 (Blender 5.2).

Run via:
  blender.exe -b --factory-startup --disable-autoexec --python verify_v12.py

Also supports --standalone-check <blend_path> <render_out_png> <json_out>
to verify an exported standalone asset in a clean Blender session WITHOUT
importing or registering aurelia_clouds.
"""
import json
import math
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace


# ---------------------------------------------------------------------------
# Mode 1: Addon-free standalone asset verification subprocess
# ---------------------------------------------------------------------------
def run_standalone_check(blend_path: str, render_png: str, json_out: str):
    import bpy

    res = {
        "addon_loaded": "aurelia_clouds" in sys.modules,
        "blend_path": blend_path,
        "ok": False,
        "errors": [],
    }
    try:
        assert not res["addon_loaded"], "aurelia_clouds must NOT be loaded in standalone check"
        bpy.ops.wm.open_mainfile(filepath=blend_path)
        bpy.context.view_layer.update()

        vol_objs = [o for o in bpy.data.objects if o.type == "VOLUME"]
        res["volume_objects"] = [o.name for o in vol_objs]
        assert len(vol_objs) >= 1, f"Expected >=1 VOLUME object, got {len(vol_objs)}"
        ob = vol_objs[0]
        res["object_name"] = ob.name
        res["asset_marked"] = ob.asset_data is not None
        res["asset_description"] = ob.asset_data.description if ob.asset_data else ""
        res["asset_tags"] = [t.name for t in ob.asset_data.tags] if ob.asset_data else []
        res["vdb_filepath_raw"] = ob.data.filepath
        vdb_abs = Path(bpy.path.abspath(ob.data.filepath))
        res["vdb_filepath_abs"] = str(vdb_abs)
        res["vdb_exists"] = vdb_abs.is_file()
        assert res["vdb_exists"], f"Resolved VDB missing: {vdb_abs}"

        ob.data.grids.load()
        grid_names = sorted(g.name for g in ob.data.grids)
        res["grids"] = grid_names
        assert grid_names == ["density", "sunlight"], f"Unexpected grids: {grid_names}"
        dims = [round(float(x), 4) for x in ob.dimensions]
        rot = [round(float(x), 5) for x in ob.rotation_euler]
        res["dimensions"] = dims
        res["rotation_euler"] = rot
        assert all(d > 0.01 for d in dims), f"Invalid volume dimensions: {dims}"

        # Material checks
        mat = ob.active_material
        assert mat is not None and mat.node_tree is not None, "Missing volume material / node_tree"
        nodes = mat.node_tree.nodes
        node_types = {n.type for n in nodes}
        res["material_name"] = mat.name
        res["has_ac_color"] = nodes.get("AC Color") is not None
        attrs = sorted(n.attribute_name for n in nodes if n.type == "ATTRIBUTE")
        res["material_attributes"] = attrs
        assert res["has_ac_color"], "Missing AC Color ramp node"
        assert attrs == ["density", "sunlight"], f"Unexpected attributes: {attrs}"
        assert {"EMISSION", "VOLUME_ABSORPTION", "ADD_SHADER", "OUTPUT_MATERIAL"}.issubset(node_types)

        # Quick GPU-accelerated Cycles render (OPTIX -> CUDA -> CPU)
        sc = bpy.context.scene
        if ob.name not in sc.collection.objects:
            sc.collection.objects.link(ob)
        cam_data = bpy.data.cameras.new("StandaloneCam")
        cam = bpy.data.objects.new("StandaloneCam", cam_data)
        sc.collection.objects.link(cam)
        sc.camera = cam
        max_dim = max(dims)
        cam.location = (0.0, -max_dim * 2.2, 0.0)
        cam.rotation_euler = (math.pi / 2.0, 0.0, 0.0)

        if sc.world is None:
            sc.world = bpy.data.worlds.new("World")
        sc.world.use_nodes = True
        bg = next((n for n in sc.world.node_tree.nodes if n.type == "BACKGROUND"), None)
        if bg:
            bg.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
            bg.inputs[1].default_value = 0.0

        sc.render.engine = "CYCLES"
        sc.cycles.samples = 12
        sc.cycles.use_denoising = True
        sc.render.resolution_x = 320
        sc.render.resolution_y = 240
        sc.render.resolution_percentage = 100
        sc.render.image_settings.file_format = "PNG"
        sc.render.filepath = render_png

        # Mandatory GPU Render Priority: OPTIX -> CUDA -> CPU (with runtime fallback if OptiX PTX fails)
        prefs = bpy.context.preferences.addons["cycles"].preferences
        backends_tried = []
        render_ok = False
        for backend in ("OPTIX", "CUDA", "CPU"):
            try:
                if backend in ("OPTIX", "CUDA"):
                    prefs.compute_device_type = backend
                    prefs.get_devices()
                    matched = [d for d in prefs.devices if d.type == backend]
                    if not matched:
                        backends_tried.append((backend, "no_device"))
                        continue
                    for d in prefs.devices:
                        d.use = (d.type == backend)
                    sc.cycles.device = "GPU"
                else:
                    prefs.compute_device_type = "NONE"
                    sc.cycles.device = "CPU"
                    sc.render.threads_mode = "FIXED"
                    sc.render.threads = max(1, (os.cpu_count() or 4) // 2)
                t0 = time.perf_counter()
                bpy.ops.render.render(write_still=True)
                res["render_s"] = round(time.perf_counter() - t0, 3)
                res["cycles_backend"] = backend
                backends_tried.append((backend, "ok"))
                render_ok = True
                break
            except Exception as exc:
                backends_tried.append((backend, f"{type(exc).__name__}: {str(exc)[:180]}"))
        res["cycles_backends_tried"] = backends_tried
        assert render_ok, f"All Cycles backends failed: {backends_tried}"

        img = bpy.data.images.load(render_png)
        import numpy as np
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
        rgb = px.reshape(-1, 4)[:, :3]
        non_black = int((rgb.max(axis=1) > 0.02).sum())
        res["render_mean_rgb"] = [round(float(x), 4) for x in rgb.mean(axis=0)]
        res["render_max_rgb"] = [round(float(x), 4) for x in rgb.max(axis=0)]
        res["render_non_black_pixels"] = non_black
        res["render_total_pixels"] = int(rgb.shape[0])
        assert non_black > 200, f"Standalone render appears blank ({non_black} non-black pixels)"
        res["ok"] = True
    except Exception as exc:
        res["errors"].append(f"{type(exc).__name__}: {exc}")
        res["traceback"] = traceback.format_exc()

    Path(json_out).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf8")
    print("STANDALONE_CHECK", json.dumps(res, ensure_ascii=False), flush=True)
    if not res["ok"]:
        sys.exit(1)


if "--standalone-check" in sys.argv:
    idx = sys.argv.index("--standalone-check")
    run_standalone_check(sys.argv[idx + 1], sys.argv[idx + 2], sys.argv[idx + 3])
    sys.exit(0)


# ---------------------------------------------------------------------------
# Mode 2: Full Aurelia Clouds 1.2.0 verification suite
# ---------------------------------------------------------------------------
import bpy
import numpy as np
import openvdb as vdb

TEST_DIR = Path(__file__).resolve().parent
REPO_ROOT = TEST_DIR.parents[1]
INSTALLED = "--installed" in sys.argv
INSTALLED_ADDONS = Path(os.environ["APPDATA"]) / "Blender Foundation" / "Blender" / "5.2" / "scripts" / "addons"
CACHE_DIR = TEST_DIR / ("verify_cache_installed" if INSTALLED else "verify_cache")
REPORT_PATH = TEST_DIR / ("verify_v12_installed_report.json" if INSTALLED else "verify_v12_report.json")

if INSTALLED:
    sys.path.insert(0, str(INSTALLED_ADDONS))
elif str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import aurelia_clouds as a
LOADED_FILE = Path(a.__file__).resolve()
if INSTALLED:
    assert str(LOADED_FILE).lower().startswith(str(INSTALLED_ADDONS.resolve()).lower()), (
        f"--installed did not load from APPDATA: {LOADED_FILE}"
    )
assert a.bl_info["version"] == (1, 2, 0), f"Unexpected addon version: {a.bl_info}"
print(f"LOADED_ADDON installed={INSTALLED} version={a.bl_info['version']} file={LOADED_FILE}", flush=True)


# ---- OpenVDB helpers ----
def read_vdb(path: Path):
    grids, _meta = vdb.readAll(str(path))
    by_name = {g.name: g for g in grids}
    assert set(by_name.keys()) == {"density", "sunlight"}, f"Unexpected grids in {path}: {list(by_name)}"
    return by_name


def grid_stats(grid):
    lo, hi = grid.evalActiveVoxelBoundingBox()
    dims = tuple(hi[i] - lo[i] + 1 for i in range(3))
    arr = np.zeros(dims, dtype=np.float32)
    grid.copyToArray(arr, ijk=lo)
    vx = tuple(float(x) for x in grid.transform.voxelSize())
    wlo = tuple(float(x) for x in grid.transform.indexToWorld(lo))
    whi = tuple(float(x) for x in grid.transform.indexToWorld(hi))
    wext = tuple(round(whi[i] - wlo[i], 5) for i in range(3))
    return {
        "active": int(grid.activeVoxelCount()),
        "ijk_lo": tuple(int(x) for x in lo),
        "ijk_hi": tuple(int(x) for x in hi),
        "active_dims": dims,
        "voxel_size": vx,
        "world_lo": wlo,
        "world_hi": whi,
        "world_extent": wext,
        "min": float(arr.min()),
        "max": float(arr.max()),
        "sum": float(arr.sum()),
        "mean_active": float(arr[arr > 0].mean()) if (arr > 0).any() else 0.0,
        "recipe": str(grid["recipe"]),
    }


def diff_grids(g_base, g_mod):
    """Compute exact voxel-aligned L1, Linf, RMSE, changed-voxel count between two VDB grids."""
    lo1, hi1 = g_base.evalActiveVoxelBoundingBox()
    lo2, hi2 = g_mod.evalActiveVoxelBoundingBox()
    lo = tuple(min(lo1[i], lo2[i]) for i in range(3))
    hi = tuple(max(hi1[i], hi2[i]) for i in range(3))
    shape = tuple(hi[i] - lo[i] + 1 for i in range(3))
    a1 = np.zeros(shape, dtype=np.float32)
    a2 = np.zeros(shape, dtype=np.float32)
    g_base.copyToArray(a1, ijk=lo)
    g_mod.copyToArray(a2, ijk=lo)
    d = np.abs(a2 - a1)
    vx1 = tuple(float(x) for x in g_base.transform.voxelSize())
    vx2 = tuple(float(x) for x in g_mod.transform.voxelSize())
    o1 = tuple(float(x) for x in g_base.transform.indexToWorld((0, 0, 0)))
    o2 = tuple(float(x) for x in g_mod.transform.indexToWorld((0, 0, 0)))
    same_xform = (
        all(abs(vx1[i] - vx2[i]) < 1e-6 for i in range(3))
        and all(abs(o1[i] - o2[i]) < 1e-5 for i in range(3))
    )
    return {
        "same_transform": same_xform,
        "union_shape": shape,
        "l1_sum": float(d.sum()),
        "l1_mean": float(d.mean()),
        "linf_max": float(d.max()),
        "changed_voxels": int((d > 1e-5).sum()),
        "active_delta": int(g_mod.activeVoxelCount()) - int(g_base.activeVoxelCount()),
        "sum_delta": float(a2.sum() - a1.sum()),
    }


def diff_vdb(base_path: Path, mod_path: Path):
    gb = read_vdb(base_path)
    gm = read_vdb(mod_path)
    return {
        "density": diff_grids(gb["density"], gm["density"]),
        "sunlight": diff_grids(gb["sunlight"], gm["sunlight"]),
    }


# ---- Scene / operator helpers ----
def clear_scene():
    ctx = bpy.context
    sc = ctx.scene
    for o in list(sc.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    for m in list(bpy.data.meshes):
        if m.users == 0:
            bpy.data.meshes.remove(m)
    for v in list(bpy.data.volumes):
        if v.users == 0:
            bpy.data.volumes.remove(v)
    ctx.view_layer.update()


def act(code: str, expect_ok: bool = True):
    t0 = time.perf_counter()
    err_msg = ""
    try:
        res = bpy.ops.aurelia.cloud(action=code)
    except RuntimeError as exc:
        if expect_ok:
            raise
        res = {"CANCELLED"}
        err_msg = str(exc).strip()
    bpy.context.view_layer.update()
    dt = time.perf_counter() - t0
    if expect_ok:
        assert res == {"FINISHED"}, f"Action {code} returned {res}"
        return res, dt
    return res, dt, err_msg


def poll_until(pv, cond, ob, limit=25.0):
    t0 = time.monotonic()
    timeline = []
    p = ob.ac_cloud
    while time.monotonic() - t0 < limit:
        pause = pv.poll()
        bpy.context.view_layer.update()
        entry = (int(p.preview_level), str(p.key), round(time.monotonic() - t0, 3))
        if not timeline or (timeline[-1][0] != entry[0] or timeline[-1][1] != entry[1]):
            timeline.append(entry)
        if cond():
            return timeline, round(time.monotonic() - t0, 3)
        time.sleep(min(pause, 0.03))
    raise RuntimeError(f"Timeout waiting for preview: job={pv.job} msg={pv.message} fail={pv.failure} timeline={timeline}")


def make_trefoil_curve(name="TrefoilCurve"):
    curve = bpy.data.curves.new(name, "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 0.72
    curve.bevel_resolution = 5
    pts = curve.splines.new("POLY")
    n = 256
    pts.points.add(n - 1)
    pts.use_cyclic_u = True
    for i, v in enumerate(pts.points):
        ang = i * 2.0 * math.pi / n
        v.co = (
            1.5 * (math.sin(ang) + 2.0 * math.sin(2.0 * ang)),
            1.24 * math.sin(3.0 * ang),
            1.5 * (math.cos(ang) - 2.0 * math.cos(2.0 * ang)),
            1.0,
        )
    ob = bpy.data.objects.new(name, curve)
    bpy.context.scene.collection.objects.link(ob)
    a.select(bpy.context, ob)
    bpy.context.view_layer.update()
    return ob


def mesh_fingerprint(mesh):
    verts = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    mesh.vertices.foreach_get("co", verts.ravel())
    import hashlib
    return {
        "verts": len(mesh.vertices),
        "edges": len(mesh.edges),
        "polys": len(mesh.polygons),
        "hash": hashlib.sha256(verts.tobytes()).hexdigest(),
    }


def modifier_fingerprint(ob):
    out = []
    for m in ob.modifiers:
        item = {"name": m.name, "type": m.type, "show_viewport": m.show_viewport, "show_render": m.show_render}
        if m.type == "SUBSURF":
            item["levels"] = m.levels
            item["render_levels"] = m.render_levels
        elif m.type == "DISPLACE":
            item["strength"] = round(float(m.strength), 6)
        out.append(item)
    return out


# ---- Test runner infrastructure ----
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
            "section": section,
            "name": name,
            "status": "FAIL",
            "time_s": dt,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": tb,
        })
        print(f"FAIL [{section}] {name} ({dt}s): {exc}\n{tb}", flush=True)


# ===========================================================================
# SECTION A: 6-Layer Advanced Noise
# ===========================================================================
def test_a1_six_layers_preset():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "noise")
    sc.ac_cloud.profile = "Peak_0"
    sc.ac_cloud.quality = "256"
    sc.ac_cloud.force = False
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"
    act("BAKE")
    base_key = p.key
    base_path = Path(bpy.path.abspath(ob.data.filepath))
    base_vdb = read_vdb(base_path)
    base_stats = {k: grid_stats(base_vdb[k]) for k in ("density", "sunlight")}
    seen_keys = {base_key: "baseline"}
    layer_metrics = {}

    # Modify EACH of the 6 layers across all 4 knobs: on, gain, scale, seed
    for layer in a.E.LAYERS:
        layer_metrics[layer] = {}
        edits = [
            ("on_off", f"{layer}_on", False),
            ("gain_1.85", f"{layer}_gain", 1.85),
            ("scale_2.3", f"{layer}_scale", 2.3),
            ("seed_137", f"{layer}_seed", 137),
        ]
        for tag, attr, val in edits:
            act("NOISE_RESET")
            setattr(p, attr, val)
            act("BAKE")
            k = p.key
            mod_path = Path(bpy.path.abspath(ob.data.filepath))
            assert k not in seen_keys, f"Cache key collision for {layer}.{tag}: {k} == {seen_keys[k]}"
            seen_keys[k] = f"{layer}.{tag}"
            df = diff_vdb(base_path, mod_path)
            assert df["density"]["same_transform"] and df["sunlight"]["same_transform"], f"Transform mismatch on {layer}.{tag}"
            assert df["density"]["l1_sum"] > 0 and df["density"]["changed_voxels"] > 0, f"Zero density delta on {layer}.{tag}: {df}"
            assert df["sunlight"]["l1_sum"] > 0 and df["sunlight"]["changed_voxels"] > 0, f"Zero sunlight delta on {layer}.{tag}: {df}"
            layer_metrics[layer][tag] = {
                "key": k,
                "density_l1": round(df["density"]["l1_sum"], 2),
                "density_linf": round(df["density"]["linf_max"], 5),
                "density_changed": df["density"]["changed_voxels"],
                "density_active_delta": df["density"]["active_delta"],
                "sunlight_l1": round(df["sunlight"]["l1_sum"], 2),
                "sunlight_linf": round(df["sunlight"]["linf_max"], 5),
                "sunlight_changed": df["sunlight"]["changed_voxels"],
            }

    # Global octaves & roughness
    globals_metrics = {}
    for tag, attr, val in [("octaves_2", "octaves", 2), ("roughness_0.55", "roughness", 0.55)]:
        act("NOISE_RESET")
        setattr(p, attr, val)
        act("BAKE")
        k = p.key
        mod_path = Path(bpy.path.abspath(ob.data.filepath))
        assert k not in seen_keys, f"Cache key collision for {tag}: {k} == {seen_keys[k]}"
        seen_keys[k] = tag
        df = diff_vdb(base_path, mod_path)
        assert df["density"]["l1_sum"] > 0 and df["sunlight"]["l1_sum"] > 0, f"Zero delta on {tag}"
        globals_metrics[tag] = {
            "key": k,
            "density_l1": round(df["density"]["l1_sum"], 2),
            "density_linf": round(df["density"]["linf_max"], 5),
            "density_changed": df["density"]["changed_voxels"],
            "sunlight_l1": round(df["sunlight"]["l1_sum"], 2),
            "sunlight_linf": round(df["sunlight"]["linf_max"], 5),
            "sunlight_changed": df["sunlight"]["changed_voxels"],
        }

    # Test NOISE_RESET after mutating ALL 26 noise fields simultaneously
    for layer in a.E.LAYERS:
        setattr(p, f"{layer}_on", False)
        setattr(p, f"{layer}_gain", 2.1)
        setattr(p, f"{layer}_scale", 3.3)
        setattr(p, f"{layer}_seed", 777)
    p.octaves = 7
    p.roughness = 1.35
    assert p.snapshot != a.snapshot(ob), "Snapshot did not mark dirty after noise mutation"
    act("NOISE_RESET")
    for layer in a.E.LAYERS:
        assert getattr(p, f"{layer}_on") is True
        assert abs(getattr(p, f"{layer}_gain") - 1.0) < 1e-6
        assert abs(getattr(p, f"{layer}_scale") - 1.0) < 1e-6
        assert getattr(p, f"{layer}_seed") == 0
    assert p.octaves == 4 and abs(p.roughness - 1.0) < 1e-6

    base_mtime = base_path.stat().st_mtime_ns
    vdb_count_before = len(list((CACHE_DIR / "noise").glob("*.vdb")))
    _, reset_bake_s = act("BAKE")
    vdb_count_after = len(list((CACHE_DIR / "noise").glob("*.vdb")))
    reset_path = Path(bpy.path.abspath(ob.data.filepath))
    assert p.key == base_key, f"NOISE_RESET key {p.key} != base {base_key}"
    assert reset_path == base_path, f"NOISE_RESET path {reset_path} != base {base_path}"
    assert base_path.stat().st_mtime_ns == base_mtime and vdb_count_after == vdb_count_before, "NOISE_RESET did not hit cache!"

    # Quick 6-layer check on a MODEL cloud (count==0 kernel path)
    bpy.ops.mesh.primitive_torus_add(major_radius=4, minor_radius=1.15)
    act("MODEL")
    mob = bpy.context.object
    mp = mob.ac_cloud
    mp.quality = "256"
    act("BAKE")
    mbase_path = Path(bpy.path.abspath(mob.data.filepath))
    mbase_key = mp.key
    model_layer_deltas = {}
    for layer in a.E.LAYERS:
        act("NOISE_RESET")
        setattr(mp, f"{layer}_gain", 1.85)
        act("BAKE")
        assert mp.key != mbase_key
        mdf = diff_vdb(mbase_path, Path(bpy.path.abspath(mob.data.filepath)))
        assert mdf["density"]["l1_sum"] > 0 and mdf["sunlight"]["l1_sum"] > 0, f"Zero model delta for {layer}"
        model_layer_deltas[layer] = {
            "key": mp.key,
            "density_l1": round(mdf["density"]["l1_sum"], 2),
            "density_changed": mdf["density"]["changed_voxels"],
            "sunlight_l1": round(mdf["sunlight"]["l1_sum"], 2),
        }

    return {
        "base_key": base_key,
        "base_density_active": base_stats["density"]["active"],
        "base_sunlight_active": base_stats["sunlight"]["active"],
        "unique_keys_count": len(seen_keys),
        "noise_reset_cache_hit": True,
        "noise_reset_bake_s": round(reset_bake_s, 4),
        "preset_layers": layer_metrics,
        "preset_globals": globals_metrics,
        "model_layers_gain_1.85": model_layer_deltas,
    }


def test_a2_preview_vs_bake_parity():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(CACHE_DIR / "parity")
    sc.ac_cloud.force = False
    sc.ac_live = True
    sc.ac_adaptive = True
    sc.ac_refine = "256"
    pv = a.live.preview
    pv.stop()

    out = {}
    # 1. Preset cloud parity at 256 (with non-default 6-layer noise)
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.warp_gain = 1.4
    p.macro_scale = 1.7
    p.billow_seed = 55
    p.cell_gain = 0.65
    p.edge_scale = 1.5
    p.micro_gain = 1.6
    p.octaves = 5
    p.roughness = 0.85
    timeline, dt = poll_until(pv, lambda: p.preview_level == 256 and a.snapshot(ob) == p.snapshot, ob)
    prev_path = Path(bpy.path.abspath(ob.data.filepath))
    prev_key = p.key
    prev_stats = {k: grid_stats(read_vdb(prev_path)[k]) for k in ("density", "sunlight")}

    p.quality = "256"
    act("BAKE")
    bake_path = Path(bpy.path.abspath(ob.data.filepath))
    bake_key = p.key
    bake_stats = {k: grid_stats(read_vdb(bake_path)[k]) for k in ("density", "sunlight")}
    df = diff_vdb(prev_path, bake_path)
    assert prev_key == bake_key, f"Preset preview key {prev_key} != bake key {bake_key}"
    assert df["density"]["same_transform"] and df["density"]["linf_max"] == 0.0 and df["sunlight"]["linf_max"] == 0.0, f"Preset parity mismatch: {df}"
    out["preset_256"] = {
        "preview_file": prev_path.name,
        "bake_file": bake_path.name,
        "key": bake_key,
        "keys_equal": prev_key == bake_key,
        "density_linf": df["density"]["linf_max"],
        "sunlight_linf": df["sunlight"]["linf_max"],
        "density_active": bake_stats["density"]["active"],
        "world_extent": bake_stats["density"]["world_extent"],
        "timeline": timeline,
    }

    # 2. Model cloud parity at 256 (with non-default 6-layer noise)
    bpy.ops.mesh.primitive_torus_add(major_radius=3.8, minor_radius=1.1)
    act("MODEL")
    mob = bpy.context.object
    mp = mob.ac_cloud
    mp.warp_gain = 1.35
    mp.billow_scale = 1.6
    mp.edge_seed = 42
    mp.micro_on = False
    timeline_m, _ = poll_until(pv, lambda: mp.preview_level == 256 and a.snapshot(mob) == mp.snapshot, mob)
    mprev_path = Path(bpy.path.abspath(mob.data.filepath))
    mprev_key = mp.key

    mp.quality = "256"
    act("BAKE")
    mbake_path = Path(bpy.path.abspath(mob.data.filepath))
    mbake_key = mp.key
    mdf = diff_vdb(mprev_path, mbake_path)
    assert mprev_key == mbake_key, f"Model preview key {mprev_key} != bake key {mbake_key}"
    assert mdf["density"]["same_transform"] and mdf["density"]["linf_max"] == 0.0 and mdf["sunlight"]["linf_max"] == 0.0, f"Model parity mismatch: {mdf}"
    out["model_256"] = {
        "preview_file": mprev_path.name,
        "bake_file": mbake_path.name,
        "key": mbake_key,
        "keys_equal": mprev_key == mbake_key,
        "density_linf": mdf["density"]["linf_max"],
        "sunlight_linf": mdf["sunlight"]["linf_max"],
        "timeline": timeline_m,
    }
    pv.stop()
    return out


# ===========================================================================
# SECTION B: Arbitrary Model-to-Cloud Matrix
# ===========================================================================
def test_b1_closed_mesh_with_modifiers():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "models")
    sc.ac_hide_source = True

    # 1. Baseline unmodified cube
    bpy.ops.mesh.primitive_cube_add(size=4.0)
    plain = bpy.context.object
    plain.name = "PlainCube"
    act("MODEL")
    plain_cloud = bpy.context.object
    plain_cloud.ac_cloud.quality = "256"
    act("BAKE")
    plain_vdb_path = Path(bpy.path.abspath(plain_cloud.data.filepath))
    plain_stats = grid_stats(read_vdb(plain_vdb_path)["density"])

    # 2. Cube with non-applied Subsurf + Displace modifiers
    bpy.ops.mesh.primitive_cube_add(size=4.0)
    src = bpy.context.object
    src.name = "ModCube"
    sub = src.modifiers.new("Subsurf", "SUBSURF")
    sub.levels = 3
    sub.render_levels = 3
    tex = bpy.data.textures.new("CloudDispTex", type="CLOUDS")
    tex.noise_scale = 0.75
    disp = src.modifiers.new("Displace", "DISPLACE")
    disp.texture = tex
    disp.strength = 0.9
    bpy.context.view_layer.update()

    mesh_before = mesh_fingerprint(src.data)
    mods_before = modifier_fingerprint(src)

    act("MODEL")
    mod_cloud = bpy.context.object
    p = mod_cloud.ac_cloud
    assert p.surface == "SOLID" and bool(p.outline["ac_closed"]) is True, f"Expected SOLID closed, got {p.surface}/{p.outline['ac_closed']}"
    assert src.hide_render is True, "Expected source hidden when ac_hide_source=True"
    p.quality = "256"
    act("BAKE")
    mod_vdb_path = Path(bpy.path.abspath(mod_cloud.data.filepath))
    mod_stats = grid_stats(read_vdb(mod_vdb_path)["density"])

    # Source mesh & modifiers MUST be completely untouched
    mesh_after = mesh_fingerprint(src.data)
    mods_after = modifier_fingerprint(src)
    assert mesh_before == mesh_after, f"Source mesh mutated! {mesh_before} != {mesh_after}"
    assert mods_before == mods_after, f"Source modifiers mutated! {mods_before} != {mods_after}"

    # Verify modifiers actually changed the VDB compared to plain cube
    assert mod_cloud.ac_cloud.key != plain_cloud.ac_cloud.key
    assert mod_cloud.ac_cloud.outline["ac_hash"] != plain_cloud.ac_cloud.outline["ac_hash"]
    active_diff_vs_plain = mod_stats["active"] - plain_stats["active"]
    extent_diff_vs_plain = [round(mod_stats["world_extent"][i] - plain_stats["world_extent"][i], 4) for i in range(3)]
    assert abs(active_diff_vs_plain) > 100 or any(abs(e) > 0.1 for e in extent_diff_vs_plain), "Modifiers had no measurable effect on VDB"

    # Mutate Displace strength & RECAPTURE
    hash_before_recap = str(p.outline["ac_hash"])
    disp.strength = 1.8
    bpy.context.view_layer.update()
    act("RECAPTURE")
    hash_after_recap = str(p.outline["ac_hash"])
    assert hash_after_recap != hash_before_recap, "RECAPTURE did not update outline hash after modifier change"
    act("BAKE")
    recap_stats = grid_stats(read_vdb(Path(bpy.path.abspath(mod_cloud.data.filepath)))["density"])
    assert recap_stats["active"] != mod_stats["active"] or recap_stats["world_extent"] != mod_stats["world_extent"]
    assert mesh_fingerprint(src.data) == mesh_before, "Source mesh mutated after RECAPTURE"
    assert len(src.modifiers) == 2, "Modifiers lost after RECAPTURE"

    # Visibility toggle
    act("VISIBILITY")
    vis_shown = not src.hide_render
    act("VISIBILITY")
    vis_hidden_again = src.hide_render
    assert vis_shown and vis_hidden_again

    return {
        "surface": p.surface,
        "ac_closed": bool(p.outline["ac_closed"]),
        "source_untouched": True,
        "source_verts_polys": (mesh_after["verts"], mesh_after["polys"]),
        "modifiers_count": len(src.modifiers),
        "plain_active_voxels": plain_stats["active"],
        "plain_world_extent": plain_stats["world_extent"],
        "mod_active_voxels": mod_stats["active"],
        "mod_world_extent": mod_stats["world_extent"],
        "recapture_active_voxels": recap_stats["active"],
        "recapture_world_extent": recap_stats["world_extent"],
        "outline_hash_changed_on_recapture": True,
        "visibility_toggle_ok": True,
    }


def test_b2_open_thin_surface_shell():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "models")

    bpy.ops.mesh.primitive_grid_add(x_subdivisions=8, y_subdivisions=8, size=6.0)
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    assert p.surface == "SHELL" and bool(p.outline["ac_closed"]) is False, f"Plane not detected as SHELL: {p.surface}/{p.outline['ac_closed']}"
    p.quality = "256"

    samples = {}
    for thick in (2.0, 5.0, 12.0):
        p.shell = thick
        act("BAKE")
        st = grid_stats(read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"])
        samples[str(thick)] = {
            "key": p.key,
            "active": st["active"],
            "z_voxels": st["active_dims"][2],
            "z_world_extent": st["world_extent"][2],
        }
    assert samples["2.0"]["active"] < samples["5.0"]["active"] < samples["12.0"]["active"], f"Non-monotonic active voxels: {samples}"
    assert samples["2.0"]["z_world_extent"] < samples["5.0"]["z_world_extent"] < samples["12.0"]["z_world_extent"], f"Non-monotonic Z extent: {samples}"
    return {"auto_surface": "SHELL", "ac_closed": False, "thickness_sweep": samples}


def test_b3_beveled_curve_with_holes():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "models")

    src = make_trefoil_curve("TrefoilKnot")
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    assert src.type == "CURVE", "Source curve type modified"
    p.quality = "256"
    act("BAKE")
    vdb_path = Path(bpy.path.abspath(ob.data.filepath))
    grids = read_vdb(vdb_path)
    dst = grid_stats(grids["density"])
    sst = grid_stats(grids["sunlight"])
    assert dst["active"] > 10000 and sst["active"] > 10000

    # Verify holes exist in trefoil knot: convert world points to VDB local space!
    g = grids["density"]
    acc = g.getConstAccessor()
    inv_m = ob.matrix_world.inverted()

    def sample_world(pt):
        local_pt = inv_m @ a.Vector(pt)
        ijk = tuple(int(round(x)) for x in g.transform.worldToIndex(tuple(local_pt)))
        return ijk, round(float(acc.getValue(ijk)), 5)

    hole_pts = [(0.0, 0.0, -3.0), (2.6, 0.0, 1.5), (-2.6, 0.0, 1.5)]
    hole_samples = {str(pt): sample_world(pt) for pt in hole_pts}
    body_pts = [(0.0, 0.0, -4.5), (3.9, 0.0, 2.25), (-3.9, 0.0, 2.25)]
    body_samples = {str(pt): sample_world(pt) for pt in body_pts}
    center_sample = sample_world((0.0, 0.0, 0.0))

    # All 3 major loop holes must be empty (0.0) while curve body points have strong density (>1.0)
    assert all(v[1] == 0.0 for v in hole_samples.values()), f"Expected empty trefoil holes, got {hole_samples}"
    assert all(v[1] > 1.0 for v in body_samples.values()), f"Expected solid density on trefoil body, got {body_samples}"
    return {
        "auto_surface": p.surface,
        "ac_closed": bool(p.outline["ac_closed"]),
        "key": p.key,
        "density_active": dst["active"],
        "sunlight_active": sst["active"],
        "world_extent": dst["world_extent"],
        "hole_samples": hole_samples,
        "body_samples": body_samples,
        "center_sample": center_sample,
    }


def test_b4_3d_text_cloud():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "models")

    bpy.ops.object.text_add(rotation=(math.pi / 2.0, 0.0, 0.0))
    src = bpy.context.object
    src.name = "Source_CLOUD"
    font = src.data
    font.body = "CLOUD"
    font.align_x = "CENTER"
    font.align_y = "CENTER"
    font.size = 4.0
    font.extrude = 0.4
    font.bevel_depth = 0.075
    font.bevel_resolution = 3
    bpy.context.view_layer.update()

    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    auto_surface = p.surface
    ac_closed = bool(p.outline["ac_closed"])

    # P0 #1: Extruded/beveled 3D Text MUST auto-detect as SOLID (welded closure)
    assert ac_closed is True and auto_surface == "SOLID", f"Expected 3D Text SOLID, got {auto_surface}/{ac_closed}"
    # P0 #2: Baked world rotation -> cloud object has identity rotation & unit scale, standing upright in Z
    rot_max = max(abs(x) for x in ob.rotation_euler)
    scale_err = max(abs(x - 1.0) for x in ob.scale)
    assert rot_max < 1e-5, f"Expected identity cloud rotation, got {tuple(ob.rotation_euler)}"
    assert scale_err < 1e-5, f"Expected unit cloud scale, got {tuple(ob.scale)}"
    dims_preview = [round(float(x), 4) for x in ob.dimensions]
    assert dims_preview[0] > dims_preview[2] > dims_preview[1], f"Expected upright X > Z > Y dims, got {dims_preview}"

    p.quality = "256"
    modes = {}
    sunlight_top_vs_bottom = {}
    for mode in ("SOLID", "SHELL"):
        p.surface = mode
        act("BAKE")
        grids = read_vdb(Path(bpy.path.abspath(ob.data.filepath)))
        dst = grid_stats(grids["density"])
        sst = grid_stats(grids["sunlight"])
        assert dst["active"] > 1000 and sst["active"] > 1000, f"3D Text {mode} produced empty/tiny VDB"
        modes[mode] = {
            "key": p.key,
            "density_active": dst["active"],
            "density_max": round(dst["max"], 4),
            "sunlight_active": sst["active"],
            "world_extent": dst["world_extent"],
        }
        if mode == "SOLID":
            # Verify top-down world +Z sky lighting (upper Z half brighter than lower Z half)
            sg = grids["sunlight"]
            lo, hi = sg.evalActiveVoxelBoundingBox()
            arr = np.zeros(tuple(hi[i] - lo[i] + 1 for i in range(3)), dtype=np.float32)
            sg.copyToArray(arr, ijk=lo)
            mid_z = arr.shape[2] // 2
            lower = arr[:, :, :mid_z]
            upper = arr[:, :, mid_z:]
            mean_lo = float(lower[lower > 0].mean())
            mean_hi = float(upper[upper > 0].mean())
            sunlight_top_vs_bottom = {"lower_z_mean": round(mean_lo, 4), "upper_z_mean": round(mean_hi, 4)}
            assert mean_hi > mean_lo, f"Expected top-down lighting (upper_z > lower_z), got {sunlight_top_vs_bottom}"

    # P0 #2: RECAPTURE stays world-aligned with identity rotation after moving/rotating source
    src.location = (3.5, -2.0, 4.0)
    src.rotation_euler = (math.pi / 2.0, 0.0, 0.25)
    bpy.context.view_layer.update()
    act("RECAPTURE")
    assert max(abs(x) for x in ob.rotation_euler) < 1e-5, f"RECAPTURE lost identity rotation: {tuple(ob.rotation_euler)}"
    assert abs(ob.location.x - 3.5) < 0.25 and abs(ob.location.z - 4.0) < 0.5, f"RECAPTURE misaligned location: {tuple(ob.location)}"

    # P0 #1 extra: Flattened zero-thickness closed cube -> SHELL (must not fail empty VDB)
    bpy.ops.mesh.primitive_cube_add(size=4.0)
    flat = bpy.context.object
    flat.name = "FlatCube"
    flat.scale = (2.0, 2.0, 0.0)
    bpy.context.view_layer.update()
    act("MODEL")
    fcloud = bpy.context.object
    assert bool(fcloud.ac_cloud.outline["ac_closed"]) is False and fcloud.ac_cloud.surface == "SHELL", (
        f"Flattened cube should auto-detect SHELL, got {fcloud.ac_cloud.surface}/{fcloud.ac_cloud.outline['ac_closed']}"
    )
    fcloud.ac_cloud.quality = "256"
    act("BAKE")
    flat_active = grid_stats(read_vdb(Path(bpy.path.abspath(fcloud.data.filepath)))["density"])["active"]
    assert flat_active > 1000

    # P0 #1 extra: Capped non-cyclic 3D beveled curve -> SOLID
    cap_curve = bpy.data.curves.new("CappedTube", "CURVE")
    cap_curve.dimensions = "3D"
    cap_curve.bevel_depth = 0.65
    cap_curve.bevel_resolution = 4
    cap_curve.use_fill_caps = True
    sp = cap_curve.splines.new("POLY")
    sp.points.add(3)
    for pt, co in zip(sp.points, [(-3, 0, 0, 1), (-1, 1, 1, 1), (1, -1, 1, 1), (3, 0, 0, 1)]):
        pt.co = co
    cap_ob = bpy.data.objects.new("CappedTube", cap_curve)
    sc.collection.objects.link(cap_ob)
    a.select(bpy.context, cap_ob)
    bpy.context.view_layer.update()
    act("MODEL")
    ccloud = bpy.context.object
    assert bool(ccloud.ac_cloud.outline["ac_closed"]) is True and ccloud.ac_cloud.surface == "SOLID", (
        f"Capped beveled curve should auto-detect SOLID, got {ccloud.ac_cloud.surface}/{ccloud.ac_cloud.outline['ac_closed']}"
    )

    return {
        "auto_surface": auto_surface,
        "ac_closed": ac_closed,
        "identity_rotation_ok": True,
        "upright_dims_preview": dims_preview,
        "sunlight_top_vs_bottom": sunlight_top_vs_bottom,
        "recapture_world_aligned_ok": True,
        "flattened_cube_shell_active": flat_active,
        "capped_curve_auto_solid": True,
        "modes": modes,
    }


def test_b5_degenerate_and_missing_source():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "edge")
    report = {}

    # 1. Wire-only mesh (cube edges only, 0 polygons)
    wire_mesh = bpy.data.meshes.new("WireCube")
    verts = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    edges = [(0,1),(1,3),(3,2),(2,0),(4,5),(5,7),(7,6),(6,4),(0,4),(1,5),(2,6),(3,7)]
    wire_mesh.from_pydata(verts, edges, [])
    wire_ob = bpy.data.objects.new("WireCube", wire_mesh)
    sc.collection.objects.link(wire_ob)
    a.select(bpy.context, wire_ob)
    bpy.context.view_layer.update()
    res, _, err = act("MODEL", expect_ok=False)
    wire_info = {"op_result": list(res), "error": err}
    if res == {"FINISHED"}:
        wcloud = bpy.context.object
        wp = wcloud.ac_cloud
        wire_info["surface"] = wp.surface
        wire_info["ac_closed"] = bool(wp.outline["ac_closed"])
        wp.quality = "256"
        res_b, _, err_b = act("BAKE", expect_ok=False)
        wire_info["bake_result"] = list(res_b)
        wire_info["bake_error"] = err_b
        if res_b == {"FINISHED"}:
            dst = grid_stats(read_vdb(Path(bpy.path.abspath(wcloud.data.filepath)))["density"])
            wire_info["density_active"] = dst["active"]
            wire_info["world_extent"] = dst["world_extent"]
    report["wire_only_mesh"] = wire_info

    # 2. Single zero-length degenerate edge (coincident vertices -> size < 1e-6)
    deg_mesh = bpy.data.meshes.new("ZeroSpan")
    deg_mesh.from_pydata([(0, 0, 0), (0, 0, 0)], [(0, 1)], [])
    deg_ob = bpy.data.objects.new("ZeroSpan", deg_mesh)
    sc.collection.objects.link(deg_ob)
    a.select(bpy.context, deg_ob)
    n_before = len(sc.objects)
    res, _, err = act("MODEL", expect_ok=False)
    assert res == {"CANCELLED"} and len(sc.objects) == n_before
    report["zero_span_degenerate"] = {"op_result": list(res), "error": err, "no_orphan_created": True}

    # 3. Vertex-only mesh (no edges, no faces)
    vonly_mesh = bpy.data.meshes.new("VertsOnly")
    vonly_mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [])
    vonly_ob = bpy.data.objects.new("VertsOnly", vonly_mesh)
    sc.collection.objects.link(vonly_ob)
    a.select(bpy.context, vonly_ob)
    n_before = len(sc.objects)
    res, _, err = act("MODEL", expect_ok=False)
    assert res == {"CANCELLED"} and len(sc.objects) == n_before
    report["verts_only_mesh"] = {"op_result": list(res), "error": err, "no_orphan_created": True}

    # 4. Empty mesh (0 verts)
    emp_mesh = bpy.data.meshes.new("EmptyMesh")
    emp_ob = bpy.data.objects.new("EmptyMesh", emp_mesh)
    sc.collection.objects.link(emp_ob)
    a.select(bpy.context, emp_ob)
    n_before = len(sc.objects)
    res, _, err = act("MODEL", expect_ok=False)
    assert res == {"CANCELLED"} and len(sc.objects) == n_before
    report["empty_mesh"] = {"op_result": list(res), "error": err, "no_orphan_created": True}

    # 5. Unsupported object type (EMPTY)
    empty_obj = bpy.data.objects.new("PlainEmpty", None)
    sc.collection.objects.link(empty_obj)
    a.select(bpy.context, empty_obj)
    n_before = len(sc.objects)
    res, _, err = act("MODEL", expect_ok=False)
    assert res == {"CANCELLED"} and len(sc.objects) == n_before
    report["unsupported_empty_obj"] = {"op_result": list(res), "error": err, "no_orphan_created": True}

    # 6. Deleted/missing source object on an existing model cloud
    bpy.ops.mesh.primitive_cube_add(size=3.0)
    src = bpy.context.object
    src.name = "TempSourceCube"
    act("MODEL")
    mcloud = bpy.context.object
    mp = mcloud.ac_cloud
    assert mp.source == src
    bpy.data.objects.remove(src, do_unlink=True)
    bpy.context.view_layer.update()
    assert mp.source is None and mp.outline is not None

    a.select(bpy.context, mcloud)
    mp.quality = "256"
    res_bake, _, err_bake = act("BAKE", expect_ok=False)
    assert res_bake == {"FINISHED"}, f"BAKE should still succeed from cached outline after source deletion: {err_bake}"
    res_recap, _, err_recap = act("RECAPTURE", expect_ok=False)
    assert res_recap == {"CANCELLED"}, "RECAPTURE should gracefully cancel when source is deleted"
    res_vis, _, err_vis = act("VISIBILITY", expect_ok=False)
    assert res_vis == {"CANCELLED"} and "找不到源模型" in err_vis, f"Expected clear missing-source VISIBILITY error, got {err_vis}"
    res_edit, _, err_edit = act("EDIT", expect_ok=False)
    assert res_edit == {"CANCELLED"}, "EDIT on model cloud should gracefully cancel"

    # Also ensure live.preview.poll() does not crash with deleted source
    sc.ac_live = True
    pause = a.live.preview.poll()
    assert isinstance(pause, float) and not a.live.preview.failure
    a.live.preview.stop()
    sc.ac_live = False

    report["deleted_source_handling"] = {
        "source_is_none": True,
        "outline_preserved": True,
        "bake_still_works": res_bake == {"FINISHED"},
        "recapture_graceful_cancel": res_recap == {"CANCELLED"},
        "recapture_error": err_recap,
        "visibility_graceful_cancel": res_vis == {"CANCELLED"},
        "visibility_error": err_vis,
        "edit_on_model_graceful_cancel": res_edit == {"CANCELLED"},
        "edit_error": err_edit,
        "live_poll_safe": True,
    }

    # 7. P0 #3: Negative-scale mirrored mesh MUST have positive signed volume after flip_normals()
    bpy.ops.mesh.primitive_cube_add(size=3.0)
    neg_ob = bpy.context.object
    neg_ob.name = "MirroredCube"
    neg_ob.scale = (-1.0, 1.0, 1.0)
    bpy.context.view_layer.update()
    res_neg, _, err_neg = act("MODEL", expect_ok=False)
    assert res_neg == {"FINISHED"}, f"MirroredCube MODEL failed: {err_neg}"
    nc = bpy.context.object
    nc.ac_cloud.quality = "256"
    res_nb, _, err_nb = act("BAKE", expect_ok=False)
    assert res_nb == {"FINISHED"}, f"MirroredCube BAKE failed: {err_nb}"
    dst = grid_stats(read_vdb(Path(bpy.path.abspath(nc.data.filepath)))["density"])
    v_arr, f_arr = a.geometry.buffers(nc.ac_cloud.outline)
    tri_v = v_arr[f_arr]
    signed_vol = float(np.einsum("ij,ij->i", tri_v[:, 0], np.cross(tri_v[:, 1], tri_v[:, 2])).sum() / 6.0)
    assert signed_vol > 0, f"Expected positive signed volume after flip_normals, got {signed_vol}"
    report["negative_scale_fixed"] = {
        "surface": nc.ac_cloud.surface,
        "density_active": dst["active"],
        "outline_signed_volume": round(signed_vol, 2),
    }

    # 8. P1 #4: source_filter poll + VISIBILITY viewport/render sync + RECAPTURE closed<->open flip
    cam_ob = bpy.data.objects.new("FilterCam", bpy.data.cameras.new("FilterCam"))
    sc.collection.objects.link(cam_ob)
    assert a.source_filter(nc.ac_cloud, cam_ob) is False
    assert a.source_filter(nc.ac_cloud, nc) is False  # VOLUME cloud itself rejected
    assert a.source_filter(nc.ac_cloud, neg_ob) is True

    # Viewport-only hidden -> VISIBILITY must unhide BOTH viewport & render, then hide BOTH
    neg_ob.hide_set(True)
    neg_ob.hide_render = False
    a.select(bpy.context, nc)
    act("VISIBILITY")
    assert neg_ob.hide_get() is False and neg_ob.hide_render is False, "VISIBILITY failed to reveal viewport-only hidden source"
    act("VISIBILITY")
    assert neg_ob.hide_get() is True and neg_ob.hide_render is True, "VISIBILITY failed to hide both viewport & render"

    # RECAPTURE closed Cube -> open mesh flips surface SOLID -> SHELL cleanly
    bpy.ops.mesh.primitive_cube_add(size=3.0)
    flip_src = bpy.context.object
    flip_src.name = "FlipCube"
    act("MODEL")
    flip_cloud = bpy.context.object
    assert flip_cloud.ac_cloud.surface == "SOLID"
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(flip_src.data)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[0]], context="FACES_ONLY")
    bm.to_mesh(flip_src.data)
    bm.free()
    flip_src.data.update()
    bpy.context.view_layer.update()
    act("RECAPTURE")
    assert flip_cloud.ac_cloud.surface == "SHELL" and bool(flip_cloud.ac_cloud.outline["ac_closed"]) is False

    # 9. P1 #5: Model empty-cloud error message mentions shell/inflate guidance
    bpy.ops.mesh.primitive_plane_add(size=4.0)
    act("MODEL")
    pl_cloud = bpy.context.object
    pl_cloud.ac_cloud.surface = "SOLID"
    pl_cloud.ac_cloud.inflate = -5.0
    pl_cloud.ac_cloud.turbulence = 0.15
    pl_cloud.ac_cloud.fidelity = 1.0
    pl_cloud.ac_cloud.quality = "256"
    res_emp, _, err_emp = act("BAKE", expect_ok=False)
    assert res_emp == {"CANCELLED"} and "壳层" in err_emp, f"Expected model-specific empty VDB message, got {res_emp} / {err_emp}"

    report["p1_ux_checks"] = {
        "source_filter_ok": True,
        "visibility_viewport_render_sync_ok": True,
        "recapture_closed_to_open_flip_ok": True,
        "model_empty_error": err_emp,
    }

    return report


def test_b6_standalone_export_clean_blender():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    export_cache = CACHE_DIR / "export_test"
    if export_cache.exists():
        shutil.rmtree(export_cache)
    sc.ac_cloud.folder = str(export_cache)
    # P1 #3: Set leeward profile (Aurora_0) & AUTO palette on scene to verify model cloud does NOT leak it!
    sc.ac_cloud.profile = "Aurora_0"
    sc.ac_cloud.palette = "AUTO"
    sc.ac_cloud.gain = 1.0

    # Upright 3D Text CLOUD to verify P0 #2 upright export + P1 #3 metadata naming/palette/quality!
    bpy.ops.object.text_add(rotation=(math.pi / 2.0, 0.0, 0.0))
    src = bpy.context.object
    src.name = "HeroCloudText"
    font = src.data
    font.body = "CLOUD"
    font.align_x = "CENTER"
    font.align_y = "CENTER"
    font.size = 4.0
    font.extrude = 0.4
    font.bevel_depth = 0.075
    font.bevel_resolution = 3
    bpy.context.view_layer.update()

    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    assert ob.data.name.startswith("轮廓 · HeroCloudText"), f"Unexpected model volume name: {ob.data.name}"
    prefix = "re-cloud" if a.bl_info["version"] >= (1, 4, 0) else "云上春庭"
    assert ob.active_material.name.startswith(f"{prefix} · HeroCloudText"), f"Profile leaked into material name: {ob.active_material.name}"
    # Verify AUTO palette painted 'gold' (top color > 3.0 linear) rather than 'leeward' (~1.46)
    ramp_top = ob.active_material.node_tree.nodes["AC Color"].color_ramp.elements[-1].color
    gold_top = a.material.linear(a.material.PALETTES["gold"].split()[-1], 3.48)
    assert all(abs(ramp_top[i] - gold_top[i]) < 1e-4 for i in range(3)), f"Model AUTO palette did not default to gold: {tuple(ramp_top)} vs {gold_top}"
    # Verify dynamic quality_items hides SOURCE on model clouds & shows SOURCE on preset clouds
    model_q_ids = [it[0] for it in a.quality_items(p, bpy.context)]
    preset_q_ids = [it[0] for it in a.quality_items(sc.ac_cloud, bpy.context)]
    assert "SOURCE" not in model_q_ids and "SOURCE" in preset_q_ids, f"quality_items mismatch: model={model_q_ids} preset={preset_q_ids}"

    p.quality = "256"
    act("BAKE")
    # Volume data name MUST stay model-scoped after BAKE too (no 'VDB · Aurora_0' regression!)
    assert ob.data.name.startswith("轮廓 · HeroCloudText"), f"Volume name leaked profile after BAKE: {ob.data.name}"
    act("EXPORT")

    assets_dir = export_cache / "Assets"
    blends = sorted(assets_dir.glob("*.blend"))
    vdbs = sorted(assets_dir.glob("*.vdb"))
    assert len(blends) == 1 and len(vdbs) == 1, f"Expected 1 blend & 1 vdb in {assets_dir}, got {blends}, {vdbs}"
    blend_file = blends[0]
    vdb_file = vdbs[0]
    assert blend_file.with_suffix(".vdb") == vdb_file

    # Spawn a brand new clean Blender 5.2 process WITHOUT aurelia_clouds
    render_png = TEST_DIR / "verify_standalone_render.png"
    sub_json = TEST_DIR / "verify_standalone_result.json"
    cmd = [
        bpy.app.binary_path,
        "-b",
        "--factory-startup",
        "--disable-autoexec",
        "--python",
        str(Path(__file__).resolve()),
        "--",
        "--standalone-check",
        str(blend_file),
        str(render_png),
        str(sub_json),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, f"Standalone check subprocess failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    sub_res = json.loads(sub_json.read_text(encoding="utf8"))
    assert sub_res["ok"] is True
    # P0 #2: Upright orientation preserved in standalone export (X > Z > Y, identity rotation)
    sd = sub_res["dimensions"]
    assert sd[0] > sd[2] > sd[1], f"Exported upright text is NOT upright! dims={sd}"
    assert max(abs(x) for x in sub_res["rotation_euler"]) < 1e-5
    # P1 #3: Export description & material name carry model title, NOT Aurora_0/Peak_0
    assert "HeroCloudText" in sub_res["asset_description"] and "Aurora_0" not in sub_res["asset_description"], (
        f"Profile leaked into export description: {sub_res['asset_description']}"
    )
    assert "HeroCloudText" in sub_res["material_name"] and "Aurora_0" not in sub_res["material_name"]
    return {
        "exported_blend": str(blend_file),
        "exported_vdb": str(vdb_file),
        "vdb_size_mb": round(vdb_file.stat().st_size / 1e6, 2),
        "model_metadata_no_profile_leak": True,
        "model_auto_palette_gold": True,
        "quality_items_hides_source": True,
        "standalone_subprocess": sub_res,
    }


# ===========================================================================
# SECTION C: Adaptive Live Preview & SDF Cache Reuse
# ===========================================================================
def test_c1_adaptive_staging_and_cancellation():
    clear_scene()
    sc = bpy.context.scene
    fresh = CACHE_DIR / "adaptive_fresh"
    if fresh.exists():
        shutil.rmtree(fresh)
    sc.ac_cloud.folder = str(fresh)
    sc.ac_cloud.force = False
    sc.ac_live = True
    sc.ac_adaptive = True
    sc.ac_refine = "320"
    pv = a.live.preview
    pv.stop()

    bpy.ops.mesh.primitive_torus_add(major_radius=4.0, minor_radius=1.15, rotation=(1.2, 0.2, 0.0))
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    init_tl, init_s = poll_until(pv, lambda: p.preview_level == 320 and a.snapshot(ob) == p.snapshot, ob)

    # 1a. P0 #6 + P1 #2: Provisional <=96 fast draft during continuous drag (must NOT stamp snapshot!)
    p.warp_gain = 1.45
    drag_args = SimpleNamespace(**{k: getattr(p, k) for k in pv.fields + a.E.NOISE_FIELDS + a.E.MESH_FIELDS})
    drag_args.preview = "80"
    drag_key_80 = a.E.plan(drag_args, None, True, a.geometry.packet(p))[2]

    t_wait = time.monotonic()
    while pv.job is None and time.monotonic() - t_wait < 2.0:
        pv.poll()
        time.sleep(0.01)
    submitted_fast_job = pv.job is not None and pv.job["token"][1] <= 96
    assert submitted_fast_job, f"Expected <=96 job submission, got {pv.job}"

    # Mutate to 1.95 BEFORE 80-voxel job finishes
    p.warp_gain = 1.95
    final_args = SimpleNamespace(**{k: getattr(p, k) for k in pv.fields + a.E.NOISE_FIELDS + a.E.MESH_FIELDS})
    final_args.preview = "320"
    final_key_320 = a.E.plan(final_args, None, True, a.geometry.packet(p))[2]

    provisional_observed = False
    pending_msg_seen = ""
    t0 = time.monotonic()
    stale_tl = []
    while time.monotonic() - t0 < 20.0:
        pause = pv.poll()
        bpy.context.view_layer.update()
        if "等待细化" in pv.message and not pending_msg_seen:
            pending_msg_seen = pv.message
        if p.key == drag_key_80:
            # Provisional draft applied to viewport WITHOUT stamping snapshot!
            assert p.snapshot != a.snapshot(ob), "Provisional fast draft erroneously stamped p.snapshot!"
            provisional_observed = True
        entry = (int(p.preview_level), str(p.key), round(time.monotonic() - t0, 3))
        if not stale_tl or (stale_tl[-1][0] != entry[0] or stale_tl[-1][1] != entry[1]):
            stale_tl.append(entry)
        if p.preview_level == 320 and a.snapshot(ob) == p.snapshot:
            break
        time.sleep(min(pause, 0.015))
    stale_s = round(time.monotonic() - t0, 3)
    assert p.key == final_key_320, f"Final key {p.key} != expected {final_key_320}"
    assert provisional_observed, f"Expected provisional <=96 drag frame ({drag_key_80}) in timeline: {stale_tl}"
    assert pending_msg_seen, "Expected pending refinement status message ('等待细化 · ...') during adaptive wait"
    # P1 #2: Pure worker bake duration must NOT include subprocess/CUDA cold-start -> cost < 0.24
    cost_after_cold_start = round(float(pv.cost), 4)
    assert 0.0 < cost_after_cold_start < 0.24, f"Worker cold-start polluted pv.cost: {cost_after_cold_start}"

    # 1b. P0 #6: Stale >96 job MUST be discarded (never applied!)
    p.warp_gain = 1.65
    stale_mid_key = None
    t_wait = time.monotonic()
    while time.monotonic() - t_wait < 5.0:
        pv.poll()
        if pv.job is not None and pv.job["token"][1] > 96:
            mid_lvl = str(pv.job["token"][1])
            mid_args = SimpleNamespace(**{k: getattr(p, k) for k in pv.fields + a.E.NOISE_FIELDS + a.E.MESH_FIELDS})
            mid_args.preview = mid_lvl
            stale_mid_key = a.E.plan(mid_args, None, True, a.geometry.packet(p))[2]
            break
        time.sleep(0.015)
    assert stale_mid_key is not None, "Did not observe >96 job in flight"
    p.warp_gain = 2.25
    mid_final_args = SimpleNamespace(**{k: getattr(p, k) for k in pv.fields + a.E.NOISE_FIELDS + a.E.MESH_FIELDS})
    mid_final_args.preview = "320"
    mid_final_key = a.E.plan(mid_final_args, None, True, a.geometry.packet(p))[2]
    mid_tl, _ = poll_until(pv, lambda: p.preview_level == 320 and a.snapshot(ob) == p.snapshot, ob)
    assert stale_mid_key not in [e[1] for e in mid_tl], f"Stale >96 job ({stale_mid_key}) leaked! {mid_tl}"
    assert p.key == mid_final_key

    # 2. Rapid burst of 20 edits -> refine 80 -> 160 -> 320
    p.billow_seed = 77
    for i in range(20):
        p.cell_gain = round(0.8 + i * 0.05, 3)
        pv.poll()
        time.sleep(0.03)
    burst_final_args = SimpleNamespace(**{k: getattr(p, k) for k in pv.fields + a.E.NOISE_FIELDS + a.E.MESH_FIELDS})
    burst_final_args.preview = "320"
    burst_final_key = a.E.plan(burst_final_args, None, True, a.geometry.packet(p))[2]

    burst_tl, burst_s = poll_until(pv, lambda: p.preview_level == 320 and a.snapshot(ob) == p.snapshot, ob)
    levels = [e[0] for e in burst_tl]
    assert 80 in levels and 160 in levels and 320 in levels, f"Missing 80->160->320 stages: {burst_tl}"
    assert levels.index(160) < levels.index(320), f"Stages out of order: {burst_tl}"
    assert p.key == burst_final_key

    # 3. P0 #8: Lowering sc.ac_refine (320 -> 256) & clean 1.1.0 preview_level==0 MUST NOT downgrade/rebuild
    key_at_320 = p.key
    sc.ac_refine = "256"
    for _ in range(10):
        pv.poll()
        time.sleep(0.02)
    assert pv.job is None and p.preview_level == 320 and p.key == key_at_320, "Lowering ac_refine caused unnecessary downgrade!"

    sc.ac_refine = "320"
    p.preview_level = 0
    p.stage = "PREVIEW"
    p.snapshot = a.snapshot(ob)
    for _ in range(10):
        pv.poll()
        time.sleep(0.02)
    assert pv.job is None and p.preview_level == 0 and p.key == key_at_320, "Clean 1.1.0 preview_level==0 triggered unnecessary rebuild!"

    # 4. P1 #1: Manual BAKE stops background CUDA worker (VRAM safety) & is not overwritten
    assert pv.proc is not None, "Expected worker active before manual BAKE"
    p.quality = "256"
    p.micro_scale = 1.45
    pv.poll()
    act("BAKE")
    worker_stopped_on_bake = pv.proc is None
    assert worker_stopped_on_bake, "Manual BAKE did NOT stop background CUDA preview worker!"
    baked_path = ob.data.filepath
    for _ in range(12):
        pv.poll()
        time.sleep(0.03)
    assert p.stage == "BAKED" and ob.data.filepath == baked_path, "Live preview overwrote manual BAKE!"

    # 5. P0 #7: Worker timeout, crash cleanup, and stop() stdin-error isolation
    pv.start()
    pv.job = {"token": ("timeout_tok", 80), "stale": False}
    pv.last_used = time.monotonic() - 50.0
    tok_res = pv.receive()
    assert tok_res is not None and "超时" in tok_res[1].get("error", "") and pv.proc is None and pv.temp is None

    pv.start()
    crashed_proc = pv.proc
    crashed_proc.kill()
    crashed_proc.wait(timeout=3)
    pv.job = {"token": ("crash_tok", 80), "stale": False}
    tok_res2 = pv.receive()
    assert tok_res2 is not None and "退出" in tok_res2[1].get("error", "") and pv.proc is None and pv.temp is None

    pv.start()
    old_proc = pv.proc
    old_proc.stdin.close()
    pv.stop()
    assert pv.proc is None and pv.temp is None and old_proc.poll() is not None

    return {
        "init_timeline": init_tl,
        "init_s": init_s,
        "provisional_fast_draft_ok": provisional_observed,
        "pending_refine_msg": pending_msg_seen,
        "pure_worker_cost_s": cost_after_cold_start,
        "stale_gt96_discarded": True,
        "stale_timeline": stale_tl,
        "stale_s": stale_s,
        "burst_timeline": burst_tl,
        "burst_s": burst_s,
        "no_downgrade_on_lower_refine": True,
        "no_rebuild_on_clean_110_preview": True,
        "manual_bake_stops_worker": worker_stopped_on_bake,
        "manual_bake_preserved": True,
        "worker_timeout_crash_stop_cleanup_ok": True,
    }


def test_c2_sdf_cache_reuse():
    clear_scene()
    sc = bpy.context.scene
    sdf_dir = CACHE_DIR / "sdf_reuse"
    if sdf_dir.exists():
        shutil.rmtree(sdf_dir)
    sc.ac_cloud.folder = str(sdf_dir)
    sc.ac_cloud.force = False
    sc.ac_live = False

    # Create high-poly model (~32k tris) so SDF build cost is clearly visible
    bpy.ops.mesh.primitive_monkey_add(size=4.0)
    src = bpy.context.object
    sub = src.modifiers.new("Sub", "SUBSURF")
    sub.levels = 3
    sub.render_levels = 3
    bpy.context.view_layer.update()
    act("MODEL")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "384"
    poly_count = len(p.outline.loop_triangles)

    # Instrument engine.distance_volume in-memory (no source files edited)
    orig_dv = a.E.distance_volume
    dv_log = []

    def wrapped_dv(model, mesh):
        key = (model["mesh"], tuple(model["dims"]), model["pitch"], model["band"])
        was_cached = key in a.E._sdf_cache
        t0 = time.perf_counter()
        arr = orig_dv(model, mesh)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        dv_log.append({"sdf_hit": was_cached, "sdf_ms": dt_ms, "dims": list(model["dims"]), "arr_id": id(arr), "nbytes": int(arr.nbytes)})
        return arr

    a.E._sdf_cache.clear()
    a.E.distance_volume = wrapped_dv
    try:
        # Bake 1: Cold SDF
        _, t_cold = act("BAKE")
        key1 = p.key
        # Bake 2: Noise-only tweak (new VDB key, SAME SDF key -> must HIT _sdf_cache!)
        p.warp_seed = 42
        p.billow_gain = 1.45
        p.edge_scale = 1.7
        _, t_warm_noise = act("BAKE")
        key2 = p.key
        assert key2 != key1, "Noise tweak did not produce new VDB key"
        # Bake 3: Shape-changing tweak (inflate changes band/dims -> must MISS _sdf_cache!)
        p.inflate = 2.5
        _, t_shape_change = act("BAKE")
        key3 = p.key
    finally:
        a.E.distance_volume = orig_dv

    assert len(dv_log) == 3, f"Expected 3 distance_volume calls, got {len(dv_log)}: {dv_log}"
    assert dv_log[0]["sdf_hit"] is False, "Bake 1 should be cold SDF miss"
    assert dv_log[1]["sdf_hit"] is True, "Bake 2 (noise-only) MUST hit _sdf_cache!"
    assert dv_log[1]["arr_id"] == dv_log[0]["arr_id"], "Expected exact cached ndarray object reuse"
    assert dv_log[2]["sdf_hit"] is False, "Bake 3 (inflate change) should miss _sdf_cache"

    # Also test persistent preview_worker SDF + outline.npz reuse!
    sc.ac_live = True
    sc.ac_adaptive = False
    p.preview = "224"
    pv = a.live.preview
    pv.stop()

    # Worker Edit 1 (cold 224 in worker)
    p.micro_seed = 11
    _, t_w_cold = poll_until(pv, lambda: a.snapshot(ob) == p.snapshot, ob)
    npz = pv.root / "outline.npz"
    tag = pv.root / "outline.tag"
    assert npz.is_file() and tag.is_file()
    npz_mtime_1 = npz.stat().st_mtime_ns
    npz_size = npz.stat().st_size

    # Worker Edit 2 (noise-only at fixed 224 -> reuses outline.npz AND worker _sdf_cache)
    p.micro_seed = 22
    _, t_w_warm = poll_until(pv, lambda: a.snapshot(ob) == p.snapshot, ob)
    npz_mtime_2 = npz.stat().st_mtime_ns
    assert npz_mtime_2 == npz_mtime_1, "outline.npz was needlessly rewritten on noise-only edit!"

    # Also measure multi-slot LRU adaptive mode (80 -> 224 -> 320) across 2 consecutive noise-only edits!
    # P0 #5: Edit 2 MUST reuse all 3 cached SDFs (80, 224, 320) and finish significantly faster than Edit 1!
    sc.ac_adaptive = True
    sc.ac_refine = "320"
    p.macro_seed = 101
    tl_ada_1, t_ada_1 = poll_until(pv, lambda: p.preview_level == 320 and a.snapshot(ob) == p.snapshot, ob)
    p.macro_seed = 202
    tl_ada_2, t_ada_2 = poll_until(pv, lambda: p.preview_level == 320 and a.snapshot(ob) == p.snapshot, ob)
    npz_mtime_3 = npz.stat().st_mtime_ns
    assert npz_mtime_3 == npz_mtime_1, "outline.npz rewritten during adaptive noise edits!"
    # Stage-320 execution delta (after 1.05s debounce) on Edit 2 should be notably faster than cold Edit 1!
    stage320_1 = round(tl_ada_1[-1][2] - tl_ada_1[-2][2], 3)
    stage320_2 = round(tl_ada_2[-1][2] - tl_ada_2[-2][2], 3)
    assert t_ada_2 < t_ada_1 - 0.15, f"Adaptive LRU did not speed up Edit 2: edit1={t_ada_1}s edit2={t_ada_2}s"

    # Also verify in-process multi-slot LRU keeps 256 and 384 simultaneously hot
    a.E._sdf_cache.clear()
    p.inflate = 0.0
    p.quality = "256"
    act("BAKE")
    p.quality = "384"
    act("BAKE")
    inproc_lru_slots = len(a.E._sdf_cache)
    assert inproc_lru_slots == 2, f"Expected 2 simultaneous LRU SDF slots (256 & 384), got {inproc_lru_slots}"

    pv.stop()
    return {
        "mesh_triangles": poly_count,
        "in_process_384": {
            "cold_bake_s": round(t_cold, 3),
            "warm_noise_bake_s": round(t_warm_noise, 3),
            "shape_change_bake_s": round(t_shape_change, 3),
            "dv_calls": dv_log,
            "sdf_speedup_ratio": round(dv_log[0]["sdf_ms"] / max(dv_log[1]["sdf_ms"], 0.001), 1),
            "multi_slot_lru_count": inproc_lru_slots,
        },
        "worker_fixed_224": {
            "outline_npz_reused": True,
            "outline_npz_bytes": npz_size,
            "cold_preview_s": t_w_cold,
            "warm_noise_preview_s": t_w_warm,
        },
        "worker_adaptive_320_two_noise_edits": {
            "edit1_s": t_ada_1,
            "edit1_stage320_s": stage320_1,
            "edit1_timeline": tl_ada_1,
            "edit2_s": t_ada_2,
            "edit2_stage320_s": stage320_2,
            "edit2_timeline": tl_ada_2,
            "adaptive_lru_speedup_s": round(t_ada_1 - t_ada_2, 3),
        },
    }


def test_c3_live_preview_toggle_off_on():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_cloud.folder = str(CACHE_DIR / "toggle")
    sc.ac_live = True
    sc.ac_adaptive = True
    sc.ac_refine = "256"
    pv = a.live.preview
    pv.stop()

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.warp_gain = 1.25
    _, t_on_1 = poll_until(pv, lambda: p.preview_level == 256 and a.snapshot(ob) == p.snapshot, ob)
    assert pv.proc is not None and pv.proc.poll() is None, "Worker process should be running while ac_live=True"

    # Toggle OFF
    sc.ac_live = False
    pv.poll()
    assert pv.proc is None, "Worker process was NOT stopped when ac_live set to False!"

    # Edits while OFF must NOT auto-update
    p.density = 1.85
    for _ in range(8):
        pv.poll()
        time.sleep(0.03)
    assert p.snapshot != a.snapshot(ob), "Preview updated even though ac_live=False!"
    assert pv.proc is None

    # Manual PREVIEW still works while OFF
    act("PREVIEW")
    assert p.snapshot == a.snapshot(ob)

    # Toggle back ON
    sc.ac_live = True
    p.density = 1.35
    _, t_on_2 = poll_until(pv, lambda: p.preview_level == 256 and a.snapshot(ob) == p.snapshot, ob)
    assert pv.proc is not None and pv.proc.poll() is None
    assert p.snapshot == a.snapshot(ob)

    pv.stop()
    return {
        "worker_started_when_on": True,
        "worker_stopped_when_off": True,
        "no_auto_update_when_off": True,
        "manual_preview_works_when_off": True,
        "worker_restarted_when_re_enabled": True,
        "t_on_1_s": t_on_1,
        "t_on_2_s": t_on_2,
    }


# ===========================================================================
# SECTION D: 1.1.0 Regressions
# ===========================================================================
def test_d1_all_42_presets():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "presets")
    sc.ac_cloud.force = False
    sc.ac_cloud.preview = "96"

    keys = list(a.E.PROFILES.keys())
    assert len(keys) == 42, f"Expected 42 presets, got {len(keys)}"
    missing_thumbs = [k for k in keys if not (a.E.HOME / "thumbs" / f"{k}.png").is_file()]
    assert not missing_thumbs, f"Missing preset thumbnails: {missing_thumbs}"

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.preview = "96"

    built = 0
    min_active = 10**9
    max_active = 0
    for k in keys:
        p.profile = k
        act("PREVIEW")
        grids = read_vdb(Path(bpy.path.abspath(ob.data.filepath)))
        ac = int(grids["density"].activeVoxelCount())
        assert ac > 0 and grids["sunlight"].activeVoxelCount() > 0, f"Preset {k} built empty VDB"
        min_active = min(min_active, ac)
        max_active = max(max_active, ac)
        # Also verify SOURCE plan succeeds for every preset
        p.quality = "SOURCE"
        plan = a.E.plan(p, None, False)
        assert plan[0]["dims"] == a.E.PROFILES[k]["dims"], f"SOURCE dims mismatch for {k}"
        built += 1

    # Actually BAKE 2 presets at SOURCE quality
    source_bakes = {}
    for k in ("Peak_0", "Aurora_0"):
        p.profile = k
        p.quality = "SOURCE"
        _, dt = act("BAKE")
        st = grid_stats(read_vdb(Path(bpy.path.abspath(ob.data.filepath)))["density"])
        source_bakes[k] = {"dims": a.E.PROFILES[k]["dims"], "active": st["active"], "time_s": round(dt, 3)}

    return {
        "preset_count": len(keys),
        "all_thumbs_present": True,
        "all_42_preview_built": built == 42,
        "preview96_active_voxels_range": [min_active, max_active],
        "all_42_source_plans_exact": True,
        "source_bakes": source_bakes,
    }


def test_d2_control_spheres_edit_reset():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "spheres")
    sc.ac_cloud.profile = "Peak_0"
    sc.ac_cloud.quality = "256"

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"
    act("BAKE")
    base_key = p.key
    base_path = Path(bpy.path.abspath(ob.data.filepath))

    # Enter EDIT mode
    act("EDIT")
    hs = a.handles(ob)
    expected_n = len(list(a.E.anchors(p)))
    assert p.edited is True and len(hs) == expected_n and expected_n > 0

    # Move, scale, and duplicate control spheres
    hs[0].location.x += 1.8
    hs[0].location.z += 1.1
    hs[1].scale *= 1.35
    dup = hs[-1].copy()
    ob.users_collection[0].objects.link(dup)
    dup.parent = ob
    dup.location = hs[-1].location + a.Vector((-1.2, 0.5, 1.0))
    bpy.context.view_layer.update()
    assert len(a.handles(ob)) == expected_n + 1

    a.select(bpy.context, ob)
    act("BAKE")
    edited_key = p.key
    edited_path = Path(bpy.path.abspath(ob.data.filepath))
    assert edited_key != base_key
    df = diff_vdb(base_path, edited_path)
    assert df["density"]["changed_voxels"] > 1000, f"Control sphere edits had tiny VDB delta: {df}"

    # Verify deleting all handles fails gracefully on PREVIEW/BAKE
    for h in list(a.handles(ob)):
        bpy.data.objects.remove(h, do_unlink=True)
    bpy.context.view_layer.update()
    res_zero, _, err_zero = act("PREVIEW", expect_ok=False)
    assert res_zero == {"CANCELLED"}, "Expected graceful CANCELLED when 0 control spheres remain"

    # Reset back to preset
    act("RESET")
    assert p.edited is False and len(a.handles(ob)) == 0 and bpy.context.object == ob
    act("BAKE")
    assert p.key == base_key, f"RESET key {p.key} != baseline {base_key}"

    return {
        "anchor_count": expected_n,
        "duplicated_count": expected_n + 1,
        "edited_density_changed_voxels": df["density"]["changed_voxels"],
        "zero_spheres_graceful_cancel": True,
        "zero_spheres_error": err_zero,
        "reset_restored_exact_key": True,
    }


def test_d3_dual_engine_eevee_tiers_color_sun():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(CACHE_DIR / "engine_ui")

    orig_tile = sc.eevee.volumetric_tile_size
    act("EEVEE")
    assert sc.render.engine == "BLENDER_EEVEE"
    assert sc.ac_original_tile == orig_tile
    tile_after_eevee = sc.eevee.volumetric_tile_size

    act("TILE4")
    assert sc.eevee.volumetric_tile_size == "4" and sc.ac_tile == "4"
    act("TILE2")
    assert sc.eevee.volumetric_tile_size == "2" and sc.ac_tile == "2"
    act("TILE1")
    assert sc.eevee.volumetric_tile_size == "1" and sc.ac_tile == "1"

    act("CYCLES")
    assert sc.render.engine == "CYCLES"

    act("EEVEE")
    assert sc.render.engine == "BLENDER_EEVEE" and sc.eevee.volumetric_tile_size == "1"

    act("RESTORE")
    assert sc.eevee.volumetric_tile_size == orig_tile
    assert sc.ac_original_tile == "" and sc.ac_tile == ""

    # Test COLOR repaint (no rebake), SUN direction sync, SEED randomization
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    vdb_before = ob.data.filepath
    ramp = ob.active_material.node_tree.nodes["AC Color"].color_ramp
    col_before = tuple(round(c, 5) for c in ramp.elements[-1].color)
    p.palette = "dawn"
    p.gain = 1.6
    act("COLOR")
    col_after = tuple(round(c, 5) for c in ramp.elements[-1].color)
    assert col_after != col_before and ob.data.filepath == vdb_before

    sun_data = bpy.data.lights.new("TestSun", type="SUN")
    sun_ob = bpy.data.objects.new("TestSun", sun_data)
    sc.collection.objects.link(sun_ob)
    sun_ob.rotation_euler = (math.radians(40), math.radians(15), math.radians(110))
    bpy.context.view_layer.update()
    sc.ac_sun = sun_ob
    az0, el0 = p.azimuth, p.elevation
    act("SUN")
    assert (p.azimuth, p.elevation) != (az0, el0)

    seed0 = p.seed
    act("SEED")
    assert p.seed != seed0 and 1 <= p.seed <= 99999

    return {
        "orig_tile": orig_tile,
        "tile_after_eevee": tile_after_eevee,
        "tiers_verified": ["4", "2", "1"],
        "cycles_toggle_ok": True,
        "eevee_memory_ok": True,
        "restore_reverted_to": sc.eevee.volumetric_tile_size,
        "color_repaint_no_rebake_ok": True,
        "sun_sync_ok": True,
        "seed_random_ok": True,
    }


def test_d4_cache_reuse_and_force_rebake():
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    cdir = CACHE_DIR / "cache_force"
    if cdir.exists():
        shutil.rmtree(cdir)
    sc.ac_cloud.folder = str(cdir)
    sc.ac_cloud.profile = "Peak_1"
    sc.ac_cloud.quality = "256"
    sc.ac_cloud.force = False

    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"

    # Bake 1: cold
    _, t1 = act("BAKE")
    p1 = Path(bpy.path.abspath(ob.data.filepath))
    mtime1 = p1.stat().st_mtime_ns
    assert p1.is_file() and p1.name == f"Cloud_{p.key}.vdb"

    # Bake 2: cache reuse
    _, t2 = act("BAKE")
    p2 = Path(bpy.path.abspath(ob.data.filepath))
    assert p2 == p1 and p2.stat().st_mtime_ns == mtime1, "Expected cache hit reusing exact file!"

    # Bake 3: force rebake creates new suffixed file and keeps original
    sc.ac_cloud.force = True
    _, t3 = act("BAKE")
    p3 = Path(bpy.path.abspath(ob.data.filepath))
    sc.ac_cloud.force = False
    assert p3 != p1 and p3.is_file() and p1.is_file()
    assert p3.name.startswith(f"Cloud_{p.key}_") and p3.suffix == ".vdb"

    return {
        "cold_file": p1.name,
        "cold_s": round(t1, 3),
        "cache_hit_same_file": True,
        "cache_hit_s": round(t2, 4),
        "force_new_file": p3.name,
        "force_s": round(t3, 3),
        "original_preserved": p1.is_file(),
    }


def test_e1_p1_os_replace_and_start_py():
    # 1. P1 #1: Windows os.replace PermissionError retry & fallback to unique filename
    clear_scene()
    sc = bpy.context.scene
    sc.ac_live = False
    cdir = CACHE_DIR / "perm_fallback"
    if cdir.exists():
        shutil.rmtree(cdir)
    sc.ac_cloud.folder = str(cdir)
    sc.ac_cloud.profile = "Peak_0"
    act("NEW")
    ob = bpy.context.object
    p = ob.ac_cloud
    p.quality = "256"

    orig_replace = a.E.os.replace
    attempts = {"n": 0}

    def flaky_replace(src, dst):
        attempts["n"] += 1
        if attempts["n"] <= 3:
            raise PermissionError("Simulated Windows VDB lock")
        return orig_replace(src, dst)

    a.E.os.replace = flaky_replace
    try:
        act("BAKE")
    finally:
        a.E.os.replace = orig_replace

    baked_path = Path(bpy.path.abspath(ob.data.filepath))
    assert attempts["n"] == 4, f"Expected 3 retries + 1 fallback replace, got {attempts['n']}"
    assert baked_path.is_file() and baked_path.name.startswith(f"Cloud_{p.key}_")

    # 2. P1 #5: Verify start.py loads local 1.2.0 cleanly even when a dummy pre-installed aurelia_clouds exists
    probe = "\n".join([
        "import sys, types, bpy",
        "dummy = types.ModuleType('aurelia_clouds')",
        r"dummy.__file__ = r'C:\fake\aurelia_clouds\__init__.py'",
        "dummy.unregistered = False",
        "def _unreg():",
        "    dummy.unregistered = True",
        "    del bpy.types.Object.ac_cloud",
        "dummy.unregister = _unreg",
        "sys.modules['aurelia_clouds'] = dummy",
        "bpy.types.Object.ac_cloud = None",
        f"exec(open(r'{REPO_ROOT / 'start.py'}', encoding='utf8').read(), {{'__file__': r'{REPO_ROOT / 'start.py'}'}})",
        "import aurelia_clouds as real",
        "assert dummy.unregistered, 'start.py did not unregister old addon'",
        "assert real.bl_info['version'] == (1, 2, 0), f'wrong version {real.bl_info}'",
        f"assert str(real.__file__).lower().startswith(r'{str(REPO_ROOT / 'aurelia_clouds').lower()}')",
        "print('START_PY_OK', real.bl_info['version'], real.__file__)",
        "real.unregister()",
    ])
    proc = subprocess.run(
        [bpy.app.binary_path, "-b", "--factory-startup", "--disable-autoexec", "--python-expr", probe],
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0 and "START_PY_OK" in proc.stdout, (
        f"start.py probe failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )

    return {
        "os_replace_retries_and_fallback_ok": True,
        "fallback_file": baked_path.name,
        "start_py_overrides_installed_ok": True,
    }


def main():
    if CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    a.register()
    try:
        run_check("A_Noise", "6_layers_all_knobs_and_reset", test_a1_six_layers_preset)
        run_check("A_Noise", "preview_vs_bake_256_parity", test_a2_preview_vs_bake_parity)
        run_check("B_Models", "closed_mesh_with_modifiers", test_b1_closed_mesh_with_modifiers)
        run_check("B_Models", "open_surface_shell_thickness", test_b2_open_thin_surface_shell)
        run_check("B_Models", "beveled_curve_with_holes", test_b3_beveled_curve_with_holes)
        run_check("B_Models", "3d_text_cloud_shell_and_solid", test_b4_3d_text_cloud)
        run_check("B_Models", "degenerate_and_missing_source", test_b5_degenerate_and_missing_source)
        run_check("B_Models", "standalone_export_addon_free", test_b6_standalone_export_clean_blender)
        run_check("C_Live", "adaptive_staging_and_stale_cancel", test_c1_adaptive_staging_and_cancellation)
        run_check("C_Live", "sdf_cache_reuse_inproc_and_worker", test_c2_sdf_cache_reuse)
        run_check("C_Live", "live_preview_toggle_off_on", test_c3_live_preview_toggle_off_on)
        run_check("D_Regr", "all_42_presets_load_and_build", test_d1_all_42_presets)
        run_check("D_Regr", "control_spheres_edit_and_reset", test_d2_control_spheres_edit_reset)
        run_check("D_Regr", "dual_engine_eevee_tiers_color_sun", test_d3_dual_engine_eevee_tiers_color_sun)
        run_check("D_Regr", "cache_reuse_and_force_rebake", test_d4_cache_reuse_and_force_rebake)
        run_check("E_P1", "os_replace_fallback_and_start_py", test_e1_p1_os_replace_and_start_py)
    finally:
        a.unregister()
        worker_cleaned = (a.live.preview.proc is None and a.live.preview.temp is None)
        RESULTS.append({
            "section": "C_Live",
            "name": "unregister_worker_cleanup",
            "status": "PASS" if worker_cleaned else "FAIL",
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
    print(f"\n=== VERIFY_V12 SUMMARY: {passed}/{len(RESULTS)} PASS, {failed} FAIL ===", flush=True)
    if failed:
        for r in RESULTS:
            if r["status"] == "FAIL":
                print(f"  FAILED: [{r['section']}] {r['name']} -> {r.get('error')}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
