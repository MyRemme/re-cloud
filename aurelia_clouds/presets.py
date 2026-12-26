"""Built-in and user-saved noise recipes plus lighting presets for re_cloud."""
import json
import math
import os
import time
import uuid
from pathlib import Path

LAYERS = ('warp', 'macro', 'billow', 'cell', 'edge', 'micro')
NOISE_FIELDS = tuple(f'{k}_{f}' for k in LAYERS for f in ('on', 'gain', 'scale', 'seed')) + ('octaves', 'roughness')
NOISE_CAPTURE_FIELDS = NOISE_FIELDS + ('erosion', 'turbulence')

_BOOL_FIELDS = {f'{k}_on' for k in LAYERS}
_INT_FIELDS = {f'{k}_seed' for k in LAYERS} | {'octaves'}
_FLOAT_FIELDS = (
    {f'{k}_gain' for k in LAYERS}
    | {f'{k}_scale' for k in LAYERS}
    | {'roughness', 'erosion', 'turbulence'}
)


def _noise_fields(
    *,
    warp=(True, 1.0, 1.0, 0),
    macro=(True, 1.0, 1.0, 0),
    billow=(True, 1.0, 1.0, 0),
    cell=(True, 1.0, 1.0, 0),
    edge=(True, 1.0, 1.0, 0),
    micro=(True, 1.0, 1.0, 0),
    octaves=4,
    roughness=1.0,
    erosion=1.0,
    turbulence=1.0,
):
    specs = {
        'warp': warp,
        'macro': macro,
        'billow': billow,
        'cell': cell,
        'edge': edge,
        'micro': micro,
    }
    out = {}
    for layer in LAYERS:
        on, gain, scale, seed = specs[layer]
        out[f'{layer}_on'] = bool(on)
        out[f'{layer}_gain'] = float(gain)
        out[f'{layer}_scale'] = float(scale)
        out[f'{layer}_seed'] = int(seed)
    out['octaves'] = int(octaves)
    out['roughness'] = float(roughness)
    out['erosion'] = float(erosion)
    out['turbulence'] = float(turbulence)
    return out


NOISE_PRESETS = {
    'default': {
        'name': '默认积云',
        'desc': '标准六层积云平衡配方，蓬松自然',
        'fields': _noise_fields(),
    },
    'cumulonimbus': {
        'name': '厚重积雨云',
        'desc': '强对流大团块与深邃褶皱，适合厚重雷雨云塔',
        'fields': _noise_fields(
            warp=(True, 1.25, 1.35, 0),
            macro=(True, 1.55, 1.40, 0),
            billow=(True, 1.65, 1.25, 0),
            cell=(True, 1.35, 0.95, 0),
            edge=(True, 0.85, 1.10, 0),
            micro=(True, 0.90, 0.85, 0),
            octaves=5,
            roughness=1.08,
            erosion=1.15,
            turbulence=1.20,
        ),
    },
    'stylized': {
        'name': '蓬松动画云',
        'desc': '动画风格圆润大团块，边缘柔和少细碎噪点',
        'fields': _noise_fields(
            warp=(True, 0.65, 1.60, 0),
            macro=(True, 1.15, 1.50, 0),
            billow=(True, 1.45, 1.45, 0),
            cell=(True, 0.75, 1.30, 0),
            edge=(True, 0.35, 1.60, 0),
            micro=(False, 0.20, 1.40, 0),
            octaves=3,
            roughness=0.78,
            erosion=0.72,
            turbulence=0.88,
        ),
    },
    'cirrus': {
        'name': '风吹丝缕卷云',
        'desc': '高空强风拉扯的轻薄丝缕与絮状卷云',
        'fields': _noise_fields(
            warp=(True, 2.10, 2.20, 0),
            macro=(True, 1.20, 2.00, 0),
            billow=(True, 0.45, 1.80, 0),
            cell=(True, 0.55, 1.40, 0),
            edge=(True, 1.75, 1.35, 0),
            micro=(True, 1.45, 1.15, 0),
            octaves=5,
            roughness=1.18,
            erosion=1.65,
            turbulence=1.45,
        ),
    },
    'broken': {
        'name': '破碎残云',
        'desc': '强侵蚀与胞状镂空，呈现风散的零碎残云',
        'fields': _noise_fields(
            warp=(True, 1.50, 1.10, 0),
            macro=(True, 1.35, 0.85, 0),
            billow=(True, 0.95, 0.75, 0),
            cell=(True, 1.80, 0.80, 0),
            edge=(True, 1.95, 0.85, 0),
            micro=(True, 1.60, 0.75, 0),
            octaves=6,
            roughness=1.22,
            erosion=1.85,
            turbulence=1.35,
        ),
    },
    'sculpted': {
        'name': '雕塑清晰轮廓',
        'desc': '低扰动高保真，适合文字、建筑与模型转云保持清晰外形',
        'fields': _noise_fields(
            warp=(True, 0.30, 1.40, 0),
            macro=(True, 0.40, 1.20, 0),
            billow=(True, 0.65, 0.90, 0),
            cell=(True, 0.55, 0.80, 0),
            edge=(True, 0.45, 1.10, 0),
            micro=(True, 0.60, 0.90, 0),
            octaves=3,
            roughness=0.85,
            erosion=0.55,
            turbulence=0.60,
        ),
    },
}

NOISE_PRESET_ITEMS = tuple((k, v['name'], v['desc']) for k, v in NOISE_PRESETS.items())

LIGHT_PRESETS = {
    'noon': {
        'name': '正午晴空',
        'desc': '高仰角明朗日光，洁白通透、天光充沛',
        'fields': {
            'azimuth': round(math.radians(45.0), 4),
            'elevation': round(math.radians(64.0), 4),
            'bias': 0.04,
            'light': 1.12,
            'silver_lining': 1.05,
            'multi_scatter': 1.15,
            'translucency': 1.10,
            'sky_fill': 1.35,
            'bottom_shadow': 0.85,
            'palette': 'day',
            'gain': 1.05,
            'light_mode': 'HYBRID',
            'anisotropy': 0.42,
            'hybrid_mix': 0.60,
        },
    },
    'sunrise': {
        'name': '日出金辉',
        'desc': '低角度金色晨光，强银边与温暖透光',
        'fields': {
            'azimuth': round(math.radians(68.0), 4),
            'elevation': round(math.radians(16.0), 4),
            'bias': 0.02,
            'light': 1.22,
            'silver_lining': 1.55,
            'multi_scatter': 1.25,
            'translucency': 1.30,
            'sky_fill': 0.95,
            'bottom_shadow': 1.05,
            'palette': 'dawn',
            'gain': 1.12,
            'light_mode': 'BAKED',
            'anisotropy': 0.62,
            'hybrid_mix': 0.65,
        },
    },
    'sunset': {
        'name': '黄昏霞云',
        'desc': '斜阳鎏金晚霞，层次丰厚、明暗对比浓郁',
        'fields': {
            'azimuth': round(math.radians(-62.0), 4),
            'elevation': round(math.radians(12.0), 4),
            'bias': -0.02,
            'light': 1.28,
            'silver_lining': 1.65,
            'multi_scatter': 1.35,
            'translucency': 1.25,
            'sky_fill': 0.82,
            'bottom_shadow': 1.25,
            'palette': 'gold',
            'gain': 1.15,
            'light_mode': 'BAKED',
            'anisotropy': 0.68,
            'hybrid_mix': 0.65,
        },
    },
    'storm': {
        'name': '阴雨风暴',
        'desc': '厚重深沉雷暴云底，冷灰蓝调配凌厉银脊',
        'fields': {
            'azimuth': round(math.radians(32.0), 4),
            'elevation': round(math.radians(28.0), 4),
            'bias': -0.14,
            'light': 0.88,
            'silver_lining': 1.20,
            'multi_scatter': 0.72,
            'translucency': 0.55,
            'sky_fill': 0.68,
            'bottom_shadow': 1.75,
            'palette': 'storm',
            'gain': 0.95,
            'light_mode': 'HYBRID',
            'anisotropy': 0.50,
            'hybrid_mix': 0.55,
        },
    },
    'dream_pink': {
        'name': '梦幻粉霞',
        'desc': '柔和粉紫桃色云海，轻盈通透的梦幻霞光',
        'fields': {
            'azimuth': round(math.radians(52.0), 4),
            'elevation': round(math.radians(22.0), 4),
            'bias': 0.06,
            'light': 1.10,
            'silver_lining': 1.35,
            'multi_scatter': 1.30,
            'translucency': 1.45,
            'sky_fill': 1.25,
            'bottom_shadow': 0.70,
            'palette': 'dream',
            'gain': 1.08,
            'light_mode': 'BAKED',
            'anisotropy': 0.55,
            'hybrid_mix': 0.65,
        },
    },
}

LIGHT_PRESET_ITEMS = tuple((k, v['name'], v['desc']) for k, v in LIGHT_PRESETS.items())


def default_store_path():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'AureliaClouds' / 'noise_presets.json'


def _normalize_name(name):
    raw = str(name or '').strip()
    if raw.startswith('user::'):
        raw = raw[6:].strip()
    return ' '.join(raw.split())


def _coerce_noise_value(key, value):
    if key in _BOOL_FIELDS:
        return bool(value)
    if key in _INT_FIELDS:
        return int(round(float(value)))
    if key in _FLOAT_FIELDS:
        return float(value)
    return value


def _write_json_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f'.{path.name}.{uuid.uuid4().hex}.tmp'
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(text, encoding='utf-8')
        for delay in (0.0, 0.02, 0.06):
            if delay:
                time.sleep(delay)
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                continue
        else:
            os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def load_user_presets(store_path=None):
    path = Path(store_path) if store_path is not None else default_store_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for k, v in raw.items():
        name = _normalize_name(k)
        if not name or name == 'NONE' or not isinstance(v, dict):
            continue
        cleaned = {}
        for fk in NOISE_CAPTURE_FIELDS:
            if fk in v:
                try:
                    cleaned[fk] = _coerce_noise_value(fk, v[fk])
                except (TypeError, ValueError):
                    continue
        if cleaned:
            result[name] = cleaned
    return result


def save_user_preset(name, p, store_path=None):
    norm = _normalize_name(name)
    if not norm or norm == 'NONE':
        raise ValueError('请输入有效的配方名称')
    defaults = NOISE_PRESETS['default']['fields']
    fields = {}
    for k in NOISE_CAPTURE_FIELDS:
        val = getattr(p, k, defaults[k])
        fields[k] = _coerce_noise_value(k, val)
    path = Path(store_path) if store_path is not None else default_store_path()
    data = load_user_presets(path)
    data[norm] = fields
    _write_json_atomic(path, data)
    return norm


def delete_user_preset(name, store_path=None):
    norm = _normalize_name(name)
    if not norm or norm == 'NONE':
        return False
    path = Path(store_path) if store_path is not None else default_store_path()
    data = load_user_presets(path)
    if norm not in data:
        return False
    del data[norm]
    _write_json_atomic(path, data)
    return True


def user_preset_items(store_path=None):
    data = load_user_presets(store_path)
    if not data:
        return [('NONE', '暂无自定义配方', '')]
    return [('user::' + name, name, f'自定义噪声配方 · {name}') for name in data]


def apply_noise_preset(p, preset_id, store_path=None):
    pid = str(preset_id or '').strip()
    if not pid or pid == 'NONE':
        raise ValueError('请先选择一个噪声配方')
    if pid.startswith('user::'):
        uname = _normalize_name(pid[6:])
        user_data = load_user_presets(store_path)
        if uname not in user_data:
            raise ValueError(f'找不到自定义噪声配方：{uname}')
        fields = user_data[uname]
        display_name = uname
    elif pid in NOISE_PRESETS:
        preset = NOISE_PRESETS[pid]
        fields = preset['fields']
        display_name = preset['name']
    else:
        uname = _normalize_name(pid)
        user_data = load_user_presets(store_path)
        if uname in user_data:
            fields = user_data[uname]
            display_name = uname
        else:
            raise ValueError(f'未知噪声配方：{pid}')
    for k, v in fields.items():
        if hasattr(p, k):
            setattr(p, k, _coerce_noise_value(k, v))
    return display_name


def apply_light_preset(p, preset_id):
    pid = str(preset_id or '').strip()
    if pid not in LIGHT_PRESETS:
        raise ValueError(f'未知光照预设：{pid}')
    preset = LIGHT_PRESETS[pid]
    for k, v in preset['fields'].items():
        if hasattr(p, k):
            setattr(p, k, v)
    return preset['name']
