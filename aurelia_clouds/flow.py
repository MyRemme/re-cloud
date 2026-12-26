"""Blender-independent, deterministic wind field and height profiles."""
import math
import numpy as np

def padding(w,span):
    if not w:return np.zeros(3)
    dx,dy=w['dir']
    stretch=w['stretch']
    scale=max(1.,max(w['curves'][1]))
    reach=(abs(dx)*span[0]+abs(dy)*span[1])*stretch*.5*scale
    reach+=abs(w['shear'])*max(w['curves'][3])*.55
    pad=np.asarray(span)*(scale-1.)*.5
    pad[2]=0
    return pad+np.array([abs(dx)*reach,abs(dy)*reach,0.])

def install(model,w,center,span):
    if not w:return
    unit=model['unit']
    dx,dy=w['dir']
    speed=w['speed']
    roll=w['roll']
    duration=w['duration']
    phase=w['phase']
    if w['loop']:
        theta=phase*math.tau
        t=math.sin(theta)*duration/math.tau
        side=(1.-math.cos(theta))*duration/math.tau
        life=.5-.5*math.cos(theta)
    else:
        t=phase*duration
        side=0.
        life=phase
    drift=w['drift']*speed
    origin=np.array(model['origin'])+np.array([dx*t-dy*side,dy*t+dx*side,0])*drift
    if 'source_offset' in w:
        # A translated source moves the VDB transform rather than stretching
        # the mesh grid. Local regions must see the same shifted origin.
        origin+=w['source_offset']
    origin[2]+=w['rise']*t
    model['origin']=origin.tolist()
    tx=dx*speed*8*t-dy*roll*9*side
    ty=dy*speed*8*t+dx*roll*9*side
    tz=roll*10*t+speed*5*side
    # ABI: 20 scalars, 6 responses, 5 x 5 curve samples, then 18 floats per region.
    data=[unit,*origin,center[2]-span[2]*.5,1./max(1.,span[2]),*center[:2],
          dx,dy,1./(1.+w['stretch']),w['shear'],w['swirl'],
          (w['growth']-w['fade'])*12*life,max(.005,1.-w['fade']*life),
          len(w['regions']),tx,ty,tz,w['turbulence'],*w['response']]
    custom=len(w['curves'][0])==33
    if custom:data.extend([-1.]*25)
    else:
        for curve in w['curves']:data.extend(curve)
    for region in w['regions']:data.extend(region)
    assert len(data)==51+18*len(w['regions'])
    data.extend([0.]*(18*(8-len(w['regions']))))
    if custom:
        for curve in w['curves']:data.extend(curve)
    else:data.extend([0.]*165)
    model['weather']=[float(v) for v in data]
