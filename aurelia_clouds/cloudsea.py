"""One-click Cloud Sea Generator for re-cloud.

Designed for 《云上春庭》 and 8 GB VRAM GPUs (e.g. RTX 4060 Laptop):
uses 3-tier distance LOD (near/mid/far) with shared OpenVDB volume instancing
(<= 8 unique VDB bakes per 4–80 cloud sea), terrain/island AABB avoidance,
camera clearance, and wind-aligned composition.
"""
from pathlib import Path
import inspect
import json
import math
import os
import time
from types import SimpleNamespace
import numpy as np

try:
    import bpy
    from mathutils import Vector
except ImportError:  # Allows pure-Python inspection & layout unit tests outside Blender.
    bpy = None
    Vector = None

from . import engine

# Canonical 1.2.0 / 1.3.0 default values for the 26 6-layer noise fields.
_DEFAULT_NOISE = {
    **{f"{layer}_on": True for layer in engine.LAYERS},
    **{f"{layer}_gain": 1.0 for layer in engine.LAYERS},
    **{f"{layer}_scale": 1.0 for layer in engine.LAYERS},
    **{f"{layer}_seed": 0 for layer in engine.LAYERS},
    "octaves": 4,
    "roughness": 1.0,
}

# Fallback palettes when running against a 1.2.0 material.py that lacks 1.3.0 palettes.
_PALETTE_FALLBACKS = {
    "storm": "distant",
    "dream": "rose",
}

# Per-tier prototype budget: 3 + 3 + 2 = 8 max unique VDB bakes per cloud sea.
_TIER_MAX_PROTOS = {
    "near": 3,
    "mid": 3,
    "far": 2,
}

_TIER_LABELS = {
    "near": "近景",
    "mid": "中景",
    "far": "远景",
}

_TIER_PROFILE_OFFSET = {
    "near": 0,
    "mid": 2,
    "far": 4,
}

_TIER_SEED_OFFSET = {
    "near": 11,
    "mid": 101,
    "far": 211,
}

_TIER_SEED_STRIDE = {
    "near": 37,
    "mid": 41,
    "far": 53,
}


WEATHER_PRESETS = {
    "sunny_cumulus": {
        "name": "晴天空积云",
        "desc": "明朗晴空下的蓬松积云群，天光充沛、层次清透，适合白日浮岛全景",
        "profiles": ["Peak_0", "Peak_1", "Dew_0", "Auric_0", "Summit_1", "Harbour_0"],
        "palette": "day",
        "gain": 1.08,
        "density": 1.05,
        "erosion": 0.95,
        "turbulence": 0.92,
        "height_scale": 1.12,
        "depth_scale": 1.08,
        "azimuth": 0.85,
        "elevation": 0.78,
        "bias": 0.05,
        "light": 1.12,
        "light_mode": "HYBRID",
        "silver_lining": 1.05,
        "multi_scatter": 1.18,
        "translucency": 1.00,
        "sky_fill": 1.35,
        "bottom_shadow": 0.85,
        "anisotropy": 0.42,
        "hybrid_mix": 0.60,
        "noise_overrides": {
            "billow_gain": 1.12,
            "edge_gain": 0.92,
            "micro_gain": 0.88,
            "octaves": 4,
            "roughness": 0.96,
        },
        "default_height": 22.0,
        "default_thickness": 16.0,
        "default_cluster": 0.50,
    },
    "sunset_gold": {
        "name": "日落金色云海",
        "desc": "暖金暮色云海，低角度逆光金边与冷暖过渡层次丰富",
        "profiles": ["Pass_0", "Veil_0", "Wings_0", "Harbour_0", "Shoal_0", "Peak_0"],
        "palette": "gold",
        "gain": 1.15,
        "density": 1.00,
        "erosion": 0.98,
        "turbulence": 1.00,
        "height_scale": 0.92,
        "depth_scale": 1.18,
        "azimuth": 0.96,
        "elevation": 0.22,
        "bias": -0.02,
        "light": 1.22,
        "light_mode": "BAKED",
        "silver_lining": 1.45,
        "multi_scatter": 1.25,
        "translucency": 1.20,
        "sky_fill": 0.95,
        "bottom_shadow": 1.12,
        "anisotropy": 0.62,
        "hybrid_mix": 0.70,
        "noise_overrides": {
            "macro_gain": 1.08,
            "billow_gain": 1.10,
            "edge_gain": 1.05,
            "micro_gain": 1.02,
            "octaves": 5,
            "roughness": 1.02,
        },
        "default_height": 0.0,
        "default_thickness": 18.0,
        "default_cluster": 0.58,
    },
    "high_cirrus": {
        "name": "高空卷云",
        "desc": "高海拔轻盈丝缕卷云带，顺风拉丝、通透飘逸，适合天空顶层点缀",
        "profiles": ["Spindles_0", "Hazelets_0", "Stratus_0", "Froth_0", "Return_0", "Morning_0"],
        "palette": "high",
        "gain": 1.12,
        "density": 0.56,
        "erosion": 1.32,
        "turbulence": 1.18,
        "height_scale": 0.65,
        "depth_scale": 1.25,
        "azimuth": 0.72,
        "elevation": 0.48,
        "bias": 0.10,
        "light": 1.08,
        "light_mode": "BAKED",
        "silver_lining": 1.25,
        "multi_scatter": 1.08,
        "translucency": 1.45,
        "sky_fill": 1.28,
        "bottom_shadow": 0.65,
        "anisotropy": 0.52,
        "hybrid_mix": 0.65,
        "noise_overrides": {
            "warp_gain": 1.42,
            "warp_scale": 1.55,
            "billow_gain": 0.65,
            "cell_gain": 0.74,
            "edge_gain": 1.30,
            "micro_gain": 1.18,
            "octaves": 5,
            "roughness": 1.12,
        },
        "default_height": 68.0,
        "default_thickness": 12.0,
        "default_cluster": 0.38,
    },
    "heavy_anvil": {
        "name": "厚重积雨云",
        "desc": "巍峨翻涌的厚重积雨云塔与云砧，体积扎实、底部深沉、顶部雕塑感强",
        "profiles": ["Foothills_0", "Curtain_0", "Twilight_0", "Summit_0", "Crown_0", "Wreath_0"],
        "palette": "distant",
        "gain": 0.95,
        "density": 1.65,
        "erosion": 0.78,
        "turbulence": 1.18,
        "height_scale": 1.50,
        "depth_scale": 1.22,
        "azimuth": 1.18,
        "elevation": 0.42,
        "bias": -0.12,
        "light": 1.05,
        "light_mode": "HYBRID",
        "silver_lining": 1.30,
        "multi_scatter": 1.12,
        "translucency": 0.75,
        "sky_fill": 0.85,
        "bottom_shadow": 1.48,
        "anisotropy": 0.50,
        "hybrid_mix": 0.55,
        "noise_overrides": {
            "warp_gain": 1.15,
            "macro_gain": 1.28,
            "billow_gain": 1.38,
            "cell_gain": 1.22,
            "edge_gain": 0.82,
            "micro_gain": 1.05,
            "octaves": 5,
            "roughness": 1.08,
        },
        "default_height": 12.0,
        "default_thickness": 30.0,
        "default_cluster": 0.68,
    },
    "mountain_mist": {
        "name": "山间云雾",
        "desc": "贴合山谷与浮岛底部的柔雾云带，低密度高通透，营造缥缈仙气层次",
        "profiles": ["Below_0", "Fugue_0", "Veil_0", "Hazelets_0", "Neck_0", "Crossing_0"],
        "palette": "leeward",
        "gain": 0.96,
        "density": 0.52,
        "erosion": 1.22,
        "turbulence": 0.84,
        "height_scale": 0.68,
        "depth_scale": 1.35,
        "azimuth": 0.65,
        "elevation": 0.36,
        "bias": 0.06,
        "light": 0.92,
        "light_mode": "BAKED",
        "silver_lining": 0.88,
        "multi_scatter": 1.15,
        "translucency": 1.50,
        "sky_fill": 1.30,
        "bottom_shadow": 0.62,
        "anisotropy": 0.35,
        "hybrid_mix": 0.65,
        "noise_overrides": {
            "warp_gain": 1.20,
            "macro_gain": 1.12,
            "billow_gain": 0.68,
            "cell_gain": 0.55,
            "edge_gain": 1.20,
            "micro_gain": 0.75,
            "octaves": 4,
            "roughness": 0.86,
        },
        "default_height": -14.0,
        "default_thickness": 12.0,
        "default_cluster": 0.45,
    },
    "dream_pink": {
        "name": "梦幻粉色云海",
        "desc": "粉霞紫黛交融的唯美动画云海，柔和散射光感，适合仙境氛围",
        "profiles": ["Ridge_0", "Rifts_0", "Lucent_0", "Petrel_0", "Petrel_2", "Gulf_0"],
        "palette": "dream",
        "gain": 1.16,
        "density": 0.88,
        "erosion": 1.02,
        "turbulence": 0.90,
        "height_scale": 0.95,
        "depth_scale": 1.22,
        "azimuth": 1.05,
        "elevation": 0.26,
        "bias": 0.08,
        "light": 1.18,
        "light_mode": "BAKED",
        "silver_lining": 1.35,
        "multi_scatter": 1.32,
        "translucency": 1.30,
        "sky_fill": 1.22,
        "bottom_shadow": 0.72,
        "anisotropy": 0.58,
        "hybrid_mix": 0.68,
        "noise_overrides": {
            "warp_gain": 1.05,
            "macro_gain": 1.08,
            "billow_gain": 1.15,
            "cell_gain": 0.78,
            "edge_gain": 0.95,
            "micro_gain": 0.82,
            "octaves": 4,
            "roughness": 0.92,
        },
        "default_height": -4.0,
        "default_thickness": 18.0,
        "default_cluster": 0.60,
    },
    "storm_wall": {
        "name": "风暴云墙",
        "desc": "低沉压迫的聚集风暴锋面，暗底银脊强对比与剧烈湍流，适合戏剧化大片",
        "profiles": ["West_0", "Wreath_0", "Aurora_0", "Crown_0", "Foothills_0", "Foamfall_0"],
        "palette": "storm",
        "gain": 0.82,
        "density": 1.75,
        "erosion": 0.85,
        "turbulence": 1.36,
        "height_scale": 1.28,
        "depth_scale": 1.32,
        "azimuth": 1.45,
        "elevation": 0.24,
        "bias": -0.20,
        "light": 0.86,
        "light_mode": "HYBRID",
        "silver_lining": 1.42,
        "multi_scatter": 0.88,
        "translucency": 0.65,
        "sky_fill": 0.72,
        "bottom_shadow": 1.68,
        "anisotropy": 0.60,
        "hybrid_mix": 0.52,
        "noise_overrides": {
            "warp_gain": 1.35,
            "macro_gain": 1.32,
            "billow_gain": 1.30,
            "cell_gain": 1.28,
            "edge_gain": 1.08,
            "micro_gain": 1.22,
            "octaves": 6,
            "roughness": 1.16,
        },
        "default_height": 4.0,
        "default_thickness": 26.0,
        "default_cluster": 0.78,
    },
}

WEATHER_ITEMS = tuple(
    (key, data["name"], data["desc"]) for key, data in WEATHER_PRESETS.items()
)


def _get_param(settings, name, default, base_settings=None):
    if settings is not None and hasattr(settings, name):
        val = getattr(settings, name)
        if val is not None:
            return val
    if base_settings is not None and hasattr(base_settings, name):
        val = getattr(base_settings, name)
        if val is not None:
            return val
    return default


def _wrap_angle(rad):
    return math.atan2(math.sin(rad), math.cos(rad))


def _norm_quality(val, default_int, lo=48, hi=512):
    try:
        q = int(str(val).strip())
    except (TypeError, ValueError):
        q = int(default_int)
    q = max(lo, min(hi, q))
    q = max(8, ((q + 4) // 8) * 8)
    return str(q)


def _resolve_folder(folder_path):
    if isinstance(folder_path, Path):
        dest = folder_path
    else:
        raw = str(folder_path or "").strip()
        if not raw:
            raw = "//CloudBakes/"
        if raw.startswith("//") and bpy is not None:
            if not bpy.data.filepath:
                dest = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "AureliaClouds" / "CloudBakes"
            else:
                dest = Path(bpy.path.abspath(raw))
        else:
            dest = Path(raw)
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def _volume_filepath(path):
    if bpy is not None and bpy.data.filepath:
        try:
            return bpy.path.relpath(str(path))
        except ValueError:
            pass
    return str(path)


def _resolve_palette(palette_name, material_mod):
    palettes = getattr(material_mod, "PALETTES", {}) or {}
    if palette_name in palettes:
        return palette_name
    fallback = _PALETTE_FALLBACKS.get(palette_name)
    if fallback and fallback in palettes:
        return fallback
    if "gold" in palettes:
        return "gold"
    return next(iter(palettes), "gold")


def _valid_profiles(preset):
    chosen = [p for p in preset.get("profiles", ()) if p in engine.PROFILES]
    if chosen:
        return chosen
    return [next(iter(engine.PROFILES))]


def _accepts_kwarg(fn, kw_name):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kw_name:
            return True
    return False


def _world_aabb(obj):
    """Return (aabb_min, aabb_max) as float64 (3,) numpy arrays from object world bound_box."""
    if obj is None or not hasattr(obj, "bound_box") or not hasattr(obj, "matrix_world"):
        return None
    try:
        mat = obj.matrix_world
        if Vector is not None:
            pts = np.array([tuple(mat @ Vector(c)) for c in obj.bound_box], dtype=np.float64)
        else:
            pts = np.array([tuple(c) for c in obj.bound_box], dtype=np.float64)
    except Exception:
        return None
    if pts.size == 0 or not np.all(np.isfinite(pts)):
        return None
    return pts.min(axis=0), pts.max(axis=0)


def _inside_expanded_aabb(pos, aabb_min, aabb_max, pad):
    return (
        (aabb_min[0] - pad) <= pos[0] <= (aabb_max[0] + pad)
        and (aabb_min[1] - pad) <= pos[1] <= (aabb_max[1] + pad)
        and (aabb_min[2] - pad) <= pos[2] <= (aabb_max[2] + pad)
    )


def _push_outside_aabb_xy(pos, aabb_min, aabb_max, pad, rng, preferred_dir=None):
    """Push candidate XY radially outward past the expanded XY AABB boundary."""
    center = 0.5 * (aabb_min + aabb_max)
    half = 0.5 * (aabb_max - aabb_min)
    hx = float(half[0] + pad)
    hy = float(half[1] + pad)
    if preferred_dir is not None:
        ux, uy = float(preferred_dir[0]), float(preferred_dir[1])
        norm = math.hypot(ux, uy)
    else:
        ux = float(pos[0] - center[0])
        uy = float(pos[1] - center[1])
        norm = math.hypot(ux, uy)
    if norm < 1e-5:
        theta = float(rng.uniform(0.0, 2.0 * math.pi))
        ux, uy = math.cos(theta), math.sin(theta)
    else:
        ux /= norm
        uy /= norm
    tx = hx / abs(ux) if abs(ux) > 1e-8 else float("inf")
    ty = hy / abs(uy) if abs(uy) > 1e-8 else float("inf")
    t_exit = min(tx, ty)
    r_out = t_exit + float(rng.uniform(1.5, 6.0))
    return np.array([center[0] + ux * r_out, center[1] + uy * r_out, pos[2]], dtype=np.float64)


def _push_outside_camera_xy(pos, cam_pos, cam_clear, rng, cam_fwd_xy=None):
    """Push candidate XY radially outward until 3D distance from cam_pos >= cam_clear."""
    dx = float(pos[0] - cam_pos[0])
    dy = float(pos[1] - cam_pos[1])
    dz = float(pos[2] - cam_pos[2])
    xy_dist = math.hypot(dx, dy)
    need_xy_sq = max(0.0, (cam_clear + 1.5) ** 2 - dz * dz)
    need_xy = math.sqrt(need_xy_sq)
    if xy_dist < 1e-5:
        if cam_fwd_xy is not None:
            ux, uy = float(cam_fwd_xy[0]), float(cam_fwd_xy[1])
        else:
            theta = float(rng.uniform(0.0, 2.0 * math.pi))
            ux, uy = math.cos(theta), math.sin(theta)
    else:
        ux, uy = dx / xy_dist, dy / xy_dist
    r_out = max(xy_dist, need_xy) + float(rng.uniform(0.8, 3.5))
    return np.array([cam_pos[0] + ux * r_out, cam_pos[1] + uy * r_out, pos[2]], dtype=np.float64)


def _plan_placements(
    *,
    count,
    area,
    height,
    thickness,
    cluster,
    wind,
    seed,
    scale_min,
    scale_max,
    base_width,
    avoid_aabb,
    avoid_margin,
    cam_pos,
    cam_fwd_xy,
    camera_avoid,
    lod_near,
    lod_mid,
    sampler=None,
):
    """Generate deterministic cloud placements, scales, wind yaw, and 3-tier LOD classes."""
    rng = np.random.default_rng(int(seed) + 1301)
    half_area = 0.5 * area
    half_thick = 0.5 * thickness
    n_clusters = max(2, int(round(2.0 + (1.0 - cluster) * 6.0)))

    # Stratified cluster centers across the play area, softly biased toward camera horizon on large seas.
    centers = []
    use_horizon_bias = cam_fwd_xy is not None and area >= 120.0
    base_angle = math.atan2(cam_fwd_xy[1], cam_fwd_xy[0]) if use_horizon_bias else float(rng.uniform(0.0, 2.0 * math.pi))
    for idx in range(n_clusters):
        ang = base_angle + (2.0 * math.pi * idx) / n_clusters + float(rng.uniform(-0.35, 0.35))
        rad = float(rng.uniform(0.14, 0.43)) * area
        cx = math.cos(ang) * rad
        cy = math.sin(ang) * rad
        if use_horizon_bias and (idx % 2 == 0):
            # Shift half of clusters gently along camera forward view / horizon.
            shift = float(rng.uniform(0.06, 0.16)) * area
            cx += float(cam_fwd_xy[0]) * shift
            cy += float(cam_fwd_xy[1]) * shift
        cx = float(np.clip(cx, -half_area * 0.88, half_area * 0.88))
        cy = float(np.clip(cy, -half_area * 0.88, half_area * 0.88))
        centers.append((cx, cy))

    cluster_prob = 0.25 + 0.65 * cluster
    sigma_along = area * (0.23 - 0.13 * cluster)
    sigma_cross = sigma_along * (0.78 if cluster > 0.35 else 0.92)
    cos_w, sin_w = math.cos(wind), math.sin(wind)

    ref_pos = cam_pos if cam_pos is not None else np.array([0.0, 0.0, 0.0], dtype=np.float64)
    placed_xy = []
    placements = []

    for _ in range(count):
        base_scale = float(rng.uniform(scale_min, scale_max))
        cloud_radius = 0.5 * base_width * base_scale
        avoid_pad = avoid_margin + cloud_radius * 0.45
        cam_clear = camera_avoid + cloud_radius * 0.35
        min_sep = max(3.0, cloud_radius * 0.38)

        chosen_pos = None
        for attempt in range(28):
            if float(rng.random()) < cluster_prob:
                cx, cy = centers[int(rng.integers(0, n_clusters))]
                du = float(rng.normal(0.0, sigma_along))
                dv = float(rng.normal(0.0, sigma_cross))
                x = cx + du * cos_w - dv * sin_w
                y = cy + du * sin_w + dv * cos_w
                x = float(np.clip(x, -half_area, half_area))
                y = float(np.clip(y, -half_area, half_area))
            else:
                x = float(rng.uniform(-half_area, half_area))
                y = float(rng.uniform(-half_area, half_area))
                if use_horizon_bias and float(rng.random()) < 0.38:
                    # Gently pull a subset of uniform fills toward camera view hemisphere.
                    dot_fwd = x * float(cam_fwd_xy[0]) + y * float(cam_fwd_xy[1])
                    if dot_fwd < -0.18 * half_area:
                        x = float(np.clip(x + float(cam_fwd_xy[0]) * half_area * 0.45, -half_area, half_area))
                        y = float(np.clip(y + float(cam_fwd_xy[1]) * half_area * 0.45, -half_area, half_area))

            if half_thick > 0.0:
                # Slightly denser near base height while spanning full [height - thickness/2, height + thickness/2].
                z_u = float(rng.uniform(-half_thick, half_thick))
                z_g = float(np.clip(rng.normal(0.0, half_thick * 0.48), -half_thick, half_thick))
                z = height + (0.65 * z_u + 0.35 * z_g)
                z = float(np.clip(z, height - half_thick, height + half_thick))
            else:
                z = height

            pos = sampler(rng,z) if sampler else np.array([x, y, z], dtype=np.float64)

            # 1) Terrain / floating island avoidance.
            if avoid_aabb is not None:
                a_min, a_max = avoid_aabb
                if _inside_expanded_aabb(pos, a_min, a_max, avoid_pad):
                    pos = _push_outside_aabb_xy(pos, a_min, a_max, avoid_pad, rng)

            # 2) Camera clearance check.
            if cam_pos is not None:
                if float(np.linalg.norm(pos - cam_pos)) < cam_clear:
                    if attempt < 16:
                        continue
                    pos = _push_outside_camera_xy(pos, cam_pos, cam_clear, rng, cam_fwd_xy=cam_fwd_xy)
                    if avoid_aabb is not None and _inside_expanded_aabb(pos, avoid_aabb[0], avoid_aabb[1], avoid_pad):
                        continue

            # 3) Soft inter-cloud spacing on early attempts so clouds spread organically.
            if attempt < 14 and placed_xy:
                too_close = False
                for px, py in placed_xy:
                    if math.hypot(pos[0] - px, pos[1] - py) < min_sep:
                        too_close = True
                        break
                if too_close:
                    continue

            chosen_pos = pos
            break

        # Deterministic conflict fallback (e.g., camera right next to a huge island).
        if chosen_pos is None:
            z = float(height + rng.uniform(-half_thick, half_thick)) if half_thick > 0.0 else height
            if avoid_aabb is not None:
                a_min, a_max = avoid_aabb
                center = 0.5 * (a_min + a_max)
                if cam_pos is not None:
                    away = center[:2] - cam_pos[:2]
                    base_ang = math.atan2(away[1], away[0]) if np.linalg.norm(away) > 1e-4 else float(rng.uniform(0.0, 2.0 * math.pi))
                else:
                    base_ang = float(rng.uniform(0.0, 2.0 * math.pi))
                ang = base_ang + float(rng.uniform(-0.85, 0.85))
                pref = (math.cos(ang), math.sin(ang))
                chosen_pos = _push_outside_aabb_xy(
                    np.array([center[0], center[1], z], dtype=np.float64),
                    a_min,
                    a_max,
                    avoid_pad,
                    rng,
                    preferred_dir=pref,
                )
                if cam_pos is not None and float(np.linalg.norm(chosen_pos - cam_pos)) < cam_clear:
                    # Push further along the same away direction until clear of both AABB and camera.
                    dist_c = math.hypot(chosen_pos[0] - cam_pos[0], chosen_pos[1] - cam_pos[1])
                    extra = max(0.0, (cam_clear + 2.5) - dist_c) + 2.0
                    chosen_pos = np.array(
                        [chosen_pos[0] + pref[0] * extra, chosen_pos[1] + pref[1] * extra, z],
                        dtype=np.float64,
                    )
            elif cam_pos is not None:
                ang = float(rng.uniform(0.0, 2.0 * math.pi))
                r_out = cam_clear + float(rng.uniform(2.0, 10.0))
                chosen_pos = np.array(
                    [cam_pos[0] + math.cos(ang) * r_out, cam_pos[1] + math.sin(ang) * r_out, z],
                    dtype=np.float64,
                )
            else:
                chosen_pos = np.array(
                    [float(rng.uniform(-half_area, half_area)), float(rng.uniform(-half_area, half_area)), z],
                    dtype=np.float64,
                )

        dist = float(np.linalg.norm(chosen_pos - ref_pos))
        if dist <= lod_near:
            tier = "near"
            yaw_jitter = float(rng.uniform(-0.28, 0.28))
            sx = base_scale * float(rng.uniform(0.92, 1.08))
            sy = base_scale * float(rng.uniform(0.90, 1.12))
            sz = base_scale * float(rng.uniform(0.90, 1.10))
        elif dist <= lod_mid:
            tier = "mid"
            yaw_jitter = float(rng.uniform(-0.35, 0.35))
            sx = base_scale * float(rng.uniform(0.92, 1.16))
            sy = base_scale * float(rng.uniform(0.88, 1.18))
            sz = base_scale * float(rng.uniform(0.84, 1.08))
        else:
            tier = "far"
            yaw_jitter = float(rng.uniform(-0.25, 0.25))
            # Horizon clouds stretch wider and flatter for sweeping scale at minimal VRAM.
            sx = base_scale * float(rng.uniform(1.22, 1.55))
            sy = base_scale * float(rng.uniform(1.10, 1.38))
            sz = base_scale * float(rng.uniform(0.62, 0.84))

        placed_xy.append((float(chosen_pos[0]), float(chosen_pos[1])))
        placements.append(
            {
                "pos": (float(chosen_pos[0]), float(chosen_pos[1]), float(chosen_pos[2])),
                "dist": dist,
                "tier": tier,
                "yaw": float(wind + yaw_jitter),
                "scale": (sx, sy, sz),
            }
        )

    # Assign deterministic prototype slot indices within each tier's budget (3 / 3 / 2).
    tier_counts = {"near": 0, "mid": 0, "far": 0}
    for item in placements:
        t = item["tier"]
        idx = tier_counts[t]
        item["slot"] = idx % _TIER_MAX_PROTOS[t]
        tier_counts[t] = idx + 1

    return placements, tier_counts


def _f32(val):
    """Quantize to IEEE-754 float32 so prototype values match Blender FloatProperty precision bit-for-bit."""
    return float(np.float32(val))


def _build_prototype_ns(preset, profile_name, proto_width, proto_seed, quality_str, local_azimuth, resolved_palette):
    """Create a lightweight SimpleNamespace compatible with engine.plan() and material.make()."""
    noise = dict(_DEFAULT_NOISE)
    for k, v in (preset.get("noise_overrides") or {}).items():
        if k in noise:
            noise[k] = v
    for k, v in list(noise.items()):
        if isinstance(v, float):
            noise[k] = _f32(v)

    return SimpleNamespace(
        profile=profile_name,
        width=_f32(proto_width),
        height=_f32(preset["height_scale"]),
        depth=_f32(preset["depth_scale"]),
        seed=int(proto_seed) % 100000,
        density=_f32(preset["density"]),
        turbulence=_f32(preset["turbulence"]),
        erosion=_f32(preset["erosion"]),
        azimuth=_f32(local_azimuth),
        elevation=_f32(preset["elevation"]),
        light=_f32(preset["light"]),
        bias=_f32(preset["bias"]),
        palette=resolved_palette,
        gain=_f32(preset["gain"]),
        preview="160",
        quality=str(quality_str),
        outline=None,
        source=None,
        light_mode=str(preset.get("light_mode", "BAKED")),
        silver_lining=_f32(preset.get("silver_lining", 1.0)),
        multi_scatter=_f32(preset.get("multi_scatter", 1.0)),
        translucency=_f32(preset.get("translucency", 1.0)),
        sky_fill=_f32(preset.get("sky_fill", 1.0)),
        bottom_shadow=_f32(preset.get("bottom_shadow", 1.0)),
        anisotropy=_f32(preset.get("anisotropy", 0.45)),
        hybrid_mix=_f32(preset.get("hybrid_mix", 0.60)),
        **noise,
    )


def _safe_set_ac_prop(ac, name, value):
    """Safely assign a Blender PropertyGroup attribute with enum & range validation."""
    if not hasattr(ac, name):
        return
    prop_def = None
    bl_rna = getattr(ac, "bl_rna", None)
    if bl_rna is not None:
        prop_def = bl_rna.properties.get(name)
    if prop_def is not None:
        ptype = prop_def.type
        if ptype == "ENUM":
            valid_ids = [it.identifier for it in prop_def.enum_items]
            if value in valid_ids:
                setattr(ac, name, value)
                return
            if name == "palette":
                fb = _PALETTE_FALLBACKS.get(value)
                if fb in valid_ids:
                    setattr(ac, name, fb)
                    return
                if "AUTO" in valid_ids:
                    setattr(ac, name, "AUTO")
                return
            if name == "quality":
                # Pick nearest numeric bake quality supported by AC_Settings.quality EnumProperty.
                numeric = []
                for vid in valid_ids:
                    try:
                        numeric.append((int(vid), vid))
                    except ValueError:
                        pass
                if numeric:
                    try:
                        target_q = int(value)
                    except (TypeError, ValueError):
                        target_q = 256
                    best = min(numeric, key=lambda pair: abs(pair[0] - target_q))[1]
                    setattr(ac, name, best)
                elif valid_ids:
                    setattr(ac, name, valid_ids[0])
                return
            return
        if ptype == "FLOAT":
            if prop_def.is_array:
                setattr(ac, name, tuple(value))
                return
            v = float(value)
            v = max(float(prop_def.hard_min), min(float(prop_def.hard_max), v))
            setattr(ac, name, v)
            return
        if ptype == "INT":
            v = int(round(float(value)))
            v = max(int(prop_def.hard_min), min(int(prop_def.hard_max), v))
            setattr(ac, name, v)
            return
        if ptype == "BOOLEAN":
            setattr(ac, name, bool(value))
            return
        if ptype == "STRING":
            setattr(ac, name, str(value))
            return
    try:
        setattr(ac, name, value)
    except Exception:
        pass


def _populate_cloud_props(ob, proto_ns, vdb_path, vdb_key, dims, vdb_size):
    """Populate obj.ac_cloud metadata cleanly so each sea cloud can be inspected/tweaked/re-baked."""
    if not hasattr(ob, "ac_cloud"):
        return
    ac = ob.ac_cloud
    from . import atmosphere
    fields = (
        "profile", "width", "height", "depth", "seed",
        "density", "turbulence", "erosion",
        "azimuth", "elevation", "light", "bias",
        "palette", "gain", "preview", "quality",
        "light_mode", "silver_lining", "multi_scatter",
        "translucency", "sky_fill", "bottom_shadow",
        "anisotropy", "hybrid_mix",
    ) + tuple(engine.NOISE_FIELDS) + atmosphere.FIELDS

    for name in fields:
        if hasattr(proto_ns, name):
            _safe_set_ac_prop(ac, name, getattr(proto_ns, name))

    _safe_set_ac_prop(ac, "is_cloud", True)
    _safe_set_ac_prop(ac, "edited", False)
    _safe_set_ac_prop(ac, "stage", "BAKED")
    _safe_set_ac_prop(ac, "key", vdb_key)
    _safe_set_ac_prop(ac, "preview_level", 0)
    _safe_set_ac_prop(ac, "label", " × ".join(str(i) for i in dims) + f"   {vdb_size / 1e6:.1f} MB")

    # Forward-compatible 1.3.0 optional fields.
    _safe_set_ac_prop(ac, "ready", True)
    _safe_set_ac_prop(ac, "kind", "BAKE")
    _safe_set_ac_prop(ac, "vdb_path", str(vdb_path))
    _safe_set_ac_prop(ac, "vdb_key", vdb_key)

    # Stamp paint & snapshot tokens so live preview doesn't unnecessarily rebake on click.
    try:
        from . import snapshot as _ac_snapshot
        _safe_set_ac_prop(ac, "snapshot", _ac_snapshot(ob))
    except Exception:
        pass

    try:
        from . import paint_signature as _paint_sig
        _safe_set_ac_prop(ac, "painted", _paint_sig(ac))
    except Exception:
        if hasattr(ac, "palette") and hasattr(ac, "gain"):
            _safe_set_ac_prop(ac, "painted", repr((ac.palette, ac.gain)))


def apply_weather_defaults(settings, weather_id):
    """Apply a weather preset's recommended height, thickness, and clustering defaults to settings."""
    if weather_id not in WEATHER_PRESETS:
        raise ValueError(f"未知云海天气预设: {weather_id}")
    preset = WEATHER_PRESETS[weather_id]
    if hasattr(settings, "sea_height"):
        settings.sea_height = float(preset["default_height"])
    if hasattr(settings, "sea_thickness"):
        settings.sea_thickness = float(preset["default_thickness"])
    if hasattr(settings, "sea_cluster"):
        settings.sea_cluster = float(preset["default_cluster"])
    return preset["name"]


def _sea_member(obj):
    return obj.get("ac_cloud_sea") or obj.get("ac_cloud_sea_root")


def _scene_cloud_references(scene):
    """Separate explicit plugin inputs from the scene's implicit view-layer users."""
    settings = scene.ac_cloud
    refs = {settings.sea_avoid_obj, settings.sea_path, settings.wind_object,
            settings.source, settings.bool_add_obj}
    refs.update(item.obj for item in settings.booleans)
    refs.update(item.target for item in settings.regions)
    refs.discard(None)
    return refs | {ob.parent for ob in refs if ob.parent}


def _plan_clear(scene, collection_name=None, layer=None):
    """Classify all targets before touching links, including on a multi-layer clear."""
    parents = {c: [] for c in scene.collection.children_recursive}
    targets = [c for c in parents if c.get("ac_cloud_sea") and not c.library
               and (collection_name is None or c.name == collection_name)
               and (layer is None or c.get("ac_layer", 1) == layer)]
    if not targets:
        return [], [], set()

    for parent in (scene.collection, *parents):
        for child in parent.children:
            parents[child].append(parent)

    # Any user beyond this scene's direct links (another parent, an instance,
    # a fake user, etc.) needs the original collection and all its descendants.
    shared = set()
    for col, links in parents.items():
        if col.library or col.override_library or col.users != len(links):
            shared.add(col)
            shared.update(col.children_recursive)

    protected = _scene_cloud_references(scene)
    detach, local = [], []
    for col in targets:
        if any(parent in shared for parent in parents[col]):
            raise ValueError(f"云海「{col.name}」的父集合被共享，请先将父集合独立化")
        if col in shared:
            if any(ob in protected for ob in col.objects):
                raise ValueError(f"当前场景仍引用共享云海「{col.name}」中的对象，请先解除引用")
            if col.children or any(not _sea_member(ob) for ob in col.objects):
                raise ValueError(f"共享云海「{col.name}」含有其他内容，请先将其移出云海集合")
            detach.extend((parent, col) for parent in parents[col])
        else:
            local.append(col)
    return detach, local, protected


def _apply_clear(scene, plan):
    detach, local, protected = plan
    members = {ob for col in local for ob in col.objects if _sea_member(ob) and ob not in protected}
    outside = {ob for ob in members if any(c not in local for c in ob.users_collection)}
    # Keep dependencies of surviving objects, e.g. the moving controller of
    # a cloud also linked to an artist's collection. The scene has view-layer
    # references to every visible object, so disregard that implicit user.
    remove = {ob for ob in members - outside if not (ob.library or ob.override_library or ob.use_fake_user)}
    if remove:
        users = bpy.data.user_map(subset=remove)
        allowed = set(local) | {scene}
        while True:
            keep = {ob for ob in remove if users[ob] - allowed - remove}
            if not keep:
                break
            remove -= keep

    volumes = {ob.data for ob in remove if ob.type == 'VOLUME' and ob.data}
    materials = {slot.material for ob in remove for slot in ob.material_slots if slot.material}
    materials.update(mat for vol in volumes for mat in vol.materials if mat)

    # Unlink only edges owned by this scene. Restore earlier links if Blender
    # refuses a later one before the irreversible local cleanup.
    links = [(parent.children, col) for parent, col in detach]
    links.extend((col.objects, ob) for ob in outside for col in ob.users_collection if col in local)
    unlinked = []
    try:
        for group, item in links:
            group.unlink(item)
            unlinked.append((group, item))
    except Exception:
        for group, item in reversed(unlinked):
            group.link(item)
        raise

    count = len(remove)
    for ob in remove:
        bpy.data.objects.remove(ob, do_unlink=True)
    for col in local:
        if col.objects or col.children:
            # Leave user-added contents and their links in place.
            for key in ('ac_cloud_sea', 'ac_layer', 'ac_settings', 'ac_settings_version'):
                if key in col:
                    del col[key]
        else:
            bpy.data.collections.remove(col)
    for vol in volumes:
        if vol.users == 0 and not vol.library:
            bpy.data.volumes.remove(vol)
    for mat in materials:
        if mat.users == 0 and not mat.library:
            bpy.data.materials.remove(mat)
    return count


def clear_cloud_sea(ctx, collection_name=None):
    """Clear generated layers in the current scene and return the removed object count."""
    if bpy is None:
        return 0
    scene = ctx.scene if ctx else bpy.context.scene
    return _apply_clear(scene, _plan_clear(scene, collection_name))


def _effective_mid(near, mid):
    # The next RNA float may be needed when near + 5 falls between two
    # representable values. Keep the same minimum gap after a round trip.
    limit = near + 5.0
    if mid >= limit:
        return mid
    value = np.float32(limit)
    if float(value) < limit:
        value = np.nextafter(value, np.float32(math.inf))
    return float(value)


def _legacy_ranges(settings, values):
    # Through 1.9, generation corrected the order only in its local variables.
    # Reject invalid individual inputs before either correction can hide one.
    for key in ('sea_scale_min', 'sea_scale_max', 'sea_lod_near', 'sea_lod_mid'):
        prop = settings.bl_rna.properties[key]
        value = values.get(key)
        if type(value) not in (int, float) or not prop.hard_min <= value <= prop.hard_max:
            raise ValueError(f'图层的「{prop.name}」类型或数值无效')
    values['sea_scale_min'], values['sea_scale_max'] = sorted((values['sea_scale_min'], values['sea_scale_max']))
    values['sea_lod_mid'] = _effective_mid(values['sea_lod_near'], values['sea_lod_mid'])


def read_layer(ctx, settings):
    from . import art_recipe
    layer = settings.sea_layer
    col = next((c for c in reversed(list(ctx.scene.collection.children_recursive))
                if c.get('ac_cloud_sea') and c.get('ac_layer') == layer), None)
    if not col:
        raise ValueError('未找到这一层的生成参数')
    raw = col.get('ac_settings')
    if not isinstance(raw, str) or len(raw.encode('utf8')) > art_recipe.MAX_BYTES:
        raise ValueError('图层参数缺失或过长')
    try:
        values = json.loads(raw, object_pairs_hook=art_recipe._unique)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError('无法解析图层参数') from None
    if not isinstance(values, dict) or values.get('sea_layer') != layer:
        raise ValueError('保存的图层编号与所选图层不符')
    if 'ac_settings_version' not in col:
        _legacy_ranges(settings, values)
    elif col['ac_settings_version'] != 2:
        raise ValueError('不支持此图层参数版本')

    # Older snapshots include the generation command's replace/append option.
    # Reading a layer must never change the user's next generation operation.
    values.pop('sea_replace', None)
    references = {}
    for key in ('sea_path', 'sea_avoid_obj'):
        if key not in values:
            continue
        name = values.pop(key)
        if name is None:
            references[key] = None
            continue
        matches = [ob for ob in ctx.scene.objects if ob.name == name]
        if len(matches) != 1:
            label = settings.bl_rna.properties[key].name
            raise ValueError(f'图层的「{label}」缺失或重名，请检查当前场景')
        references[key] = matches[0]
    return art_recipe.apply_layer(ctx.scene, values, references=references)

def redistribute(ctx,settings):
    from .distribution import sampler
    targets=[o for o in ctx.selected_objects if o.get('ac_cloud_sea') and o.type=='VOLUME' and not o.library]
    if not targets:raise ValueError('请先选择要重新分布的云海单体')
    cam=ctx.scene.camera
    pos=np.array(cam.matrix_world.translation) if cam else None
    terrain=_world_aabb(settings.sea_avoid_obj) if settings.sea_avoid_obj else None
    offset=max(o.get('ac_local_revision',0) for o in targets)+1
    layout,_=_plan_placements(count=len(targets),area=settings.sea_area,height=settings.sea_height,
        thickness=settings.sea_thickness,cluster=settings.sea_cluster,wind=settings.sea_wind,
        seed=settings.sea_seed+offset,scale_min=settings.sea_scale_min,scale_max=settings.sea_scale_max,
        base_width=settings.sea_area*.19,avoid_aabb=terrain,avoid_margin=settings.sea_avoid_margin,
        cam_pos=pos,cam_fwd_xy=None,camera_avoid=settings.sea_camera_avoid,
        lod_near=settings.sea_lod_near,lod_mid=settings.sea_lod_mid,sampler=sampler(ctx,settings))
    for ob,item in zip(sorted(targets,key=lambda x:x.name),layout):
        ob.location=item['pos']
        ob['ac_local_revision']=offset
    return f'已重新分布 {len(targets)} 朵，保留原云形与共享缓存'

def generate_cloud_sea(ctx, settings, folder_path, base_settings=None):
    """Generate an instanced 3-tier LOD Cloud Sea tailored for 8 GB VRAM GPUs.

    Parameters are read via `getattr` from `settings` (with `base_settings` fallback):
    sea_weather, sea_area, sea_height, sea_thickness, sea_count, sea_cluster, sea_wind,
    sea_seed, sea_scale_min, sea_scale_max, sea_avoid_obj, sea_avoid_margin,
    sea_camera_avoid, sea_lod_near, sea_lod_mid, sea_quality_near, sea_quality_mid,
    sea_quality_far, sea_replace.

    Returns:
        dict(collection, weather, total, near, mid, far, unique_bakes, elapsed)
    """
    if bpy is None:
        raise RuntimeError("generate_cloud_sea 需要 Blender 运行环境")

    t0 = time.perf_counter()

    # 1. Read & validate parameters.
    weather_id = str(_get_param(settings, "sea_weather", "sunset_gold", base_settings) or "sunset_gold")
    if weather_id not in WEATHER_PRESETS:
        raise ValueError(f"未知云海天气预设: {weather_id}")
    preset = WEATHER_PRESETS[weather_id]

    area = max(20.0, float(_get_param(settings, "sea_area", 180.0, base_settings)))
    height = float(_get_param(settings, "sea_height", 0.0, base_settings))
    thickness = max(0.0, float(_get_param(settings, "sea_thickness", 18.0, base_settings)))
    count = max(4, min(80, int(_get_param(settings, "sea_count", 24, base_settings))))
    cluster = float(np.clip(float(_get_param(settings, "sea_cluster", 0.55, base_settings)), 0.0, 1.0))
    wind = float(_get_param(settings, "sea_wind", 0.0, base_settings))
    seed = int(_get_param(settings, "sea_seed", 0, base_settings))

    scale_min = max(0.15, min(10.0, float(_get_param(settings, "sea_scale_min", 0.65, base_settings))))
    scale_max = max(0.15, min(10.0, float(_get_param(settings, "sea_scale_max", 1.55, base_settings))))
    if scale_max < scale_min:
        scale_min, scale_max = scale_max, scale_min

    avoid_obj = getattr(settings, "sea_avoid_obj", None) if settings is not None else None
    if avoid_obj is None and base_settings is not None:
        avoid_obj = getattr(base_settings, "sea_avoid_obj", None)
    avoid_margin = max(0.0, float(_get_param(settings, "sea_avoid_margin", 12.0, base_settings)))
    camera_avoid = max(0.0, float(_get_param(settings, "sea_camera_avoid", 18.0, base_settings)))

    lod_near = max(5.0, float(_get_param(settings, "sea_lod_near", 75.0, base_settings)))
    lod_mid = _effective_mid(lod_near, float(_get_param(settings, "sea_lod_mid", 150.0, base_settings)))

    qualities = {
        "near": _norm_quality(_get_param(settings, "sea_quality_near", "192", base_settings), 192, lo=64, hi=512),
        "mid": _norm_quality(_get_param(settings, "sea_quality_mid", "128", base_settings), 128, lo=64, hi=384),
        "far": _norm_quality(_get_param(settings, "sea_quality_far", "96", base_settings), 96, lo=48, hi=256),
    }
    sea_replace = bool(_get_param(settings, "sea_replace", True, base_settings))

    dest_folder = _resolve_folder(folder_path)

    # 2. Compute proportional base cloud width & prototype bake width.
    density_factor = float(np.clip((24.0 / max(count, 4)) ** 0.3, 0.78, 1.28))
    base_width = float(np.clip(area * 0.19 * density_factor, 10.0, 140.0))
    proto_width = max(12.0, round(base_width / 4.0) * 4.0)
    width_ratio = base_width / proto_width

    # 3. Inspect scene camera & optional terrain/island AABB.
    scene = ctx.scene if ctx is not None else bpy.context.scene
    cam = scene.camera if scene is not None else None
    cam_pos = None
    cam_fwd_xy = None
    if cam is not None:
        cam_pos = np.array(cam.matrix_world.translation, dtype=np.float64)
        fwd_vec = cam.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0))
        fwd_xy = np.array([fwd_vec.x, fwd_vec.y], dtype=np.float64)
        fwd_norm = float(np.linalg.norm(fwd_xy))
        if fwd_norm > 1e-4:
            cam_fwd_xy = fwd_xy / fwd_norm

    avoid_aabb = _world_aabb(avoid_obj) if avoid_obj is not None else None

    from . import distribution
    layer=int(getattr(settings,'sea_layer',1))
    previous = _plan_clear(scene, layer=layer) if sea_replace else None
    if not getattr(settings,'sea_lock',True):
        seed=int(np.random.default_rng().integers(0,99999))
        settings.sea_seed=seed
    # 4. Plan deterministic layout & LOD slots BEFORE mutating the scene.
    placements, tier_counts = _plan_placements(
        count=count,
        area=area,
        height=height,
        thickness=thickness,
        cluster=cluster,
        wind=wind,
        seed=seed,
        scale_min=scale_min,
        scale_max=scale_max,
        base_width=base_width,
        avoid_aabb=avoid_aabb,
        avoid_margin=avoid_margin,
        cam_pos=cam_pos,
        cam_fwd_xy=cam_fwd_xy,
        camera_avoid=camera_avoid,
        lod_near=lod_near,
        lod_mid=lod_mid,
        sampler=distribution.sampler(ctx,settings),
    )

    from . import material

    resolved_palette = _resolve_palette(preset["palette"], material)
    profiles = _valid_profiles(preset)
    # Compensate baked local sun azimuth by -wind so world-rotated clouds face the true sun.
    local_azimuth = _wrap_angle(float(preset["azimuth"]) - wind)

    # Identify unique (tier, slot) prototypes actually needed (strictly <= 8 total).
    needed_keys = []
    seen_proto_keys = set()
    for item in placements:
        pk = (item["tier"], item["slot"])
        if pk not in seen_proto_keys:
            seen_proto_keys.add(pk)
            needed_keys.append(pk)

    from . import atmosphere
    proto_specs = {}
    for tier, slot in needed_keys:
        prof_idx = (_TIER_PROFILE_OFFSET[tier] + slot) % len(profiles)
        choice=getattr(settings,"sea_shape_"+tier,"AUTO")
        prof_name = profiles[prof_idx] if choice=="AUTO" else choice
        proto_seed = (abs(seed) * 13 + _TIER_SEED_OFFSET[tier] + slot * _TIER_SEED_STRIDE[tier]) % 99999
        ns = _build_prototype_ns(
            preset=preset,
            profile_name=prof_name,
            proto_width=proto_width,
            proto_seed=proto_seed,
            quality_str=qualities[tier],
            local_azimuth=local_azimuth,
            resolved_palette=resolved_palette,
        )
        if getattr(settings,"look_on",False):
            atmosphere.copy_fields(settings,ns)
        recipe = engine.plan(ns, None, False)
        proto_specs[(tier, slot)] = (ns, recipe)

    # 5. Stop live preview subprocess before CUDA baking to avoid dual CUDA contexts.
    try:
        from . import live
        if getattr(live, "preview", None) is not None:
            live.preview.release(scene)
    except Exception:
        pass

    # 7. Bake <= 8 unique prototypes (reusing one Driver only on cache misses, releasing after).
    driver = None
    use_factory = _accepts_kwarg(engine.bake, "device_factory")
    device_index = ctx.scene.ac_device_index
    if device_index and not use_factory:
        raise RuntimeError('当前云海引擎不支持指定 CUDA 设备，请重新加载插件')

    def _get_driver():
        nonlocal driver
        if driver is None:
            from .device import Driver
            driver = Driver(device_index=device_index)
        return driver

    proto_map = {}
    created_volumes = []
    shared_mat = None
    col = None
    created_objects = []

    try:
        for pk, (ns, recipe) in proto_specs.items():
            if use_factory:
                vdb_path, _hit = engine.bake(recipe, dest_folder, False, device_factory=_get_driver)
            else:
                vdb_path, _hit = engine.bake(recipe, dest_folder, False)
            vdb_path = Path(vdb_path)
            proto_map[pk] = {
                "ns": ns,
                "path": vdb_path,
                "dims": tuple(recipe[0]["dims"]),
                "key": str(recipe[2]),
                "size": vdb_path.stat().st_size,
                "volume": None,
            }
    except BaseException as error:
        if driver is not None:
            from .device import cleanup_step
            cleanup_step(error, driver.close)
        raise
    else:
        # A teardown failure must abort before creating or replacing any layer.
        # Completed VDBs remain available for the next attempt.
        if driver is not None:
            driver.close()

    # 8. Build shared material, instanced Volume datablocks, collection, controller, and objects.
    try:
        first_ns = proto_map[needed_keys[0]]["ns"]
        shared_mat = material.make(first_ns)
        shared_mat.name = f"云海材质 · {preset['name']}"

        for (tier, slot), info in proto_map.items():
            vol_name = f"云海VDB · {preset['name']} · {_TIER_LABELS[tier]}{slot + 1}"
            vol = bpy.data.volumes.new(vol_name)
            created_volumes.append(vol)
            vol.filepath = _volume_filepath(info["path"])
            vol.render.precision = "HALF"
            vol.render.space = "OBJECT"
            vol.display.density = 0.5
            vol.display.wireframe_type = "BOXES"
            vol.grids.load()
            if {g.name for g in vol.grids} != {"density", "sunlight"}:
                msg = vol.grids.error_message
                raise RuntimeError(f"云海 VDB 读取失败: {msg}")
            vol.materials.append(shared_mat)
            info["volume"] = vol

        col = bpy.data.collections.new(f"云海 · {preset['name']}")
        col["ac_cloud_sea"] = weather_id
        col["ac_layer"]=layer
        if hasattr(settings,"bl_rna"):
            params={}
            for prop in settings.bl_rna.properties:
                if prop.identifier.startswith('sea_'):
                    value=getattr(settings,prop.identifier)
                    params[prop.identifier]=getattr(value,"name",None) if prop.type=='POINTER' else value
            params.update(sea_scale_min=scale_min, sea_scale_max=scale_max,
                          sea_lod_near=lod_near, sea_lod_mid=lod_mid)
            col["ac_settings_version"] = 2
            col["ac_settings"]=json.dumps(params)
        col.name=f"云海 L{layer:02d} · {preset['name']}"
        scene.collection.children.link(col)

        root_empty = bpy.data.objects.new(f"云海控制 · {preset['name']}", None)
        created_objects.append(root_empty)
        root_empty.empty_display_type = "PLAIN_AXES"
        root_empty.empty_display_size = max(5.0, area * 0.06)
        root_empty.location = (0.0, 0.0, 0.0)
        root_empty["ac_cloud_sea_root"] = weather_id
        col.objects.link(root_empty)
        distribution.drive(root_empty,settings,scene)

        for idx, item in enumerate(placements, start=1):
            pk = (item["tier"], item["slot"])
            info = proto_map[pk]
            vol = info["volume"]
            tier_cn = _TIER_LABELS[item["tier"]]
            ob = bpy.data.objects.new(f"云海 · {tier_cn}_{idx:02d}", vol)
            created_objects.append(ob)
            col.objects.link(ob)

            ob.parent = root_empty
            ob.location = item["pos"]
            ob.rotation_euler = (0.0, 0.0, item["yaw"])
            sx, sy, sz = item["scale"]
            ob.scale = (sx * width_ratio, sy * width_ratio, sz * width_ratio)

            if hasattr(ob, "visible_shadow"):
                ob.visible_shadow = (getattr(info["ns"], "light_mode", "BAKED") != "BAKED")
            if hasattr(ob, "visible_glossy"):
                ob.visible_glossy = False
            if hasattr(ob, "visible_diffuse"):
                ob.visible_diffuse = False

            ob["ac_cloud_sea"] = weather_id
            ob["ac_cloud_sea_tier"] = item["tier"]
            ob["ac_lod_quality"] = str(info["ns"].quality)
            ob["ac_cloud_sea_vdb_path"] = str(info["path"])
            ob["ac_cloud_sea_vdb_key"] = info["key"]

            _populate_cloud_props(
                ob=ob,
                proto_ns=info["ns"],
                vdb_path=info["path"],
                vdb_key=info["key"],
                dims=info["dims"],
                vdb_size=info["size"],
            )
        if ctx is not None and getattr(ctx, "view_layer", None) is not None:
            ctx.view_layer.update()
        if previous:
            _apply_clear(scene, previous)

    except Exception:
        # Roll back partially created scene datablocks cleanly on any error.
        for ob in created_objects:
            try:
                bpy.data.objects.remove(ob, do_unlink=True)
            except ReferenceError:
                pass
        if col is not None:
            try:
                if col.name in scene.collection.children:
                    scene.collection.children.unlink(col)
                bpy.data.collections.remove(col)
            except (ReferenceError, RuntimeError):
                pass
        for vol in created_volumes:
            try:
                if vol.users == 0 and not vol.library:
                    bpy.data.volumes.remove(vol)
            except ReferenceError:
                pass
        if shared_mat is not None:
            try:
                if shared_mat.users == 0 and not shared_mat.library:
                    bpy.data.materials.remove(shared_mat)
            except ReferenceError:
                pass
        raise

    elapsed = time.perf_counter() - t0
    return dict(
        collection=col.name,
        weather=preset["name"],
        total=len(placements),
        near=int(tier_counts["near"]),
        mid=int(tier_counts["mid"]),
        far=int(tier_counts["far"]),
        unique_bakes=len(proto_map),
        elapsed=round(elapsed, 3),
    )
