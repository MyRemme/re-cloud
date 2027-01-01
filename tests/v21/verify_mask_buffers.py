"""Real Blender/CUDA mesh-mask parity and allocation audit for T29.

Copy this script to tests/v21/ in each private, freshly extracted ZIP.
Run the 2.0.2 baseline first, then the candidate with the same Blender build.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 \
  --python tests/v21/verify_mask_buffers.py -- --report NEW.json [--against OLD.json]

The peak counts live device-buffer bytes requested by the add-on. It excludes
CUDA contexts/modules, driver rounding, Blender, OpenVDB and host memory.
"""
import argparse
from contextlib import chdir
import hashlib
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import bpy
import numpy as np
import openvdb


ROOT = Path(__file__).resolve().parents[2]
CTX = bpy.context
FIELDS = ('density','sunlight')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def mesh_hash(mesh):
    mesh.calc_loop_triangles()
    vertices,triangles = addon.geometry.buffers(mesh)
    h = hashlib.sha256(vertices)
    h.update(triangles)
    return h.hexdigest()


def originals(objects):
    return [dict(name=ob.name,mesh=ob.data.name,sha256=mesh_hash(ob.data),
                 transform=[list(row) for row in ob.matrix_world]) for ob in objects]


def sphere(name,radius,x):
    # Freeze triangle order as well as positions. Separate invocations of
    # primitive_uv_sphere_add need not number their faces identically.
    sides,rings = 32,16
    verts = [(0.,0.,radius)]
    faces = []
    for j in range(1,rings):
        theta = math.pi*j/rings
        r,z = radius*math.sin(theta),radius*math.cos(theta)
        for i in range(sides):
            phi = 2*math.pi*i/sides
            verts.append((r*math.cos(phi),r*math.sin(phi),z))
    bottom = len(verts)
    verts.append((0.,0.,-radius))
    for i in range(sides):
        a,b = i+1,(i+1)%sides+1
        faces.append((0,a,b))
        for j in range(rings-2):
            c,d = a+sides,b+sides
            faces.extend(((a,c,d),(a,d,b)))
            a,b = c,d
        faces.append((a,bottom,b))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts,[],faces)
    mesh.update()
    obj = bpy.data.objects.new(name,mesh)
    CTX.collection.objects.link(obj)
    obj.location.x=x
    return obj


def outlines(p):
    result = []
    for mesh in (p.outline,*(item.outline for item in p.booleans)):
        value = mesh_hash(mesh)
        assert value==mesh['ac_hash'] and mesh['ac_closed']
        result.append(value)
    return result


def decode(path, dims, recipe):
    # Compare every decoded float32, including inactive background voxels.
    # File bytes include container metadata and are not a numerical comparison.
    with chdir(path.parent):
        grids,_ = openvdb.readAll(path.name)
        assert sorted(g.name for g in grids)==list(FIELDS)
        result = {}
        for g in grids:
            assert isinstance(g,openvdb.FloatGrid) and g.gridClass==openvdb.GridClass.FOG_VOLUME
            assert g['recipe']==recipe and g.saveFloatAsHalf and g.activeVoxelCount()>0
            lo,hi = g.evalActiveVoxelBoundingBox()
            assert all(0<=a<=b<d for a,b,d in zip(lo,hi,dims,strict=True))
            basis = [list(g.transform.indexToWorld(point)) for point in
                     ((0,0,0),(1,0,0),(0,1,0),(0,0,1))]
            assert np.isfinite(basis).all()
            values = hashlib.sha256()
            total = 0.
            for x in range(0,dims[0],16):
                slab = np.zeros((min(16,dims[0]-x),*dims[1:]),dtype=np.float32)
                g.copyToArray(slab,ijk=(x,0,0))
                assert np.isfinite(slab).all() and slab.min()>=0
                values.update(slab)
                total += float(slab.sum(dtype=np.float64))
            assert total>0
            result[g.name] = dict(sha256=values.hexdigest(),active=int(g.activeVoxelCount()),
                                  bounds=[list(lo),list(hi)],basis=basis,sum=total)
        assert result['density']['basis']==result['sunlight']['basis']
        return result


def measured_bake(dims, masked, baseline):
    driver = addon.device.Driver
    allocate,run,cmd = driver.allocate,driver.run,driver.cmd
    grid_bytes = 4*math.prod(dims)
    active, kernels, sizes, released = {}, {}, [], []
    peak = 0

    def alloc(dev, n):
        nonlocal peak
        ptr = allocate(dev,n)
        assert ptr.value and ptr.value not in active and not dev.reuses
        assert dev.device_index==CTX.scene.ac_device_index
        active[ptr.value] = int(n)
        sizes.append(int(n))
        peak = max(peak,sum(active.values()))
        return ptr

    def command(dev, name, *args):
        result = cmd(dev,name,*args)
        if name=='cuMemFree_v2':
            released.append(active.pop(args[0].value))
        return result

    def launch(dev, name, n, *args):
        assert n==math.prod(dims) and name not in kernels
        addresses = tuple(x.value for x in args[:3 if name=='illuminate' else 2])
        assert all(active[p]==grid_bytes for p in addresses)
        assert len(set(addresses))==len(addresses)
        if name=='puffs':
            assert args[2].value==0  # mesh SDF, not a control-ball array
        kernels[name] = addresses
        return run(dev,name,n,*args)

    with patch.object(driver,'allocate',alloc), patch.object(driver,'cmd',command), \
            patch.object(driver,'run',launch):
        addon.run(CTX,'BAKE')
    assert not addon.E.LAST_STATS['cache_hit'] and not addon.E.LAST_STATS['relight_only']
    assert not active and sorted(released)==sorted(sizes) and sum(sizes)==peak
    assert list(kernels)==['puffs']+(['apply_mask'] if masked else [])+['illuminate']
    rho,sdf = kernels['puffs']
    raw,dye,water = kernels['illuminate']
    assert raw==rho and (water==sdf)==(not baseline)
    if masked:
        raw,mask = kernels['apply_mask']
        assert raw==rho and mask!=sdf and (dye==mask)==(not baseline)
    assert sizes.count(grid_bytes)==(4+int(masked) if baseline else 3)
    return dict(grid_bytes=grid_bytes,grid_buffers=sizes.count(grid_bytes),peak_bytes=peak,
                peak_MiB=peak/2**20,allocations=sizes,freed_bytes=sum(released),
                sdf_to_water=water==sdf,mask_to_sunlight=dye==mask if masked else None)


def exercise(folder, args, baseline):
    sc = CTX.scene
    sc.ac_live = sc.ac_adaptive = sc.ac_hide_source = False
    sc.ac_device_index = args.device
    assert sc.ac_device_index==args.device
    sc.ac_cloud.folder,sc.ac_cloud.preview = str(folder),'96'
    sc.ac_cloud.seed,sc.ac_cloud.force = 13,True
    bpy.ops.mesh.primitive_cube_add(size=4.)
    source = CTX.object
    source.scale = (1.,.78,.85)
    mask = sphere('mask',1.6,1.8)
    cutter = sphere('cutter',.85,-1.65)
    CTX.view_layer.update()
    objects = (source,mask,cutter)
    before = originals(objects)
    if args.against:
        expected = json.loads(args.against.read_bytes())['evidence']
        assert before==expected['sources'], (before,expected['sources'])
    addon.select(CTX,source)
    addon.run(CTX,'MODEL')
    ob = CTX.object
    p = ob.ac_cloud
    assert p.source==source and p.surface=='SOLID' and not p.weather_on
    p.quality,p.shell = str(args.level),6.
    p.follow_sun = p.auto_follow = False
    for operand in (mask,cutter):
        p.bool_add_obj = operand
        addon.run(CTX,'BOOL_ADD')
    m,cut = p.booleans
    assert m.obj==mask and cut.obj==cutter
    m.op,m.smooth,cut.op = 'MASK',8.,'SUBTRACT'
    captured = outlines(p)
    if args.against:
        assert captured==expected['outlines'], (captured,expected['outlines'])
    fields,allocations = {},{}
    for name,surface,csg in [('solid','SOLID',False),('shell','SHELL',False),('shell_cut','SHELL',True)]:
        p.surface,cut.enabled = surface,csg
        for suffix,weight in [('',None),('_mask',0.),('_boost',2.)]:
            label = name+suffix
            m.enabled,m.weight = weight is not None,weight if weight is not None else 0.
            CTX.view_layer.update()
            model,_,recipe = addon.E.plan(p,addon.controls(ob),False,addon.geometry.packet(p))
            dims = model['dims']
            assert max(dims)==args.level and bool(model['baked_shell'])==csg
            assert [item['op'] for item in model['bool_ops']]==(
                (['MASK'] if m.enabled else [])+(['SUBTRACT'] if csg else []))
            allocations[label] = measured_bake(dims,m.enabled,baseline)
            assert CTX.object==ob and p.stage=='BAKED' and p.key==recipe and p.snapshot==addon.snapshot(ob)
            path = Path(bpy.path.abspath(ob.data.filepath)).resolve()
            assert not ob.data.is_sequence and path.parent==folder and path.stem.endswith(recipe)
            fields[label] = dict(recipe=recipe,dims=dims,mesh=model['mesh'],surface=surface,
                                 baked_shell=csg,weight=weight,grids=decode(path,dims,recipe))
            assert originals(objects)==before and outlines(p)==captured, label+' source or outline changed'
        variants = [fields[name+suffix] for suffix in ('_mask','','_boost')]
        assert all(item['dims']==variants[0]['dims'] for item in variants)
        low,normal,high = (item['grids']['density']['sum'] for item in variants)
        assert 0<low<normal<high, name+' mask did not change density'
        for field in FIELDS:
            assert len({item['grids'][field]['sha256'] for item in variants})==3, (name,field)
    assert len({item['recipe'] for item in fields.values()})==len(fields)
    return dict(sources=before,outlines=captured,fields=fields),allocations


def main():
    global addon
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--against',type=Path)
    parser.add_argument('--level',type=int,choices=(256,384),default=256)
    parser.add_argument('--device',type=int,default=0)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    if not __debug__ or not bpy.app.background or bpy.data.filepath or '--factory-startup' not in sys.argv:
        raise RuntimeError('Use a fresh background Blender with factory startup and assertions enabled')
    assert '--disable-autoexec' in sys.argv and 'aurelia_clouds' not in sys.modules
    assert args.report.is_absolute() and args.report.parent.is_dir() and not args.report.exists()
    sys.path.insert(0,str(ROOT))
    import aurelia_clouds as addon
    package = ROOT/'aurelia_clouds'
    assert Path(addon.__file__).resolve()==package/'__init__.py'
    version = list(addon.bl_info['version'])
    baseline = version==[2,0,2]
    assert args.device>=0
    identity = dict(blender=bpy.app.version_string,build=bpy.app.build_hash.decode(),device=args.device,
                    adapter=addon.device.adapters()[args.device],level=args.level,
                    ptx_sha256=sha(package/'cumulus.ptx'),script_sha256=sha(Path(__file__)))
    old = json.loads(args.against.read_bytes()) if args.against else None
    if args.against:
        assert not baseline and old['status']=='PASS' and old['version']==[2,0,2]
        assert old['identity']==identity, 'Blender, adapter, level, PTX or script mismatch'
    addon.register()
    try:
        with TemporaryDirectory(prefix='rc-mask-') as temp:
            evidence,memory = exercise(Path(temp).resolve(),args,baseline)
    finally:
        addon.unregister()
    reductions = {}
    if args.against:
        assert old['evidence']['sources']==evidence['sources'] and old['evidence']['outlines']==evidence['outlines']
        assert old['evidence']['fields'].keys()==evidence['fields'].keys()
        for label,case in evidence['fields'].items():
            assert old['evidence']['fields'][label]==case, label+' recipe, grid values or metadata mismatch'
            delta = old['buffers'][label]['peak_bytes']-memory[label]['peak_bytes']
            assert delta==memory[label]['grid_bytes']*(1 if case['weight'] is None else 2), label+' peak'
            reductions[label] = delta
    report = dict(status='PASS',version=version,identity=identity,evidence=evidence,buffers=memory,
                  compared_to_202=bool(args.against),saved_bytes=reductions,
                  module_sha256={k:sha(package/k) for k in ('__init__.py','device.py','engine.py')},
                  peak_scope='Live CUDA buffer sizes requested by BAKE, excluding context and driver overhead')
    with args.report.open('x',encoding='utf8') as stream:
        json.dump(report,stream,ensure_ascii=False,indent=2,allow_nan=False)
    print('MASK BUFFERS PASS',version,len(memory),'cases',len(reductions),'compared')


if __name__=='__main__':
    main()
