"""Sample evaluated splines by arc length, polygons by world surface area."""
import math
import numpy as np
from mathutils import Vector

def _guide(ctx,settings):
    mode=getattr(settings,'sea_distribution','自由')
    if mode=='自由':return None
    src=settings.sea_path
    if not src or src.type not in ('MESH','CURVE'):
        raise ValueError('请指定曲线或网格作为引导对象')
    obj=src.evaluated_get(ctx.evaluated_depsgraph_get())
    mesh=obj.to_mesh()
    try:
        points=np.array([tuple(obj.matrix_world @ v.co) for v in mesh.vertices],dtype=float)
        if mode=='曲线':
            indices=[tuple(edge.vertices) for edge in mesh.edges]
        else:
            mesh.calc_loop_triangles()
            indices=[tuple(t.vertices) for t in mesh.loop_triangles]
        if mode=='区域' and not indices and mesh.edges:
            from mathutils.geometry import tessellate_polygon
            links={}
            for edge in mesh.edges:
                a,b=edge.vertices
                links.setdefault(a,[]).append(b)
                links.setdefault(b,[]).append(a)
            if any(len(v)!=2 for v in links.values()):raise ValueError('区域需要闭合轮廓')
            rings=[]
            ordered=[]
            while links:
                idx=next(iter(links))
                ring=[]
                while idx in links:
                    point=points[idx]
                    ring.append(Vector((point[0],point[1],0)))
                    ordered.append(point)
                    nxt=links.pop(idx)
                    idx=next((x for x in nxt if x in links),-1)
                rings.append(ring)
            indices=tessellate_polygon(rings)
            points=np.array(ordered)
        if not indices:raise ValueError('曲线需要边，区域需要闭合轮廓，地表需要面')
        vertices=points[np.array(indices)]
    finally:obj.to_mesh_clear()
    if mode=='曲线':
        weights=np.linalg.norm(vertices[:,1]-vertices[:,0],axis=1)
    else:
        if mode=='区域':vertices[:,:,2]=0
        weights=np.linalg.norm(np.cross(vertices[:,1]-vertices[:,0],vertices[:,2]-vertices[:,0]),axis=1)
    cdf=np.cumsum(weights)
    if cdf[-1]<1.e-6:raise ValueError('引导对象面积或长度为零')
    spread=settings.sea_spread
    def sample(rng,z):
        tri=vertices[np.searchsorted(cdf,rng.random()*cdf[-1],side='right')]
        a,b=tri[:2]
        t=rng.random()
        if mode=='曲线':
            pos=a+t*(b-a)
            pos[:2]+=rng.normal(0,spread,2)
        else:
            u=math.sqrt(t)
            pos=(1-u)*a+u*(b+rng.random()*(tri[2]-b))
        pos[2]+=z
        return pos
    return sample

def sampler(ctx,settings):
    guide=_guide(ctx,settings)
    sc=ctx.scene
    camera=sc.camera
    if not (getattr(settings,'sea_frustum',False) and camera):return guide
    from bpy_extras.object_utils import world_to_camera_view
    def preferred(rng,z):
        best=None
        score=float('inf')
        for _ in range(10):
            if guide:candidate=guide(rng,z)
            else:candidate=np.array([*rng.uniform(-.5,.5,2)*settings.sea_area,z])
            v=world_to_camera_view(sc,camera,Vector(candidate))
            if camera.data.clip_start<v.z<camera.data.clip_end and 0<v.x<1 and 0<v.y<1:
                return candidate
            cost=abs(v.x-.5)+abs(v.y-.5)+(10 if v.z<=0 else 0)
            if best is None or cost<score:best,score=candidate,cost
        return best
    return preferred

def drive(root,settings,sc):
    if not getattr(settings,'sea_motion',False):return
    # One native driver per horizontal axis, no per-cloud handlers or unique VDBs.
    root['speed']=settings.sea_speed
    root['wind']=settings.sea_wind
    for axis,fn in enumerate(('cos','sin')):
        d=root.driver_add('location',axis).driver
        for key in ('speed','wind'):
            var=d.variables.new()
            var.name=key
            var.targets[0].id=root
            var.targets[0].data_path='["'+key+'"]'
        d.expression=f'{fn}(wind)*speed*(frame-{sc.frame_start})*{sc.render.fps_base/sc.render.fps:.10f}'
