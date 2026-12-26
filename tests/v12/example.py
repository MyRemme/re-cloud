import sys,bpy,time,json,os
from pathlib import Path
t=Path(__file__).resolve().parent
r=t.parents[1]
if '--installed' in sys.argv:sys.path.insert(0,str(Path(os.environ['APPDATA'])/'Blender Foundation/Blender/5.2/scripts/addons'))
else:sys.path.insert(0,str(r))
import aurelia_clouds as a
a.register()
print('ADDON',a.__file__,a.bl_info['version'],flush=True)
ctx=bpy.context;sc=ctx.scene
sc.ac_cloud.folder=str(t/'cache')
def act(code):
    s=time.monotonic()
    assert bpy.ops.aurelia.cloud(action=code)=={'FINISHED'}
    ctx.view_layer.update()
    print('OP',code,round(time.monotonic()-s,3),flush=True)
import math
from math import sin,cos,pi
from mathutils import Vector
for o in list(sc.objects):bpy.data.objects.remove(o,do_unlink=True)
folder=r/'Studio12'
folder.mkdir(exist_ok=True)
sc.ac_cloud.folder=str(folder/'CloudBakes')
sc.ac_cloud.quality='384';sc.ac_cloud.gain=.94
sc.render.resolution_percentage=100;sc.render.resolution_x=1120;sc.render.resolution_y=768
sc.view_settings.view_transform='AgX';sc.view_settings.look='AgX - Medium High Contrast';sc.view_settings.exposure=.4
cam=bpy.data.objects.new('云朵预览',bpy.data.cameras.new('Preview'))
sc.collection.objects.link(cam);sc.camera=cam;cam.location=(0,-26,0)
cam.rotation_euler=(pi/2,0,0);cam.data.lens=55
world=sc.world
if not world.node_tree:world.use_nodes=True
tr=world.node_tree;bg=next(n for n in tr.nodes if n.type=='BACKGROUND')
coord=tr.nodes.new('ShaderNodeTexCoord');coord.location=(-800,0)
z=tr.nodes.new('ShaderNodeSeparateXYZ');z.location=(-600,0)
mapn=tr.nodes.new('ShaderNodeMapRange');mapn.location=(-400,0)
# Wide Normal.Z range (beyond +/-0.22 vertical FOV) prevents top/bottom sky clamp banding.
mapn.inputs[1].default_value=-.34;mapn.inputs[2].default_value=.28
ramp=tr.nodes.new('ShaderNodeValToRGB');ramp.location=(-200,0)
bg.location=(140,0);next(n for n in tr.nodes if n.type=='OUTPUT_WORLD').location=(400,0)
ramp.color_ramp.elements[0].color=(.035,.12,.28,1)
ramp.color_ramp.elements[1].color=(.48,.62,.80,1)
for u,v in [(coord.outputs['Normal'],z.inputs[0]),(z.outputs[2],mapn.inputs[0]),(mapn.outputs[0],ramp.inputs[0]),(ramp.outputs[0],bg.inputs[0])]:tr.links.new(u,v)
cam.data.type='PERSP';cam.location=(0,-28,0)
sc.render.engine='CYCLES';sc.cycles.samples=32;sc.cycles.use_denoising=True;sc.cycles.preview_samples=8
def render(name):
    sc.render.filepath=str(folder/(name+'.png'))
    pref=bpy.context.preferences.addons['cycles'].preferences
    last_err=None
    for backend in ('OPTIX','CUDA','CPU'):
        try:
            if backend in ('OPTIX','CUDA'):
                pref.compute_device_type=backend
                pref.get_devices()
                matched=[d for d in pref.devices if d.type==backend]
                if not matched:continue
                for dev in pref.devices:dev.use=(dev.type==backend)
                sc.cycles.device='GPU'
            else:
                pref.compute_device_type='NONE'
                sc.cycles.device='CPU'
                sc.render.threads_mode='FIXED'
                sc.render.threads=max(1,(os.cpu_count() or 4)//2)
            t0=time.monotonic()
            bpy.ops.render.render(write_still=True)
            print('RENDER_OK',name,'backend=',backend,'device=',sc.cycles.device,'sec=',round(time.monotonic()-t0,3),flush=True)
            return backend
        except Exception as exc:
            last_err=exc
            print('RENDER_FALLBACK',name,backend,type(exc).__name__,str(exc).splitlines()[0][:140],flush=True)
    raise RuntimeError(f'All Cycles backends failed: {last_err}')
def frame_cloud(ob,dist):
    pts=[ob.matrix_world@Vector(c) for c in ob.bound_box]
    lo=Vector((min(p.x for p in pts),min(p.y for p in pts),min(p.z for p in pts)))
    hi=Vector((max(p.x for p in pts),max(p.y for p in pts),max(p.z for p in pts)))
    mid=(lo+hi)*.5
    cam.location=(mid.x,mid.y-dist,mid.z)
    cam.rotation_euler=(pi/2,0,0)
def save(name):
    sc.ac_cloud.folder='//CloudBakes/'
    sc.render.filepath='//'+name+'.png'
    bpy.context.preferences.filepaths.save_version=0
    for s in bpy.data.screens:
        for area in s.areas:
            if area.type=='VIEW_3D':
                sp=area.spaces.active;sp.region_3d.view_perspective='CAMERA';sp.region_3d.view_camera_zoom=-2;sp.overlay.show_overlays=False;sp.show_region_ui=True
    bpy.ops.wm.save_as_mainfile(filepath=str(folder/(name+'.blend')),relative_remap=False)
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_as_mainfile(filepath=str(folder/(name+'.blend')))
if '--type' in sys.argv:
    bpy.ops.object.text_add(rotation=(pi/2,0,0))
    source=ctx.object;source.name='Source · CLOUD'
    font=source.data;font.body='CLOUD';font.align_x='CENTER';font.align_y='CENTER'
    font.size=4;font.extrude=.4;font.bevel_depth=.075;font.bevel_resolution=3
    font.space_character=1.08
    sc.render.resolution_y=480
    name='Cloud_Type'
    sc.ac_cloud.quality='512';sc.ac_cloud.fidelity=.81;sc.ac_cloud.shell=4
    cam_dist=28.5
else:
    curve=bpy.data.curves.new('三叶结轮廓','CURVE')
    curve.dimensions='3D';curve.bevel_depth=.72;curve.bevel_resolution=5
    pts=curve.splines.new('POLY');n=384;pts.points.add(n-1);pts.use_cyclic_u=True
    for i,v in enumerate(pts.points):
        angle=i*2*pi/n
        v.co=(1.5*(sin(angle)+2*sin(2*angle)),1.24*sin(3*angle),1.5*(cos(angle)-2*cos(2*angle)),1)
    source=bpy.data.objects.new('三叶结 · 可编辑源曲线',curve)
    sc.collection.objects.link(source);a.select(ctx,source)
    name='Cloud_Knot'
    sc.ac_cloud.quality='384';sc.ac_cloud.fidelity=.53
    cam_dist=28.0
ctx.view_layer.update()
act('MODEL')
o=ctx.object;p=o.ac_cloud
print(name,p.surface,p.outline.name,p.source.name,'rot=',tuple(round(v,4) for v in o.rotation_euler),'dims=',tuple(round(v,4) for v in o.dimensions),flush=True)
assert p.surface=='SOLID',f'Expected automatic SOLID detection for {name}, got {p.surface}'
if name=='Cloud_Type':
    assert all(abs(v)<1e-4 for v in o.rotation_euler),f'Expected upright identity rot, got {o.rotation_euler}'
    assert o.dimensions.x>o.dimensions.z>o.dimensions.y,f'Expected upright dims X>Z>Y, got {o.dimensions}'
p.palette='gold'
act('BAKE')
act('EXPORT')
ctx.view_layer.update()
frame_cloud(o,cam_dist)
backend=render(name)
assert backend in ('OPTIX','CUDA'),f'Expected GPU Cycles backend, got {backend}'
save(name)
a.unregister()
