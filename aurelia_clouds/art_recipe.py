"""Portable look and cloud-sea controls. Import never generates or replaces a cloud."""
from contextlib import ExitStack
import json
import math
from pathlib import Path
import struct
from types import SimpleNamespace

import bpy
from bpy.props import EnumProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import atmosphere


KINDS = (('LOOK', '光色配方', '天光云影面板的光色和雾色'),
         ('LAYER', '云海图层', '只载入生成参数，保留本工程的对象引用和替换选项'))
LAYER = ('sea_weather', 'sea_layer', 'sea_area', 'sea_height', 'sea_thickness', 'sea_count',
         'sea_cluster', 'sea_wind', 'sea_seed', 'sea_scale_min', 'sea_scale_max',
         'sea_avoid_margin', 'sea_camera_avoid', 'sea_distribution', 'sea_spread',
         'sea_frustum', 'sea_lock', 'sea_motion', 'sea_speed', 'sea_lod_near', 'sea_lod_mid',
         'sea_shape_near', 'sea_shape_mid', 'sea_shape_far')
WIND = ('sea_wind', 'sea_motion', 'sea_speed')
# Keep the v1 field list and its order for existing readers and exports.
FIELDS = {'LOOK': tuple(k for k in atmosphere.FIELDS if k != 'look_detail'), 'LAYER': LAYER}
FORMAT = 're-cloud.art'
VERSION = 1
DETAIL_VERSION = 2
MAX_BYTES = 65536


def _path(filepath):
    if filepath.startswith('//') and not bpy.data.filepath:
        raise ValueError('使用相对路径前请先保存工程')
    path = Path(bpy.path.abspath(filepath))
    if not path.is_absolute() or path.suffix.lower() != '.json':
        raise ValueError('请选择 JSON 配方文件')
    return path


def _unique(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError('配方含重复字段 '+key)
        fields[key] = value
    return fields


def _settings(p, kind, *, complete=False):
    values = {key: list(p.haze_color) if key == 'haze_color' else getattr(p, key) for key in FIELDS[kind]}
    if kind == 'LOOK' and (complete or p.look_detail):
        values['look_detail'] = p.look_detail
    return values


def _check_fields(values, fields):
    if type(values) is not dict or values.keys() != set(fields):
        raise ValueError('配方字段缺失或含未知字段')


def _validate(p, kind, values):
    """Reject incomplete, unknown and out-of-range data before any RNA assignment."""
    _check_fields(values, atmosphere.FIELDS if kind == 'LOOK' else FIELDS[kind])
    for key, value in values.items():
        prop = p.bl_rna.properties[key]
        if prop.type == 'BOOLEAN':
            valid = type(value) is bool
        elif prop.type == 'ENUM':
            valid = type(value) is str and value in prop.enum_items.keys()
        elif prop.type == 'INT':
            valid = type(value) is int and prop.hard_min <= value <= prop.hard_max
        elif prop.type == 'FLOAT':
            numbers = value if prop.is_array else [value]
            valid = (type(numbers) is list and len(numbers) == (prop.array_length or 1)
                     and all(type(x) in (float, int) and abs(x) <= 3.4028234663852886e38 and math.isfinite(x)
                             for x in numbers))
            if valid and key == 'look_detail':
                # Check before rounding. Even a small overrun can round back to 0 or 1.
                valid = 0 <= value <= 1
            if valid:
                # Match RNA's single precision for shader staging and limit checks.
                cast = [struct.unpack('f', struct.pack('f', x))[0] for x in numbers]
                valid = all(prop.hard_min <= x <= prop.hard_max for x in cast)
                values[key] = cast if prop.is_array else cast[0]
        else:
            valid = False
        if not valid:
            raise ValueError(f'配方中的「{prop.name}」类型或数值无效')
    if kind == 'LAYER':
        if values['sea_scale_min'] > values['sea_scale_max']:
            raise ValueError('最小缩放不能超过最大缩放')
        if values['sea_lod_mid'] < values['sea_lod_near']+5:
            raise ValueError('中景距离至少比近景距离大 5')
    elif values['haze_start']+values['haze_span'] > p.bl_rna.properties['haze_start'].hard_max:
        raise ValueError('雾色距离过大')


def export_file(context, path, kind):
    from . import cloud
    ob = cloud(context) if kind == 'LOOK' else None
    p = (ob or context.scene).ac_cloud
    values = _settings(p, kind, complete=True)
    _validate(p, kind, values)
    version = VERSION
    if kind == 'LOOK':
        if values['look_detail']:
            version = DETAIL_VERSION
        else:
            del values['look_detail']
    data = dict(format=FORMAT, version=version, kind=kind, values=values)
    encoded = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode('utf8')
    # Exclusive creation covers both the file browser and direct operator calls.
    try:
        stream = path.open('xb')
    except FileExistsError:
        raise ValueError('配方文件已存在，请另选文件名') from None
    try:
        with stream:
            stream.write(encoded)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _read(path, kind):
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise ValueError('配方超过 64 KiB')
    try:
        data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('无法解析 JSON 配方') from None
    versions = (VERSION, DETAIL_VERSION) if kind == 'LOOK' else (VERSION,)
    if (type(data) is not dict or data.keys() != {'format', 'version', 'kind', 'values'}
            or data['format'] != FORMAT or type(data['version']) is not int or data['version'] not in versions):
        raise ValueError('配方格式或版本不受支持')
    if data['kind'] != kind:
        raise ValueError('配方类型与所选导入范围不符')
    values = data['values']
    _check_fields(values, atmosphere.FIELDS if data['version'] == DETAIL_VERSION else FIELDS[kind])
    if kind == 'LOOK' and data['version'] == VERSION:
        # Old recipes must reset an existing detail effect on every target,
        # including the scene defaults. Stage and commit the same full settings.
        values['look_detail'] = 0.0
    return values


def _write(tx, p, values):
    for key, value in values.items():
        old = list(p.haze_color) if key == 'haze_color' else getattr(p, key)
        if old == value:
            continue
        if p.is_property_set(key):
            tx.callback(setattr, p, key, old)
        else:
            tx.callback(p.property_unset, key)
        setattr(p, key, value)


def _targets(context, active):
    targets, skipped = [], 0
    objects = [active]
    if context.scene.ac_look_selection:
        objects.extend(o for o in context.selected_objects
                       if o != active and o.type == 'VOLUME' and o.ac_cloud.is_cloud)
    for ob in objects:
        if ob.library or ob.data.library or ob.ac_cloud.lock_light or ob.ac_cloud.light_mode == 'PHYSICAL':
            if ob == active:
                raise ValueError('当前云已锁定光照、来自外部库或使用纯物理模式')
            skipped += 1
        else:
            targets.append(ob)
    return targets, skipped


def _apply_look(tx, context, active, values, replaced):
    from . import base_paint_signature, paint_signature
    targets, skipped = _targets(context, active)
    # Prepare shaders on detached copies before changing any object. One copy
    # suffices for users with the same original material, mode and gain.
    prepared, bindings = {}, []
    for ob in targets:
        p = ob.ac_cloud
        proxy = SimpleNamespace(**values, light_mode=p.light_mode, gain=p.gain)
        enabled = bool(atmosphere.signature(proxy))
        nodes = atmosphere._validate(ob, enabled, allow_recovery=False)
        mat = ob.active_material
        if bool(nodes) != bool(mat.get(atmosphere.MARKER)):
            raise ValueError(f'{ob.name} 的天光云影标记与材质节点不一致，请先检查材质')
        if enabled == bool(nodes) and (
                not enabled or (_settings(p, 'LOOK', complete=True) == values and p.painted == paint_signature(p))):
            continue
        key = (mat, p.light_mode, p.gain)
        if key not in prepared:
            local = mat.copy()
            tx.callback(bpy.data.materials.remove, local)
            atmosphere.paint(local, proxy)
            local['ac_recipe_copy'] = True
            prepared[key] = local
        bindings.append((ob, prepared[key]))
    for ob, local in bindings:
        slot = ob.material_slots[ob.active_material_index]
        if slot.link == 'DATA' and ob.data.users > 1:
            # Leave the shared volume and all other instances untouched.
            tx.callback(setattr, slot, 'link', 'DATA')
            slot.link = 'OBJECT'
        tx.callback(setattr, ob, 'active_material', ob.active_material)
        if ob.active_material and ob.active_material.get('ac_recipe_copy'):
            replaced.add(ob.active_material)
        ob.active_material = local
    for ob in targets:
        p = ob.ac_cloud
        _write(tx, p, values)
        # A pending base palette edit must still be visible as pending.
        if not p.painted or p.painted.partition('|')[0] == base_paint_signature(p):
            _write(tx, p, {'painted': paint_signature(p)})
    return f'已导入光色 · {len(targets)} 朵云' + (f'，跳过 {skipped} 朵' if skipped else '')


def apply_layer(scene, values, *, references=None):
    """Shared validation and atomic writes for JSON imports and native layer recall."""
    if scene.library:
        raise ValueError('请先本地化场景')
    p = scene.ac_cloud
    _validate(p, 'LAYER', values)
    # Only native layer recall may restore references from the current scene.
    settings = dict(values)
    if references:
        if references.keys() - {'sea_path', 'sea_avoid_obj'}:
            raise ValueError('未知的图层对象引用')
        settings.update(references)
    changed = {key for key, value in settings.items() if getattr(p, key) != value}
    if (p.lock_shape and changed.difference(WIND)) or (p.lock_wind and changed.intersection(WIND)):
        raise ValueError('场景的造型或动态已锁定，未更改图层参数')
    with ExitStack() as tx:
        _write(tx, p, settings)
        tx.pop_all()
    mode = '替换' if p.sea_replace else '追加'
    return f'已载入第 {p.sea_layer} 层参数，请检查引导与避让对象。再次生成将{mode}同层云海'


def import_file(context, path, kind):
    from . import cloud, sequence
    if sequence.job.active:
        raise ValueError('请先结束序列任务')
    sc = context.scene
    p = sc.ac_cloud
    values = _read(path, kind)
    if kind == 'LAYER':
        return apply_layer(sc, values)
    _validate(p, kind, values)
    active = cloud(context)
    replaced = set()
    with ExitStack() as tx:
        if active:
            message = _apply_look(tx, context, active, values, replaced)
        else:
            if sc.library:
                raise ValueError('请先本地化场景')
            if p.lock_light or p.light_mode == 'PHYSICAL':
                raise ValueError('场景默认光照已锁定或使用纯物理模式')
            message = '已设置新建云和云海的默认光色'
            _write(tx, p, values)
        tx.pop_all()
    # Avoid accumulating unused copies during repeated changes of recipe.
    for mat in replaced:
        if not mat.users and not mat.library:
            bpy.data.materials.remove(mat, do_unlink=False)
    return message


class AC_OT_recipe_export(bpy.types.Operator, ExportHelper):
    bl_idname = 'aurelia.recipe_export'
    bl_label = '导出美术配方'
    bl_description = '将当前参数写入新的 JSON 文件，不覆盖已有文件'
    filename_ext = '.json'
    filter_glob: StringProperty(default='*.json', options={'HIDDEN'})
    kind: EnumProperty(name='导出范围', items=KINDS, options={'SKIP_SAVE'})

    def execute(self, context):
        try:
            path = _path(self.filepath)
            export_file(context, path, self.kind)
        except Exception as exc:
            self.report({'ERROR'}, f'无法导出配方 · {exc}')
            return {'CANCELLED'}
        self.report({'INFO'}, '已导出配方 · '+path.name)
        return {'FINISHED'}


class AC_OT_recipe_import(bpy.types.Operator, ImportHelper):
    bl_idname = 'aurelia.recipe_import'
    bl_label = '导入美术配方'
    bl_description = '读取所选范围的参数。可撤销，不重烘或替换云海'
    bl_options = {'UNDO'}
    filter_glob: StringProperty(default='*.json', options={'HIDDEN'})
    kind: EnumProperty(name='导入范围', items=KINDS, options={'SKIP_SAVE'})

    def execute(self, context):
        try:
            message = import_file(context, _path(self.filepath), self.kind)
        except Exception as exc:
            self.report({'ERROR'}, f'无法导入配方 · {exc}')
            return {'CANCELLED'}
        self.report({'INFO'}, message)
        return {'FINISHED'}


class AC_PT_recipe(bpy.types.Panel):
    bl_idname = 'AC_PT_recipe'
    bl_label = '美术配方 · JSON'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 're-cloud'
    bl_parent_id = 'AC_PT_main'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        from . import cloud, sequence
        layout = self.layout
        layout.enabled = not sequence.job.active
        for kind, label, _ in KINDS:
            box = layout.box()
            box.label(text=label)
            if kind == 'LOOK':
                if cloud(context):
                    box.prop(context.scene, 'ac_look_selection', text='同时导入选中云')
                    box.label(text='保留锁定光照的云')
                else:
                    box.label(text='用于新建云和云海')
            else:
                box.label(text='仅载入参数，不生成云海')
                box.label(text='保留对象引用和替换选项')
                if context.scene.ac_cloud.sea_replace:
                    box.label(text='生成时将替换同层云海', icon='INFO')
            row = box.row(align=True)
            row.operator('aurelia.recipe_import', text='导入', icon='IMPORT').kind = kind
            row.operator('aurelia.recipe_export', text='导出', icon='EXPORT').kind = kind


classes = (AC_OT_recipe_export, AC_OT_recipe_import, AC_PT_recipe)
