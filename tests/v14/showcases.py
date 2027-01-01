"""Three portable, native OpenVDB sequence scenes. Run only with factory startup."""
from pathlib import Path
import sys,time,json,math
import bpy,openvdb
from mathutils import Vector
here=Path(__file__).resolve().parent
dest=here.parents[1]/'Studio14'
dest.mkdir(exist_ok=True)
sys.path.insert(0,str(here.parent/'v13'))
import render_showcases as stage
a=stage.a
stage.STUDIO_DIR=dest
a.register()
ctx=bpy.context
sc=ctx.scene
sc.ac_live=False
sc.render.fps=24
sc.frame_start=1
sc.frame_end=48
sc.render.image_settings.file_format='PNG'
sc.render.film_transparent=False
gpu=ctx.preferences.addons['cycles'].preferences
gpu.compute_device_type='CUDA'
gpu.get_devices()
for d in gpu.devices:d.use=d.type=='CUDA'
sc.cycles.device='GPU'
sc.render.use_persistent_data=False
plans=[
 ('Summer','盛夏积云',[(.012,.085,.26,1),(.07,.28,.64,1),(.45,.78,1.05,1)],1.28),
 ('Tower','天空之塔',[(.04,.06,.18,1),(.28,.19,.36,1),(.98,.52,.21,1)],1.15),
 ('Ribbon','暮色流云',[(.025,.055,.21,1),(.22,.16,.4,1),(.93,.35,.27,1)],1.23)]
report={}
for idx,(name,style,colors,framing) in enumerate(plans):
    if '--only' in sys.argv and sys.argv[-1]!=name:continue
    stage.clear_scene()
    sc.frame_set(1)
    sc.ac_cloud.folder=str(dest/'CloudBakes')
    stage.configure_common_render(960,540,16,-.15 if idx==0 else .12,1)
    stage.setup_world([(0,colors[0]),(.5,colors[1]),(1,colors[2])],strength=.9,z_min=-.27,z_max=.23)
    stage.add_sun('Sun',rot_deg=(45,0,124),energy=5.8,color=(1,.91,.8))
    sp=sc.ac_cloud
    sp.preview='96'
    sp.width=22
    sp.seed=[17,31,8][idx]
    a.run(ctx,'ART_'+style)
    sp.seq_res='256' if idx!=1 else '192'
    sp.begin=1
    sp.end=48
    if idx==0:
        sp.roll=1.65
        sp.light_mode='BAKED'
        sp.erosion=.78
    if idx==1:
        sp.wind_angle=.2
        sp.rise=.42
        sp.growth=.86
        sp.height=1.85
        sp.azimuth=1.05
    if idx==2:
        sp.wind_speed=1.45
        sp.wind_angle=.24
        sp.height=1.05
        sp.stretch=.34
        sp.azimuth=.6
    a.run(ctx,'NEW')
    ob=ctx.object
    ob.name=style
    p=ob.ac_cloud
    job=a.sequence.job
    job.start(ctx,ob)
    while job.active:
        job.poll(ctx)
        time.sleep(.004)
    assert ob.data.is_sequence,job.status
    print(name,job.status,flush=True)
    bounds=[]
    for frame in (1,12,24,36,48):
        grid=openvdb.read(str(job.dest/a.sequence.frame_name(frame)),'density')
        for v in grid.evalActiveVoxelBoundingBox():bounds.append(Vector(grid.transform.indexToWorld(v)))
    low=Vector(tuple(min(v[i] for v in bounds) for i in range(3)))
    high=Vector(tuple(max(v[i] for v in bounds) for i in range(3)))
    mid=(low+high)*.5
    dim=high-low
    dist=max(dim.x,dim.z*16/9)*framing*55/36+.25*dim.y
    stage.make_camera(mid+Vector((.035*dist,-dist,-.012*dist)),mid,55)
    print('camera',dim,mid,dist,flush=True)
    banks=[(-.82,.55,-.37,1.28,.47),(-.39,.92,-.45,1.10,.42),
           (.18,1.36,-.54,1.18,.31),(.47,.84,-.44,1.66,.41),(.78,.49,-.36,1.38,.55),
           (-.17,.28,-.35,1.9,.24)]
    if idx==1:banks=[(-.7,.62,-.36,1.32,.47),(.68,.48,-.32,1.08,.42),(-.17,.4,-.4,2.5,.24)]
    for j,(x,y,z,scale,thickness) in enumerate(banks):
        pos=(x,y,z)
        bg=ob.copy()
        sc.collection.objects.link(bg)
        bg.name='远景 · '+str(j+1)
        bg.rotation_euler.z=(.12,-.24,.38,-.45,.76,.42)[j]
        bg.scale=(scale*(1. if j%2 else -1.),scale,scale*thickness)
        bg.location=mid+Vector(pos)*dist*.68-Vector([mid[i]*bg.scale[i] for i in range(3)])
    a.select(ctx,ob)
    sc.frame_set(22)
    ctx.view_layer.update()
    sc.render.use_stamp_filename=False
    sc.render.filepath=str(dest/(name+'.png'))
    bpy.ops.render.render(write_still=True)
    sc.frame_set(1)
    sc.render.filepath='//Frames/'+name+'_'
    sc.ac_cloud.folder='//CloudBakes/'
    bpy.context.preferences.filepaths.save_version=0
    for space in [ar.spaces.active for screen in bpy.data.screens for ar in screen.areas if ar.type=='VIEW_3D']:
        space.region_3d.view_perspective='CAMERA'
        space.overlay.show_overlays=False
        # start.py opens the sidebar once Blender has a window. Creating the
        # panel in background mode leaves UI allocations alive at shutdown.
        if not bpy.app.background:
            space.show_region_ui=True
    ob.data.filepath='//'+(job.dest/a.sequence.frame_name(1)).relative_to(dest).as_posix()
    bpy.ops.wm.save_as_mainfile(filepath=str(dest/(name+'.blend')),relative_remap=False)
    report[name]=dict(sequence=job.dest.name,frames=48,shared=len([o for o in sc.objects if o.type=='VOLUME']),bytes=job.written)
    (here/'showcase_report.json').write_text(json.dumps(report,indent=2))
a.unregister()
