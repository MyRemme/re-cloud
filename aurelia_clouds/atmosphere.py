"""Non-destructive height shading and camera-distance haze for native VDB playback."""
from collections import defaultdict

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty


# (caption, linear sky tint, height shading, tone contrast, highlight scale,
#  atmosphere, sRGB shadow-to-light stops, linear luminance multipliers)
STYLES = {
    'EMBER': ('熔金晚霞', (1.36,.56,.43), .48, 1.05, 1., .79,
              '253555 485181 8C7298 E79078 FFB263 FFD185 FFF3CC',
              (.58,.67,.74,.91,1.37,2.35,4.4)),
    'AZURE': ('晴空映雪', (.53, .91, 1.48), .51, 1.08, .92, .86,
              '173454 33567E 7496BE B7D4EA E7F7FF FFFAF0 FFFCEC',
              (.53,.60,.78,.92,1.25,1.85,2.92)),
    'LILAC': ('紫暮余晖', (.68,.43,.87), .43, 1.05, 1., .74,
              '30315A 51527B 8D759F CC8CAE FFB893 FFD18A FFF1BE',
              (.58,.71,.79,.94,1.34,2.14,3.68)),
    'JADE': ('雨后青岚', (.33,.6,.68), .41, 1.03, .95, .84,
             '1B3742 375A67 608393 90ACB0 C3D9CD F3E8C8 FFF7D6',
             (.45,.63,.76,.95,1.38,2.02,3.23)),
}
FIELDS = ('look_on','look_style','look_mix','look_fast','look_shadow','look_contrast','look_peak',
          'haze_amount','haze_start','haze_span','haze_color','look_detail')
PREFIX = 'AC16 '
MARKER = 'ac_tone_v16'
KEYS = ('Grade','Coordinates','Height','Shade','Tone','Eye','Mist','HazeDelta','Air','Delta','Blend')


def properties(table):
    table.update(
        look_on=BoolProperty(name='启用天光云影', description='在预烘焙部分叠加高度着色和相机距离雾色，无需重烘'),
        look_style=EnumProperty(name='光色', items=[(k,s[0],'') for k,s in STYLES.items()]),
        look_mix=FloatProperty(name='效果混合', subtype='FACTOR', min=0, max=1, default=1),
        look_fast=BoolProperty(name='轻量 · 仅色带', description='跳过高度和距离计算，保留高光与对比设置'),
        look_detail=FloatProperty(name='透光与层次', subtype='FACTOR', min=0, max=1, default=0,
            description='突出受光云缘和中间调细节，减轻中景雾色。设为 0 恢复原有光色，无需重烘'),
        look_shadow=FloatProperty(name='云底渐暗', subtype='FACTOR', min=0, max=1, default=.48),
        look_contrast=FloatProperty(name='明暗对比', min=.35, max=2., default=1.05),
        look_peak=FloatProperty(name='高光亮度', min=.1, max=3., default=1.),
        haze_amount=FloatProperty(name='远景雾量', min=0, max=1, default=.79, subtype='FACTOR'),
        haze_start=FloatProperty(name='起雾距离', min=0., soft_max=500., default=40., subtype='DISTANCE'),
        haze_span=FloatProperty(name='过渡距离', min=.01, soft_max=1000., default=181., subtype='DISTANCE'),
        haze_color=FloatVectorProperty(name='远景雾色', size=3, subtype='COLOR', min=0., soft_max=1.,
                                      default=STYLES['EMBER'][1]))


def signature(p):
    if not getattr(p,'look_on',False) or p.look_mix==0 or p.light_mode=='PHYSICAL':
        return ()
    settings = (p.look_style,p.look_mix,p.look_contrast,p.look_peak)
    if p.look_fast:
        return settings
    # Leave every legacy signature, including ramp-only, byte-identical.
    detail = getattr(p, 'look_detail', 0.)
    if detail:
        settings += ('detail', detail)
    if not p.haze_amount:
        return settings+(p.look_shadow,)
    return settings+(p.look_shadow,p.haze_amount,p.haze_start,p.haze_span,tuple(p.haze_color))


def preset(p, key):
    if key not in STYLES:
        raise ValueError('未知光色配方')
    _, color, shadow, contrast, peak, fog, _, _ = STYLES[key]
    p.look_style = key
    p.look_shadow, p.look_contrast, p.look_peak = shadow, contrast, peak
    p.haze_color, p.haze_amount = color, fog
    p.look_mix = 1
    p.look_on = True


def _managed(tree):
    nodes = {}
    for node in tree.nodes:
        key = node.get(MARKER)
        if key not in KEYS:
            continue
        if key in nodes:
            raise ValueError(f'天光云影标记 {key} 重复（{nodes[key].name}、{node.name}），请先检查并移除重复标记')
        nodes[key] = node
    return nodes


def _check_links(nodes, socket):
    if (nodes.keys()!=set(KEYS)
            or len(nodes['Grade'].color_ramp.elements)!=7
            or not socket.is_linked or socket.links[0].from_node not in nodes.values()
            or not nodes['Blend'].inputs[2].is_linked):
        raise ValueError('天光云影节点已被修改，请先关闭效果再重新应用')


def validate_material(mat, p, *, enabled=None, allow_recovery=True):
    """Check before copying datablocks, changing parameters or writing shader inputs."""
    if enabled is None:
        enabled = bool(signature(p))
    tree = mat.node_tree
    nodes = _managed(tree)
    # Only the active cloud may repair an incomplete graph by switching off.
    # A batch operation should leave damaged targets for the artist to inspect.
    if not enabled and (allow_recovery or not (nodes or mat.get(MARKER))):
        return nodes
    em = tree.nodes.get('AC BakedEm')
    sun = tree.nodes.get('AC Sunlight')
    if not em or not em.inputs[0].is_linked or not sun or not sun.outputs.get('Fac'):
        raise ValueError('云材质缺少预烘焙节点或连接')
    if nodes or mat.get(MARKER):
        _check_links(nodes,em.inputs[0])
    elif any(tree.nodes.get(PREFIX+key) for key in KEYS):
        raise ValueError('天光云影节点名称被占用，请检查云材质')
    return nodes


def _unlink(tree, nodes, socket):
    # Only restore the edge we inserted. Leave artist rewiring elsewhere untouched.
    if socket and (not socket.is_linked or socket.links[0].from_node in nodes.values()):
        for key,i in (('Blend',2),('Delta',1)):
            if key in nodes and nodes[key].inputs[i].is_linked:
                tree.links.new(nodes[key].inputs[i].links[0].from_socket,socket)
                break
        else:
            if tree.nodes.get('AC Color'):
                tree.links.new(tree.nodes['AC Color'].outputs[0],socket)
    for node in nodes.values():
        tree.nodes.remove(node)


def _build(tree, socket):
    original = socket.links[0].from_socket
    signal = tree.nodes['AC Sunlight']
    nodes = {}
    def add(key, kind, label, x, y):
        node = tree.nodes.new('ShaderNode'+kind)
        nodes[key] = node
        node.name = PREFIX+key
        node.label = label
        node[MARKER] = key
        node.location = (x,y)
        return node
    link = tree.links.new
    try:
        grade = add('Grade','ValToRGB','天光色带',-1190,1270)
        grade.width = 225
        for pos in (.15,.31,.47,.64,.81):
            grade.color_ramp.elements.new(pos)
        link(signal.outputs['Fac'], grade.inputs[0])
        coord = add('Coordinates','TexCoord','网格局部坐标',-1670,940)
        split = add('Height','SeparateXYZ','云内高度',-1470,940)
        link(coord.outputs['Generated'],split.inputs[0])
        shade = add('Shade','MapRange','云底透光',-1190,910)
        shade.clamp = True
        shade.interpolation_type = 'SMOOTHSTEP'
        shade.inputs[1].default_value = .06
        shade.inputs[2].default_value = .92
        shade.inputs[4].default_value = 1.
        link(split.outputs[2],shade.inputs[0])
        # A legacy MixRGB on the volume path crashes Cycles 5.2.2 during
        # optimize_volume_output. Use vector scale and fused a + t * (b - a).
        tone = add('Tone','VectorMath','云底渐暗',-902,1260)
        tone.operation = 'SCALE'
        link(grade.outputs[0],tone.inputs[0])
        link(shade.outputs[0],tone.inputs[3])
        eye = add('Eye','CameraData','相机距离',-897,910)
        mist = add('Mist','MapRange','远景过渡',-671,915)
        mist.clamp = True
        mist.interpolation_type = 'SMOOTHSTEP'
        mist.inputs[3].default_value = 0.
        link(eye.outputs['View Distance'],mist.inputs[0])
        haze_delta = add('HazeDelta','VectorMath','雾色差',-686,1260)
        haze_delta.operation = 'SUBTRACT'
        link(tone.outputs[0],haze_delta.inputs[1])
        air = add('Air','VectorMath','远景雾色',-477,1260)
        air.operation = 'MULTIPLY_ADD'
        link(haze_delta.outputs[0],air.inputs[0])
        link(mist.outputs[0],air.inputs[1])
        link(tone.outputs[0],air.inputs[2])
        delta = add('Delta','VectorMath','原色差',-268,1260)
        delta.operation = 'SUBTRACT'
        link(air.outputs[0],delta.inputs[0])
        link(original,delta.inputs[1])
        blend = add('Blend','VectorMath','天光云影 · 混合',-60,1100)
        blend.operation = 'MULTIPLY_ADD'
        link(delta.outputs[0],blend.inputs[0])
        link(original,blend.inputs[2])
        link(blend.outputs[0],socket)
        return nodes
    except Exception:
        _unlink(tree,nodes,socket)
        raise


def paint(mat, p):
    from .material import linear
    tree = mat.node_tree
    enabled = bool(signature(p))
    if not enabled and not mat.get(MARKER):
        return
    nodes = validate_material(mat,p,enabled=enabled)
    em = tree.nodes.get('AC BakedEm')
    socket = em.inputs[0] if em else None
    if not enabled:
        _unlink(tree,nodes,socket)
        if MARKER in mat:del mat[MARKER]
        return
    if not nodes:
        nodes = _build(tree,socket)
        mat[MARKER] = True
    _,_,_,_,_,_,colors,gains = STYLES[p.look_style]
    detail = 0. if p.look_fast else getattr(p, 'look_detail', 0.)
    stops = nodes['Grade'].color_ramp.elements
    for i,(el,code,gain) in enumerate(zip(stops,colors.split(),gains)):
        factor=(.5+.5*p.look_peak) if i==4 else p.look_peak if i>4 else 1.
        # Lift the lit shoulder without raising the peak or the black point.
        if detail:
            factor *= 1. + detail * (0., 0., 0., .06, .28, .14, 0.)[i]
        el.color=linear(code,gain*factor*p.gain)
    # Move stops in a safe order without crossing a neighbor.
    def position(x):
        pivot = .45
        if p.look_contrast>=1.:
            return pivot+(x-pivot)/p.look_contrast
        # Keep both ends in gamut at low contrast, with no coincident stops.
        edge = 0. if x<pivot else 1.
        ratio = (x-edge)/(pivot-edge)
        return edge+(pivot-edge)*ratio**(1./p.look_contrast)
    positions = [position(x) for x in (0.,.19,.35,.51,.68,.83,1.)]
    if detail:
        # Compress only the inner part of the sunlight ramp. The endpoints
        # stay fixed and the derivative stays positive at every strength.
        lo, span = positions[1], positions[5] - positions[1]
        for index in (2, 3, 4):
            t = (positions[index] - lo) / span
            positions[index] -= .34 * detail * span * t * (1.-t) * (2.*t-1.)
    for i in range(6,-1,-1):
        if positions[i]>stops[i].position:stops[i].position=positions[i]
    for i,pos in enumerate(positions):
        stops[i].position=pos
    nodes['Shade'].inputs[3].default_value=1.-p.look_shadow
    mist=nodes['Mist']
    # Reduce middle-distance washout while keeping the far tint and endpoint.
    mist.inputs[1].default_value=p.haze_start + .024*detail*p.haze_span
    mist.inputs[2].default_value=p.haze_start+p.haze_span
    mist.inputs[4].default_value=p.haze_amount
    nodes['HazeDelta'].inputs[0].default_value=tuple(p.haze_color)
    nodes['Blend'].inputs[1].default_value=(p.look_mix,)*3

    # Bypass unused branches at the output so Cycles can eliminate them
    # entirely, including the camera and coordinate reads in ramp-only mode.
    def connect(src, dest):
        if not dest.is_linked or dest.links[0].from_node!=src:
            tree.links.new(src.outputs[0],dest)
    color = nodes['Grade'] if p.look_fast or not p.look_shadow else nodes['Tone']
    if not p.look_fast and p.haze_amount:
        connect(color,nodes['HazeDelta'].inputs[1])
        connect(color,nodes['Air'].inputs[2])
        color = nodes['Air']
    connect(color,nodes['Delta'].inputs[0])
    connect(nodes['Blend'] if p.look_mix<1. else color,socket)


def copy_fields(source, dest):
    for key in FIELDS:
        value = getattr(source,key)
        setattr(dest,key,tuple(value) if key=='haze_color' else value)


def _validate(ob, enabled, *, allow_recovery=True):
    mat = ob.active_material
    if not mat or not mat.node_tree or not mat.node_tree.nodes.get('AC Color'):
        raise ValueError('找不到原有云体色带')
    nodes = validate_material(mat,ob.ac_cloud,enabled=enabled,allow_recovery=allow_recovery)
    if enabled and ob.ac_cloud.light_mode=='HYBRID' and not mat.node_tree.nodes.get('AC ModeMix'):
        raise ValueError('请先更新旧云的混合光照材质')
    return nodes


def _paint_groups(targets):
    """Keep shared VDB prototypes and materials when every user is selected."""
    from . import live, material, paint_signature
    volumes = defaultdict(list)
    materials = defaultdict(list)
    for ob in targets:
        p = ob.ac_cloud
        token = paint_signature(p)
        if p.painted==token and bool(ob.active_material.get(MARKER))==bool(signature(p)):
            continue
        key = (ob.active_material,token,material._resolve_palette(p))
        slot = ob.active_material_index
        if ob.material_slots[slot].link=='OBJECT':
            materials[key].append([ob])
        else:
            volumes[(ob.data,slot,key)].append(ob)

    # A volume has one data-linked slot per material, even if there are
    # many object users. Isolate a subset once, never once per instance.
    for (volume,slot,key),objects in volumes.items():
        if volume.users>len(objects):
            local = volume.copy()
            for ob in objects:
                live.preview.isolate(ob, local)
        materials[key].append(objects)
    for (mat,token,_),groups in materials.items():
        if mat.library or mat.users>len(groups):
            mat = mat.copy()
            for objects in groups:
                objects[0].active_material = mat
        p = groups[0][0].ac_cloud
        material.refresh(mat,p)
        for objects in groups:
            for ob in objects:
                ob.ac_cloud.painted = token
                ob.visible_shadow = ob.ac_cloud.light_mode!='BAKED'


def action(ctx, ob, p, code):
    choice = code[len('LOOK_'):]
    sync = choice=='SYNC'
    if choice not in (*STYLES,'TOGGLE','QUALITY','SYNC','UPDATE'):
        raise ValueError('未知光色操作')
    if p.light_mode=='PHYSICAL':
        raise ValueError('请切换到预烘焙或混合光照')
    if ob and (ob.library or ob.data.library):
        raise ValueError('请先本地化云对象')
    if sync and not ob:
        raise ValueError('请选择一朵云作为光色来源')
    enabled = choice in STYLES or ((not p.look_on if choice=='TOGGLE' else p.look_on) and p.look_mix>0)
    if ob:
        _validate(ob,enabled)
    targets = [ob] if ob else []
    skipped = 0
    if ob and (sync or (ctx.scene.ac_look_selection and choice!='UPDATE')):
        for dst in ctx.selected_objects:
            if dst==ob or dst.type!='VOLUME' or not dst.ac_cloud.is_cloud:
                continue
            if dst.library or dst.data.library or dst.ac_cloud.lock_light or dst.ac_cloud.light_mode=='PHYSICAL':
                skipped += 1
                continue
            try:
                _validate(dst,enabled,allow_recovery=False)
            except ValueError:
                skipped += 1
                continue
            targets.append(dst)
    if choice in STYLES:
        preset(p,choice)
    elif choice=='TOGGLE':
        p.look_on = not p.look_on
    elif choice=='QUALITY':
        p.look_fast = not p.look_fast
    for dst in targets[1:]:
        copy_fields(p,dst.ac_cloud)
    _paint_groups(targets)
    status = STYLES[p.look_style][0] if p.look_on else '已关闭天光云影'
    if p.look_on and p.look_fast:
        status += ' · 轻量'
    if not ob:
        return status+' · 已设为新建云和云海的光色'
    return f'{status} · {len(targets)} 朵云' + (f'，跳过 {skipped} 朵' if skipped else '')


def draw(layout, sc, p, ob, btn):
    header,box = layout.panel('AC_look16',default_closed=True)
    header.label(text='天光云影',icon='LIGHT_SUN')
    if not box:
        return
    if p.light_mode=='PHYSICAL':
        box.label(text='仅用于预烘焙或混合光照',icon='INFO')
        return
    if ob:
        box.prop(sc,'ac_look_selection')
    else:
        box.label(text='应用于新建云和云海')
    for i,(key,values) in enumerate(STYLES.items()):
        if i%2==0:
            row = box.row(align=True)
        btn(row,'LOOK_'+key,values[0],active=p.look_on and p.look_style==key)
    btn(box,'LOOK_TOGGLE','关闭并恢复原色' if p.look_on else '启用上次光色',active=p.look_on)
    if p.look_on:
        btn(box,'LOOK_QUALITY','轻量 · 仅色带',active=p.look_fast)
        box.prop(p,'look_mix')
        box.prop(p,'look_contrast')
        box.prop(p,'look_peak')
        if not p.look_fast:
            box.prop(p,'look_detail',slider=True)
            box.prop(p,'look_shadow')
            box.prop(p,'haze_amount')
            if p.haze_amount:
                box.prop(p,'haze_color')
                box.prop(p,'haze_start')
                box.prop(p,'haze_span')
    if ob:
        if not sc.ac_live:
            btn(box,'LOOK_UPDATE','更新当前云 · 无需重烘')
        btn(box,'LOOK_SYNC','同步光色至选中云','DUPLICATE')
