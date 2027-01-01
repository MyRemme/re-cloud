"""Render paired, locked Blender shots or benchmark the optional shader on the same grids."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import zipfile

import bpy

here = Path(__file__).resolve().parent
repo = here.parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--study', choices=['Ember','Azure','Lilac','Jade'], default='Ember')
parser.add_argument('--source', type=Path, default=repo/'Studio16')
parser.add_argument('--out', type=Path, default=here/'renders')
parser.add_argument('--archive', type=Path, help='Validate and render the current build instead of the 1.6.0 reference')
parser.add_argument('--mode', choices=['pair','benchmark','save','native','restore'], default='pair')
parser.add_argument('--engine', choices=['CYCLES','EEVEE'], default='CYCLES')
parser.add_argument('--width', type=int, default=1920)
parser.add_argument('--samples', type=int, default=24)
parser.add_argument('--eevee-tile-size', choices=['1','2','4','8','16'], default='2',
                    help='EEVEE volume resolution divisor. Use 1 for full resolution.')
parser.add_argument('--eevee-steps', type=int, help='EEVEE volume depth samples, defaults to the saved scene')
parser.add_argument('--step', type=float, default=.8)
parser.add_argument('--rounds', type=int, default=2)
parser.add_argument('--save', action='store_true')
parser.add_argument('--also-fast', action='store_true')
parser.add_argument('--cpu', action='store_true')
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
assert bpy.app.background and not bpy.data.filepath
name = args.study
base = args.source.resolve()/(name+'_base.blend')
project = args.source.resolve()/(name+'.blend')
out = args.out.resolve()
out.mkdir(exist_ok=True,parents=True)
native = args.mode=='native'
if not native:
    if args.archive is None:
        args.archive = repo/'re-cloud-1.6.0.zip'
        expected_version = (1, 6, 0)
    else:
        sys.path.insert(0, str(here.parent))
        import package
        args.archive = package.verify(args.archive).archive
        expected_version = package.VERSION
study = project if native else base
if (args.save or args.mode=='save') and project.exists():
    raise FileExistsError(str(project))


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def configure(sc):
    sc.render.resolution_percentage = 100
    sc.render.resolution_x = args.width
    sc.render.resolution_y = round(args.width*9/16)
    sc.render.image_settings.file_format = 'PNG'
    sc.render.image_settings.color_mode = 'RGB'
    sc.render.image_settings.color_depth = '8'
    sc.render.use_file_extension = True
    sc.render.use_persistent_data = args.mode=='restore'
    sc.render.engine = 'CYCLES' if args.engine=='CYCLES' else 'BLENDER_EEVEE'
    sc.cycles.samples = args.samples
    sc.cycles.use_adaptive_sampling = False
    sc.cycles.use_denoising = True
    sc.cycles.use_animated_seed = False
    sc.cycles.seed = 316
    sc.cycles.volume_step_rate = args.step
    if args.engine=='EEVEE':
        sc.eevee.volumetric_tile_size = args.eevee_tile_size
        if args.eevee_steps is not None:
            sc.eevee.volumetric_samples = args.eevee_steps
            if sc.eevee.volumetric_samples != args.eevee_steps:
                raise ValueError('EEVEE volume depth samples outside supported range')
        sc.eevee.taa_render_samples = args.samples
        return ['EEVEE']
    if args.cpu:
        sc.cycles.device = 'CPU'
        return ['CPU']
    pref = bpy.context.preferences.addons['cycles'].preferences
    pref.compute_device_type = 'CUDA'
    pref.get_devices()
    for device in pref.devices:
        device.use = device.type=='CUDA'
    sc.cycles.device = 'GPU'
    devices = [d.name for d in pref.devices if d.use]
    assert devices, 'No CUDA device found'
    return devices


def digest_files(clouds):
    paths = {Path(bpy.path.abspath(o.data.filepath)).resolve() for o in clouds}
    return {v.name:(v.stat().st_size,v.stat().st_mtime_ns,sha(v)) for v in sorted(paths)}


def check_grids(clouds):
    for data in {o.data for o in clouds}:
        assert data.filepath.startswith('//'),data.filepath
        data.grids.load()
        assert not data.grids.error_message
        assert {g.name for g in data.grids}=={'density','sunlight'}


def shot(sc,clouds):
    cam = sc.camera
    sun = next(o for o in sc.objects if o.type=='LIGHT')
    def matrix(o):
        return tuple(tuple(row) for row in o.matrix_world)
    def socket(v):
        x = getattr(v,'default_value',None)
        return tuple(x) if hasattr(x,'__iter__') and not isinstance(x,str) else x
    def node(n):
        ramp = [(e.position,tuple(e.color)) for e in n.color_ramp.elements] if hasattr(n,'color_ramp') else []
        return n.name,n.type,[socket(v) for v in n.inputs],ramp
    world = sc.world.node_tree
    w = ([node(n) for n in world.nodes],[(l.from_node.name,l.from_socket.identifier,
                                         l.to_node.name,l.to_socket.identifier) for l in world.links])
    if sc.render.engine == 'BLENDER_EEVEE':
        settings = dict(samples=sc.eevee.taa_render_samples,volumetric_tile_size=sc.eevee.volumetric_tile_size,
                        volumetric_samples=sc.eevee.volumetric_samples)
    else:
        settings = dict(samples=sc.cycles.samples,seed=sc.cycles.seed,step=sc.cycles.volume_step_rate)
    return dict(frame=sc.frame_current,camera=matrix(cam),lens=cam.data.lens,
                sun=matrix(sun),energy=sun.data.energy,world=hashlib.sha256(repr(w).encode()).hexdigest(),
                transform=sc.view_settings.view_transform,look=sc.view_settings.look,exposure=sc.view_settings.exposure,
                resolution=[sc.render.resolution_x,sc.render.resolution_y],engine=sc.render.engine,
                volumes={o.name:(o.data.filepath,matrix(o)) for o in clouds},**settings)


def run(a):
    ctx = bpy.context
    bpy.ops.wm.open_mainfile(filepath=str(study),load_ui=False,use_scripts=False)
    sc = ctx.scene
    clouds = [o for o in sc.objects if o.type=='VOLUME']
    if not native:
        # Only the dedicated 1.5 study copies get the current display names.
        for mat in {o.active_material for o in clouds}:
            if mat.name.startswith('re_cloud · '):
                mat.name = mat.name.replace('re_cloud · ','re-cloud · ',1)
        if 're_cloud_solver' in sc:
            sc['re-cloud solver'] = sc['re_cloud_solver']
            del sc['re_cloud_solver']
    assert clouds and ctx.object in clouds
    check_grids(clouds)
    before = digest_files(clouds)
    devices = configure(sc)
    original = shot(sc,clouds)
    original_ids = [(o.data,o.active_material) for o in clouds]
    prefix = name+('_EEVEE' if args.engine=='EEVEE' else '')
    log = dict(scene=name,blender=bpy.app.version_string,devices=devices,engine=sc.render.engine,
               mode=args.mode,objects=len(clouds),volumes=len({o.data for o in clouds}),
               materials=len({o.active_material for o in clouds}),vdb_sha256={k:x[2] for k,x in before.items()},
               total_bytes=sum(x[0] for x in before.values()),renders=[],changes_ms=[],shot=original)
    if native:
        assert not hasattr(ctx.object,'ac_cloud')
        assert all(o.active_material.get('ac_tone_v16') for o in clouds)
    else:
        assert a.bl_info['version']==expected_version
        log['addon_version'] = a.bl_info['version']
        log['archive_sha256'] = sha(args.archive)
        sc.ac_live = False
        sc.ac_look_selection = True
        for ob in clouds:
            assert ob.ac_cloud.is_cloud and not ob.ac_cloud.look_on
            assert ob.ac_cloud.painted==a.paint_signature(ob.ac_cloud)
            ob.select_set(True)
        ctx.view_layer.update()
        def no_bake(*args,**kwargs):
            raise AssertionError('Material editing must not bake')
        a.E.bake = no_bake
    def check():
        assert shot(sc,clouds)==original
        assert [(o.data,o.active_material) for o in clouds]==original_ids
    def change(enabled,fast=False):
        p = ctx.object.ac_cloud
        if enabled!=p.look_on or (enabled and fast!=p.look_fast):
            t = time.perf_counter()
            if enabled and p.look_on:
                action = 'QUALITY'
            elif enabled:
                p.look_fast = fast
                action = name.upper()
            else:
                action = 'TOGGLE'
            assert bpy.ops.aurelia.cloud(action='LOOK_'+action)=={'FINISHED'}
            log['changes_ms'].append((time.perf_counter()-t)*1000)
            ctx.view_layer.update()
        for ob in clouds:
            assert ob.ac_cloud.look_on==enabled
            if enabled:assert ob.ac_cloud.look_fast==fast
            assert ob.ac_cloud.painted==a.paint_signature(ob.ac_cloud)
            assert bool(ob.active_material.get(a.atmosphere.MARKER))==enabled
        check()
    def render(label,save=True):
        path = out/(prefix+'_'+label+'.png')
        sc.render.filepath = str(path)
        check()
        t = time.perf_counter()
        assert bpy.ops.render.render(write_still=save)=={'FINISHED'}
        seconds = time.perf_counter()-t
        row = dict(label=label,seconds=seconds)
        if save:
            row.update(image=path.name,sha256=sha(path))
        log['renders'].append(row)
        print('RENDER',name,label,round(seconds,4),flush=True)
        return seconds
    if native:
        render('native')
    elif args.mode=='benchmark':
        # Every mode has a warmup. ABCACB balances the six directed
        # transitions and prevents cached consecutive frames favoring a mode.
        for label in 'ACB':
            change(label!='A',label=='C')
            render('warmup_'+label,False)
        times = {'A':[],'B':[],'C':[]}
        for label in 'ABCACB'*args.rounds:
            change(label!='A',label=='C')
            times[label].append(render(label,False))
        log['durations_s'] = times
        log['labels'] = dict(A='original',B='full',C='ramp_only')
        log['medians_s'] = {k:statistics.median(v) for k,v in times.items()}
        log['change_percent'] = {k:100*(log['medians_s'][k]/log['medians_s']['A']-1) for k in 'BC'}
    elif args.mode!='save':
        render('before')
        if args.mode=='restore':
            render('repeat')
        change(True)
        render('after')
        if args.also_fast:
            change(True,True)
            render('fast')
        if args.mode=='restore':
            change(False)
            render('restored')
    if args.mode=='save' or args.save:
        change(True)
        sc.render.filepath = '//renders/'+name
        sc.render.use_persistent_data = False
        ctx.preferences.filepaths.save_version = 0
        assert bpy.ops.wm.save_as_mainfile(filepath=str(project),relative_remap=False)=={'FINISHED'}
        log['project'] = project.name
    check()
    assert before==digest_files(clouds)
    log['vdb_unchanged'] = True
    log['status'] = 'PASS'
    (out/(prefix+'_'+args.mode+'.json')).write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding='utf8')
    print('PASS',name,args.mode,log.get('medians_s',''),flush=True)


if native:
    run(None)
else:
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(args.archive) as z:
            assert z.testzip() is None
            z.extractall(tmp)
        sys.path.insert(0,tmp)
        import aurelia_clouds as a
        assert Path(a.__file__).resolve().is_relative_to(Path(tmp).resolve())
        a.register()
        try:
            run(a)
        finally:
            a.unregister()
