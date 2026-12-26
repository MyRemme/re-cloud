import sys,bpy
from pathlib import Path
from mathutils import Vector
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
import aurelia_clouds as a
a.register()
out=root/'Demo';out.mkdir(exist_ok=True)
sc=bpy.context.scene
for o in list(sc.objects):bpy.data.objects.remove(o,do_unlink=True)
sc.ac_cloud.folder=str(out/'CloudBakes')
sc.ac_cloud.width=20
sc.ac_cloud.profile='Peak_0'
sc.ac_cloud.preview='160'
bpy.ops.aurelia.cloud(action='NEW')
ob=bpy.context.object
bpy.ops.aurelia.cloud(action='BAKE')
sc.ac_cloud.folder='//CloudBakes/'
sc.camera=cam=bpy.data.objects.new('预览机位',bpy.data.cameras.new('云层'))
sc.collection.objects.link(cam);cam.location=(0,-35,1.2)
cam.rotation_euler=(Vector((0,0,0))-cam.location).to_track_quat('-Z','Y').to_euler()
cam.data.lens=55
sc.render.engine='CYCLES';sc.cycles.samples=20;sc.cycles.use_denoising=True
sc.render.resolution_percentage=100;sc.render.resolution_x=960;sc.render.resolution_y=480
sc.view_settings.view_transform='AgX';sc.view_settings.look='AgX - Medium High Contrast';sc.view_settings.exposure=.4
world=sc.world
if not world.node_tree:world.use_nodes=True
tr=world.node_tree
bg=next(n for n in tr.nodes if n.type=='BACKGROUND')
coord=tr.nodes.new('ShaderNodeTexCoord');coord.location=(-800,0)
z=tr.nodes.new('ShaderNodeSeparateXYZ');z.location=(-600,0)
mapn=tr.nodes.new('ShaderNodeMapRange');mapn.location=(-400,0)
mapn.inputs[1].default_value=-.16;mapn.inputs[2].default_value=.22
r=tr.nodes.new('ShaderNodeValToRGB');r.location=(-200,0)
bg.location=(140,0);next(n for n in tr.nodes if n.type=='OUTPUT_WORLD').location=(400,0)
r.color_ramp.elements[0].color=(.054,.15,.3,1)
r.color_ramp.elements[1].color=(.53,.62,.77,1)
for u,v in [(coord.outputs['Normal'],z.inputs[0]),(z.outputs[2],mapn.inputs[0]),(mapn.outputs[0],r.inputs[0]),(r.outputs[0],bg.inputs[0])]:tr.links.new(u,v)
for screen in bpy.data.screens:
    for area in screen.areas:
        if area.type=='VIEW_3D':
            sp=area.spaces.active
            sp.region_3d.view_perspective='CAMERA';sp.region_3d.view_camera_zoom=5;sp.overlay.show_overlays=False;sp.show_region_ui=True
sc.render.filepath='//Preview.png'
bpy.context.preferences.filepaths.save_version=0
ob.data.filepath='//CloudBakes/'+Path(ob.data.filepath).name
bpy.ops.wm.save_as_mainfile(filepath=str(out/'Aurelia_Cloud_Demo.blend'),relative_remap=False)
pref=bpy.context.preferences.addons['cycles'].preferences;pref.compute_device_type='CUDA';pref.refresh_devices()
for dev in pref.devices:dev.use=dev.type=='CUDA'
sc.cycles.device='GPU'
bpy.ops.render.render(write_still=True)
print('Scene saved',ob.ac_cloud.profile,ob.data.filepath)
a.unregister()
