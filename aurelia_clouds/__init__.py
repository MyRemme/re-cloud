bl_info = {
    "name": "re-cloud · 天光云影",
    "author": "Aurelia",
    "version": (2, 0, 3),
    "blender": (5, 2, 0),
    "location": "3D View > Sidebar > re-cloud",
    "description": "CUDA 动态云、天光着色、分层云海和 OpenVDB 序列（Windows / NVIDIA）",
    "category": "Object",
}
from . import flow,weather,take,sampling,sequence,distribution,atmosphere,versions,handoff,batch,art_recipe
if 'bpy' in locals():
    import importlib
    if 'live' in locals():
        try:
            sequence.unregister()
            live.unregister()
            device.monitor.close()
        except Exception:
            pass
    if '_previews' in locals() and _previews is not None:
        try:
            from bpy.utils import previews as _prev_utils
            _prev_utils.remove(_previews)
        except Exception:
            pass
    for _mod in (flow,distribution,device, shape, geometry, E, presets, cache_mgr, atmosphere, material, cloudsea, live,weather,take,sampling,sequence,versions,handoff,batch,art_recipe):
        importlib.reload(_mod)
else:
    import bpy
    from . import (device, shape, geometry, engine as E, presets, cache_mgr, material, cloudsea, live)

import hashlib, os, math, time, random, traceback, shutil
from pathlib import Path
from bpy.props import (FloatProperty as Float, IntProperty as Int, BoolProperty as Bool,
                       EnumProperty as Enum, StringProperty as String,
                       PointerProperty as Pointer, CollectionProperty as Collection)
from mathutils import Vector,Matrix

PROFILES=[(k,m['label'],k) for k,m in E.PROFILES.items()]
def levels(items):
    return [(str(i),str(i),'最长边体素数') for i in items]
QUALITY_PRESET=[('SOURCE','原工程','沿用各云形原始网格精度','',0)]+[
    (str(i),str(i),'最长边体素数','',i) for i in (256,384,512,768,1024)]
QUALITY_MODEL=[(str(i),str(i),'最长边体素数','',i) for i in (256,384,512,768,1024)]
def quality_items(self,context):
    return QUALITY_MODEL if (self is not None and self.outline) else QUALITY_PRESET
def source_filter(self,o):
    return o.type in geometry.SUPPORTED
_USER_PRESET_MTIME=None
_USER_PRESET_CACHE=[('NONE','暂无自定义配方','','NONE',0)]
def _stable_enum_id(key):
    return (int.from_bytes(hashlib.blake2b(key.encode('utf-8'),digest_size=4).digest(),'little')&0x7FFFFFFF) or 1
def _invalidate_user_preset_cache():
    global _USER_PRESET_MTIME
    _USER_PRESET_MTIME=None
def _user_preset_items(self,context):
    global _USER_PRESET_MTIME,_USER_PRESET_CACHE
    path=presets.default_store_path()
    try:
        mtime=path.stat().st_mtime_ns
    except OSError:
        mtime=-1
    if _USER_PRESET_MTIME==mtime and _USER_PRESET_CACHE:
        return _USER_PRESET_CACHE
    raw=presets.user_preset_items(path)
    seen={0}
    items=[]
    for ident,label,desc in raw:
        if ident=='NONE':
            num=0
        else:
            num=_stable_enum_id(ident)
            while num in seen:
                num=(num+1)&0x7FFFFFFF or 1
            seen.add(num)
        items.append((ident,label,desc,'NONE',num))
    _USER_PRESET_CACHE=items or [('NONE','暂无自定义配方','','NONE',0)]
    _USER_PRESET_MTIME=mtime
    return _USER_PRESET_CACHE
def _clamp_bool_index(self,context):
    n=len(self.booleans)
    clamped=max(0,min(self.bool_index,n-1)) if n else 0
    if self.bool_index!=clamped:
        self.bool_index=clamped

PALETTE_ITEMS=[
    ('AUTO','跟随预设','跟随预设'),
    ('gold','鎏金','鎏金'),
    ('rose','蔷薇','蔷薇'),
    ('dawn','朝霞','朝霞'),
    ('high','高空','高空'),
    ('distant','远山','远山'),
    ('leeward','背光','背光'),
    ('day','晴昼','晴昼'),
    ('storm','阴雨风暴','阴雨风暴'),
    ('dream','梦幻粉霞','梦幻粉霞'),
]
LIGHT_MODE_ITEMS=[
    ('BAKED','预烘焙','高速烘焙体积着色，保留经典质感'),
    ('HYBRID','混合光照','烘焙多次散射与物理体积混合，兼顾层次与场景光照'),
    ('PHYSICAL','实时物理','纯 Volume Principled 物理散射，实时响应场景灯光'),
]
BOOL_OP_ITEMS=[
    ('UNION','并集','合并布尔对象体积'),
    ('SUBTRACT','挖空','从主云中挖去布尔对象区域'),
    ('INTERSECT','交集','仅保留主云与布尔对象重叠区域'),
    ('SMOOTH_UNION','柔滑融合','平滑融合主云与布尔对象'),
    ('MASK','密度遮罩','在区域内按权重增强或削弱密度'),
]
BOOL_SURFACE_ITEMS=[
    ('AUTO','自动','封闭模型按实心，开放模型按壳层'),
    ('SOLID','实心','作为实心体参与运算'),
    ('SHELL','壳层','沿表面生成双向壳层参与运算'),
]
_previews=None
def load_icons():
    global _previews
    from bpy.utils import previews
    if _previews is not None:
        try:
            previews.remove(_previews)
        except Exception:
            pass
        _previews=None
    if bpy.app.background and not os.environ.get('AURELIA_TEST_ICONS'):return
    _previews=previews.new()
    items=[]
    for i,(k,label,tip) in enumerate(PROFILES):
        icon=_previews.load(k,str(E.HOME/'thumbs'/(k+'.png')),'IMAGE')
        items.append((k,label,tip,icon.icon_id,i))
    AC_Settings.__annotations__['profile']=Enum(name='云形',items=items,default='Peak_0')

class AC_BoolItem(bpy.types.PropertyGroup):
    enabled:Bool(name='启用',default=True)
    obj:Pointer(name='对象',type=bpy.types.Object,poll=source_filter)
    outline:Pointer(type=bpy.types.Mesh)
    op:Enum(name='运算',items=BOOL_OP_ITEMS,default='UNION')
    surface:Enum(name='表面',items=BOOL_SURFACE_ITEMS,default='AUTO')
    shell:Float(name='壳厚 %',default=4.0,min=.5,max=22.0,description='占主模型最长边的百分比')
    smooth:Float(name='柔滑 %',default=8.0,min=.5,max=30.0,description='过渡半径占主模型最长边的百分比')
    weight:Float(name='权重',default=0.0,min=0.0,max=2.5,description='遮罩区域内的密度倍率（0=镂空，1=不变，>1=增厚）')

class AC_Settings(bpy.types.PropertyGroup):
    profile:Enum(name='云形',items=PROFILES,default='Peak_0')
    width:Float(name='参考宽度',default=20,min=.2,max=10000,subtype='DISTANCE')
    height:Float(name='高度比例',default=1,min=.2,max=4)
    depth:Float(name='厚度比例',default=1,min=.2,max=4)
    seed:Int(name='变化种子',min=0,max=99999,default=0)
    density:Float(name='密度',default=1,min=.02,max=5)
    turbulence:Float(name='翻卷尺度',default=1,min=.15,max=3)
    erosion:Float(name='边缘侵蚀',default=1,min=0,max=2.5)
    azimuth:Float(name='方位角',subtype='ANGLE',min=-math.pi,max=math.pi,default=math.atan2(.686,.483))
    elevation:Float(name='仰角',subtype='ANGLE',min=-math.pi/2,max=math.pi/2,default=math.asin(.542))
    light:Float(name='光照强度',min=0,max=3,default=1)
    bias:Float(name='暗部偏移',min=-.5,max=.5,default=0)
    light_mode:Enum(name='光照模式',items=LIGHT_MODE_ITEMS,default='BAKED')
    silver_lining:Float(name='银边强度',default=1.0,min=0.0,max=2.5)
    multi_scatter:Float(name='多重散射',default=1.0,min=0.0,max=2.5)
    translucency:Float(name='云内透光',default=1.0,min=0.0,max=2.5)
    sky_fill:Float(name='天空补光',default=1.0,min=0.0,max=2.5)
    bottom_shadow:Float(name='云底阴影',default=1.0,min=0.0,max=2.5)
    anisotropy:Float(name='前向散射',default=0.45,min=-0.8,max=0.95)
    hybrid_mix:Float(name='烘焙混合比',default=0.55,min=0.0,max=1.0,subtype='FACTOR')
    follow_sun:Bool(name='跟随太阳灯',default=False,description='实时预览时自动同步指定太阳灯方向')
    light_preset:Enum(name='光照预设',items=presets.LIGHT_PRESET_ITEMS,default='sunset')
    palette:Enum(name='配色',items=PALETTE_ITEMS,default='AUTO')
    gain:Float(name='亮度',min=.05,max=5,default=1)
    preview:Enum(name='预览精度',items=levels([96,160,224]),default='160')
    quality:Enum(name='烘焙精度',items=quality_items)
    outline:Pointer(type=bpy.types.Mesh)
    source:Pointer(type=bpy.types.Object,poll=source_filter)
    surface:Enum(name='填充方式',items=[('SOLID','实心','保留模型内部'),('SHELL','壳层','沿表面向两侧扩展')],default='SOLID')
    shell:Float(name='壳厚 %',default=5,min=.5,max=22,description='占模型最长边的百分比')
    inflate:Float(name='膨胀 %',default=0,min=-5,max=8)
    fidelity:Float(name='轮廓保真',min=0,max=1,default=.64,subtype='FACTOR')
    mesh_span:Float(name='最长边',min=.000001,default=20,subtype='DISTANCE')
    booleans:Collection(type=AC_BoolItem)
    bool_index:Int(name='选中项',default=0,min=0,update=_clamp_bool_index)
    bool_add_obj:Pointer(name='布尔对象',type=bpy.types.Object,poll=source_filter)
    auto_follow:Bool(name='自动跟随源模型',default=False,description='源模型或布尔对象变动停顿后自动重读轮廓')
    octaves:Int(name='细节层数',default=4,min=1,max=7)
    roughness:Float(name='分形粗糙度',default=1,min=.1,max=1.42)
    noise_preset:Enum(name='噪声风格',items=presets.NOISE_PRESET_ITEMS,default='default')
    user_preset:Enum(name='自定义配方',items=_user_preset_items)
    user_preset_name:String(name='配方名称',default='',description='保存自定义六层噪声配方的名称')
    sea_weather:Enum(name='天气预设',items=cloudsea.WEATHER_ITEMS,default='sunset_gold')
    sea_area:Float(name='覆盖范围',default=180.0,min=20.0,max=2000.0,subtype='DISTANCE')
    sea_height:Float(name='云层高度',default=0.0,min=-500.0,max=1000.0,subtype='DISTANCE')
    sea_thickness:Float(name='层厚起伏',default=18.0,min=0.0,max=300.0,subtype='DISTANCE')
    sea_count:Int(name='云朵数量',default=24,min=4,max=80)
    sea_cluster:Float(name='聚集程度',default=0.55,min=0.0,max=1.0,subtype='FACTOR')
    sea_wind:Float(name='风向',default=0.0,min=-math.pi,max=math.pi,subtype='ANGLE')
    sea_seed:Int(name='随机种子',default=0,min=0,max=99999)
    sea_scale_min:Float(name='最小缩放',default=0.65,min=0.15,max=5.0)
    sea_scale_max:Float(name='最大缩放',default=1.55,min=0.15,max=5.0)
    sea_avoid_obj:Pointer(name='地形避让',type=bpy.types.Object)
    sea_avoid_margin:Float(name='避让距离',default=12.0,min=0.0,max=300.0,subtype='DISTANCE')
    sea_camera_avoid:Float(name='相机净空',default=18.0,min=0.0,max=300.0,subtype='DISTANCE')
    sea_replace:Bool(name='替换已有云海',default=True)
    preview_level:Int(default=0)
    edited:Bool(default=False)
    is_cloud:Bool(default=False)
    stage:String()
    key:String()
    label:String()
    snapshot:String()
    painted:String()
    folder:String(name='缓存目录',subtype='DIR_PATH',options={'PATH_SUPPORTS_BLEND_RELATIVE'},default='//CloudBakes/')
    force:Bool(name='忽略已有缓存',description='强制生成新的文件，保留历史烘焙')

LAYER_LABELS=('域扭曲','大尺度起伏','蓬松团块','胞状细节','边缘侵蚀','微小云絮')
for k,name in zip(E.LAYERS,LAYER_LABELS):
    table=AC_Settings.__annotations__
    table[k+'_on']=Bool(name=name,default=True)
    table[k+'_gain']=Float(name='强度',min=0,max=2.5,default=1)
    table[k+'_scale']=Float(name='尺度',min=.1,max=6,default=1)
    table[k+'_seed']=Int(name='种子',min=0,max=9999,default=0)

weather.properties(table,PROFILES)
atmosphere.properties(table)
_SKIP_COPY={
    'curve_tree','regions','wind_object','clipboard','query','category','favorites',
    'folder','force','edited','is_cloud','stage','key','label','snapshot','painted','preview_level',
    'booleans','bool_index','bool_add_obj',
    'noise_preset','user_preset','user_preset_name','light_preset',
    'sea_weather','sea_area','sea_height','sea_thickness','sea_count','sea_cluster',
    'sea_wind','sea_seed','sea_scale_min','sea_scale_max','sea_avoid_obj',
    'sea_avoid_margin','sea_camera_avoid','sea_replace',
}

def cloud(context):
    o=context.active_object
    if o and o.get('ac_handle'):o=o.parent
    if o and o.type=='VOLUME' and o.ac_cloud.is_cloud:return o
def handles(o):
    return sorted([h for h in o.children if h.type=='EMPTY' and h.get('ac_handle')],key=lambda h:h.name)
def controls(o):
    if o and o.ac_cloud.edited:
        return [(tuple(h.location),tuple(h.scale)) for h in handles(o)]
def folder(sc):
    path=sc.ac_cloud.folder.strip() or '//CloudBakes/'
    if path.startswith('//') and not bpy.data.filepath:
        if path!='//CloudBakes/':raise ValueError('使用相对路径前请先保存工程，或指定绝对目录')
        return Path(os.getenv('LOCALAPPDATA',Path.home()))/'AureliaClouds'/'CloudBakes'
    dest=Path(bpy.path.abspath(path))
    if not dest.is_absolute():raise ValueError('请选择完整目录或 // 相对路径')
    return dest.resolve()
def select(context,o):
    for q in context.selected_objects:q.select_set(False)
    o.select_set(True);context.view_layer.objects.active=o
def base_paint_signature(p):
    mode=getattr(p,'light_mode','BAKED')
    aniso=round(float(getattr(p,'anisotropy',0.45)),4)
    mix=round(float(getattr(p,'hybrid_mix',0.55)),4)
    if mode=='BAKED' and abs(aniso-0.45)<1e-4 and abs(mix-0.55)<1e-4:
        return repr((p.palette,p.gain))
    return repr((p.palette,p.gain,mode,aniso,mix))
def paint_signature(p):
    base=base_paint_signature(p)
    look=atmosphere.signature(p)
    return base+'|'+repr(look) if look else base
def bool_signature(p):
    return tuple(
        (it.op,it.surface,round(it.shell,4),round(it.smooth,4),round(it.weight,4),
         it.outline.get('ac_hash') if it.outline else None)
        for it in getattr(p,'booleans',()) if it.enabled and it.outline
    )
def snapshot(ob,baked_quality=None,weather_state=None):
    p=ob.ac_cloud
    base=repr((p.profile,p.width,p.depth,p.height,p.seed,p.turbulence,p.erosion,p.density,
                 p.light,p.bias,p.azimuth,p.elevation,(baked_quality or p.quality) if p.stage=='BAKED' else p.preview,controls(ob)))
    if p.weather_on:
        state=weather_state or weather.capture(p,ob,bpy.context.scene)
        base+=hashlib.blake2s(repr(state).encode(),digest_size=16).hexdigest()
    extra=tuple(getattr(p,k) for k in E.NOISE_FIELDS)
    if p.outline:extra+=(p.outline.get('ac_hash'),)+tuple(getattr(p,k) for k in E.MESH_FIELDS)
    light_extra=tuple(getattr(p,k) for k in E.LIGHT_FIELDS)
    bool_extra=bool_signature(p) if p.outline else ()
    has_v13=(light_extra!=(1.,1.,1.,1.,1.) or bool(bool_extra))
    # Retain the original fingerprint for unchanged 1.0/1.1/1.2 projects.
    if not has_v13:
        if not p.outline and extra==(True,1.,1.,0)*6+(4,1.):return base
        return base+repr(extra)
    return base+repr(extra)+repr((light_extra,bool_extra))
def repaint(ob):
    p=ob.ac_cloud
    mat=ob.active_material
    if ob.library or ob.data.library:raise ValueError('请先本地化云对象')
    if not mat or not mat.node_tree or not mat.node_tree.nodes.get('AC Color'):
        raise ValueError('找不到原有云体色带')
    atmosphere.validate_material(mat,p)
    if ob.data.users>1 and ob.material_slots[ob.active_material_index].link=='DATA':
        live.preview.isolate(ob, ob.data.copy())
    if mat.users>1 or mat.library:mat=mat.copy();ob.active_material=mat
    if getattr(p,'light_mode','BAKED')!='BAKED' and not mat.node_tree.nodes.get('AC ModeMix'):
        name=mat.name
        fresh=material.make(p)
        ob.active_material=fresh
        if not mat.users and not mat.library:bpy.data.materials.remove(mat)
        fresh.name=name
    else:
        material.refresh(mat,p)
    ob.visible_shadow=(getattr(p,'light_mode','BAKED')!='BAKED')
    p.painted=paint_signature(p)
def generate(context,ob,draft):
    sc=context.scene;p=ob.ac_cloud if ob else sc.ac_cloud
    if ob and p.follow_sun:
        context.view_layer.update()
        live.preview._sync_sun(ob,sc.ac_sun)
    recipe=E.plan(p,controls(ob),draft,geometry.packet(p),weather.capture(p,ob,sc))
    path,hit=E.bake(recipe,folder(sc),draft,sc.ac_cloud.force,device_index=sc.ac_device_index)
    assign_volume(context,ob,draft,path,recipe[0]['dims'],recipe[2])
    return ('复用缓存' if hit else ('预览完成' if draft else '烘焙完成'))+'  '+cloud(context).ac_cloud.label
def assign_volume(context,ob,draft,path,dims,key,automatic=False,provisional=False):
    sc=context.scene;p=ob.ac_cloud if ob else sc.ac_cloud
    mat=ob.active_material if ob else None
    if mat and mat.node_tree and mat.node_tree.nodes.get('AC Color'):
        atmosphere.validate_material(mat,p)
    size=path.stat().st_size
    tag=geometry.title(p)
    volume=bpy.data.volumes.new(('轮廓 · ' if p.outline else 'VDB · ')+tag)
    try:
        volume.filepath=bpy.path.relpath(str(path)) if bpy.data.filepath else str(path)
    except ValueError:
        # Windows caches can live on a different drive from the .blend.
        volume.filepath=str(path)
    volume.render.precision='HALF';volume.render.space='OBJECT'
    volume.display.density=.5;volume.display.wireframe_type='BOXES'
    volume.grids.load()
    if {g.name for g in volume.grids}!={'density','sunlight'}:
        msg=volume.grids.error_message
        bpy.data.volumes.remove(volume)
        raise RuntimeError('VDB 读取失败 '+msg)
    if ob is None:
        volume.materials.append(material.make(p))
        ob=bpy.data.objects.new('云 · '+tag,volume)
        context.collection.objects.link(ob);ob.location=sc.cursor.location
        for prop in AC_Settings.__annotations__:
            if prop not in _SKIP_COPY and not prop.startswith('sea_'):
                val=getattr(p,prop)
                if prop=='quality' and not val:continue
                setattr(ob.ac_cloud,prop,val)
        if p.curve_tree:ob.ac_cloud.curve_tree=p.curve_tree.copy()
        p=ob.ac_cloud;p.is_cloud=True
        ob.visible_shadow=(getattr(p,'light_mode','BAKED')!='BAKED')
        ob.visible_glossy=False;ob.visible_diffuse=False
    else:
        old=ob.data
        # Keep user labels intact when switching profiles.
        if not p.outline and old.name.startswith('VDB · ') and ob.name=='云 · '+old.name[6:].split('.')[0]:
            ob.name='云 · '+p.profile
        replaced_mat=None;replaced_name=None
        if mat and mat.node_tree and mat.node_tree.nodes.get('AC Color'):
            if mat.users>1 or old.users>1 or mat.library:mat=mat.copy()
            if getattr(p,'light_mode','BAKED')!='BAKED' and not mat.node_tree.nodes.get('AC ModeMix'):
                replaced_mat=mat;replaced_name=mat.name
                mat=material.make(p)
            else:
                material.paint(mat,p)
        elif not mat:mat=material.make(p)
        volume.materials.append(mat)
        ob.data=volume
        # A material override from a shared cloud survives the data swap.
        # The new volume has its own refreshed slot, so retire the override.
        slot=ob.material_slots[0]
        if slot.link=='OBJECT':
            slot.material=None
            slot.link='DATA'
        if not old.users and not old.library:bpy.data.volumes.remove(old)
        if replaced_mat is not None:
            if not replaced_mat.users and not replaced_mat.library:
                bpy.data.materials.remove(replaced_mat)
            mat.name=replaced_name
        ob.visible_shadow=(getattr(p,'light_mode','BAKED')!='BAKED')
    p.preview_level=max(dims) if draft else 0
    p.key=key;p.stage='PREVIEW' if draft else 'BAKED'
    p.label=' × '.join(str(i) for i in dims)+'   %.1f MB'%(size/1e6)
    p.snapshot='' if provisional else snapshot(ob)
    p.painted=paint_signature(p)
    if not automatic:select(context,ob)
    ob.update_tag()
def _baked_vdb_valid(ob,p):
    if p.stage!='BAKED' or not p.key or ob.data.is_sequence:return False
    src=Path(bpy.path.abspath(ob.data.filepath))
    if not src.is_file():return False
    try:
        import openvdb as v
        meta=v.readAllGridMetadata(str(src))
        if len(meta)!=2 or {g.name for g in meta}!={'density','sunlight'} or not all(str(g['recipe'])==p.key for g in meta):
            return False
    except Exception:
        return False
    if E.plan(p,controls(ob),False,geometry.packet(p),weather.capture(p,ob,bpy.context.scene))[2]==p.key:return True
    # Allow exporting clean pre-baked LOD clouds (e.g. Cloud Sea 192/128/96 tiers)
    # whose snapshot matches and whose on-disk VDB metadata recipe equals p.key.
    if p.snapshot!=snapshot(ob):return False
    return bool(ob.get('ac_lod_quality') or ob.get('ac_cloud_sea'))
def export_asset(ob):
    p=ob.ac_cloud
    if not _baked_vdb_valid(ob,p):
        raise ValueError('当前造型尚未烘焙，请先烘焙 VDB')
    if p.painted!=paint_signature(p):raise ValueError('请先点更新配色')
    src=Path(bpy.path.abspath(ob.data.filepath))
    if not src.is_file():raise ValueError('找不到烘焙文件，请重新烘焙')
    dst=src.parent/'Assets'
    dst.mkdir(exist_ok=True)
    name='re-cloud-'+('Model' if p.outline else p.profile)+'_'+p.key[:8]
    target=dst/(name+'.blend')
    i=1
    while target.exists() or target.with_suffix('.vdb').exists():
        i+=1;target=dst/(name+'_'+str(i)+'.blend')
    vdb=target.with_suffix('.vdb')
    shutil.copyfile(src,vdb)
    obj=ob.copy();obj.data=ob.data.copy()
    v=obj.data
    try:
        v.filepath=str(vdb)
        obj.parent=None;obj.matrix_world=Matrix.Identity(4);obj.animation_data_clear()
        obj.name=target.stem;obj.ac_cloud.is_cloud=False
        obj.ac_cloud.source=None;obj.ac_cloud.outline=None
        obj.ac_cloud.curve_tree=None
        obj.ac_cloud.regions.clear();obj.ac_cloud.wind_object=None
        obj.ac_cloud.booleans.clear();obj.ac_cloud.bool_add_obj=None
        obj.asset_mark()
        obj.asset_data.description=bl_info['name']+' · '+geometry.title(p)+' / 静态 OpenVDB'
        obj.asset_data.tags.new('Cloud')
        bpy.data.libraries.write(str(target),{obj},path_remap='RELATIVE_ALL',fake_user=True,compress=True)
    finally:
        bpy.data.objects.remove(obj,do_unlink=True)
        if not v.users:bpy.data.volumes.remove(v)
    return '已导出 '+str(target)
def find_template(ob):
    if ob and ob.type=='VOLUME':
        key=Path(ob.data.filepath).stem
        if key in E.PROFILES:return key
    if ob and ob.instance_collection:
        for k,m in E.PROFILES.items():
            if ob.instance_collection.name.startswith(m['label']):return k
def recapture_booleans(context,ob):
    p=ob.ac_cloud
    context.view_layer.update()
    updated=0
    for it in p.booleans:
        if not it.enabled or not it.obj or it.obj.type not in geometry.SUPPORTED:continue
        old=it.outline
        mesh,_,_=geometry.capture_operand(context,it.obj,ob,p.mesh_span)
        it.outline=mesh
        if old and old.users==0 and not old.library:
            bpy.data.meshes.remove(old)
        updated+=1
    if p.outline:
        p.outline['ac_src_sig']=geometry.source_signature(context,p)
    return updated
def recapture_silent(context,ob):
    """Silently recapture base source (if present) and enabled booleans for auto-follow."""
    p=ob.ac_cloud
    if not p.outline:return
    orig_outline=p.outline
    orig_span=p.mesh_span
    orig_surface=p.surface
    orig_mw=ob.matrix_world.copy()
    orig_bools=[it.outline for it in p.booleans]
    new_base=None
    new_bools=[]
    try:
        if p.source and p.source.type in geometry.SUPPORTED:
            prev_closed=bool(orig_outline.get('ac_closed')) if orig_outline is not None else None
            new_base,transform=geometry.capture(context,p.source)
            p.outline=new_base
            p.mesh_span=new_base['ac_span']
            closed=bool(new_base['ac_closed'])
            if prev_closed is None or prev_closed!=closed:
                p.surface='SOLID' if closed else 'SHELL'
            ob.matrix_world=transform
            context.view_layer.update()
        for it in p.booleans:
            if not it.enabled or not it.obj or it.obj.type not in geometry.SUPPORTED:continue
            bm,_,_=geometry.capture_operand(context,it.obj,ob,p.mesh_span)
            new_bools.append(bm)
            it.outline=bm
        if p.outline:
            p.outline['ac_src_sig']=geometry.source_signature(context,p)
        if new_base is not None and orig_outline and orig_outline.users==0 and not orig_outline.library:
            bpy.data.meshes.remove(orig_outline)
        for old_bm in orig_bools:
            if old_bm and old_bm.users==0 and not old_bm.library:
                bpy.data.meshes.remove(old_bm)
    except Exception:
        p.outline=orig_outline
        p.mesh_span=orig_span
        p.surface=orig_surface
        ob.matrix_world=orig_mw
        for it,old_bm in zip(p.booleans,orig_bools):
            it.outline=old_bm
        context.view_layer.update()
        if new_base is not None and new_base.users==0 and not new_base.library:
            bpy.data.meshes.remove(new_base)
        for bm in new_bools:
            if bm and bm.users==0 and not bm.library:
                bpy.data.meshes.remove(bm)
        raise
def convert_model(context,ob=None):
    sc=context.scene
    src=ob.ac_cloud.source if ob else context.active_object
    if not src:raise ValueError('请先指定源模型')
    if not ob and src.library and sc.ac_hide_source:raise ValueError('链接模型请取消勾选隐藏源模型')
    previous=ob.ac_cloud.outline if ob else None
    prev_closed=bool(previous.get('ac_closed')) if previous is not None else None
    snapshot_mesh,transform=geometry.capture(context,src)
    # On creation only, borrow Scene settings to avoid creating a broken object on failure.
    p=ob.ac_cloud if ob else sc.ac_cloud
    names=('source','outline','surface','mesh_span','quality','edited','inflate')
    orig={k:getattr(p,k) for k in names}
    orig_mw=ob.matrix_world.copy() if ob else None
    orig_bools=[it.outline for it in p.booleans] if ob else []
    new_bool_meshes=[]
    try:
        p.source=src;p.outline=snapshot_mesh;p.mesh_span=snapshot_mesh['ac_span'];p.edited=False
        closed=bool(snapshot_mesh['ac_closed'])
        if not ob:
            p.surface='SOLID' if closed else 'SHELL'
            p.inflate=0.
            if orig['quality'] in ('','SOURCE'):p.quality='384'
        else:
            if prev_closed is None or prev_closed!=closed:
                p.surface='SOLID' if closed else 'SHELL'
            if p.quality in ('','SOURCE'):p.quality='384'
            ob.matrix_world=transform
            context.view_layer.update()
            for it in p.booleans:
                if not it.enabled or not it.obj or it.obj.type not in geometry.SUPPORTED:continue
                bm,_,_=geometry.capture_operand(context,it.obj,ob,p.mesh_span)
                new_bool_meshes.append(bm)
                it.outline=bm
        generate(context,ob,True)
        new=cloud(context)
        new.matrix_world=transform
        context.view_layer.update()
        if new and new.ac_cloud.outline:
            new.ac_cloud.outline['ac_src_sig']=geometry.source_signature(context,new.ac_cloud)
        if ob is None:
            new.name='云 · '+src.name
            new.data.name='轮廓 · '+src.name
            if sc.ac_hide_source:geometry.visibility(src,True)
        if previous and previous.users==0 and not previous.library:bpy.data.meshes.remove(previous)
        for old_bm in orig_bools:
            if old_bm and old_bm.users==0 and not old_bm.library:
                bpy.data.meshes.remove(old_bm)
        return ('已更新模型轮廓 · ' if ob else '已生成模型云 · ')+src.name
    except Exception:
        for key,value in orig.items():
            if key=='quality' and not value:continue
            setattr(p,key,value)
        if ob is not None:
            ob.matrix_world=orig_mw
            for it,old_bm in zip(p.booleans,orig_bools):it.outline=old_bm
            context.view_layer.update()
        for bm in new_bool_meshes:
            if bm and bm.users==0 and not bm.library:bpy.data.meshes.remove(bm)
        if not snapshot_mesh.users:bpy.data.meshes.remove(snapshot_mesh)
        raise
    finally:
        if ob is None:
            for key,value in orig.items():
                if key=='quality' and not value:continue
                setattr(p,key,value)

def _format_cache_summary(stats):
    if not stats['exists']:return '缓存目录尚未创建'
    lines=[f"共 {stats['total_count']} 文件 · {cache_mgr.format_bytes(stats['total_bytes'])}",
           f"静帧 {stats['bake_count']} · 预览 {stats['preview_count']}"]
    if stats['sequence_count']:
        lines.append(f"序列 {stats['sequence_count']} 组 / {stats['sequence_frames']} 帧 · {cache_mgr.format_bytes(stats['sequence_bytes'])}")
    lines.append(f"可清理预览 {stats['unreferenced_preview_count']} · {cache_mgr.format_bytes(stats['unreferenced_preview_bytes'])}")
    if stats['unknown_preview_count']:
        lines.append(f"保留 {stats['unknown_preview_count']} 个未确认归属的文件")
    if stats['incomplete_scan']:lines.append('部分目录不可读，统计可能不完整')
    return '\n'.join(lines)

def run(context,action,*,confirmed=None):
    sc=context.scene;ob=cloud(context)
    p=ob.ac_cloud if ob else sc.ac_cloud
    if sequence.job.active and action!='SEQ_CANCEL':raise ValueError('请先结束序列任务')
    if action.startswith('BATCH_'):return batch.action(context,action)
    if action in ('HANDOFF_CHECK','HANDOFF_COPY'):return handoff.action(context,action)
    if action.startswith('LOOK_'):return atmosphere.action(context,ob,p,action)
    if action.startswith(('FX_','ART_','SEQ_')):
        if action!='SEQ_CANCEL' and ob and (ob.library or ob.data.library):raise ValueError('请先本地化云对象')
        if action.startswith('SEQ_'):return sequence.action(context,ob,action)
        return weather.action(context,ob,p,action)
    if action=='SEA_READ':return cloudsea.read_layer(context,sc.ac_cloud)
    if action=='SEA_LOCAL':return cloudsea.redistribute(context,sc.ac_cloud)
    if action in ('EEVEE','CYCLES','TILE1','TILE2','TILE4','RESTORE'):
        if action=='CYCLES':
            sc.render.engine='CYCLES'
        else:
            sc.render.engine='BLENDER_EEVEE'
            e=sc.eevee
            if action=='RESTORE':
                if sc.ac_original_tile:e.volumetric_tile_size=sc.ac_original_tile
                sc.ac_original_tile=''
                sc.ac_tile=''
            else:
                if not sc.ac_original_tile:sc.ac_original_tile=e.volumetric_tile_size
                tile=action[-1] if action.startswith('TILE') else (sc.ac_tile or ('1' if e.volumetric_tile_size=='1' else '2'))
                e.volumetric_tile_size=tile
                sc.ac_tile=tile
        if context.area and context.area.type=='VIEW_3D':
            context.space_data.shading.type='RENDERED'
        return 'Cycles' if action=='CYCLES' else 'EEVEE · 体积分辨率 1:'+sc.eevee.volumetric_tile_size
    if action=='BAKE':live.preview.release(sc, ob)
    elif action in ('PREVIEW','NEW','FROM','RESET'):live.preview.invalidate()
    if action=='MODEL':
        live.preview.invalidate()
        return convert_model(context)
    if action=='NOISE_RESET':
        for k in E.NOISE_FIELDS:p.property_unset(k)
        return '已恢复六层噪声默认值'
    if action=='NOISE_PRESET_APPLY':
        name=presets.apply_noise_preset(p,p.noise_preset)
        return '已应用噪声风格 · '+name
    if action=='NOISE_USER_SAVE':
        saved=presets.save_user_preset(p.user_preset_name,p)
        _invalidate_user_preset_cache()
        _user_preset_items(p,context)
        try:p.user_preset='user::'+saved
        except (TypeError,ValueError):pass
        return '已保存自定义配方 · '+saved
    if action=='NOISE_USER_LOAD':
        loaded=presets.apply_noise_preset(p,p.user_preset)
        return '已载入自定义配方 · '+loaded
    if action=='NOISE_USER_DELETE':
        target=p.user_preset
        if not target or target=='NONE' or not presets.delete_user_preset(target):
            raise ValueError('请先选择要删除的自定义配方')
        _invalidate_user_preset_cache()
        items=_user_preset_items(p,context)
        try:p.user_preset=items[0][0]
        except (TypeError,ValueError):pass
        return '已删除自定义配方'
    if action=='LIGHT_PRESET_APPLY':
        name=presets.apply_light_preset(p,p.light_preset)
        if ob and not ob.library and not ob.data.library:
            repaint(ob)
        return '已应用光照预设 · '+name
    if action=='CACHE_SCAN':
        stats=cache_mgr.scan_cache(folder(sc),bpy.data)
        sc.ac_cache_summary=_format_cache_summary(stats)
        return sc.ac_cache_summary
    if action=='CACHE_CLEAN':
        live.preview.release(sc)
        res=cache_mgr.clean_unused_previews(folder(sc),bpy.data,confirmed=confirmed)
        stats=cache_mgr.scan_cache(folder(sc),bpy.data)
        sc.ac_cache_summary=_format_cache_summary(stats)
        msg=f"已清理 {res['deleted']} 个预览，释放 {cache_mgr.format_bytes(res['freed_bytes'])}"
        if res['skipped']:msg+=f"（跳过 {res['skipped']} 个已变更、被引用或无法删除的文件）"
        return msg
    if action in ('FOLDER','CACHE_OPEN'):
        path=folder(sc);path.mkdir(exist_ok=True,parents=True)
        bpy.ops.wm.path_open(filepath=str(path))
        return str(path)
    if action=='SEA_DEFAULTS':
        name=cloudsea.apply_weather_defaults(sc.ac_cloud,sc.ac_cloud.sea_weather)
        return '已应用天气默认参数 · '+name
    if action=='SEA_GENERATE':
        live.preview.release(sc)
        info=cloudsea.generate_cloud_sea(context,sc.ac_cloud,folder(sc))
        return f"已生成{info['weather']} · {info['total']} 朵 (近{info['near']}/中{info['mid']}/远{info['far']}，{info['unique_bakes']} 组VDB)"
    if action=='SEA_CLEAR':
        layers=sum(1 for c in sc.collection.children_recursive if c.get('ac_cloud_sea') and not c.library)
        removed=cloudsea.clear_cloud_sea(context)
        return f'当前场景已清理 {layers} 层云海，删除 {removed} 个独占对象' if layers else '当前场景没有可清理的云海'
    if action=='NEW':
        if ob:
            weather.clear_graph(sc.ac_cloud)
            if p.curve_tree:sc.ac_cloud.curve_tree=p.curve_tree.copy()
            copy_fields=(('profile','width','height','depth','seed','density','turbulence','erosion',
                          'azimuth','elevation','light','bias','light_mode','anisotropy','hybrid_mix',
                          'follow_sun','palette','gain','preview','quality')+E.NOISE_FIELDS+E.LIGHT_FIELDS+weather.WIND+atmosphere.FIELDS)
            for field in copy_fields:
                val=getattr(p,field)
                if field=='quality' and not val:val='SOURCE'
                setattr(sc.ac_cloud,field,val)
        return generate(context,None,True)
    if action=='FROM':
        origin=context.active_object;key=find_template(origin)
        if not key:raise ValueError('请选择原库中的单体云')
        settings=sc.ac_cloud
        was=settings.profile;settings.profile=key
        try:generate(context,None,True)
        finally:settings.profile=was
        new=cloud(context);m=E.PROFILES[key]
        if origin.type=='VOLUME':
            offset=sum((Vector(q) for q in origin.bound_box),Vector())/8
            offset=origin.matrix_world@offset
        else:offset=origin.matrix_world.translation
        new.matrix_world=Matrix.Translation(offset)@origin.matrix_world.to_quaternion().to_matrix().to_4x4()
        new.scale=origin.matrix_world.to_scale()*((m['dims'][0]-1)*m['pitch']*m['depth']/1900/settings.width)
        return '已在原位置生成可编辑副本，请隐藏原云后对照'
    if action=='SEED':p.seed=random.randint(1,99999);return '种子已更换'
    if not ob:raise ValueError('请先选择插件生成的体积云')
    if ob.library or ob.data.library:raise ValueError('请先将链接资产本地化')
    if action=='BOOL_ADD':
        if not p.outline:raise ValueError('仅模型云支持布尔组合')
        src=p.bool_add_obj
        if src is None:
            others=[o for o in context.selected_objects if o!=ob and o.type in geometry.SUPPORTED]
            src=others[0] if others else None
        if not src:raise ValueError('请先指定或选中要添加的布尔对象')
        if src==ob:raise ValueError('不能将云对象自身作为布尔对象')
        mesh,_,_=geometry.capture_operand(context,src,ob,p.mesh_span)
        item=p.booleans.add()
        item.enabled=True;item.obj=src;item.outline=mesh;item.op='UNION';item.surface='AUTO'
        p.bool_index=len(p.booleans)-1
        p.bool_add_obj=None
        p.outline['ac_src_sig']=geometry.source_signature(context,p)
        live.preview.invalidate()
        return '已添加布尔对象 · '+src.name
    if action=='BOOL_REMOVE':
        if not p.outline:raise ValueError('仅模型云支持布尔组合')
        if not len(p.booleans):raise ValueError('没有可删除的布尔项')
        idx=max(0,min(p.bool_index,len(p.booleans)-1))
        old_mesh=p.booleans[idx].outline
        label=p.booleans[idx].obj.name if p.booleans[idx].obj else '#%d'%(idx+1)
        p.booleans.remove(idx)
        p.bool_index=max(0,min(idx,len(p.booleans)-1))
        if old_mesh and old_mesh.users==0 and not old_mesh.library:
            bpy.data.meshes.remove(old_mesh)
        p.outline['ac_src_sig']=geometry.source_signature(context,p)
        live.preview.invalidate()
        return '已删除布尔项 · '+label
    if action=='BOOL_RECAPTURE':
        if not p.outline:raise ValueError('仅模型云支持布尔组合')
        live.preview.invalidate()
        n=recapture_booleans(context,ob)
        if not n:raise ValueError('没有可重读的已启用布尔对象')
        return f'已重读 {n} 个布尔轮廓'
    if action=='RECAPTURE':
        if not p.outline:raise ValueError('当前云不是模型云')
        live.preview.invalidate()
        return convert_model(context,ob)
    if action=='VISIBILITY':
        if not p.source:raise ValueError('找不到源模型，可能已被删除')
        if p.source.library:raise ValueError('链接源模型无法切换可见性')
        hidden=not geometry.is_hidden(p.source,context.view_layer)
        geometry.visibility(p.source,hidden)
        return '已隐藏源模型' if hidden else '已显示源模型'
    if action=='EDIT' and p.outline:raise ValueError('请编辑源模型后重新读取轮廓')
    if action in ('PREVIEW','BAKE'):return generate(context,ob,action=='PREVIEW')
    if action=='EXPORT':return export_asset(ob)
    if action=='COLOR':
        repaint(ob);return '配色已更新'
    if action=='SUN':
        context.view_layer.update()
        angles=live.sun_angles(ob,sc.ac_sun)
        if angles is None:raise ValueError('请指定一盏太阳灯')
        p.azimuth,p.elevation=angles
        return '已读取局部太阳方向'
    if action=='EDIT':
        if p.edited:raise ValueError('已进入控制球模式')
        for j,(pos,radii) in enumerate(E.anchors(p)):
            h=bpy.data.objects.new('云形球 %03d'%(j+1),None)
            ob.users_collection[0].objects.link(h);h.empty_display_type='SPHERE';h.empty_display_size=1
            h.parent=ob;h.location=pos;h.scale=radii;h.show_in_front=True;h['ac_handle']=True
            h.lock_rotation=(True,True,True)
        if context.area and context.area.type=='VIEW_3D':context.space_data.overlay.show_overlays=True
        p.edited=True
        return '用 G 移动、S 缩放或 Shift+D 复制球'
    if action=='RESET':
        select(context,ob)
        for h in handles(ob):bpy.data.objects.remove(h,do_unlink=True)
        p.edited=False;return '已恢复预设控制'
    raise ValueError('未知操作')

class AC_OT_action(bpy.types.Operator):
    bl_idname='aurelia.cloud'
    bl_label=bl_info['name']
    bl_options={'UNDO'}
    action:String(options={'SKIP_SAVE'})
    def invoke(self,context,event):
        if self.action=='SEA_CLEAR':return context.window_manager.invoke_confirm(self,event,title='清空全部云海图层？')
        if self.action=='CACHE_CLEAN':
            try:
                self.cache_root=folder(context.scene)
                self.confirmed={}
                stats=cache_mgr.scan_cache(self.cache_root,bpy.data,candidates=self.confirmed)
            except (OSError,ValueError) as exc:
                self.report({'ERROR'},str(exc))
                return {'CANCELLED'}
            context.scene.ac_cache_summary=_format_cache_summary(stats)
            if not self.confirmed:
                self.report({'INFO'},'没有可清理的插件预览')
                return {'CANCELLED'}
            self.cache_size=cache_mgr.format_bytes(stats['unreferenced_preview_bytes'])
            return context.window_manager.invoke_props_dialog(self,width=480,
                title='清理未引用的插件预览？',confirm_text='清理预览')
        if self.action=='RESET':
            return context.window_manager.invoke_confirm(self,event,title='恢复预设轮廓？',message='会移除这朵云的控制球和手动造型。')
        return self.execute(context)
    def draw(self,context):
        if self.action=='CACHE_CLEAN' and hasattr(self,'confirmed'):
            self.layout.label(text=f'将删除 {len(self.confirmed)} 个预览，共 {self.cache_size}')
            path=str(self.cache_root)
            for i in range(0,len(path),36):
                self.layout.label(text=path[i:i+36])
            self.layout.label(text='仅检查当前工程。共用此目录时请先确认其他工程没有引用。')
            self.layout.label(text='保留正式烘焙、序列目录与无法确认归属的文件。')
    def execute(self,context):
        t=time.perf_counter()
        try:
            if context.window:context.window.cursor_modal_set('WAIT')
            result=run(context,self.action,confirmed=getattr(self,'confirmed',None))
            self.report({'INFO'},result+'  %.2f s'%(time.perf_counter()-t))
            return {'FINISHED'}
        except Exception as e:
            traceback.print_exc()
            self.report({'ERROR'},str(e) or type(e).__name__)
            return {'CANCELLED'}
        finally:
            if context.window:context.window.cursor_modal_restore()

def btn(row,action,text,icon='NONE',active=False):
    row.operator('aurelia.cloud',text=text,icon=icon,depress=active).action=action
def sun_filter(self,o):return o.type=='LIGHT' and o.data.type=='SUN'

def cloud_status(sc,ob):
    p=ob.ac_cloud
    if ob.data.is_sequence:return 'VDB 序列 · '+p.label,'VOLUME_DATA'
    if sc.ac_live and live.preview.message and live.preview.owner in (None,(sc.session_uid,ob.session_uid)):
        return live.preview.message,'INFO'
    # A deleted curve node must not prevent drawing the controls that repair it.
    try:
        state=weather.capture(p,ob,sc)
        if p.snapshot!=snapshot(ob,weather_state=state):
            if p.stage=='BAKED' and any(p.snapshot==snapshot(ob,q,state) for q in ('SOURCE','256','384','512','768','1024')):
                return '精度已变，点击烘焙 VDB','INFO'
            return ('等待预览' if sc.ac_live else '造型或光照已变，请刷新预览'),'INFO'
    except (ValueError,ReferenceError,RuntimeError) as exc:
        return str(exc),'ERROR'
    if p.painted!=paint_signature(p):return '请点击更新配色','INFO'
    return ('预览  ' if p.stage=='PREVIEW' else '已烘焙  ')+p.label,'NONE'

class AC_MT_devices(bpy.types.Menu):
    bl_idname = 'AC_MT_devices'
    bl_label = '选择造云设备'

    def draw(self, context):
        index = context.scene.ac_device_index
        try:
            names = device.adapters()
        except (OSError, AttributeError, RuntimeError):
            names = []
        if not names:
            self.layout.label(text='未找到 CUDA 设备',icon='ERROR')
        for i, name in enumerate(names or ['默认设备']):
            op = self.layout.operator('wm.context_set_int', text=f'{i} · {name}',
                                      icon='CHECKMARK' if i == index else 'NONE')
            op.data_path = 'scene.ac_device_index'
            op.value = i


class AC_PT_main(bpy.types.Panel):
    bl_label=bl_info['name']
    bl_idname='AC_PT_main'
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category='re-cloud'
    @classmethod
    def poll(cls,context):return context.mode=='OBJECT'
    def draw(self,context):
        lay=self.layout
        sc=context.scene;ob=cloud(context);p=ob.ac_cloud if ob else sc.ac_cloud
        lay.label(text=device.monitor.sample(sc.ac_device_index),icon='MEMORY')
        if sequence.job.active:
            lay.progress(factor=sequence.job.fraction,type='BAR',text=sequence.job.status)
            btn(lay,'SEQ_CANCEL','取消校验' if sequence.job.loading else '取消烘焙 · 保留已完成帧','CANCEL')
            return
        model = device.monitor.name.removeprefix('NVIDIA ').removeprefix('GeForce ')
        lay.menu('AC_MT_devices',text=f"CUDA {sc.ac_device_index} · {model or '选择造云设备'}")
        ee=sc.render.engine=='BLENDER_EEVEE'
        row=lay.row(align=True)
        btn(row,'EEVEE','EEVEE',active=ee)
        btn(row,'CYCLES','Cycles',active=sc.render.engine=='CYCLES')
        if ee:
            tile=sc.eevee.volumetric_tile_size
            row=lay.row(align=True)
            for k,title in [('4','轻量'),('2','清晰'),('1','特写')]:
                btn(row,'TILE'+k,title+' 1:'+k,active=tile==k)
            if sc.ac_original_tile:btn(row,'RESTORE','','LOOP_BACK')
            if int(tile)>4:lay.label(text='体积分辨率 1:'+tile+'，建议选清晰',icon='INFO')
            if tile=='1':lay.label(text='特写档显存开销高',icon='INFO')
        row=lay.row(align=True)
        row.prop(sc,'ac_live')
        sub=row.row();sub.enabled=sc.ac_live;sub.prop(sc,'ac_adaptive')
        if context.active_object and context.active_object.type in geometry.SUPPORTED:
            btn(lay,'MODEL','选中模型转云','MESH_DATA')
            lay.prop(sc,'ac_hide_source')
        row=lay.row();row.scale_y=1.25
        btn(row,'NEW','新建体积云','ADD')
        if find_template(context.active_object):btn(lay,'FROM','从选中的原版云创建副本','DUPLICATE')
        if ob:
            lay.label(text=ob.name,icon='VOLUME_DATA')
            message,icon=cloud_status(sc,ob)
            lay.label(text=message,icon=icon)
        else:lay.label(text='先设置参数，再于游标处新建')

        weather.draw_art(lay,sc.ac_cloud,p,btn)
        atmosphere.draw(lay,sc,p,ob,btn)
        weather.draw_weather(lay,p,ob,btn)
        box=lay.box();box.label(text='轮廓与细节',icon='MOD_DISPLACE')
        col=box.column(align=True);col.enabled=not p.edited
        if p.outline:
            col.prop(p,'source',text='源')
            row=col.row(align=True)
            btn(row,'RECAPTURE','重读轮廓','FILE_REFRESH')
            if p.source:btn(row,'VISIBILITY','显示原物' if geometry.is_hidden(p.source,context.view_layer) else '隐藏原物')
            col.prop(p,'auto_follow')
            col.prop(p,'surface')
            if p.surface=='SHELL':col.prop(p,'shell')
            col.prop(p,'mesh_span');col.prop(p,'inflate');col.prop(p,'fidelity')
            # Collapsible Boolean Composition section for model clouds.
            sub=box.box()
            row=sub.row(align=True)
            row.prop(sc,'ac_open_bool',text=f'布尔组合 ({len(p.booleans)})',
                     icon='TRIA_DOWN' if sc.ac_open_bool else 'TRIA_RIGHT',emboss=False)
            if sc.ac_open_bool:
                for idx,it in enumerate(p.booleans):
                    item_box=sub.box()
                    r1=item_box.row(align=True)
                    r1.prop(it,'enabled',text=f'#{idx}')
                    r1.prop(it,'obj',text='')
                    r1.prop(it,'op',text='')
                    r2=item_box.row(align=True)
                    r2.prop(it,'surface',text='')
                    if it.surface=='SHELL' or (it.surface=='AUTO' and it.outline and not it.outline.get('ac_closed',True)):
                        r2.prop(it,'shell')
                    if it.op in ('SMOOTH_UNION','MASK'):
                        r2.prop(it,'smooth')
                    if it.op=='MASK':
                        r2.prop(it,'weight')
                row=sub.row(align=True)
                row.prop(p,'bool_add_obj',text='')
                btn(row,'BOOL_ADD','添加','ADD')
                if len(p.booleans):
                    row=sub.row(align=True)
                    row.prop(p,'bool_index',text='项')
                    btn(row,'BOOL_RECAPTURE','重读','FILE_REFRESH')
                    btn(row,'BOOL_REMOVE','删除','TRASH')
        elif _previews:
            row=col.row(align=True)
            row.template_icon_view(p,'profile',show_labels=True,scale=4.2,scale_popup=5.6)
            sizes=row.column(align=True)
        else:sizes=col
        if not p.outline:
            sizes.prop(p,'width');sizes.prop(p,'height');sizes.prop(p,'depth')
            col.prop(p,'profile',text='')
        if ob and not p.outline:
            if p.edited:
                box.label(text='G 移动 · S 缩放 · Shift+D 复制')
                btn(box,'RESET','退出控制球并恢复预设','LOOP_BACK')
            else:btn(box,'EDIT','展开造型控制球','EMPTY_AXIS')
        row=box.row(align=True);row.prop(p,'seed');btn(row,'SEED','','FILE_REFRESH')
        for k in ['density','turbulence','erosion']:box.prop(p,k)

        header,box=lay.panel('AC_layers',default_closed=True)
        header.label(text='高级噪声 · 六层',icon='TEXTURE')
        if box:
            row=box.row(align=True)
            row.prop(p,'noise_preset',text='风格')
            btn(row,'NOISE_PRESET_APPLY','应用','CHECKMARK')
            row=box.row(align=True)
            row.prop(p,'user_preset_name',text='',placeholder='自定义配方名')
            btn(row,'NOISE_USER_SAVE','保存','FILE_TICK')
            row=box.row(align=True)
            row.prop(p,'user_preset',text='')
            btn(row,'NOISE_USER_LOAD','载入','IMPORT')
            btn(row,'NOISE_USER_DELETE','','TRASH')
            box.prop(p,'octaves');box.prop(p,'roughness')
            for k in E.LAYERS:
                cell=box.box()
                cell.prop(p,k+'_on')
                if getattr(p,k+'_on'):
                    row=cell.row(align=True);row.prop(p,k+'_gain');row.prop(p,k+'_scale')
                    cell.prop(p,k+'_seed')
            btn(box,'NOISE_RESET','重置六层噪声','LOOP_BACK')

        header,box=lay.panel('AC_light',default_closed=True)
        header.label(text='烘焙光照',icon='LIGHT_SUN')
        if box:
            row=box.row(align=True)
            row.prop(p,'light_preset',text='预设')
            btn(row,'LIGHT_PRESET_APPLY','应用','CHECKMARK')
            box.prop(p,'light_mode')
            if p.light_mode in ('HYBRID','PHYSICAL'):
                box.prop(p,'anisotropy')
            if p.light_mode=='HYBRID':
                box.prop(p,'hybrid_mix')
            row=box.row(align=True);row.prop(p,'azimuth');row.prop(p,'elevation')
            if ob:
                row=box.row(align=True);row.prop(sc,'ac_sun',text='');btn(row,'SUN','读取方向')
                box.prop(p,'follow_sun')
            box.prop(p,'light');box.prop(p,'bias')
            col=box.column(align=True)
            for k in E.LIGHT_FIELDS:col.prop(p,k)

        header,box=lay.panel('AC_color',default_closed=True)
        header.label(text='材质颜色',icon='MATERIAL')
        if box:
            box.prop(p,'palette');box.prop(p,'gain')
            if ob and not sc.ac_live:btn(box,'COLOR','更新配色 · 无需重烘')

        box=lay.box();box.label(text='OpenVDB 缓存',icon='FILE_VOLUME')
        auto=sc.ac_live and sc.ac_adaptive
        box.prop(p,'preview',text='过渡精度' if auto else '预览精度')
        if auto:box.prop(sc,'ac_refine')
        box.prop(p,'quality')
        row=box.row(align=True);row.prop(sc.ac_cloud,'folder',text='');btn(row,'FOLDER','','FILE_FOLDER')
        if not bpy.data.filepath and sc.ac_cloud.folder.startswith('//'):box.label(text='未保存工程将使用本地缓存')
        box.prop(sc.ac_cloud,'force')
        if ob:
            row=box.row(align=True);row.scale_y=1.45
            if not sc.ac_live or '失败' in live.preview.message:btn(row,'PREVIEW','更新预览','PLAY')
            btn(row,'SEQ_STILL','后台烘焙 VDB','RENDER_STILL')
            if sequence.job.status:box.label(text=sequence.job.status)
            row=box.row();row.enabled=p.stage=='BAKED'
            btn(row,'EXPORT','导出独立资产','ASSET_MANAGER')
        else:btn(box,'NEW','生成预览云','VOLUME_DATA')
        # Collapsible Cache Manager inside OpenVDB Cache box.
        sub=box.box()
        row=sub.row(align=True)
        row.prop(sc,'ac_open_cache',text='缓存管理',icon='TRIA_DOWN' if sc.ac_open_cache else 'TRIA_RIGHT',emboss=False)
        if sc.ac_open_cache:
            for line in (sc.ac_cache_summary or '点击扫描查看缓存占用').splitlines():
                sub.label(text=line)
            row=sub.row(align=True)
            btn(row,'CACHE_SCAN','扫描缓存','VIEWZOOM')
            btn(row,'CACHE_CLEAN','清理预览缓存','TRASH')
            btn(row,'CACHE_OPEN','','FILE_FOLDER')

        handoff.draw(lay,sc,btn)
        batch.draw(lay,sc,btn)
        # Bottom collapsible Cloud Sea Generator (always available even with no cloud selected).
        sp=sc.ac_cloud
        sea_box=lay.box()
        row=sea_box.row(align=True)
        row.prop(sc,'ac_open_sea',text='云海生成器',icon='TRIA_DOWN' if sc.ac_open_sea else 'TRIA_RIGHT',emboss=False)
        if sc.ac_open_sea:
            row=sea_box.row(align=True)
            row.prop(sp,'sea_weather',text='')
            btn(row,'SEA_DEFAULTS','默认','LOOP_BACK')
            col=sea_box.column(align=True)
            col.prop(sp,'sea_area')
            row=col.row(align=True);row.prop(sp,'sea_height');row.prop(sp,'sea_thickness')
            row=col.row(align=True);row.prop(sp,'sea_count');row.prop(sp,'sea_cluster')
            row=col.row(align=True);row.prop(sp,'sea_wind');row.prop(sp,'sea_seed')
            row=col.row(align=True);row.prop(sp,'sea_scale_min');row.prop(sp,'sea_scale_max')
            col.prop(sp,'sea_avoid_obj')
            row=col.row(align=True);row.prop(sp,'sea_avoid_margin');row.prop(sp,'sea_camera_avoid')
            weather.draw_sea(sea_box,sp,btn)
            sea_box.prop(sp,'sea_replace',text='替换当前图层')
            row=sea_box.row(align=True);row.scale_y=1.25
            btn(row,'SEA_GENERATE','生成云海','OUTLINER_OB_VOLUME')
            btn(row,'SEA_CLEAR','清空全部层','TRASH')

classes=(weather.AC_Region,AC_BoolItem,AC_Settings,AC_OT_action,AC_MT_devices,AC_PT_main,*art_recipe.classes)
def register():
    load_icons()
    for c in classes:bpy.utils.register_class(c)
    bpy.types.Scene.ac_cloud=Pointer(type=AC_Settings)
    bpy.types.Scene.ac_device_index=Int(name='CUDA 设备索引',min=0,default=0,options=set(),
        description='用于本场景的云预览与烘焙。0 为第一块 CUDA 设备，不更改渲染设备',update=live.device_changed)
    bpy.types.Object.ac_cloud=Pointer(type=AC_Settings)
    bpy.types.Scene.ac_sun=Pointer(name='太阳灯',type=bpy.types.Object,poll=sun_filter)
    bpy.types.Scene.ac_live=Bool(name='实时预览',description='编辑选中云或控制球后，短暂停顿即自动更新。高精度烘焙仍需手动执行',default=True)
    bpy.types.Scene.ac_original_tile=String(default='')
    bpy.types.Scene.ac_tile=String(default='')
    bpy.types.Scene.ac_adaptive=Bool(name='自适应',default=True,description='拖动时用轻量网格，停下后自动细化，手动烘焙优先')
    bpy.types.Scene.ac_refine=Enum(name='静置精度',items=levels([256,320,384]),default='320')
    bpy.types.Scene.ac_hide_source=Bool(name='转换后隐藏原物',default=True,description='同时隐藏当前视图和渲染中的原物，可在云面板恢复')
    bpy.types.Scene.ac_open_bool=Bool(name='布尔组合',default=False)
    bpy.types.Scene.ac_open_cache=Bool(name='缓存管理',default=False)
    bpy.types.Scene.ac_open_sea=Bool(name='云海生成器',default=False)
    bpy.types.Scene.ac_look_selection=Bool(name='预设与开关作用于选中云',default=False,
        description='点击天光预设或开关时一并处理所选云，跳过锁定光照的目标。滑块仅调整当前云')
    bpy.types.Scene.ac_cache_summary=String(name='缓存摘要',default='')
    bpy.types.Scene.ac_handoff_folder=String(name='交接目标上级目录',subtype='DIR_PATH',options={'SKIP_SAVE','PATH_SUPPORTS_BLEND_RELATIVE'})
    bpy.types.Scene.ac_handoff_summary=String(name='交接检查',options={'SKIP_SAVE'})
    batch.register()
    live.register()
    sequence.register()
def unregister():
    global _previews
    sequence.unregister()
    device.monitor.close()
    live.unregister()
    del bpy.types.Scene.ac_device_index
    batch.unregister()
    del bpy.types.Scene.ac_handoff_folder,bpy.types.Scene.ac_handoff_summary
    del bpy.types.Scene.ac_look_selection
    del bpy.types.Scene.ac_open_bool,bpy.types.Scene.ac_open_cache,bpy.types.Scene.ac_open_sea,bpy.types.Scene.ac_cache_summary
    del bpy.types.Scene.ac_adaptive,bpy.types.Scene.ac_refine,bpy.types.Scene.ac_hide_source
    del bpy.types.Scene.ac_live,bpy.types.Scene.ac_original_tile,bpy.types.Scene.ac_tile
    del bpy.types.Scene.ac_sun,bpy.types.Object.ac_cloud,bpy.types.Scene.ac_cloud
    for c in reversed(classes):bpy.utils.unregister_class(c)
    if _previews is not None:
        from bpy.utils import previews
        previews.remove(_previews);_previews=None
