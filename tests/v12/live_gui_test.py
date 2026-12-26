"""Real Blender 5.2 GUI interactive verification driver for Aurelia Clouds 1.2.0.

Launched against the user's real %APPDATA% Blender 5.2 environment (NO --factory-startup)
and leaves Blender 5.2 GUI open and ready for the user once all checks complete.
"""
import json
import os
import shutil
import time
import traceback
from math import pi
from pathlib import Path

import bpy
from mathutils import Vector

TESTS_DIR = Path(__file__).resolve().parent
STUDIO_DIR = TESTS_DIR.parents[1] / "Studio12"
_ART_ENV = os.environ.get("AURELIA_ARTIFACT_DIR")
ARTIFACT_DIR = Path(_ART_ENV) if _ART_ENV else None
REPORT_PATH = TESTS_DIR / "live_gui_report.json"
SHOT_PATH = TESTS_DIR / "live_gui_120.png"
LIVE_BLEND = STUDIO_DIR / "Studio_12_Live.blend"
APPDATA_ADDON = (Path(os.environ["APPDATA"]) / "Blender Foundation/Blender/5.2/scripts/addons/aurelia_clouds").resolve()

report = {
    "status": "RUNNING",
    "pid": os.getpid(),
    "blender_version": list(bpy.app.version),
    "blender_binary": bpy.app.binary_path,
    "checks": {},
    "adaptive_timeline": [],
    "events": [],
    "errors": [],
}


def log_event(tag, **extra):
    entry = {"t": round(time.monotonic() - START_T, 3), "tag": tag}
    entry.update(extra)
    report["events"].append(entry)
    print("LIVE_GUI", tag, json.dumps(extra, ensure_ascii=False), flush=True)


def write_report():
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8")


def configure_cycles_gpu(sc):
    prefs = bpy.context.preferences.addons["cycles"].preferences
    # Probe GPU backends (OPTIX -> CUDA); on this host Blender 5.2 OptiX fails to compile
    # kernel_optix.ptx.zst (OPTIX_ERROR_INTERNAL_COMPILER_ERROR), so prefer CUDA if available
    # after probing GPU devices, keeping CPU unchecked.
    found = {}
    for backend in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = backend
            prefs.get_devices()
            devs = [d.name for d in prefs.devices if d.type == backend]
            found[backend] = devs
        except Exception as exc:
            found[backend] = f"error:{exc}"
    chosen = "CUDA" if isinstance(found.get("CUDA"), list) and found["CUDA"] else (
        "OPTIX" if isinstance(found.get("OPTIX"), list) and found["OPTIX"] else "CPU"
    )
    if chosen in ("OPTIX", "CUDA"):
        prefs.compute_device_type = chosen
        prefs.get_devices()
        for d in prefs.devices:
            d.use = (d.type == chosen)
        sc.cycles.device = "GPU"
    else:
        prefs.compute_device_type = "NONE"
        sc.cycles.device = "CPU"
        sc.render.threads_mode = "FIXED"
        sc.render.threads = max(1, (os.cpu_count() or 4) // 2)
    sc.cycles.preview_samples = 8
    sc.cycles.use_denoising = True
    return {"probed": found, "chosen": chosen, "scene_device": sc.cycles.device}


def frame_camera(sc, cam, ob, dist=34.0, shift_x=0.11):
    pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    mid = (lo + hi) * 0.5
    cam.location = (mid.x, mid.y - dist, mid.z)
    cam.rotation_euler = (pi / 2, 0, 0)
    cam.data.shift_x = shift_x


def trial():
    import aurelia_clouds as a

    # 1. Verify installed addon path, version, and live timer registration
    loaded_path = Path(a.__file__).resolve()
    version = tuple(a.bl_info["version"])
    timer_ok = bool(bpy.app.timers.is_registered(a.live.preview.callback))
    assert loaded_path.parent == APPDATA_ADDON, f"Wrong addon path: {loaded_path} != {APPDATA_ADDON}"
    assert version == (1, 2, 0), f"Wrong version: {version}"
    assert timer_ok, "Live preview timer not registered in GUI mode!"
    report["checks"]["addon_install"] = {
        "ok": True,
        "file": str(loaded_path),
        "version": list(version),
        "live_timer_registered": timer_ok,
    }
    log_event("addon_verified", file=str(loaded_path), version=list(version))

    ctx = bpy.context
    win = ctx.window_manager.windows[0]
    area = next(ar for ar in win.screen.areas if ar.type == "VIEW_3D")
    win_region = next(rg for rg in area.regions if rg.type == "WINDOW")
    ui_region = next(rg for rg in area.regions if rg.type == "UI")
    sp = area.spaces.active
    sc = ctx.scene

    def op(code):
        t0 = time.monotonic()
        with ctx.temp_override(window=win, area=area, region=win_region):
            res = bpy.ops.aurelia.cloud(action=code)
        assert res == {"FINISHED"}, f"Operator {code} returned {res}"
        ctx.view_layer.update()
        dt = round(time.monotonic() - t0, 3)
        log_event("op", action=code, sec=dt, engine=sc.render.engine, tile=sc.eevee.volumetric_tile_size)
        return dt

    # 2. Open N-panel, switch tab to 云上春庭, set RENDERED shading via EEVEE 清晰 1:2
    sp.show_region_ui = True
    sp.overlay.show_overlays = False
    sp.region_3d.view_perspective = "CAMERA"
    yield 0.25
    try:
        ui_region.active_panel_category = "云上春庭"
    except Exception as exc:
        report["errors"].append(f"active_panel_category: {exc}")
    active_cat = getattr(ui_region, "active_panel_category", "")
    op("EEVEE")
    op("TILE2")
    assert sp.shading.type == "RENDERED", f"Expected RENDERED shading, got {sp.shading.type}"
    assert sc.render.engine == "BLENDER_EEVEE" and sc.eevee.volumetric_tile_size == "2"
    report["checks"]["ui_panel"] = {
        "ok": True,
        "show_region_ui": bool(sp.show_region_ui),
        "active_panel_category": active_cat,
        "shading_type": sp.shading.type,
    }
    log_event("ui_ready", tab=active_cat, shading=sp.shading.type)
    yield 0.4

    # 3. Model-to-Cloud on upright 3D Text inside live GUI
    # Hide pre-existing knot objects so the live upright CLOUD text is the clean hero
    for existing in list(sc.objects):
        if existing.type != "CAMERA":
            existing.hide_set(True)
            existing.hide_render = True

    sc.ac_cloud.folder = str(STUDIO_DIR / "CloudBakes")
    sc.ac_live = True
    sc.ac_adaptive = True
    sc.ac_refine = "320"
    sc.ac_hide_source = True
    sc.render.resolution_x = 1120
    sc.render.resolution_y = 630

    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.object.text_add(rotation=(pi / 2, 0, 0))
    src = ctx.object
    src.name = "Source · CLOUD 1.2"
    font = src.data
    font.body = "CLOUD"
    font.align_x = "CENTER"
    font.align_y = "CENTER"
    font.size = 4.0
    font.extrude = 0.4
    font.bevel_depth = 0.075
    font.bevel_resolution = 3
    font.space_character = 1.08
    ctx.view_layer.update()

    op("MODEL")
    ob = ctx.object
    p = ob.ac_cloud
    p.fidelity = 0.81
    p.palette = "gold"
    p.gain = 0.96
    p.preview = "160"
    ctx.view_layer.update()

    cam = sc.camera
    frame_camera(sc, cam, ob, dist=35.0, shift_x=0.11)
    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.view3d.view_center_camera()

    rot = [round(v, 5) for v in ob.rotation_euler]
    dims = [round(v, 4) for v in ob.dimensions]
    src_hidden = a.geometry.is_hidden(src, ctx.view_layer)
    assert p.surface == "SOLID", f"Expected auto SOLID on upright 3D Text, got {p.surface}"
    assert all(abs(v) < 1e-4 for v in rot), f"Expected identity rotation, got {rot}"
    assert dims[0] > dims[2] > dims[1], f"Expected upright dims X>Z>Y, got {dims}"
    assert src_hidden, "Expected source text hidden after MODEL"
    report["checks"]["model_to_cloud"] = {
        "ok": True,
        "cloud_name": ob.name,
        "volume_name": ob.data.name,
        "surface": p.surface,
        "rotation_euler": rot,
        "dimensions": dims,
        "source_hidden": src_hidden,
    }
    log_event("model_verified", surface=p.surface, rot=rot, dims=dims)

    # Helper to wait for real GUI bpy.app.timers live preview refinement
    def wait_refine(label, timeout=20.0):
        t0 = time.monotonic()
        tl = []
        last_lvl = None
        last_msg = None
        while time.monotonic() - t0 < timeout:
            lvl = int(p.preview_level)
            msg = str(a.live.preview.message)
            snap_ok = (p.snapshot == a.snapshot(ob))
            if lvl != last_lvl or (msg and msg != last_msg):
                tl.append({
                    "t": round(time.monotonic() - t0, 3),
                    "level": lvl,
                    "stage": p.stage,
                    "msg": msg,
                    "clean": snap_ok,
                })
                last_lvl = lvl
                last_msg = msg
            if snap_ok and p.stage == "PREVIEW" and lvl == int(sc.ac_refine) and not a.live.preview.job:
                log_event("refined", phase=label, sec=round(time.monotonic() - t0, 3), levels=[e["level"] for e in tl])
                return tl
            yield 0.03
        raise RuntimeError(f"Refine timeout ({label}): lvl={p.preview_level}, msg={a.live.preview.message}, job={a.live.preview.job}, failure={a.live.preview.failure}")

    # Let initial model creation refine to 320 first
    init_tl = yield from wait_refine("initial_model")

    # 4. Adjust 6-layer noise parameters with ac_live=True & ac_adaptive=True and record 80 -> 160 -> 320
    p.warp_gain = 1.48
    p.billow_gain = 1.38
    p.edge_gain = 1.28
    noise_tl = yield from wait_refine("six_layer_noise_edit")
    seen_levels = []
    for item in noise_tl:
        if item["level"] and (not seen_levels or seen_levels[-1] != item["level"]):
            seen_levels.append(item["level"])
    assert 160 in seen_levels and 320 in seen_levels and any(l <= 96 for l in seen_levels), (
        f"Expected adaptive stages (<=96 -> 160 -> 320), saw {seen_levels}: {noise_tl}"
    )
    report["adaptive_timeline"] = noise_tl
    report["checks"]["adaptive_six_layer_noise"] = {
        "ok": True,
        "params_edited": {"warp_gain": p.warp_gain, "billow_gain": p.billow_gain, "edge_gain": p.edge_gain},
        "initial_levels": [e["level"] for e in init_tl],
        "noise_edit_levels": seen_levels,
        "final_label": p.label,
        "worker_cost": round(float(a.live.preview.cost), 4),
    }

    # 5. Test EEVEE (清晰 1:2) <-> Cycles GPU toggle cleanly and settle on EEVEE 清晰 1:2
    gpu_info = configure_cycles_gpu(sc)
    op("CYCLES")
    assert sc.render.engine == "CYCLES" and sp.shading.type == "RENDERED"
    yield 1.4
    op("EEVEE")
    op("TILE2")
    assert sc.render.engine == "BLENDER_EEVEE" and sc.eevee.volumetric_tile_size == "2" and sp.shading.type == "RENDERED"
    yield 0.7
    report["checks"]["engine_toggle"] = {
        "ok": True,
        "cycles_gpu": gpu_info,
        "final_engine": sc.render.engine,
        "final_eevee_tile": sc.eevee.volumetric_tile_size,
        "shading_type": sp.shading.type,
    }

    # 6. Test NOISE_RESET and BAKE
    op("NOISE_RESET")
    assert p.warp_gain == 1.0 and p.billow_gain == 1.0 and p.edge_gain == 1.0, (
        f"NOISE_RESET failed: {(p.warp_gain, p.billow_gain, p.edge_gain)}"
    )
    yield 0.15
    p.quality = "384"
    p.palette = "gold"
    p.gain = 0.96
    bake_sec = op("BAKE")
    assert p.stage == "BAKED", f"Expected BAKED, got {p.stage}"
    assert a.live.preview.proc is None, "Expected background preview worker stopped on BAKE"
    assert p.snapshot == a.snapshot(ob), "Baked snapshot mismatch"
    grids = sorted(g.name for g in ob.data.grids)
    assert grids == ["density", "sunlight"], f"Unexpected grids: {grids}"
    report["checks"]["noise_reset_and_bake"] = {
        "ok": True,
        "reset_values": {"warp_gain": p.warp_gain, "billow_gain": p.billow_gain, "edge_gain": p.edge_gain},
        "stage": p.stage,
        "label": p.label,
        "grids": grids,
        "bake_sec": bake_sec,
        "worker_stopped_on_bake": a.live.preview.proc is None,
    }

    # Remove hidden old knot objects so Studio_12_Live.blend is a clean 1.2.0 workspace
    for obj in list(sc.objects):
        if obj not in (ob, src, cam):
            bpy.data.objects.remove(obj, do_unlink=True)
    ctx.view_layer.update()
    frame_camera(sc, cam, ob, dist=35.0, shift_x=0.11)
    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.view3d.view_center_camera()
    a.select(ctx, ob)
    sc.eevee.taa_samples = 32
    sc.eevee.taa_render_samples = 64

    # Let EEVEE viewport converge cleanly for the screenshot
    for ar in win.screen.areas:
        ar.tag_redraw()
    yield 1.6

    # 7. Save Studio_12_Live.blend and capture full-window GUI screenshot
    sc.ac_cloud.folder = "//CloudBakes/"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(LIVE_BLEND), relative_remap=False)
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_as_mainfile(filepath=str(LIVE_BLEND))
    yield 0.4

    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.screen.screenshot(filepath=str(SHOT_PATH))
    assert SHOT_PATH.is_file() and SHOT_PATH.stat().st_size > 10000, f"Screenshot missing or tiny: {SHOT_PATH}"

    copied = {}
    if ARTIFACT_DIR is not None:
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        for src_img in (SHOT_PATH, STUDIO_DIR / "Cloud_Knot.png", STUDIO_DIR / "Cloud_Type.png"):
            if src_img.is_file():
                dst_img = ARTIFACT_DIR / src_img.name
                shutil.copy2(src_img, dst_img)
                copied[src_img.name] = str(dst_img)

    report["checks"]["screenshot_and_save"] = {
        "ok": True,
        "live_blend": str(LIVE_BLEND),
        "screenshot": str(SHOT_PATH),
        "screenshot_bytes": SHOT_PATH.stat().st_size,
        "artifact_copies": copied,
    }
    report["status"] = "DONE"
    report["total_sec"] = round(time.monotonic() - START_T, 3)
    write_report()
    log_event("ALL_DONE", total_sec=report["total_sec"], screenshot_bytes=SHOT_PATH.stat().st_size)


START_T = time.monotonic()
_iter = trial()


def _tick():
    try:
        return next(_iter)
    except StopIteration:
        return None
    except Exception as exc:
        tb = traceback.format_exc()
        report["status"] = "ERROR"
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        report["traceback"] = tb
        write_report()
        print("LIVE_GUI_ERROR\n" + tb, flush=True)
        return None


bpy.app.timers.register(_tick, first_interval=2.0)
