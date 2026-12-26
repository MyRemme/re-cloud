"""Real Blender 5.2 GUI interactive verification driver for Aurelia Clouds 1.3.0.

Opens Studio13/Cloud_Sea.blend in the user's real %APPDATA% Blender 5.2 environment
(NO --factory-startup), exercises every 1.3.0 GUI feature via bpy.app.timers,
captures live_gui_130.png + live_gui_report.json, saves Studio13/Studio_13_Live.blend,
and LEAVES Blender 5.2 GUI OPEN for the user!
"""
import json
import math
import os
import shutil
import time
import traceback
from pathlib import Path

import bpy
from mathutils import Vector

TESTS_DIR = Path(__file__).resolve().parent
STUDIO_DIR = TESTS_DIR.parents[1] / "Studio13"
_ART_ENV = os.environ.get("AURELIA_ARTIFACT_DIR")
ARTIFACT_DIR = Path(_ART_ENV) if _ART_ENV else None
REPORT_PATH = TESTS_DIR / "live_gui_report.json"
SHOT_PATH = TESTS_DIR / "live_gui_130.png"
LIVE_BLEND = STUDIO_DIR / "Studio_13_Live.blend"
APPDATA_ADDON = (Path(os.environ["APPDATA"]) / "Blender Foundation/Blender/5.2/scripts/addons/aurelia_clouds").resolve()

report = {
    "status": "RUNNING",
    "pid": os.getpid(),
    "blender_version": list(bpy.app.version),
    "blender_binary": bpy.app.binary_path,
    "checks": {},
    "relight_timeline": [],
    "events": [],
    "errors": [],
}


def log_event(tag, **extra):
    entry = {"t": round(time.monotonic() - START_T, 3), "tag": tag}
    entry.update(extra)
    report["events"].append(entry)
    print("LIVE_GUI_130", tag, json.dumps(extra, ensure_ascii=False), flush=True)


def write_report():
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8")


def trial():
    import aurelia_clouds as a
    from aurelia_clouds import presets, cache_mgr, cloudsea

    # 1. Verify %APPDATA% 1.3.0 install, new modules, live preview timer, UI panel & EEVEE 清晰 1:2
    loaded_path = Path(a.__file__).resolve()
    version = tuple(a.bl_info["version"])
    timer_ok = bool(bpy.app.timers.is_registered(a.live.preview.callback))
    assert loaded_path.parent == APPDATA_ADDON, f"Wrong addon path: {loaded_path} != {APPDATA_ADDON}"
    assert version == (1, 3, 0), f"Wrong version: {version}"
    assert timer_ok, "Live preview timer not registered in GUI mode!"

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

    report["checks"]["addon_and_ui"] = {
        "ok": True,
        "file": str(loaded_path),
        "version": list(version),
        "modules": [presets.__name__, cache_mgr.__name__, cloudsea.__name__],
        "live_timer_registered": timer_ok,
        "active_panel_category": active_cat,
        "shading_type": sp.shading.type,
        "engine": sc.render.engine,
        "eevee_tile": sc.eevee.volumetric_tile_size,
    }
    log_event("addon_ui_ok", version=list(version), tab=active_cat)

    # Clear pre-existing sea temporarily while exercising model boolean, hybrid lighting, follow_sun, noise preset
    op("SEA_CLEAR")
    island = bpy.data.objects.get("Floating_Island")
    sun = sc.ac_sun or next((o for o in sc.objects if o.type == "LIGHT" and o.data.type == "SUN"), None)
    assert island is not None and sun is not None, "Expected Floating_Island and Sun Lamp in base blend"
    sc.ac_sun = sun

    sc.ac_cloud.folder = str(STUDIO_DIR / "CloudBakes")
    sc.ac_live = True
    sc.ac_adaptive = True
    sc.ac_refine = "256"
    sc.ac_hide_source = True
    yield 0.2

    # 2. Test BOOL_ADD (SUBTRACT) on a model cloud -> verify updated VDB
    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.mesh.primitive_cube_add(size=4.4, location=(0.0, -28.0, 8.0))
    base_mesh = ctx.object
    base_mesh.name = "Live · BoolBase"
    sub = base_mesh.modifiers.new("Subsurf", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 2

    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.mesh.primitive_uv_sphere_add(radius=1.75, location=(1.1, -28.0, 8.2))
    cut_mesh = ctx.object
    cut_mesh.name = "Live · BoolCutter"
    ctx.view_layer.update()

    a.select(ctx, base_mesh)
    op("MODEL")
    ob = ctx.object
    p = ob.ac_cloud
    key_before_bool = p.key
    p.preview = "160"
    p.bool_add_obj = cut_mesh
    op("BOOL_ADD")
    p.booleans[0].op = "SUBTRACT"
    a.geometry.visibility(cut_mesh, True)

    def wait_clean(target_lvl, timeout=22.0):
        t0 = time.monotonic()
        tl = []
        last_key = None
        last_lvl = None
        last_msg = None
        while time.monotonic() - t0 < timeout:
            lvl = int(p.preview_level)
            msg = str(a.live.preview.message)
            snap_ok = (p.snapshot == a.snapshot(ob))
            if lvl != last_lvl or msg != last_msg or p.key != last_key:
                tl.append({
                    "t": round(time.monotonic() - t0, 3),
                    "level": lvl,
                    "key": p.key[:8],
                    "msg": msg,
                    "clean": snap_ok,
                })
                last_lvl = lvl
                last_msg = msg
                last_key = p.key
            if snap_ok and p.stage == "PREVIEW" and lvl == target_lvl and not a.live.preview.job:
                return tl
            yield 0.03
        raise RuntimeError(
            f"Wait timeout (target={target_lvl}): lvl={p.preview_level}, snap={p.snapshot == a.snapshot(ob)}, "
            f"msg={a.live.preview.message}, job={a.live.preview.job}, failure={a.live.preview.failure}"
        )

    bool_tl = yield from wait_clean(256)
    key_after_bool = p.key
    assert key_after_bool != key_before_bool, "Boolean SUBTRACT did not change VDB key!"
    grids = sorted(g.name for g in ob.data.grids)
    assert grids == ["density", "sunlight"], f"Invalid VDB grids: {grids}"
    report["checks"]["bool_add"] = {
        "ok": True,
        "surface": p.surface,
        "bool_op": p.booleans[0].op,
        "key_before": key_before_bool[:10],
        "key_after": key_after_bool[:10],
        "label": p.label,
        "grids": grids,
        "events": len(bool_tl),
    }
    log_event("bool_verified", key_before=key_before_bool[:8], key_after=key_after_bool[:8], label=p.label)

    # 3. Test LIGHT_PRESET_APPLY (sunset), HYBRID mode (visible_shadow=True), and follow_sun fast relight
    #    while selecting & rotating the Scene Sun Lamp itself!
    p.light_preset = "sunset"
    op("LIGHT_PRESET_APPLY")
    p.light_mode = "HYBRID"
    op("COLOR")
    assert ob.visible_shadow is True, "Expected visible_shadow=True in HYBRID mode!"
    # Let sunset preset relight settle at 256 first
    yield from wait_clean(256)

    p.follow_sun = True
    yield from wait_clean(256)
    key_before_sun = p.key
    az_before = round(float(p.azimuth), 4)

    # Select and rotate the Scene Sun Lamp directly (testing #30 P0 #2 in live GUI!)
    a.select(ctx, sun)
    sun.rotation_euler.z += 0.72
    sun.rotation_euler.x = max(0.35, min(1.38, sun.rotation_euler.x - 0.16))
    ctx.view_layer.update()

    t0 = time.monotonic()
    relight_tl = []
    seen_fast_msg = False
    dropped_below_256 = False
    last_state = None
    while time.monotonic() - t0 < 15.0:
        lvl = int(p.preview_level)
        msg = str(a.live.preview.message)
        if lvl and lvl < 256:
            dropped_below_256 = True
        if "快速重算光照" in msg:
            seen_fast_msg = True
        cur = (lvl, p.key[:8], msg, p.snapshot == a.snapshot(ob))
        if cur != last_state:
            relight_tl.append({"t": round(time.monotonic() - t0, 3), "level": lvl, "key": p.key[:8], "msg": msg, "clean": cur[3]})
            last_state = cur
        if p.key != key_before_sun and p.snapshot == a.snapshot(ob) and not a.live.preview.job:
            break
        yield 0.025
    else:
        raise RuntimeError(f"follow_sun relight timed out: {relight_tl}")

    az_after = round(float(p.azimuth), 4)
    assert not dropped_below_256, f"Fast relight unexpectedly dropped below 256: {relight_tl}"
    assert ctx.active_object == sun, "Expected Sun Lamp to remain selected during follow_sun!"
    assert p.key != key_before_sun and az_after != az_before, "follow_sun did not update cloud lighting!"
    report["relight_timeline"] = relight_tl
    report["checks"]["hybrid_and_follow_sun"] = {
        "ok": True,
        "light_preset": "sunset",
        "light_mode": p.light_mode,
        "visible_shadow": bool(ob.visible_shadow),
        "sun_selected": ctx.active_object.name,
        "azimuth_before": az_before,
        "azimuth_after": az_after,
        "key_before": key_before_sun[:10],
        "key_after": p.key[:10],
        "dropped_to_80": dropped_below_256,
        "seen_fast_relight_msg": seen_fast_msg,
        "elapsed_s": relight_tl[-1]["t"] if relight_tl else 0.0,
    }
    log_event("follow_sun_verified", dropped=dropped_below_256, fast_msg=seen_fast_msg, az=(az_before, az_after))

    # 4. Test NOISE_PRESET_APPLY (stylized) + CACHE_SCAN
    a.select(ctx, ob)
    p.noise_preset = "stylized"
    op("NOISE_PRESET_APPLY")
    assert p.octaves == 3 and p.micro_on is False and abs(p.billow_gain - 1.45) < 1e-4, "stylized preset mismatch"
    yield from wait_clean(256)

    op("CACHE_SCAN")
    summary = str(sc.ac_cache_summary)
    assert "文件" in summary and "预览" in summary, f"Unexpected cache summary: {summary}"
    report["checks"]["noise_preset_and_cache_scan"] = {
        "ok": True,
        "noise_preset": "stylized",
        "octaves": p.octaves,
        "micro_on": bool(p.micro_on),
        "billow_gain": round(float(p.billow_gain), 3),
        "cache_summary": summary,
    }
    log_event("noise_and_cache_ok", summary=summary)

    # Remove temporary boolean test objects so the final live scene is the clean Floating Island Cloud Sea
    a.live.preview.stop()
    for tmp_obj in (ob, base_mesh, cut_mesh):
        if tmp_obj and tmp_obj.name in bpy.data.objects:
            bpy.data.objects.remove(tmp_obj, do_unlink=True)
    # Restore Sun Lamp to golden sunset orientation
    sun.rotation_euler = (math.radians(74.0), 0.0, math.radians(128.0))
    ctx.view_layer.update()

    # 5. Test SEA_GENERATE (sunset_gold, 20 clouds with floating-island avoidance)
    sp_cfg = sc.ac_cloud
    sp_cfg.sea_weather = "sunset_gold"
    op("SEA_DEFAULTS")
    sp_cfg.sea_area = 205.0
    sp_cfg.sea_height = -4.0
    sp_cfg.sea_thickness = 15.0
    sp_cfg.sea_count = 20
    sp_cfg.sea_cluster = 0.56
    sp_cfg.sea_wind = math.radians(18.0)
    sp_cfg.sea_seed = 42
    sp_cfg.sea_scale_min = 0.78
    sp_cfg.sea_scale_max = 1.62
    sp_cfg.sea_avoid_obj = island
    sp_cfg.sea_avoid_margin = 9.0
    sp_cfg.sea_camera_avoid = 20.0
    sp_cfg.sea_replace = True
    sea_sec = op("SEA_GENERATE")

    sea_objs = [o for o in sc.objects if o.type == "VOLUME" and o.get("ac_cloud_sea")]
    unique_vols = len({o.data for o in sea_objs})
    assert len(sea_objs) == 20, f"Expected 20 sea clouds, got {len(sea_objs)}"
    assert unique_vols <= 8, f"Expected <=8 unique volumes, got {unique_vols}"

    # Verify 0 island AABB overlaps
    i_pts = [island.matrix_world @ Vector(c) for c in island.bound_box]
    i_min = Vector((min(v.x for v in i_pts), min(v.y for v in i_pts), min(v.z for v in i_pts)))
    i_max = Vector((max(v.x for v in i_pts), max(v.y for v in i_pts), max(v.z for v in i_pts)))
    overlaps = 0
    for cobj in sea_objs:
        pos = cobj.matrix_world.translation
        if i_min.x <= pos.x <= i_max.x and i_min.y <= pos.y <= i_max.y and i_min.z <= pos.z <= i_max.z:
            overlaps += 1
    assert overlaps == 0, f"Found {overlaps} cloud centers inside floating island AABB!"

    # Refresh cache scan after sea generation so UI shows up-to-date stats
    op("CACHE_SCAN")
    sc.ac_open_cache = True
    sc.ac_open_sea = True
    for o in ctx.selected_objects:
        o.select_set(False)
    ctx.view_layer.objects.active = None

    # Frame camera cleanly shifting slightly left so floating island & cloud sea sit clear of N-panel
    cam = sc.camera
    cam.data.shift_x = 0.08
    cam.data.lens = 35.0
    sc.eevee.taa_samples = 32
    sc.eevee.taa_render_samples = 64
    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.view3d.view_center_camera()

    report["checks"]["cloud_sea"] = {
        "ok": True,
        "weather": sp_cfg.sea_weather,
        "cloud_count": len(sea_objs),
        "unique_volumes": unique_vols,
        "island_overlaps": overlaps,
        "gen_sec": sea_sec,
        "cache_summary_after": str(sc.ac_cache_summary),
    }
    log_event("cloud_sea_ok", count=len(sea_objs), unique_vols=unique_vols, overlaps=overlaps)

    # Let EEVEE 清晰 1:2 viewport converge cleanly
    for ar in win.screen.areas:
        ar.tag_redraw()
    yield 1.8

    # 6. Save Studio_13_Live.blend and capture full-window screenshot
    sc.ac_cloud.folder = "//CloudBakes/"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(LIVE_BLEND), relative_remap=False)
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_as_mainfile(filepath=str(LIVE_BLEND))
    yield 0.5

    with ctx.temp_override(window=win, area=area, region=win_region):
        bpy.ops.screen.screenshot(filepath=str(SHOT_PATH))
    assert SHOT_PATH.is_file() and SHOT_PATH.stat().st_size > 15000, f"Screenshot missing or tiny: {SHOT_PATH}"

    artifact_copy = None
    if ARTIFACT_DIR is not None:
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SHOT_PATH, ARTIFACT_DIR / SHOT_PATH.name)
        artifact_copy = str(ARTIFACT_DIR / SHOT_PATH.name)

    report["checks"]["screenshot_and_save"] = {
        "ok": True,
        "live_blend": str(LIVE_BLEND),
        "screenshot": str(SHOT_PATH),
        "screenshot_bytes": SHOT_PATH.stat().st_size,
        "artifact_copy": artifact_copy,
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
        print("LIVE_GUI_130_ERROR\n" + tb, flush=True)
        return None


bpy.app.timers.register(_tick, first_interval=2.0)
