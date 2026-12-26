"""Build reproducible cloud studies via the released 1.5/1.6 solver and native volumes."""
import argparse
import math
from pathlib import Path
import sys
import tempfile
import zipfile

import bpy
from mathutils import Vector

here = Path(__file__).resolve().parent
repo = here.parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--study', choices=['Ember','Azure','Lilac','Jade'], default='Ember')
parser.add_argument('--output', type=Path, default=repo/'Studio16')
parser.add_argument('--archive', type=Path, default=repo/'tests/v15/fixtures/re_cloud_1.5.0.zip')
parser.add_argument('--draft', action='store_true')
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
target = args.output.resolve()
target.mkdir(parents=True, exist_ok=True)
name = args.study
assert bpy.app.background and not bpy.data.filepath
install = tempfile.TemporaryDirectory()
with zipfile.ZipFile(args.archive) as z:
    z.extractall(install.name)
sys.path.insert(0,install.name)
import aurelia_clouds as a
a.register()
ctx = bpy.context
sc = ctx.scene
sc.ac_live = False
sc.ac_cloud.folder = str(target/'CloudBakes')
sc.ac_cloud.preview = '96'
# Factory scene only. Reuse camera, World and light.
cam = sc.camera
bpy.data.objects['Cube'].hide_render = True
bpy.data.objects['Cube'].hide_set(True)
cam.location = (0,0,0)
cam.data.lens = 40
cam.data.clip_end = 1800
altitude = {'Ember':.075,'Azure':.14,'Lilac':-.053,'Jade':.048}[name]
cam.rotation_euler = (math.pi/2+altitude,0,0)
cam.data.dof.use_dof = False
source = bpy.data.objects['Light']
source.data.type = 'SUN'
source.name = '太阳方向'
source.data.energy = 4
source.data.angle = .018
source.location = (0,0,65)
sc.ac_sun = source
sun_dir = Vector({'Ember':(-.212,1,.075),'Azure':(.83,-.18,.75),
                  'Lilac':(.128,1,.061),'Jade':(-.71,.11,.53)}[name]).normalized()
source.rotation_euler = sun_dir.to_track_quat('Z','Y').to_euler()
sc.render.engine = 'CYCLES'
sc.cycles.samples = 24
sc.cycles.volume_bounces = 1
sc.cycles.volume_step_rate = .8
sc.cycles.volume_max_steps = 768
sc.cycles.use_denoising = True
sc.cycles.seed = 316
sc.render.resolution_percentage = 100
sc.render.resolution_x,sc.render.resolution_y = 1600,900
sc.view_settings.view_transform='AgX'
sc.view_settings.look='AgX - Medium High Contrast'
sc.view_settings.exposure=-.32
sc.render.image_settings.file_format='PNG'
sc.render.image_settings.color_mode='RGB'
sc.render.film_transparent=False
sc.eevee.volumetric_tile_size='2'
if sc.world.node_tree is None:sc.world.use_nodes=True
tr = sc.world.node_tree
tr.nodes.clear()
def world_node(t, x, y, label):
    n=tr.nodes.new('ShaderNode'+t)
    n.location=(x,y)
    n.label=label
    return n
def wire(s,t):
    tr.links.new(s,t)
def gradient(node, stops, interp='LINEAR'):
    r=node.color_ramp
    r.interpolation=interp
    r.elements[0].position, r.elements[1].position=stops[0][0],stops[-1][0]
    for v,_ in stops[1:-1]:r.elements.new(v)
    for el,(_,c) in zip(r.elements,stops):el.color=(*c,1)
def sky():
    coord=world_node('TexCoord',-1140,360,'天空射线')
    sep=world_node('SeparateXYZ',-960,360,'天空高度')
    wire(coord.outputs['Generated'],sep.inputs[0])
    remap=world_node('MapRange',-745,360,'地平线')
    remap.inputs[1].default_value=-.19
    remap.inputs[2].default_value=.39
    wire(sep.outputs[2],remap.inputs[0])
    sky_color=world_node('ValToRGB',-490,380,'暮色')
    colors = {
        'Ember': [(0,(.21,.145,.30)),(.29,(1.05,.34,.16)),(.395,(1.9,.64,.29)),
                         (.56,(.42,.19,.29)),(.78,(.09,.08,.21)),(1,(.015,.035,.115))],
        'Azure': [(0,(.70,1.,1.5)),(.18,(.82,1.38,2.05)),(.34,(.45,1.14,2.35)),
                  (.46,(.104,.56,1.46)),(.64,(.038,.25,.87)),(.89,(.007,.075,.42)),(1,(.002,.027,.135))],
        'Lilac': [(0,(.19,.15,.30)),(.26,(.76,.38,.46)),(.32,(1.65,.58,.35)),
                  (.38,(1.47,.595,.56)),(.474,(.27,.168,.581)),(.592,(.048,.054,.242)),(1,(.009,.02,.07))],
        'Jade': [(0,(.052,.117,.15)),(.245,(.445,.615,.62)),(.34,(1.13,1.21,.962)),
                 (.405,(.382,.695,.79)),(.55,(.071,.22,.34)),(.81,(.019,.063,.098)),(1,(.004,.017,.035))],
    }
    gradient(sky_color,colors[name],'B_SPLINE')
    wire(remap.outputs[0],sky_color.inputs[0])
    dist=world_node('VectorMath',-945,24,'距日心')
    dist.operation='DISTANCE'
    wire(coord.outputs['Generated'],dist.inputs[0])
    dist.inputs[1].default_value=sun_dir
    sun=world_node('ValToRGB',-510,15,'日轮与辉光')
    gradient(sun,[(0,(26,16,6)),(.010,(23,12,3)),(.0106,(5.2,1.9,.36)),
                  (.026,(3.5,1.18,.28)),(.07,(1.45,.42,.082)),(.16,(.45,.10,.024)),(.32,(.068,.013,.005)),(.53,(0,0,0))])
    wire(dist.outputs['Value'],sun.inputs[0])
    add=world_node('MixRGB',-182,338,'日光')
    add.blend_type='ADD'
    add.inputs[0].default_value=1
    wire(sky_color.outputs[0],add.inputs[1])
    wire(sun.outputs[0],add.inputs[2])
    bg=world_node('Background',45,335,'天空')
    wire(add.outputs[0],bg.inputs[0])
    out=world_node('OutputWorld',263,335,'环境')
    wire(bg.outputs[0],out.inputs[0])
sky()
# Screen layout uses normalized coordinates. A single hero volume is built
# from editable controls. The horizon and near layers use shared profile grids.
def place(ob,x,y,d,scale=1,height=1,mirror=1):
    ob.location=((x-.5)*.9*d,d,(math.tan(altitude)+(y-.5)*.50625)*d)
    ob.scale=(mirror*scale,scale,scale*height)
    return ob

def make_cloud(title, profile, seed, quality, height=1.,depth=1.,turb=.92,erosion=1.):
    p=sc.ac_cloud
    p.width=32
    p.profile=profile
    p.height=height
    p.depth=depth
    p.seed=seed
    p.palette={'Ember':'high','Azure':'day','Lilac':'dream','Jade':'storm'}[name]
    p.gain=1.
    p.turbulence=turb
    p.erosion=erosion
    p.light_mode='BAKED'
    p.light=.96
    p.bias=-.009
    p.follow_sun=True
    p.azimuth=math.atan2(sun_dir.y,sun_dir.x)
    p.elevation=math.asin(sun_dir.z)
    p.silver_lining=1.3
    p.sky_fill=.93
    p.bottom_shadow=1.14
    p.multi_scatter=1.15
    p.translucency=1.15
    p.density=.68
    if name=='Azure':
        p.light=.77
        p.silver_lining=.78
    if name=='Lilac':
        p.silver_lining=1.08
        p.sky_fill=1.1
    if name=='Jade':
        p.light=.82
        p.silver_lining=.94
    p.quality=str(quality if not args.draft else 256)
    p.octaves=5
    a.generate(ctx,None,True)
    ob=ctx.object
    ob.name=title
    return ob

def bake(ob):
    a.select(ctx,ob)
    ctx.view_layer.update()
    a.run(ctx,'BAKE')
    print('CLOUD',ob.name,ob.ac_cloud.label,flush=True)
    return ob

def layer(title,profile,seed,quality,params,items):
    ob=bake(make_cloud(title,profile,seed,quality,**params))
    for i,placement in enumerate(items):
        obj=ob
        if i:
            obj=ob.copy()
            sc.collection.objects.link(obj)
        place(obj,*placement)
    return ob

def hero_cloud():
    ob=make_cloud('云塔 · 近景','Peak_0',471,512,turb=1.08,erosion=.96)
    p=ob.ac_cloud
    p.edited=True
    p.weather_on=True
    p.stretch=.04
    p.shear=.08
    p.wind_angle=0
    p.gust=.31
    p.macro_gain=1.04
    p.billow_gain=1.36
    p.edge_gain=1.12
    p.micro_gain=1.03
    p.curve0=(.25,.94,1,.95,.82)
    p.curve4=(.85,1,1.15,1.15,1.02)
    coords=[
      (-11,0,-5.2,4.8,3.1,1.9),(-7,0,-3.6,3.5,3.3,3.8),(-3,0,-3.8,5.45,4.4,3.7),
      (2.3,0,-2.6,5.5,4,5.3),(8,0,-4.2,6.3,3.4,3.1),(11,1,-5.1,5.3,2,1.6),
      (1,1,2.6,4.5,3.7,4.8),(3.2,1,6.2,3.5,3.3,3.6),(2.3,0,8.25,3.3,2.4,3.0),
      (-.95,.2,6.35,2.9,2.2,2.6),(-1.64,-.8,1.3,2.6,2.7,2.5),(-5.8,-.1,.3,2.56,2,2.1),
      (6.7,-.4,2.3,2.35,2.6,4.14),(7.8,-.3,-.6,2.8,2.2,2.7),(10.3,0,-1.7,2.9,2.6,1.9),
      (-8.45,-.3,-1.6,2.5,1.9,2.7),(-10.4,-2,-4.8,2,1.7,1.6),
      (-1.1,-3.1,-2.7,3.3,2.6,3.4),(2.8,-3.0,.45,2.5,1.9,2.6),(6,-2.5,-3.5,3.5,2.2,2.8),
      (-3.2,-3.9,-2.4,1.8,1.6,1.9),(-5.6,-2.6,-3.1,2.4,1.5,1.9),
      (2.2,-2.4,4.9,2.2,1.5,1.9),(-.4,-2.4,3.0,1.8,1.7,1.9),
      (-4.2,.4,5.5,1.6,1.6,1.45),(4.86,.55,7.63,2.5,2.1,2.34),(-12.1,0,-3.4,2.1,1.3,1.56),
      (-11.7,0,-2.2,1.42,1.2,1.5),(-14.1,0,-4.5,1.6,1.17,.95),(9.5,0,-.1,2.88,2.21,2.74)]
    return place(balls(ob,coords),.736,.413,51)

def azure_cloud():
    ob=make_cloud('晴空 · 砧状云','Peak_2',586,512,turb=.95,erosion=1.03)
    p=ob.ac_cloud
    p.edited=True
    p.billow_gain=1.52
    p.macro_gain=1.09
    p.micro_gain=1.17
    p.edge_gain=1.25
    coords=[
        (-13,0,-5,5.4,4.8,3.7),(-9,0,-2,5.1,4.2,5.8),(-3,0,0,7.4,6.5,7.6),
        (4,.6,-3.4,6.3,4.5,4.6),(9,1,-4.2,4.8,4.,3.),(13,1,-4,3.2,2.25,1.63),
        (-3,1,5,5.3,4.8,6.9),(-1,1,10.6,4.5,4.4,5.4),(2.3,1,11.2,4.3,3.74,3.7),
        (2.6,0,6,4.1,3.7,5.4),(3.32,-1.5,3.2,4.3,4.1,4.8),(5.47,-1.1,5.3,2.87,2.7,2.8),
        (8.1,-.1,-2.,3.2,3.1,3.26),(8.95,.2,-.78,2.35,1.87,2.4),(11.2,.4,-1.83,1.75,1.52,1.23),
        (-6.3,-1.8,6.73,3.73,3.22,4.7),(-5.17,-.9,10.83,2.63,2.,2.14),(-2.12,-.7,13.25,2.7,2.32,3.35),
        (-10.1,-1.,3.2,3.02,2.58,3.64),(-13.3,-.4,.45,3.26,3.56,3.83),(-10.2,-1.6,-1.7,4.87,4.8,4.8),
        (.19,-3.45,6.9,2.85,3.16,3.97),(1.56,-3,10.3,2.87,2.78,2.94),(2.2,-4.7,1.62,3,3.1,3.74),
        (-3.6,-5.5,.01,3.98,3.52,4.25),(-.62,-6.56,-1.12,3.36,2.9,3.36),(-7.45,-4.83,2.2,2.75,2.34,3.2),
        (-8.2,-4.2,-3.2,4.1,3.51,4.1),(5.6,-4.52,-3.16,3.56,3.1,3.66),(-1.01,-5.,-5.3,5.17,4.16,3.92),
        (3.64,.16,13.4,2.29,2.3,2.4),(-.47,1,15.34,2.07,2.14,2.68),(-4.57,.26,14.6,1.96,1.89,2.4)]
    return place(balls(ob,coords),.285,.343,65)

def balls(ob,coords):
    for i,xyz in enumerate(coords):
        handle=bpy.data.objects.new('云塔球 %02d'%i,None)
        sc.collection.objects.link(handle)
        handle.parent=ob
        handle.empty_display_type='SPHERE'
        handle.empty_display_size=1
        handle.location=xyz[:3]
        handle.scale=xyz[3:]
        handle['ac_handle']=True
        handle.lock_rotation=(True,True,True)
        handle.hide_set(True)
    return bake(ob)

if name=='Ember':
    main=hero_cloud()
    layer('远山带','Ridge_0',68,384,dict(height=.68,depth=1.12,turb=.68),
          [(.39,.334,225,4.1,.69),(.86,.342,255,4.8,.8),(.03,.346,196,3.4,.8)])
    layer('积云带','Peak_2',92,384,dict(height=.87,turb=.91),
          [(-.02,.415,81,1.06,1.16),(.315,.317,142,.58,.49),(.482,.292,138,.92,.66)])
    layer('云海','Foothills_0',341,384,dict(height=.93,depth=1.1),
          [(.082,.13,63,1.16,.48),(.73,.132,83,2.13,.38),(.51,.203,123,1.9,.4)])
    layer('云阶','Peak_1',42,384,dict(height=.73,depth=1.4),
          [(.02,.027,27,.57,.93),(.418,-.018,34,.54,.74),(.965,.032,28,.58,.72)])
    layer('流云','Spindles_0',35,384,dict(height=.68,depth=.88,turb=.62,erosion=1.12),
          [(-.018,.742,118,1.75,.49),(.15,.688,137,1.77,.24),(.98,.615,92,1,.4)])
elif name=='Azure':
    main=azure_cloud()
    layer('云垛','Foothills_0',746,384,dict(height=.86,turb=.96),
          [(-.033,.226,45,.61,.87),(.948,.231,102,1.49,1.06),(.645,.224,155,1.29,.92)])
    layer('云堤','West_0',631,384,dict(height=1.03,depth=1.29,turb=.78),
          [(.32,.215,187,4.6,.84),(.898,.16,172,3.17,.75),(.489,.037,64,1.51,.63)])
    layer('云端','Peak_1',27,384,dict(height=.98),
          [(.057,.014,24,.65,.82),(.918,-.02,35,.72,.88),(.687,.015,51,.53,.83)])
    layer('飞絮','Spindles_0',706,384,dict(height=.71,turb=.76),
          [(1.036,.738,157,2.37,.92),(.688,.568,126,.68,1.14)])
elif name=='Lilac':
    main=layer('天际 · 峰峦','Summit_0',343,512,dict(height=1.08,turb=1.09,depth=1.28),
               [(.127,.463,66,1.42,1.08)])
    layer('天际 · 岩壁','Peak_2',723,384,dict(height=1.24,turb=1.04),
          [(.997,.411,76,1.31,1.23),(.409,.425,118,1.12,.84),(.13,.502,143,1.62,1.05)])
    layer('暮霭','Crown_0',68,384,dict(height=.98,turb=.75),
          [(.448,.503,225,4.69,.9),(.84,.487,167,3.09,1.04),(.562,.466,131,2.,1.)])
    layer('云潮','Foothills_0',239,384,dict(height=.98,depth=1.38),
          [(.156,.21,58,1.37,.94),(.648,.153,67,1.27,.83),(.635,.312,99,2.15,.68),
           (.899,.39,78,1.04,.82),(.497,.341,122,1.92,.7)])
    layer('近海','Peak_1',875,384,dict(height=1.29),
          [(.213,-.092,32,.82,.79),(.827,-.063,32,.76,.88),(.042,.039,42,.74,.69),(1.068,.041,47,.97,.77)])
    layer('一线天','Spindles_0',80,384,dict(height=.73,turb=.61),
          [(-.04,.874,93,1.39,.49),(1.028,.905,126,1.63,.84)])
else:
    main=layer('雨幕 · 山岚','Curtain_0',526,512,dict(height=1.02,turb=1.03),
               [(.78,.521,68,1.23,.84)])
    layer('积雨','Peak_2',315,384,dict(height=1.04,depth=1.19),
          [(.036,.344,81,1.39,1.14),(.343,.311,110,1.34,.91)])
    layer('山海','Ridge_0',11,384,dict(height=.93,turb=.84),
          [(.29,.369,165,3.56,1.32),(.74,.326,186,4.65,1.16),(.46,.208,112,2.55,1.05)])
    layer('墨云','Peak_1',314,384,dict(height=.98,turb=.99),
          [(-.013,.085,31,.79,.92),(.438,.034,47,1.13,.91),(.955,.118,42,1.06,.89)])
    layer('云底','Foothills_1',924,384,dict(height=.66,depth=1.3),[(.718,.17,76,1.46,.7),(.23,.126,84,1.52,.73)])
    layer('风卷','Wings_0',792,384,dict(height=.84,turb=.66),
          [(-.026,.866,87,1.32,.72)])
sc.ac_cloud.folder='//CloudBakes/'
sc.render.filepath='//renders/'+name
sc['re-cloud solver'] = '.'.join(map(str,a.bl_info['version']))
a.select(ctx,main)
ctx.view_layer.update()
for ob in sc.objects:
    if ob.type=='VOLUME':
        path=Path(bpy.path.abspath(ob.data.filepath))
        if path.is_absolute():
            ob.data.filepath='//'+path.relative_to(target).as_posix()
# The launcher opens the sidebar once Blender has a window. Initializing it
# in a headless process leaves UI allocations alive on exit in Blender 5.2.2.
for sp in [ar.spaces.active for ar in ctx.screen.areas if ar.type=='VIEW_3D']:
    sp.region_3d.view_perspective='CAMERA'
    sp.overlay.show_overlays=False
ctx.preferences.filepaths.save_version=0
dest=target/(name+'_base.blend')
if dest.exists():raise FileExistsError(str(dest))
bpy.ops.wm.save_as_mainfile(filepath=str(dest),relative_remap=False)
print('SAVED',dest,flush=True)
a.unregister()
install.cleanup()
