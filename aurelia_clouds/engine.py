"""Physical units are Blender meters. Grid origin stays fixed across bake resolutions."""
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
import json, os, math, time, uuid, hashlib
import numpy as np
from . import flow
from .shape import W,H,F,detailed
HOME=Path(__file__).parent
PROFILES=json.loads((HOME/'profiles.json').read_text(encoding='utf8'))
VERSION=hashlib.sha256((HOME/'cumulus.ptx').read_bytes()+b'fields-3').hexdigest()
# 1.3 cache namespace for the bit-identical static specialization.
# A new PTX must invalidate that compatibility exception until revalidated.
STATIC_VERSION='718818366b3b14a479286af111ae59ca5ac09b8fd52c8887e6f354e6eb5b2e4e'
if hashlib.sha256((HOME/'cumulus.ptx').read_bytes()).hexdigest()!='e94946a9d9efde38cd0db2ef3e423866dbf2c59fed4faf53c798b52d86d253f4':
    STATIC_VERSION=VERSION
def anchors(p):
    m=PROFILES[p.profile]
    scale=p.width/((m['dims'][0]-1)*m['pitch'])
    stretch=np.array([1,p.depth,p.height])
    for x,y,a,b,c,z in m['cells']:
        center=np.array([(x-W/2)*(1+z/F),z,(H/2-y)*(1+z/F)])
        yield (center-m['mid'])*scale*stretch,np.array([a,c,b])*scale*stretch

LAYERS=('warp','macro','billow','cell','edge','micro')
NOISE_FIELDS=tuple(k+'_'+f for k in LAYERS for f in ('on','gain','scale','seed'))+('octaves','roughness')
MESH_FIELDS=('surface','shell','inflate','fidelity','mesh_span')
LIGHT_FIELDS=('silver_lining','multi_scatter','translucency','sky_fill','bottom_shadow')
LAST_STATS=dict(cache_hit=False,relight_only=False,sdf_hit=False)
def layers(p):
    return [[getattr(p,k+'_gain') if getattr(p,k+'_on') else 0.,1/getattr(p,k+'_scale'),getattr(p,k+'_seed')*.8431] for k in LAYERS]

def _light_dict(p):
    return {k:float(getattr(p,k,1.0)) for k in LIGHT_FIELDS}

def _noise_extents(data,erosion,boil):
    """Compute extra margin, narrow-band width, and cutoff for high noise gain or erosion.
    Preserves exact 1.2.0 values (0.0, 0.0, 32.0 * boil) when all gains <= 1.0 and erosion <= 1.0.
    """
    gains=[max(0.,float(layer[0])) for layer in data]
    er=max(0.,float(erosion))
    if er<=1.0 and all(g<=1.0 for g in gains):
        return 0.,0.,32.*boil
    g_warp,g_macro,g_billow,g_cell,g_edge,g_micro=gains
    warp_extra=max(0.,g_warp-1.0)*20.*boil
    cur_push=er*(9.76*g_billow+5.48*g_cell+6.5*g_edge+5.80*g_micro)+6.5*g_macro
    default_push=9.76+5.48+6.5+5.80+6.5
    push_extra=max(0.,cur_push-default_push)*boil
    extra_margin=warp_extra+push_extra
    extra_band=push_extra+warp_extra*.5
    cutoff=(32.+max(0.,cur_push-default_push)*1.15)*boil
    return extra_margin,extra_band,cutoff

def _unpack_mesh(mesh):
    if isinstance(mesh,dict):
        points,faces=mesh['base']
        ops=list(mesh.get('ops') or ())
        return points,faces,ops
    points,faces=mesh
    return points,faces,[]


@lru_cache(maxsize=16)
def _profile_balls(profile, seed, boil):
    """Weather and lighting vary per frame, but the seeded profile often does not."""
    result = detailed(PROFILES[profile]['cells'], seed, boil)
    result.setflags(write=False)
    return result

def plan(p,controls,draft,mesh=None,weather=None):
    w=weather or getattr(p,'weather',None)
    data=layers(p)
    if mesh is not None:return mesh_plan(p,draft,mesh,data,w)
    m=PROFILES[p.profile]
    unit=p.width/((m['dims'][0]-1)*m['pitch'])
    seed=m['seed']+p.seed*.17307
    boil=m['boil']*p.turbulence
    if controls is None:
        balls=_profile_balls(p.profile,seed,boil).copy()
        stretch=np.array([1,p.depth,p.height])
        balls[:,:3]=(balls[:,:3]-m['mid'])*stretch+m['mid']
        balls[:,3:6]/=stretch
        balls[:,6:]*=(p.depth*p.height)**(1/3)
    else:
        if not 1<=len(controls)<=96:raise ValueError('请保留 1 到 96 个控制球，或退出控制球模式')
        cells=[]
        for loc,radius in controls:
            pos=np.array(loc)/unit+m['mid'];rx,ry,rz=np.abs(radius)/unit
            if min(rx,ry,rz)<.01 or max(rx,ry,rz)>5000:raise ValueError('控制球尺寸超出范围')
            # Use local coordinates here to avoid perspective singularities.
            cells.append([*pos,rx,ry,rz])
        balls=detailed(cells,seed,boil,local=True)
    extra_margin,_,cutoff=_noise_extents(data,p.erosion,boil)
    margin=29*boil+4+extra_margin
    lower=(balls[:,:3]-1/balls[:,3:6]).min(0)-margin
    upper=(balls[:,:3]+1/balls[:,3:6]).max(0)+margin
    center=(upper+lower)*.5
    span=upper-lower-2*margin
    if w:
        pad=flow.padding(w,span)
        lower=lower-pad
        upper=upper+pad
    if not np.all(np.isfinite(upper-lower)) or max(upper-lower)>1e5:raise ValueError('控制球分布范围过大')
    if not w and not draft and p.quality=='SOURCE' and controls is None and not p.seed and p.turbulence==p.height==p.depth==1 and extra_margin==0.:
        dims=m['dims'];pitch=m['pitch'];lower=np.array(m['lower'])
    else:
        target=int(p.preview if draft else p.quality) if draft or p.quality!='SOURCE' else max(m['dims'])
        pitch=float(max(upper-lower)/max(target-1,1))
        # All selectable lengths are multiples of eight. A rounded float32
        # quotient must not add an extra eight-voxel block beyond the chosen limit.
        blocks=np.ceil((upper.astype(np.float64)-lower)/pitch/8+0.125-1e-6)
        dims=np.clip(blocks.astype(int)*8,8,target).tolist()
        lower=(upper+lower-(np.array(dims)-1)*pitch)*.5
    n=math.prod(dims)
    if n>160000000:raise ValueError('网格超过 1.6 亿体素，请降低烘焙档位')
    az,el=p.azimuth,p.elevation
    balls_arr=np.ascontiguousarray(balls,dtype='f')
    density_spec=dict(layers=data,octaves=p.octaves,rough=p.roughness,dims=dims,pitch=pitch,lower=lower.tolist(),
        seed=seed,boil=boil,opacity=m['opacity']*p.density,erosion=p.erosion,cutoff=cutoff)
    if w:
        density_spec['weather']=w
        density_spec['unit']=unit
    density_key=hashlib.sha256((VERSION if w else STATIC_VERSION).encode()+b'rho:'+json.dumps(density_spec,sort_keys=True).encode()+balls_arr.tobytes()).hexdigest()[:20]
    model=dict(layers=data,octaves=p.octaves,rough=p.roughness,dims=dims,pitch=pitch,lower=lower.tolist(),origin=((lower-m['mid'])*unit).tolist(),
        seed=seed,boil=boil,opacity=m['opacity']*p.density,erosion=p.erosion,cutoff=cutoff,unit=unit,
        tint=m['tint']+p.bias,boost=m['boost']*p.light,
        sun=[math.cos(el)*math.cos(az),math.cos(el)*math.sin(az),math.sin(el)],
        density_key=density_key,**_light_dict(p))
    flow.install(model,w,center,span)
    key=hashlib.sha256((VERSION if w else STATIC_VERSION).encode()+json.dumps(model,sort_keys=True).encode()+balls_arr.tobytes()).hexdigest()[:20]
    return model,balls_arr,key

def mesh_plan(p,draft,mesh,data,w):
    points,faces,ops=_unpack_mesh(mesh)
    target=int(p.preview if draft else ('384' if p.quality in ('','SOURCE') else p.quality))
    # All geometric quantities are expressed in a normalized 512-unit frame.
    unit=p.mesh_span/512.
    shell=p.shell*2.56 if p.surface=='SHELL' else 0.
    offset=p.inflate*5.12
    boil=p.turbulence*(1.15-.9*p.fidelity)
    extra_margin,extra_band,cutoff=_noise_extents(data,p.erosion,boil)
    max_abs=np.max(np.abs(points),axis=0).astype(float)
    extra_op_pad=0.
    for op in ops:
        kind=str(op.get('op','UNION'))
        if kind in ('UNION','SMOOTH_UNION'):
            v_op=op['verts']
            if len(v_op):
                max_abs=np.maximum(max_abs,np.max(np.abs(v_op),axis=0).astype(float))
            op_surf=str(op.get('surface','AUTO'))
            op_closed=bool(op.get('closed',True))
            if op_surf=='SHELL' or (op_surf=='AUTO' and not op_closed):
                extra_op_pad=max(extra_op_pad,float(op.get('shell',4.0))*2.56)
            if kind=='SMOOTH_UNION':
                extra_op_pad=max(extra_op_pad,float(op.get('smooth',8.0))*2.56)
    margin=44.*boil+shell+abs(offset)+12.+extra_margin+extra_op_pad
    span=max_abs*2.+2.*margin+2*flow.padding(w,max_abs*2.)
    pitch=float(max(span)/(target-1))
    dims=np.clip(np.ceil((span/pitch+1)/8-1e-6).astype(int)*8,8,target).tolist()
    if math.prod(dims)>160000000:raise ValueError('网格超过 1.6 亿体素，请降低烘焙档位')
    lower=-(np.array(dims)-1)*pitch*.5
    az,el=p.azimuth,p.elevation
    h=hashlib.sha256(np.ascontiguousarray(points));h.update(np.ascontiguousarray(faces))
    bool_ops=[]
    for op in ops:
        v_op=np.ascontiguousarray(op['verts'])
        t_op=np.ascontiguousarray(op['tri'])
        op_hash=op.get('hash')
        if not op_hash:
            oh=hashlib.sha256(v_op);oh.update(t_op)
            op_hash=oh.hexdigest()
        meta=dict(
            op=str(op.get('op','UNION')),
            closed=bool(op.get('closed',True)),
            surface=str(op.get('surface','AUTO')),
            shell=float(op.get('shell',4.0)),
            smooth=float(op.get('smooth',8.0)),
            weight=float(op.get('weight',1.0)),
            hash=str(op_hash),
        )
        bool_ops.append(meta)
        h.update(json.dumps(meta,sort_keys=True).encode())
    mesh_digest=h.hexdigest()
    band=max(4.*pitch,shell+abs(offset)+max(12.,18.*boil)+extra_band)
    has_csg=any(op['op'] in ('UNION','SUBTRACT','INTERSECT','SMOOTH_UNION') for op in bool_ops)
    baked_shell=bool(shell>0. and has_csg)
    density_spec=dict(dims=dims,pitch=pitch,lower=lower.tolist(),
        seed=5.32+p.seed*.17307,boil=boil,opacity=p.density,erosion=p.erosion,
        mesh=mesh_digest,bool_ops=bool_ops,shell=shell,baked_shell=baked_shell,offset=offset,
        layers=data,octaves=p.octaves,rough=p.roughness,band=band,cutoff=cutoff)
    if w:
        density_spec['weather']=w
        density_spec['unit']=unit
    density_key=hashlib.sha256((VERSION if w else STATIC_VERSION).encode()+b'rho:'+json.dumps(density_spec,sort_keys=True).encode()).hexdigest()[:20]
    model=dict(dims=dims,pitch=pitch,lower=lower.tolist(),origin=(lower*unit).tolist(),unit=unit,
        seed=5.32+p.seed*.17307,boil=boil,opacity=p.density,erosion=p.erosion,cutoff=cutoff,
        tint=.025+p.bias,boost=p.light*1.1,sun=[math.cos(el)*math.cos(az),math.cos(el)*math.sin(az),math.sin(el)],
        mesh=mesh_digest,bool_ops=bool_ops,shell=shell,baked_shell=baked_shell,offset=offset,
        layers=data,octaves=p.octaves,rough=p.roughness,band=band,
        density_key=density_key,**_light_dict(p))
    flow.install(model,w,[0.,0.,0.],max_abs*2.)
    key=hashlib.sha256((VERSION if w else STATIC_VERSION).encode()+json.dumps(model,sort_keys=True).encode()).hexdigest()[:20]
    return model,mesh,key

_SDF_CACHE_MAX_ITEMS=6
_SDF_CACHE_MAX_BYTES=256*1024**2
_sdf_cache=OrderedDict()
_DENSITY_CACHE_MAX_ITEMS=6
_DENSITY_CACHE_MAX_BYTES=256*1024**2
_density_cache=OrderedDict()

def _sdf_entry_nbytes(item):
    sdf,mask=item
    return sdf.nbytes+(mask.nbytes if mask is not None else 0)

def _density_cache_put(dkey,arr):
    nbytes=arr.nbytes
    if nbytes>_DENSITY_CACHE_MAX_BYTES:return
    if dkey in _density_cache:
        _density_cache.pop(dkey)
    total=sum(a.nbytes for a in _density_cache.values())
    while _density_cache and (len(_density_cache)>=_DENSITY_CACHE_MAX_ITEMS or total+nbytes>_DENSITY_CACHE_MAX_BYTES):
        _,evicted=_density_cache.popitem(last=False)
        total-=evicted.nbytes
    _density_cache[dkey]=arr

def distance_and_mask(model,mesh):
    import openvdb as v
    points,faces,ops=_unpack_mesh(mesh)
    dims=model['dims'];pitch=model['pitch']
    baked_shell=bool(model.get('baked_shell',False))
    shell_val=float(model.get('shell',0.))
    key=(model['mesh'],tuple(dims),pitch,model['band'],baked_shell,shell_val)
    cached=_sdf_cache.get(key)
    if cached is not None:
        _sdf_cache.move_to_end(key)
        LAST_STATS['sdf_hit']=True
        return cached
    LAST_STATS['sdf_hit']=False
    transform=v.createLinearTransform(pitch)
    transform.postTranslate(tuple(model['lower']))
    band=float(model['band'])
    base_shell_pad=shell_val if baked_shell else 0.
    base_hw_units=base_shell_pad+band
    for op in ops:
        if str(op.get('op','UNION'))=='SMOOTH_UNION':
            base_hw_units=max(base_hw_units,base_shell_pad+max(1e-3,float(op.get('smooth',8.0))*5.12)*1.1+band)
    grid=v.FloatGrid.createLevelSetFromPolygons(
        np.ascontiguousarray(points,dtype=np.float32),
        np.ascontiguousarray(faces,dtype=np.uint32),
        transform=transform,
        halfWidth=max(3.0,base_hw_units/pitch))
    sdf=np.empty(dims,dtype=np.float32)
    grid.copyToArray(sdf)
    if baked_shell:
        sdf=np.abs(sdf)-np.float32(shell_val)
    mask_arr=None
    for op in ops:
        v_op=op.get('verts')
        t_op=op.get('tri')
        if v_op is None or t_op is None or len(v_op)==0 or len(t_op)==0:
            continue
        kind=str(op.get('op','UNION'))
        op_surf=str(op.get('surface','AUTO'))
        op_closed=bool(op.get('closed',True))
        use_shell=(op_surf=='SHELL') or (op_surf=='AUTO' and not op_closed)
        op_shell=max(pitch*1.5,float(op.get('shell',4.0))*2.56) if use_shell else 0.
        op_hw_units=base_hw_units
        if use_shell:
            op_hw_units=max(op_hw_units,op_shell+band)
        if kind=='SMOOTH_UNION':
            op_hw_units=max(op_hw_units,op_shell+max(1e-3,float(op.get('smooth',8.0))*5.12)*1.1+band)
        elif kind=='MASK':
            k_mask=max(pitch*1.5,float(op.get('smooth',8.0))*2.56)
            op_hw_units=max(op_hw_units,op_shell+k_mask*1.2+pitch)
        g2=v.FloatGrid.createLevelSetFromPolygons(
            np.ascontiguousarray(v_op,dtype=np.float32),
            np.ascontiguousarray(t_op,dtype=np.uint32),
            transform=transform,
            halfWidth=max(3.0,op_hw_units/pitch))
        sd2=np.empty(dims,dtype=np.float32)
        g2.copyToArray(sd2)
        if use_shell:
            sd2=np.abs(sd2)-np.float32(op_shell)
        if kind=='UNION':
            np.minimum(sdf,sd2,out=sdf)
        elif kind=='SUBTRACT':
            np.maximum(sdf,-sd2,out=sdf)
        elif kind=='INTERSECT':
            np.maximum(sdf,sd2,out=sdf)
        elif kind=='SMOOTH_UNION':
            k=np.float32(max(1e-3,float(op.get('smooth',8.0))*5.12))
            h=np.clip(np.float32(0.5)+np.float32(0.5)*(sd2-sdf)/k,np.float32(0.0),np.float32(1.0))
            sdf=np.ascontiguousarray(sd2*(np.float32(1.0)-h)+sdf*h-k*h*(np.float32(1.0)-h),dtype=np.float32)
        elif kind=='MASK':
            k=np.float32(max(pitch*1.5,float(op.get('smooth',8.0))*2.56))
            inside=np.clip(np.float32(0.5)-sd2/(np.float32(2.0)*k),np.float32(0.0),np.float32(1.0))
            inside=inside*inside*(np.float32(3.0)-np.float32(2.0)*inside)
            w=np.float32(max(0.0,float(op.get('weight',1.0))))
            m=(np.float32(1.0)-inside)+inside*w
            if mask_arr is None:
                mask_arr=np.ascontiguousarray(m,dtype=np.float32)
            else:
                mask_arr*=m
    sdf=np.ascontiguousarray(sdf,dtype=np.float32)
    entry=(sdf,mask_arr)
    nbytes=_sdf_entry_nbytes(entry)
    if nbytes<=_SDF_CACHE_MAX_BYTES:
        total=sum(_sdf_entry_nbytes(item) for item in _sdf_cache.values())
        while _sdf_cache and (len(_sdf_cache)>=_SDF_CACHE_MAX_ITEMS or total+nbytes>_SDF_CACHE_MAX_BYTES):
            _,evicted=_sdf_cache.popitem(last=False)
            total-=_sdf_entry_nbytes(evicted)
        _sdf_cache[key]=entry
    return entry

def distance_volume(model,mesh):
    return distance_and_mask(model,mesh)[0]

def cached_grids(path,key):
    """A preview file may have changed since its last successful attachment."""
    import openvdb as v
    try:
        meta=v.readAllGridMetadata(str(path))
        return (len(meta)==2 and {g.name for g in meta}=={'density','sunlight'}
                and all(g['recipe']==key for g in meta))
    except Exception:
        return False

def _grid_values(arr, density, factor=None):
    """Quantize and check every value in cache-sized slices of the host grid."""
    flat=arr.reshape(-1) if arr.flags.c_contiguous else None
    step=256*1024
    positive=not density
    for i in range(0,arr.size,step):
        part=flat[i:i+step] if flat is not None else arr
        if factor is not None:
            part*=factor
            np.rint(part,out=part)
            part/=factor
        if not np.isfinite(part).all():
            return False
        if not positive and part.max()>0:
            positive=True
        if flat is None:
            break
    return positive


def bake(plan_data,folder,draft,refresh=False,device_factory=None,sequence_file=None,*,device_index=0):
    import openvdb as v
    LAST_STATS.update(cache_hit=False,relight_only=False,sdf_hit=False)
    model,balls,key=plan_data
    folder.mkdir(parents=True,exist_ok=True)
    path=sequence_file or folder/(('Preview_' if draft else 'Cloud_')+key+'.vdb')
    if path.exists() and not refresh and cached_grids(path,key):
        LAST_STATS['cache_hit']=True
        return path,True
    if path.exists() and not sequence_file:path=folder/(path.stem+'_'+uuid.uuid4().hex[:8]+'.vdb')
    from .device import Driver,ci,cf,cleanup_step
    shape=model['dims'];n=math.prod(shape)
    args=[ci(k) for k in shape]+[cf(e) for e in model['lower']]+[cf(model['pitch']),cf(model['seed'])]
    unit=model['unit']
    dkey=model.get('density_key')
    cached_rho=None
    if dkey and not refresh:
        cached_rho=_density_cache.get(dkey)
        if cached_rho is not None and tuple(cached_rho.shape)==tuple(shape):
            _density_cache.move_to_end(dkey)
        else:
            cached_rho=None
    grids=[]
    dev=device_factory() if device_factory else Driver(device_index=device_index)
    cleanup=dev.tidy if device_factory else dev.close
    try:
        if cached_rho is not None:
            LAST_STATS['relight_only']=True
            rho=dev.upload(cached_rho)
            dye,water=dev.allocate(n*4),dev.allocate(n*4)
        else:
            if 'mesh' in model:
                sdf,mask_arr=distance_and_mask(model,balls)
                p=dev.upload(sdf)
                count=0
            else:
                mask_arr=None
                p=dev.upload(balls)
                count=len(balls)
            layers_ptr=dev.upload(np.ascontiguousarray(model['layers'],dtype='f'))
            rho=dev.allocate(n*4)
            if mask_arr is None:
                dye=dev.allocate(n*4)
            # p is a full float32 grid only for a mesh. The density kernel
            # finishes before illumination, so its SDF upload can then hold
            # water. No host SDF, mask or raw density is overwritten.
            water=p if 'mesh' in model else dev.allocate(n*4)
            shell_arg=0. if model.get('baked_shell') else float(model.get('shell',0.))
            cutoff_arg=float(model.get('cutoff',32.*model['boil']))
            extra=[dev.upload(np.asarray(model['weather'],dtype='f'))] if 'weather' in model else []
            dev.run('weather_puffs' if extra else 'puffs',n,rho,p,ci(count),*args,cf(model['boil']),cf(model['opacity']),cf(model['erosion']),
                    layers_ptr,ci(model['octaves']),cf(model['rough']),cf(shell_arg),
                    cf(model.get('band',0.)),cf(model.get('offset',0.)),cf(cutoff_arg),*extra)
            if mask_arr is not None:
                # apply_mask is synchronous. illuminate writes all sunlight
                # values, including empty cells, over the spent mask upload.
                dye=dev.upload(mask_arr)
                dev.run('apply_mask',n,rho,dye)
            if not sequence_file and dkey and n*4<=_DENSITY_CACHE_MAX_BYTES:
                rho_cpu=dev.read(rho,shape)
                if _grid_values(rho_cpu,True):
                    _density_cache_put(dkey,rho_cpu)
        light_args=[cf(float(model.get(k,1.0))) for k in LIGHT_FIELDS]
        dev.run('illuminate',n,rho,dye,water,*args,cf(unit),cf(model['tint']),cf(model['boost']),
                *[cf(k) for k in model['sun']],*light_args)
        for name,addr,f in [('density',water,737*unit),('sunlight',dye,520.)]:
            arr=dev.read(addr,shape)
            if not _grid_values(arr,name=='density',f):
                if 'mesh' in model:
                    raise ValueError('空云体，请尝试切换为壳层模式、增大壳厚/膨胀或提高精度')
                raise ValueError('空云体，请提高精度或放大控制球')
            grid=v.FloatGrid();grid.copyFromArray(arr);del arr
            transform=v.createLinearTransform(model['pitch']*unit)
            transform.postTranslate(tuple(model['origin']))
            grid.transform=transform
            grid.gridClass=v.GridClass.FOG_VOLUME;grid.saveFloatAsHalf=True;grid.name=name
            grid['recipe']=key
            grids.append(grid)
    except BaseException as error:
        cleanup_step(error,cleanup)
        raise
    else:
        cleanup()
    tmp=folder/('.'+uuid.uuid4().hex+'.vdb')
    try:
        v.write(str(tmp),grids=grids)
        if len(v.readAllGridMetadata(str(tmp)))!=2:raise IOError('OpenVDB 文件检查未通过')
        for delay in (0.,.03,.08):
            if delay:time.sleep(delay)
            try:
                os.replace(tmp,path)
                break
            except PermissionError:
                continue
        else:
            if sequence_file:raise PermissionError('帧文件被占用，请先解除序列加载')
            alt=folder/(path.stem+'_'+uuid.uuid4().hex[:8]+'.vdb')
            os.replace(tmp,alt)
            path=alt
    finally:
        if tmp.exists():
            try:tmp.unlink()
            except OSError:pass
    return path,False
