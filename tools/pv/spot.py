"""24- and 36-second horizontal and portrait cuts from our camera masters and T29 bake.
Example from project root, with dependencies available as in film.py:
python tools/pv/spot.py releases/PV203 --work releases/PV20 --format wide --proof
Use --format tall for portrait and omit --proof for the final mux. See read_take.py.
Add --extended to use the entire 36 second cue, cloud library and animation take.
"""
import argparse
from functools import lru_cache
import json
from math import pi, cos, sin
from pathlib import Path
import os
import subprocess
import time

import numpy as np
import skia as sk
import film as f
from film import plate, dot, line, box, text, enter, ramp, paint, wash, color, sat

f.FONTS.update(song='STZHONGS.TTF',ink='STXINGKA.TTF',kai='STKAITI.TTF')
PAPER='FFF5DF'
WHITE='FFFDF8'
ORANGE='FFBB81'
SUN='FF8F59'
INK='101929'
FPS=24
N=576
CUTS=[0,58,116,173,230,288,346,461,576]
LONG_CUTS=[0,58,116,173,230,317,432,519,615,749,864]


def crop(path,src,dest,a=1):
    f.canvas.drawImageRect(f.image(path),sk.Rect.MakeXYWH(*src),sk.Rect.MakeXYWH(*dest),
                           f.SAMPLE,paint(WHITE,a))


def shot(k,idx,focus=.5):
    plate(master/k/f'{idx:04d}.png',0,0,W,H,offset=focus)


def shade(amount=.86):
    wash(0,H,0,H*.43,[(INK,amount),(INK,amount*.44),(INK,.06*amount),(INK,0)])


def label(s,x,y,a,align='left',size=24,c=PAPER):
    text(s,x,y,size,'medium',c,a,4.2,align)


def sun(x,y,r,p=1,shade=ORANGE):
    if p<=0:
        return
    canvas=f.canvas
    path=sk.Path()
    path.moveTo(x-r,y)
    path.cubicTo(x-r,y-r*1.32,x+r,y-r*1.32,x+r,y)
    path.close()
    canvas.save()
    canvas.clipRect(sk.Rect.MakeXYWH(x-r*1.1,y-r*p,2.2*r,r*p+1))
    canvas.drawPath(path,paint(shade,p))
    canvas.restore()
    line(x-r*1.55*p,y+6,x+r*1.55*p,y+6,shade,p,2.5)
    line(x-r*.68*p,y+14,x+r*.68*p,y+14,shade,p,2)


def title(t):
    shot('Lilac',t,.695)
    wash(0,H,0,H*.27,[(INK,.92),(INK,.66),(INK,.09),(INK,0)])
    y=H*(.677 if tall else .659)
    alpha=(.58+.42*ramp(t,0,12))*(1-ramp(t,50,58))
    v=enter(t,0,24)
    text('re-cloud',W/2,y-98-18*v,68 if tall else 62,'italic',PAPER,alpha,0,'center')
    for i,ch in enumerate('天光云影'):
        x=W/2+(i-1.5)*(185 if tall else 197)
        p=enter(t+5,2*i,19)
        text(ch,x,y+62+55*(1-p),166 if tall else 182,'song',WHITE,p*alpha,0,'center')
    y+=169
    text('Blender 体积云插件',W/2,y,43 if tall else 37,'cn',WHITE,alpha*v,5,'center')
    for side in (-1,1):
        x=W/2+side*(262 if tall else 237)
        line(x,y-13,x+side*v*99,y-13,ORANGE,alpha,2)
    box(0,0,W,H,INK,.32*(1-ramp(t,0,10)))


def scene(t,which):
    blue=which=='Azure'
    shot(which,t,.158 if blue else .809)
    shade(.85 if tall else .75)
    v=enter(t+1,0,13)
    a=v*(1-ramp(t,51,58))
    x=84 if tall else 118
    y=H-(371 if tall else 153)
    # Echo the source palette with small moving strokes under the scene name.
    if blue and extended:
        text('从一朵积云',x-4,y+(1-v)*36,100,'song',WHITE,a,6)
        hues=('BEDDFC','FFF6EE','F2BE8C')
    elif blue:
        text('42',x-6,y+(1-v)*36,159,'serif',PAPER,a,-5)
        text('种云形',x+205,y+(1-v)*36,83,'song',WHITE,a,8)
        hues=('BEDDFC','FFF6EE','F2BE8C')
    else:
        text('铺开一片云海',x-4,y+(1-v)*36,94 if tall else 102,'song',WHITE,a,6)
        hues=('80B5BC','BFDDDF','FFDFB9')
    for j,k in enumerate(hues):
        box(x+j*48,y+53,41*enter(t,2+j*2,12),7,k,a)
    text('晴空映雪' if blue else '雨后青岚',x+171,y+69,34 if tall else 30,'cn',WHITE,a,5)


@lru_cache(1)
def library():
    folder=f.REPO/'aurelia_clouds'
    names=json.loads((folder/'profiles.json').read_bytes())
    assert len(names)==42
    return [sk.Image.open(str(folder/'thumbs'/(name+'.png'))) for name in names]


def gallery(t):
    wash(0,H,W,0,[(INK,1),('192F48',1),('314666',1)])
    cols=6 if tall else 7
    side,gap=(147,8) if tall else (143,9)
    left,top=(79,475) if tall else (753,89)
    x,y=(83,335) if tall else (122,575)
    v=enter(t+2,0,18)
    if tall:
        label('CLOUD LIBRARY',x+5,y-104,v,size=27,c=ORANGE)
        text('42 种云形',x,y+18*(1-v),94,'song',WHITE,v,3)
    else:
        label('CLOUD LIBRARY',x+5,y-250,v,size=28,c=ORANGE)
        text('42',x-9,y+24*(1-v),245,'serif',PAPER,v,-9)
        text('种云形',x+6,y+149,89,'song',WHITE,v,7)
    for k,img in enumerate(library()):
        row,col=divmod(k,cols)
        a=enter(t+1,2.8*col+2.35*row,15)
        if a<=0:
            continue
        rect=sk.Rect.MakeXYWH(left+col*(side+gap),top+row*(side+gap)+27*(1-a),side,side)
        f.canvas.drawImageRect(img,rect,f.SAMPLE,paint(WHITE,a))


def relight(t):
    if extended:
        t=t*56/86
    root=f.REPO/'docs/v16'
    for k in ('before','after'):
        f.canvas.save()
        if k=='after':
            x=W*ramp(t,6,48)
            f.canvas.clipRect(sk.Rect.MakeXYWH(0,0,x,H))
        plate(root/f'Ember_{k}.png',0,0,W,H,offset=.72)
        f.canvas.restore()
    if 0<x<W:
        line(x,0,x,H*.61,WHITE,.91,2.8)
        for i in range(40):
            line(x,H*(.61+i*.002),x,H*(.612+i*.002),WHITE,.9*(1-i/40),2.8)
        dot(x,H*.42,9,WHITE)
        dot(x,H*.42,19,WHITE,.66,2.2)
    shade(.97)
    y=H-(365 if tall else 174)
    v=enter(t+2,0,14)
    a=v*(1-ramp(t,49,57))
    text('让光穿过云层',W/2,y+28*(1-v),97 if tall else 107,'song',WHITE,a,6,'center')
    text('同一份 VDB，重新调色',W/2,y+88,39,'cn',PAPER,a,3,'center')


def ui(t):
    shot('Ember',t,.79)
    if extended:
        t=t*57/114
    v=enter(t,0,16)
    a=ramp(t,0,7)*(1-ramp(t,51,59))
    shade(.91)
    if not tall:
        wash(60,0,1390,0,[(INK,.60*a),(INK,.6*a),(INK,.14*a),(INK,0)])
    path=work/'interface-c'
    # Unmodified controls in two states, cropped from the plugin's Blender panel.
    src=(1305,361,243,374)
    w=401 if not tall else 306
    h=w*src[3]/src[2]
    x=116 if not tall else 85
    y=H*.5-h*.5 if not tall else 871
    rect=(x-40*(1-v),y,w,h)
    box(rect[0]-2,y-2,w+4,h+4,WHITE,.53*a)
    crop(path/'Ember_default.png',src,rect,a)
    crop(path/'Ember_enhanced.png',src,rect,ramp(t,21,24)*a)
    lx=x+w+(68 if not tall else 46)
    ly=y+h*.64
    u=ramp(t,21,24)
    if tall:
        wash(W,H*.52,26,H*.52,[(INK,.24*a),(INK,.13*a),(INK,0)])
    text('透光与层次',lx,ly-13,53 if tall else 47,'cn',WHITE,a,3)
    text('80%' if u>=.5 else '0%',lx-3,ly+97,110,'serif',PAPER,a,0)
    p=enter(t,11,14)
    line(lx,ly+131,lx+225*p,ly+131,ORANGE,p*a,3)
    text('无需重新烘焙',lx,ly+212,52 if tall else 49,'song',WHITE,a,3)


def wind(t):
    # Each strip advances through a single 48-frame shot, never looping.
    for i in range(3):
        k=min(47,max(0,t-((0,19,39)[i] if extended else i*5)))
        src=work/'Aurelia_Wind'/f'{48*i+k:04d}.png'
        if tall:
            plate(src,0,i*640,W,640)
        else:
            plate(src,640*i,0,640,H,offset=(.344,.545,.58)[i])
    for j in (1,2):
        if tall:
            line(0,640*j,W,640*j,INK,.8,6)
        else:
            line(640*j,0,640*j,H,INK,.8,6)
    shade(.91 if not tall else .97)
    v=enter(t,0,12)
    a=v*(1-ramp(t,80,87) if extended else 1-ramp(t,51,58))
    y=H-(307 if tall else 144)
    text('风起，云动',W/2,y+25*(1-v),100,'song',WHITE,a,4,'center')
    text('局部风向   ·   阵风   ·   高度曲线',W/2,y+78,35,'cn',PAPER,a,3,'center')


def animation(t):
    # One frame of the Blender timeline per output frame, with a moving playhead.
    src=work/'Timeline'/f'{t:04d}.png'
    v=enter(t+1,0,14)
    if tall:
        wash(0,H,W,0,[(INK,1),('294964',1),('6A829D',1)])
        label('ANIMATION   /   24 FPS',86,321,v,size=30,c=PAPER)
        text('当日光流转',82,467,105,'song',WHITE,v,5)
        plate(src,0,604,W,640)
        text('在时间轴上编排日照与阵风',84,1493,52,'cn',WHITE,v,1)
        left,right,y=87,990,1339
    else:
        plate(src,0,0,W,H)
        shade(.94)
        text('当日光流转',103,850,98,'song',WHITE,v,5)
        text('在时间轴上编排日照与阵风',110,930,38,'cn',PAPER,v,2)
        left,right,y=880,1800,899
    line(left,y,right,y,WHITE,.46,2)
    for j in range(17):
        u=left+(right-left)*j/16
        line(u,y+10,u,y+(28 if j%4==0 else 18),WHITE,.64,2)
    pos=left+(right-left)*t/95
    line(left,y,pos,y,ORANGE,1,4)
    dot(pos,y,10,ORANGE)
    text(f'{t+1:02d}   /   96',right,y-31,36,'medium',WHITE,1,1.2,'right')
    label('24 FPS' if not tall else 'BLENDER',left,y-31,1,size=25,c=PAPER)


@lru_cache(1)
def take():
    return np.load(output/'take.npy',mmap_mode='r')


def voxel(t,cx,cy,scale):
    # Each density voxel is a point in world space. Rotate the actual 3-D
    # volume, anchored at its centre. Colour with its matching sunlight field.
    fr=min(47,max(0,int((t-6)//2)))
    rho,sunlight=take()[fr]
    a=(t/114-.5)*1.41
    b=.245+.082*sin(t*.047)
    def project(x,y,z):
        h=x*cos(a)-y*sin(a)
        d=x*sin(a)+y*cos(a)
        return cx+scale*h,cy+scale*(d*sin(b)-z*cos(b)),d*cos(b)+z*sin(b)
    v=enter(t,0,21)
    for i in range(-30,31,5):
        for d in (-1,1):
            x,y,_=project(i,-12*d,-15)
            X,Y,_=project(i,12*d,-15)
            if d==1:
                line(x,y,X,Y,'A8CFEA',.18*v,1)
    for i in range(-12,13,4):
        x,y,_=project(-30,i,-15)
        X,Y,_=project(30,i,-15)
        line(x,y,X,Y,'A8CFEA',.18*v,1)
    x,y,z=np.nonzero(rho>.15)
    intensity=sunlight[x,y,z]
    dens=rho[x,y,z]
    # Fixed sub-voxel offsets avoid alignment flashes as the camera crosses
    # the main axis. A point stays inside its own voxel on every frame.
    j=(x*1024+y*32+z)
    px,py,depth=project(x-31+.26*np.sin(j*1.873),
                        y-11.5+.26*np.sin(j*13.718),
                        z-15+.26*np.sin(j*5.237))
    light=np.clip((.12+intensity*.92)+depth*.012,0,1)
    levels=np.clip(np.int32(light*11),0,10)
    opacity=np.clip((dens/14)**.4,.24,1)
    palette=('324057','405876','4C7195','6684A2','819EBB','9AB5CD',
             'C1D3DE','E1DCCF','FFCD99','FFE2BD','FFF6DE')
    for j in range(11):
        for k,r in enumerate((.32,.57,.78)):
            mask=(levels==j)&(np.minimum((opacity*3).astype('i'),2)==k)
            if not np.any(mask):
                continue
            cloud=np.column_stack((px[mask],py[mask])).astype('f')
            pen=paint(palette[j],(.59+.18*k)*v,scale*r*v)
            f.canvas.drawPoints(sk.Canvas.kPoints_PointMode,[sk.Point(u,w) for u,w in cloud],pen)
    return fr


def bake(t):
    if extended:
        t=t*114/133
    wash(0,H,W,0,[('070F1B',1),('122237',1),('243858',1)])
    cx,cy=(W/2,568) if tall else (1292,465)
    fr=voxel(t,cx,cy,14.5 if tall else 16.1)
    x=83 if tall else 109
    y=1075 if tall else 278
    p=enter(t,1,16)
    label('OPENVDB    /    48 FRAMES',x,y-63,p,size=29 if tall else 25,c=ORANGE)
    text('48 帧序列烘焙',x-4,y+45+(1-p)*31,86 if tall else 82,'song',WHITE,p,1)
    for j,(name,num) in enumerate([('冷烘','1.77'),('续烘','1.59')]):
        pos=y+203+138*j
        alpha=enter(t,8+4*j,15)
        text(name,x,pos,49,'cn',WHITE,alpha,5)
        text(num,x+178,pos+8,113,'din',PAPER,alpha,-2)
        text('秒',x+406,pos,43,'cn',PAPER,alpha)
    y2=H-(310 if tall else 144)
    size=30 if tall else 29
    text('RTX 4060   /   Blender 5.3.1   /   64 × 24 × 32 体素',x,y2,size,'cn',WHITE,p,.15)
    text('本机 20 次中位数   ·   续烘复用 16 帧   ·   不含渲染',x,y2+54,size,'cn',WHITE,p,.12)
    base=916 if tall else 828
    start=94 if tall else 879
    step=16 if tall else 15.5
    for j in range(48):
        h=24 if j==fr else 12
        line(start+step*j,base-h/2,start+step*j,base+h/2,ORANGE if j<=fr else '8BACC5',p,3.2)
    text(f'{fr+1:02d} / 48',start+step*47+33,base+10,31,'din',PAPER,p,1)
    box(0,0,W,H,INK,.76*ramp(t,108,115))


def end(t):
    shot('Ember',t+115,.713)
    shade(.95)
    y=H-(531 if tall else 307)
    x=83 if tall else 117
    if not tall:
        wash(240,1040,875,300,[(INK,.38),(INK,.30),(INK,0)])
    a=ramp(t,0,12)
    p=enter(t,2,21)
    sun(x+50,y-205+23*(1-p),35,a)
    text('re-cloud',x-7,y+41*(1-p),170 if tall else 180,'serif',WHITE,a,-7)
    text('天光云影',x+3,y+102,55,'song',PAPER,a,12)
    q=enter(t,19,20)
    text('2.0.3  候选版',x+322,y+101,35,'cn',WHITE,q,2)
    line(x+3,y+152,x+3+632*q,y+152,ORANGE,q,2)
    text('github.com/MyRemme/re-cloud',x+2,y+225,46,'din',WHITE,q,.35)
    if not tall:
        label('BLENDER   /   OPENVDB',W-100,H-85,q,'right',24,WHITE)
    box(0,0,W,H,INK,.58*(1-ramp(t,0,10)))


def render(i):
    surface=sk.Surface(W,H)
    f.canvas=surface.getCanvas()
    f.canvas.clear(color(INK))
    if i<58: title(i)
    elif i<116: scene(i-58,'Azure')
    elif extended:
        if i<173: gallery(i-116)
        elif i<230: scene(i-173,'Jade')
        elif i<317: relight(i-230)
        elif i<432: ui(i-317)
        elif i<519: wind(i-432)
        elif i<615: animation(i-519)
        elif i<749: bake(i-615)
        else: end(i-749)
    elif i<173: scene(i-116,'Jade')
    elif i<230: relight(i-173)
    elif i<288: ui(i-230)
    elif i<346: wind(i-288)
    elif i<461: bake(i-346)
    else: end(i-461)
    return surface.makeImageSnapshot()


def init(args):
    global tall,W,H,output,work,master,extended,N
    extended=args.extended
    N=(LONG_CUTS if extended else CUTS)[-1]
    tall=args.format=='tall'
    W,H=(1080,1920) if tall else (1920,1080)
    output=args.out.resolve()
    work=args.work.resolve()
    master=work/'masters'


def pixels(i):
    return render(i).toarray(colorType=sk.kRGBA_8888_ColorType).tobytes()


def mux(args):
    from concurrent.futures import ProcessPoolExecutor
    from collections import deque
    movie=output/('re-cloud-2.0.3-'+args.format+('-36s' if extended else '')+'.mp4')
    wav,=list((work/'audio').glob('music-36s-*.wav'))
    if movie.exists():
        raise FileExistsError(movie)
    duration=str(N//FPS)
    start_audio='0' if extended else '9.600'
    cmd=[os.environ['IMAGEIO_FFMPEG_EXE'],'-nostdin','-hide_banner','-loglevel','error','-n',
         '-f','rawvideo','-pix_fmt','rgba','-s',f'{W}x{H}','-framerate','24','-i','pipe:0',
         '-ss',start_audio,'-t',duration,'-i',str(wav),'-map','0:v','-map','1:a',
         '-vf','scale=out_color_matrix=bt709:out_range=tv,format=yuv420p',
         '-c:v','libx264','-preset','fast','-crf','15','-threads','5',
         '-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709',
         '-c:a','aac','-b:a','256k','-ar','48000','-af',f'afade=t=in:d=0.035,afade=t=out:st={N/FPS-1.5}:d=1.5',
         '-movflags','+faststart','-metadata','title=re-cloud 2.0.3 | 天光云影','-t',duration,str(movie)]
    start=time.monotonic()
    with subprocess.Popen(cmd,stdin=subprocess.PIPE) as enc, ProcessPoolExecutor(
            max_workers=args.jobs,initializer=init,initargs=(args,)) as pool:
        todo=deque()
        for i in range(N):
            todo.append(pool.submit(pixels,i))
            if len(todo)>=2*args.jobs:
                enc.stdin.write(todo.popleft().result())
            if i%144==0:
                print(movie.name,i,round(time.monotonic()-start,1),flush=True)
        while todo:
            enc.stdin.write(todo.popleft().result())
        enc.stdin.close()
        if enc.wait():
            raise RuntimeError('Encode failed')
    print(movie,movie.stat().st_size,flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('out',type=Path)
    p.add_argument('--work',type=Path,default=Path('releases/PV20'))
    p.add_argument('--format',choices=['wide','tall'],required=True)
    p.add_argument('--proof',action='store_true')
    p.add_argument('--extended',action='store_true')
    p.add_argument('--jobs',type=int,default=4)
    args=p.parse_args()
    init(args)
    if args.proof:
        w,h=(306,544) if tall else (544,306)
        cols=4 if tall else 2
        samples=(156,273,380,562,679,704,743,820) if extended else (29,89,144,202,267,312,407,539)
        sheet=sk.Surface(w*cols,h*(len(samples)//cols))
        for k,i in enumerate(samples):
            small=render(i).resize(w,h,f.SAMPLE)
            sheet.getCanvas().drawImage(small,w*(k%cols),h*(k//cols))
        suffix='-36s-board.jpg' if extended else '-board.jpg'
        sheet.makeImageSnapshot().save(str(output/(args.format+suffix)),sk.kJPEG,96)
    else:
        mux(args)
