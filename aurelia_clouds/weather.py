"""Artist controls. Only plain Python values cross the worker boundary."""
from contextlib import ExitStack
import math, random, json
import bpy
from bpy.props import (FloatProperty as F, FloatVectorProperty as Vec, IntProperty as I,
    BoolProperty as B, StringProperty as S, PointerProperty as P, EnumProperty as Enum,
    CollectionProperty as Collection)
from mathutils import Matrix,Vector
from . import presets

KINDS=('密度','侵蚀','风场','消散','排斥','细节')
CURVES=('密度','膨胀','侵蚀','风力','细节')
ONES=(1.,)*5
PROFILES={
    '原始':(ONES,)*5,
    '平底积云':((0,.95,1.1,.95,.18),(.84,1.04,1,.95,.74),(1.1,.8,.8,1,1.3),(.6,.75,1,1.2,1.45),(.6,.8,1,1.2,1.3)),
    '对流塔':((.22,.8,1,1.2,.46),(.68,.8,.82,1,1.12),(1,.8,.95,1.1,1.25),(.4,.6,1,1.45,1.7),(.7,.85,1,1.2,1.35)),
    '砧状云':((.1,.7,.95,1,.12),(.7,.66,.7,1.22,1.4),(.9,1,1,.87,1.3),(.3,.5,1,1.35,1.75),(.5,.7,.9,1,1.28)),
    '层积云':((.06,.92,1,.63,.03),(.92,1,1.06,1,.8),(.7,.85,1,1.15,1.25),(.8,.9,1,1.1,1.2),(.78,.85,1,1.1,1.2)),
    '轻雾':((.03,.42,.56,.3,.02),(1,1.08,1,.9,.8),(.72,.8,.92,1,1.12),(.75,.8,1,1.17,1.3),(.4,.57,.82,.94,1))}
# speed, drift, roll, growth, fade, rise, loop
MOVES={'飘移':(.9,1,0,0,0,0,False),'翻滚':(.35,0,1,0,0,0,True),
       '生长':(.32,0,.5,1,0,.12,False),'消散':(.45,.3,.62,0,.98,.1,False),
       '升腾':(.26,.1,.72,.45,0,.65,False),'无缝循环':(.65,.42,.83,.32,.14,.21,True)}
# category, shape, height, depth, noise, light, profile, motion, stretch, shear, opacity
ART={
 '春庭云海':('云海','Foothills_0',.77,1.2,'stylized','sunrise','层积云','无缝循环',.21,.17,.9),
 '盛夏积云':('积云','Peak_0',1.25,1,'default','noon','平底积云','翻滚',.06,.04,1.1),
 '天空之塔':('积云','Summit_1',2.3,.95,'cumulonimbus','sunset','对流塔','升腾',.04,.18,1.25),
 '暮色流云':('云带','Twilight_0',.64,.86,'cirrus','sunset','层积云','飘移',.46,.42,.68),
 '山岚薄雾':('云海','Veil_0',.51,1.2,'sculpted','sunrise','轻雾','飘移',.27,.17,.34),
 '远山云带':('云带','Ridge_0',.56,.85,'default','sunrise','层积云','飘移',.6,.2,.7),
 '雷暴之眼':('积云','Crown_0',1.36,1.3,'cumulonimbus','storm','砧状云','翻滚',.09,.32,1.65),
 '极境卷云':('云带','Spindles_0',.38,.8,'cirrus','noon','轻雾','飘移',.8,.55,.58),
 '梦境棉糖':('积云','Peak_1',1.16,1,'stylized','dream_pink','平底积云','无缝循环',.04,.06,.9),
 '破晓云隙':('云海','Rifts_0',.72,1.03,'broken','sunrise','层积云','消散',.15,.24,.88)}
def items(names):
    return [(k,k,'') for k in names]
def angle(name):
    return F(name=name,subtype='ANGLE',min=-math.pi,max=math.pi)
def obj(name):
    return P(name=name,type=bpy.types.Object)

class AC_Region(bpy.types.PropertyGroup):
    enabled:B(default=True,name='启用')
    target:obj('范围对象')
    kind:Enum(items=items(KINDS),name='作用')
    amount:F(name='强度',min=0,max=3,default=1.5)
    soft:F(name='柔边',min=.01,max=1,default=.55)
    direction:angle('方向')
    box:B(name='方盒',default=False)

WIND=('weather_on','wind_angle','wind_speed','stretch','shear','swirl','gust','response',
      'animate','motion','drift','roll','growth','fade','rise','loop','begin','end','height_style')+tuple('curve'+str(i) for i in range(5))
def properties(table,profiles):
    table.update(curve_tree=P(type=bpy.types.NodeTree),weather_on=B(name='启用风场与高度曲线'),wind_angle=angle('风向'),wind_object=obj('风向控制器'),
        wind_speed=F(name='风速',min=0,max=8,default=.65),
        stretch=F(name='顺风拉伸',min=0,max=1.5,default=.1),shear=F(name='高空风切',min=-1,max=1,default=.15),
        gust=F(name='局部湍流',min=0,max=2,default=.25),swirl=F(name='旋涡',min=-2,max=2,default=.24),
        response=Vec(name='分层风力',size=6,min=0,max=3,default=(.62,.7,.9,1.05,1.2,1.35)),
        height_style=Enum(name='高度配方',items=items(PROFILES)),curve_index=Enum(name='曲线',items=items(CURVES)),
        regions=Collection(type=AC_Region),region_index=I(name='移除编号',min=1,default=1),
        animate=B(name='时间轴演化'),motion=Enum(name='动画',items=items(MOVES),default='无缝循环'),
        drift=F(name='整体飘移',min=0,max=5,default=.42),roll=F(name='翻滚',min=0,max=4,default=.83),
        growth=F(name='生长',min=0,max=1),fade=F(name='消散',min=0,max=.99),
        rise=F(name='升腾速度',min=-5,max=5,default=.21),loop=B(name='无缝循环',default=True),
        begin=I(name='起始',default=1,min=1,max=99999),end=I(name='结束',default=250,min=2,max=99999),
        seq_res=Enum(name='序列精度',items=items(('64','96','128','160','192','256','320','384','512','768')),default='256'),
        seq_sample=Enum(name='输入采样',options=set(),default='FIXED',items=[
            ('FIXED','固定输入 · 快速','沿用 1.4 工作流。固定提交时的场景输入，只计算程序化演化'),
            ('SCENE','逐帧参数','读取关键帧参数、风向、影响器、控制球和跟随的太阳灯方向，保留模型快照'),
            ('DEFORM','逐帧模型','同时读取每帧评估后的源模型和已启用的布尔对象，适合形态键与修改器动画')]),
        resume=B(name='校验并跳过已有帧',default=True),
        art=Enum(name='艺术配方',items=items(ART)),category=Enum(name='分类',items=items(('全部','收藏','积云','云海','云带'))),
        query=S(name='搜索'),favorites=S(),clipboard=S(options={'SKIP_SAVE'}),
        held_palette=S(options={'HIDDEN'}),
        lock_shape=B(name='锁定造型'),lock_noise=B(name='锁定噪声'),lock_light=B(name='锁定光照'),lock_wind=B(name='锁定动态'),
        sea_distribution=Enum(name='分布',items=items(('自由','曲线','地表','区域'))),sea_path=obj('引导对象'),
        sea_spread=F(name='路径散布',default=3,min=0,max=200),sea_layer=I(name='图层',min=1,max=32,default=1),
        sea_frustum=B(name='优先镜头内'),sea_lock=B(name='固定种子',default=True),
        sea_motion=B(name='随风移动'),sea_speed=F(name='速度',min=0,max=10,default=.6),
        sea_lod_near=F(name='近景距离',default=75,min=5),sea_lod_mid=F(name='中景距离',default=150,min=10))
    for name,label in zip(('near','mid','far'),('近景','中景','远景')):
        table['sea_shape_'+name]=Enum(name=label,items=[('AUTO','天气默认','')]+profiles)
    for i,label in enumerate(CURVES):
        table['curve'+str(i)]=Vec(name=label,size=5,default=ONES,min=.25 if i==1 else 0,max=1.6 if i==1 else 2)

def regions(p,ob):
    result=[]
    if ob is None:return result
    for it in p.regions:
        obj=it.target
        if not it.enabled or not obj or obj==ob:continue
        if obj.type=='EMPTY':
            center=Vector()
            half=[obj.empty_display_size]*3
        else:
            center=sum((Vector(c) for c in obj.bound_box),Vector())/8
            half=[max(abs(c[i]-center[i]) for c in obj.bound_box) for i in range(3)]
        m=Matrix.Diagonal([1/max(.001,h) for h in half]+[1]) @ Matrix.Translation(-center) @ obj.matrix_world.inverted_safe() @ ob.matrix_world
        result.append([round(v,6) for row in list(m)[:3] for v in row]+
                      [KINDS.index(it.kind),it.amount,it.soft,int(it.box),math.cos(it.direction),math.sin(it.direction)])
    return result[:8]

def clear_graph(p):
    tree=p.curve_tree
    if tree:
        p.curve_tree=None
        if not tree.users and not tree.library and tree.get('ac_height_curves'):
            bpy.data.node_groups.remove(tree)

def make_graph(p,points=None):
    clear_graph(p)
    tree=bpy.data.node_groups.new('.re-cloud Height','ShaderNodeTree')
    tree['ac_height_curves']=True
    p.curve_tree=tree
    for i,name in enumerate(CURVES):
        node=tree.nodes.new('ShaderNodeFloatCurve')
        node.name=name
        node.location=(i*320,0)
        m=node.mapping
        m.initialize()
        m.clip_max_y=1.6 if i==1 else 2.
        m.clip_min_y=.25 if i==1 else 0.
        line=m.curves[0]
        coords=points[i] if points else [(j/4,y,'AUTO_CLAMPED') for j,y in enumerate(getattr(p,'curve'+str(i)))]
        line.points[0].location=coords[0][:2]
        line.points[1].location=coords[-1][:2]
        for x,y,_ in coords[1:-1]:line.points.new(x,y)
        m.update()
        for pt,(_,_,style) in zip(line.points,coords):pt.handle_type=style
        m.update()

def graph_points(p):
    if p.curve_tree:
        return [[(*pt.location,pt.handle_type) for pt in p.curve_tree.nodes[k].mapping.curves[0].points] for k in CURVES]

def sampled_curves(p):
    if not p.curve_tree:return [list(getattr(p,'curve'+str(i))) for i in range(5)]
    out=[]
    for i,k in enumerate(CURVES):
        node=p.curve_tree.nodes.get(k)
        if not node or node.type!='CURVE_FLOAT':
            raise ValueError('高度曲线节点缺失，请重新应用曲线配方')
        m=node.mapping
        m.initialize()
        lo,hi=(.25,1.6) if i==1 else (0.,2.)
        out.append([round(min(hi,max(lo,m.evaluate(m.curves[0],j/32))),6) for j in range(33)])
    return out

def capture(p,ob,sc,frame=None):
    if not p.weather_on:return None
    angle=p.wind_angle
    if p.wind_object and ob:
        v=ob.matrix_world.to_3x3().inverted_safe() @ (p.wind_object.matrix_world.to_quaternion() @ Vector((0,0,1)))
        if v.xy.length>.0001:angle=math.atan2(v.y,v.x)
    count=max(2,p.end-p.begin+1)
    steps=count if p.loop else count-1
    tick=(sc.frame_current if frame is None else frame)-p.begin
    phase=(tick%steps if p.loop else min(steps,max(0,tick)))/steps if p.animate else 0.
    return dict(dir=[math.cos(angle),math.sin(angle)],stretch=p.stretch,shear=p.shear*64,swirl=p.swirl,turbulence=p.gust,
        speed=p.wind_speed,drift=p.drift,rise=p.rise,roll=p.roll,growth=p.growth,fade=p.fade,
        duration=steps*sc.render.fps_base/sc.render.fps,phase=phase,loop=p.loop,
        curves=sampled_curves(p),response=list(p.response),regions=regions(p,ob))

def apply_height(p):
    clear_graph(p)
    p.weather_on=True
    for i,arr in enumerate(PROFILES[p.height_style]):setattr(p,'curve'+str(i),arr)

def apply_motion(p):
    p.animate=p.weather_on=True
    p.wind_speed,p.drift,p.roll,p.growth,p.fade,p.rise,p.loop=MOVES[p.motion]

def apply_art(p):
    _,shape,h,d,noise,light,style,motion,stretch,shear,density=ART[p.art]
    if not p.lock_shape:
        if not p.outline and not p.edited:p.profile,p.height,p.depth=shape,h,d
        p.density=density
    if not p.lock_noise:
        p.noise_preset=noise
        presets.apply_noise_preset(p,noise)
    if not p.lock_light:
        p.light_preset=light
        presets.apply_light_preset(p,light)
    if not p.lock_wind:
        p.height_style,p.motion,p.stretch,p.shear=style,motion,stretch,shear
        p.swirl=1.25 if light=='storm' else .18
        apply_height(p)
        apply_motion(p)


def group_fields():
    from . import engine, atmosphere
    return dict(shape=('profile','width','depth','height','seed','density'),
                noise=('turbulence','erosion','noise_preset')+engine.NOISE_FIELDS,
                light=('azimuth','elevation','light','bias','palette','gain','light_mode','anisotropy','hybrid_mix','light_preset')+engine.LIGHT_FIELDS+atmosphere.FIELDS,
                wind=WIND)

def copy_settings(p):
    return dict(graph=graph_points(p)) | {k:list(getattr(p,k)) if k in ('response','haze_color') or k.startswith('curve') else getattr(p,k)
            for fields in group_fields().values() for k in fields}

def paste(p,values):
    for group,fields in group_fields().items():
        if getattr(p,'lock_'+group):continue
        if group=='wind':
            if values.get('graph'):make_graph(p,values['graph'])
            else:clear_graph(p)
        for k in fields:
            if k in values and not (k in ('profile','width','depth','height') and (p.outline or p.edited)):
                setattr(p,k,values[k])

def _value(p, key):
    value = getattr(p, key)
    return tuple(value) if getattr(p.bl_rna.properties[key], 'is_array', False) else value


def _release_stage(owner):
    clear_graph(owner.ac_cloud)
    bpy.data.objects.remove(owner, do_unlink=False)


def _stage_shader(tx, prepared, ob, candidate):
    from . import atmosphere, material, paint_signature
    if not ob or candidate.lock_light:
        return None
    mat = ob.active_material
    enabled = bool(atmosphere.signature(candidate))
    nodes = atmosphere._validate(ob, enabled, allow_recovery=False)
    if bool(nodes) != bool(mat.get(atmosphere.MARKER)):
        raise ValueError('天光云影标记与材质节点不一致')
    if candidate.light_mode != 'BAKED' and not mat.node_tree.nodes.get('AC ModeMix'):
        raise ValueError('请先更新旧云的混合光照材质')
    token = paint_signature(candidate)
    palette = material._resolve_palette(candidate)
    applied = ob.ac_cloud.held_palette or material._resolve_palette(ob.ac_cloud)
    changed_palette = palette != applied
    if candidate.painted == token and not changed_palette and enabled == bool(nodes):
        return None
    # Keep user wiring, including the original color input underneath a look.
    # Share copies only when the same original shader needs the same edits.
    key = (mat, token, palette, candidate.painted, changed_palette)
    if key not in prepared:
        local = mat.copy()
        tx.callback(bpy.data.materials.remove, local)
        if changed_palette:
            material.paint(local, candidate)
        else:
            material.refresh(local, candidate)
        local['ac_recipe_copy'] = True
        prepared[key] = local
    candidate.painted = token
    return prepared[key]


def _prepare(stage, tx, prepared, ob, p, data, art):
    # Use the real RNA field types, precision and range checks, without
    # disturbing the target or releasing its original curve datablock.
    owner = bpy.data.objects.new('.re-cloud staging', None)
    stage.callback(_release_stage, owner)
    candidate = owner.ac_cloud
    groups = group_fields()
    keys = []
    for group, fields in groups.items():
        locked = getattr(p, 'lock_'+group)
        setattr(candidate, 'lock_'+group, locked)
        for k in fields:
            setattr(candidate, k, _value(p, k))
        if not locked:
            keys.extend(fields)
    candidate.outline, candidate.edited = p.outline, p.edited
    candidate.painted = p.painted
    if art:
        candidate.art = art
        apply_art(candidate)
        keys.append('art')
    else:
        paste(candidate, data)
    if not candidate.lock_wind:
        keys.append('curve_tree')
    # A locked light can retain the original AUTO shader while its profile
    # changes. Remember the applied palette until the first unlocked sync.
    if ob and (p.held_palette or (candidate.lock_light and p.palette == 'AUTO')):
        from .material import _resolve_palette
        applied = p.held_palette or _resolve_palette(p)
        if candidate.lock_light and applied != _resolve_palette(candidate):
            candidate.held_palette = applied
        keys.append('held_palette')
    shader = _stage_shader(tx, prepared, ob, candidate)
    if shader:
        keys.append('painted')
    return ob, p, {k: _value(candidate, k) for k in keys}, shader


def _commit(tx, ob, p, values, shader):
    for key, value in values.items():
        old = _value(p, key)
        if old == value:
            continue
        if p.is_property_set(key):
            tx.callback(setattr, p, key, old)
        else:
            tx.callback(p.property_unset, key)
        setattr(p, key, value)
    if shader:
        slot = ob.material_slots[ob.active_material_index]
        if slot.link == 'DATA' and ob.data.users > 1:
            tx.callback(setattr, slot, 'link', 'DATA')
            slot.link = 'OBJECT'
        tx.callback(setattr, slot, 'material', slot.material)
        slot.material = shader
        tx.callback(setattr, ob, 'visible_shadow', ob.visible_shadow)
        ob.visible_shadow = p.light_mode != 'BAKED'


def _apply_targets(ctx, targets, *, data=None, art=None):
    prepared, plans = {}, []
    old_trees, old_materials = set(), set()
    with ExitStack() as stage, ExitStack() as tx:
        for ob in targets:
            owner = ob or ctx.scene
            if owner.library or (ob and ob.data.library):
                raise ValueError('请先本地化云对象或场景')
            p = owner.ac_cloud
            try:
                plan = _prepare(stage, tx, prepared, ob, p, data, art)
            except (ValueError, TypeError, RuntimeError) as exc:
                raise ValueError(f'「{owner.name}」无法应用配方 · {exc}') from exc
            plans.append(plan)
            if p.curve_tree and not p.lock_wind:
                old_trees.add(p.curve_tree)
            if plan[3] and ob.active_material.get('ac_recipe_copy'):
                old_materials.add(ob.active_material)
        for plan in plans:
            _commit(tx, *plan)
        tx.pop_all()
    # No earlier removal is safe. A later target can still fail to bind.
    for tree in old_trees:
        if not tree.users and not tree.library and tree.get('ac_height_curves'):
            bpy.data.node_groups.remove(tree, do_unlink=False)
    for mat in old_materials:
        if not mat.users and not mat.library:
            bpy.data.materials.remove(mat, do_unlink=False)


def action(ctx,ob,p,code):
    sc=ctx.scene
    sp=sc.ac_cloud
    if code.startswith('ART_'):
        _apply_targets(ctx, [ob], art=code[4:])
        return p.art
    if code=='FX_FAV':
        fav=set(sp.favorites.split('|'))-{''}
        fav.symmetric_difference_update([p.art])
        sp.favorites='|'.join(sorted(fav))
        return '已更新本工程收藏'
    if code=='FX_COPY':
        sp.clipboard=json.dumps(copy_settings(p))
        return '已复制参数'
    if code in ('FX_PASTE','FX_BATCH'):
        batch=code=='FX_BATCH'
        if not batch and not sp.clipboard:raise ValueError('请先复制参数')
        data=copy_settings(p) if batch else json.loads(sp.clipboard)
        targets=[o for o in ctx.selected_objects if o!=ob and o.type=='VOLUME' and o.ac_cloud.is_cloud
                 and not o.library and not o.data.library and not o.data.is_sequence] if batch else [ob]
        if not targets:raise ValueError('请加选要同步的静态云')
        _apply_targets(ctx, targets, data=data)
        return f'已同步 {len(targets)} 组参数，选中后刷新体积'
    if code=='FX_DICE':
        if not p.lock_shape:
            p.seed=random.randrange(99999)
            if not p.outline and not p.edited:p.height=random.uniform(.65,1.45)
        if not p.lock_noise:
            p.erosion=random.uniform(.65,1.45)
            p.turbulence=random.uniform(.65,1.3)
        if not p.lock_light:p.azimuth=random.uniform(-math.pi,math.pi)
        if not p.lock_wind:p.wind_angle=random.uniform(-math.pi,math.pi)
        return '已随机变化未锁定参数'
    if code=='FX_GRAPH':
        if p.curve_tree:
            for i,values in enumerate(sampled_curves(p)):setattr(p,'curve'+str(i),values[::8])
            clear_graph(p)
            return '已转换成五点曲线'
        make_graph(p)
        p.weather_on=True
        return '已开启自由曲线'
    if code=='FX_HEIGHT':
        apply_height(p)
        return p.height_style
    if code=='FX_MOTION':
        apply_motion(p)
        return p.motion
    if code=='FX_RANGE':
        if p.end<=p.begin:raise ValueError('结束帧须大于起始帧')
        sc.frame_start,sc.frame_end=p.begin,p.end
        sc.frame_set(p.begin)
        return '时间轴已匹配动画区间'
    if code=='FX_LIVE':
        p.weather_on=p.animate=sc.ac_live=True
        if ob and ob.data.is_sequence:
            from . import generate
            generate(ctx,ob,True)
        if ctx.screen and not ctx.screen.is_animation_playing and not bpy.app.background:
            bpy.ops.screen.animation_play()
        return '动态预览已启用'
    if not ob:raise ValueError('请先新建或选中一朵云')
    if code=='FX_REMOVE':
        if not p.regions or p.region_index>len(p.regions):raise ValueError('请指定有效编号')
        p.regions.remove(p.region_index-1)
        p.region_index=max(1,len(p.regions))
        return '已解除影响器，保留场景对象'
    if code in ('FX_WIND','FX_ADD'):
        arrow=code=='FX_WIND'
        if not arrow and len(p.regions)>=8:raise ValueError('单朵云最多 8 个局部影响器')
        target=bpy.data.objects.new('风向 · 旋转 Z 轴' if arrow else '云体影响范围',None)
        ob.users_collection[0].objects.link(target)
        target.parent=ob
        target.empty_display_type='SINGLE_ARROW' if arrow else 'SPHERE'
        target.show_in_front=True
        target.empty_display_size=(p.mesh_span if p.outline else p.width)*.25
        if arrow:
            target.rotation_euler=(0,math.pi/2,p.wind_angle)
            p.wind_object=target
        else:
            item=p.regions.add()
            item.target=target
            p.region_index=len(p.regions)
        p.weather_on=True
        return '已添加 '+target.name
    raise ValueError(code)

def draw_art(lay,sp,p,btn):
    h,box=lay.panel('AC_art14',default_closed=True)
    h.label(text='艺术配方与批量编辑',icon='PRESET')
    if not box:return
    row=box.row(align=True)
    row.prop(sp,'category',text='')
    row.prop(sp,'query',text='',icon='VIEWZOOM',placeholder='搜索')
    fav=sp.favorites.split('|')
    grid=box.grid_flow(columns=2,align=True)
    for name,values in ART.items():
        if sp.query not in name or (sp.category not in ('全部',values[0]) and not (sp.category=='收藏' and name in fav)):continue
        btn(grid,'ART_'+name,name,'SOLO_ON' if name in fav else 'NONE',p.art==name)
    btn(box,'FX_FAV',('取消收藏 · ' if p.art in fav else '收藏 · ')+p.art)
    row=box.row(align=True)
    for key,label in zip(group_fields(),('造型','噪声','光照','动态')):
        row.prop(p,'lock_'+key,icon='LOCKED' if getattr(p,'lock_'+key) else 'UNLOCKED',text=label,toggle=True)
    row=box.row(align=True)
    for key,title in [('COPY','复制'),('PASTE','粘贴'),('DICE','随机'),('BATCH','同步至选中')]:btn(row,'FX_'+key,title)

def draw_weather(lay,p,ob,btn):
    from . import sequence
    h,box=lay.panel('AC_wind14',default_closed=True)
    h.label(text='风场与高度曲线',icon='FORCE_WIND')
    if box:
        box.prop(p,'weather_on')
        col=box.column(align=True)
        col.enabled=p.weather_on
        if ob:
            row=col.row(align=True)
            row.prop(p,'wind_object',text='')
            btn(row,'FX_WIND','方向箭头','ADD')
        if not p.wind_object:col.prop(p,'wind_angle')
        for k in ('wind_speed','stretch','shear','swirl','gust'):col.prop(p,k,slider=True)
        grid=col.grid_flow(columns=2,align=True)
        for i,label in enumerate(('扭曲','大形','翻卷','胞状','边缘','微细')):
            grid.prop(p,'response',index=i,text=label)
        row=box.row(align=True)
        row.prop(p,'height_style',text='')
        btn(row,'FX_HEIGHT','应用曲线')
        row=box.row(align=True)
        row.prop(p,'curve_index',text='')
        btn(row,'FX_GRAPH','转成五点' if p.curve_tree else '自由编辑')
        if p.curve_tree:
            node=p.curve_tree.nodes.get(p.curve_index)
            if node and node.type=='CURVE_FLOAT':
                box.template_curve_mapping(node,'mapping',type='NONE')
                box.label(text='左侧为云底 · 右侧为云顶')
            else:box.label(text='曲线缺失，请重新应用配方')
        else:
            col=box.column(align=True)
            for i in reversed(range(5)):
                col.prop(p,'curve'+str(CURVES.index(p.curve_index)),index=i,text=('云底','25%','50%','75%','云顶')[i],slider=True)
        if ob:
            btn(box,'FX_ADD','添加局部影响器','ADD')
            for i,r in enumerate(p.regions,1):
                cell=box.box()
                row=cell.row(align=True)
                row.prop(r,'enabled',text=str(i))
                row.prop(r,'target',text='')
                row.prop(r,'kind',text='')
                row=cell.row(align=True)
                row.prop(r,'amount')
                row.prop(r,'soft')
                row.prop(r,'box')
                if r.kind=='风场':cell.prop(r,'direction')
            if p.regions:
                row=box.row(align=True)
                row.prop(p,'region_index')
                btn(row,'FX_REMOVE','解除')
    h,box=lay.panel('AC_sequence14',default_closed=True)
    h.label(text='动态云与 VDB 序列',icon='TIME')
    if box:
        row=box.row(align=True)
        row.prop(p,'motion',text='')
        btn(row,'FX_MOTION','应用动画')
        row=box.row()
        row.prop(p,'animate')
        row.prop(p,'loop')
        if not p.weather_on:box.label(text='请开启风场或应用动画配方',icon='INFO')
        for k in ('drift','roll','growth','fade','rise'):box.prop(p,k,slider=True)
        row=box.row(align=True)
        row.prop(p,'begin')
        row.prop(p,'end')
        btn(box,'FX_RANGE','将场景时间轴设为此区间')
        box.prop(p,'seq_res')
        box.prop(p,'seq_sample')
        if p.seq_sample!='FIXED':
            box.label(text='暂停播放后采样 · 自动恢复当前帧',icon='TIME')
            if p.seq_sample=='DEFORM' and not (p.outline and p.source):
                box.label(text='请先选择带源模型的模型云',icon='ERROR')
            if p.loop:box.label(text='外部动画需自行首尾衔接',icon='INFO')
        box.prop(p,'resume')
        if ob:
            row=box.row(align=True)
            btn(row,'FX_LIVE','动态预览','PLAY')
            btn(row,'SEQ_ESTIMATE','估算')
            row=box.row(align=True)
            btn(row,'SEQ_START','烘焙序列','RENDER_ANIMATION')
            btn(row,'SEQ_LOAD','校验载入','IMPORT')
            if ob.data.is_sequence:btn(box,'PREVIEW','返回单帧编辑')
            from . import versions
            versions.draw(box,ob,btn)
        if sequence.job.status:box.label(text=sequence.job.status)

def draw_sea(box,p,btn):
    row=box.row(align=True)
    row.prop(p,'sea_layer')
    btn(row,'SEA_READ','读取图层')
    box.prop(p,'sea_distribution')
    if p.sea_distribution!='自由':
        box.prop(p,'sea_path')
        if p.sea_distribution=='曲线':box.prop(p,'sea_spread')
    row=box.row()
    row.prop(p,'sea_lock')
    row.prop(p,'sea_frustum')
    row=box.row()
    row.prop(p,'sea_motion')
    if p.sea_motion:row.prop(p,'sea_speed')
    row=box.row(align=True)
    row.prop(p,'sea_lod_near')
    row.prop(p,'sea_lod_mid')
    for k in ('near','mid','far'):box.prop(p,'sea_shape_'+k)
    btn(box,'SEA_LOCAL','仅重新分布选中的云')
