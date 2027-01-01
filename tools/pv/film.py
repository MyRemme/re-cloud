"""Cut the 36 s re-cloud PV. Graphics are rendered at delivery size over Blender footage.

Requires Python 3, skia-python, NumPy, imageio-ffmpeg and the production fonts.
Point --work at the isolated render directory and --music at an original WAV.
Only --proof may use the approved static study plates as camera stand-ins.
"""
import argparse
from functools import lru_cache
from math import cos, sin, pi
import json
from pathlib import Path
import subprocess
import time

import skia as sk

REPO = Path(__file__).resolve().parents[2]
W, H, FPS, N = 1920, 1080, 24, 864
INK, WHITE, PEACH, MUTED = '0A1523', 'FFFCF4', 'FFC48B', 'B7C8DA'
CAMERAS = dict(Ember=230, Azure=58, Jade=57, Lilac=58)
LOOKS = [
    ('Azure', '晴空映雪', '173454 33567E 7496BE B7D4EA E7F7FF FFFAF0 FFFCEC'),
    ('Jade', '雨后青岚', '1B3742 375A67 608393 90ACB0 C3D9CD F3E8C8 FFF7D6'),
    ('Lilac', '紫暮余晖', '30315A 51527B 8D759F CC8CAE FFB893 FFD18A FFF1BE'),
]
FONTS = dict(cn='msyh.ttc', light='msyhl.ttc', bold='msyhbd.ttc', book='simsun.ttc',
             italic='georgiai.ttf', serif='georgia.ttf', din='DINNextLTPro-Regular.ttf',
             medium='DINNextLTPro-Medium.ttf', thin='DINNextLTPro-Light.ttf')
SAMPLE = sk.SamplingOptions(sk.CubicResampler.Mitchell())


def sat(t):
    return min(1., max(0., t))


def ramp(t, a, b):
    v = sat((t-a)/(b-a))
    return v*v*(3-2*v)


def enter(t, a=0, length=16):
    return 1-(1-sat((t-a)/length))**3


def color(hexa, alpha=1):
    return (round(255*sat(alpha)) << 24) | int(hexa, 16)


def paint(c, alpha=1, width=0):
    p = sk.Paint(AntiAlias=True, Color=color(c, alpha))
    if width:
        p.setStyle(sk.Paint.kStroke_Style)
        p.setStrokeWidth(width)
        p.setStrokeCap(sk.Paint.kRound_Cap)
    return p


def box(x, y, w, h, c, a=1):
    if w > 0 and h > 0 and a > 0:
        canvas.drawRect(sk.Rect.MakeXYWH(x,y,w,h), paint(c,a))


def line(x, y, X, Y, c=WHITE, a=1, w=1.5):
    canvas.drawLine(x,y,X,Y,paint(c,a,w))


def dot(x,y,r,c=WHITE,a=1,stroke=0):
    if r>0:
        canvas.drawCircle(x,y,r,paint(c,a,stroke))


def wash(x,y,X,Y,stops):
    shader = sk.GradientShader.MakeLinear([(x,y),(X,Y)],[color(c,a) for c,a in stops])
    canvas.drawPaint(sk.Paint(Shader=shader))


@lru_cache(None)
def face(name):
    f = sk.Typeface.MakeFromFile(str(Path('C:/Windows/Fonts')/FONTS[name]))
    if not f:
        raise ValueError(name)
    return f


@lru_cache(None)
def font(name, size):
    f=sk.Font(face(name), size)
    f.setSubpixel(True)
    f.setHinting(sk.FontHinting.kNone)
    f.setEdging(sk.Font.Edging.kAntiAlias)
    return f


def text(s, x, y, size, style='cn', c=WHITE, a=1, tracking=0, align='left'):
    if a <= 0:
        return
    f = font(style,size)
    p = paint(c,a)
    advance = [f.measureText(ch)+tracking for ch in s]
    width = sum(advance)-tracking
    x -= width * {'left':0,'center':.5,'right':1}[align]
    for ch,dx in zip(s,advance):
        canvas.drawString(ch,x,y,f,p)
        x += dx


@lru_cache(12)
def image(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    return sk.Image.open(str(path))


def plate(path, x=0, y=0, w=W, h=H, a=1, fit='cover', offset=.5):
    img = image(path)
    ratio=(max if fit=='cover' else min)(w/img.width(), h/img.height())
    wide, high = img.width()*ratio, img.height()*ratio
    canvas.save()
    canvas.clipRect(sk.Rect.MakeXYWH(x,y,w,h))
    if ratio==1 and abs(x-int(x))<1e-6 and abs(y-int(y))<1e-6:
        canvas.drawImage(img, x+(w-wide)*offset,y+(h-high)/2, paint=paint(WHITE,a))
    else:
        dest=sk.Rect.MakeXYWH(x+(w-wide)*offset,y+(h-high)/2,wide,high)
        canvas.drawImageRect(img,dest,SAMPLE,paint(WHITE,a))
    canvas.restore()


def source_folder(study):
    return work/jade/study if study=='Jade' and jade else shots/study


def camera(study, i):
    path = source_folder(study)/f'{i:04d}.png'
    if proof and not path.exists():
        path=REPO/'docs/reviews/2.0.1'/(study+'_enhanced.png')
    plate(path)


def mark(x,y,r,a=1,v=1):
    # The arc over two wind strokes is echoed by the playhead and wipes.
    dot(x+r*.87,y-.24*r,.32*r*v,PEACH,a)
    arc = sk.Path()
    arc.moveTo(x,y+.29*r)
    arc.cubicTo(x+.12*r,y-.05*r,x+.4*r,y-.14*r,x+.68*r,y+.06*r)
    arc.cubicTo(x+.91*r,y+.25*r,x+1.3*r,y+.29*r,x+1.54*r,y-.1*r)
    canvas.drawPath(arc,paint(WHITE,a,.077*r))
    line(x+.24*r,y+.48*r,x+r*(.24+.97*v),y+.48*r,WHITE,a,.067*r)


def air(t, col='172D44', light='35465A'):
    # Wide sky gradient and flowing contour lines, all drawn in film space.
    wash(200,1050,1610,-150,[(INK,1),(col,1),(light,1)])
    for i in range(20):
        z=48+i*13
        y=210+z+32*sin(t*.018+i*.064)
        path = sk.Path()
        path.moveTo(-140, y+480)
        path.cubicTo(530,y-200+z,1240,300-2*z+95*sin(t*.025),2060,80+z)
        canvas.drawPath(path,paint('B8CCDF', .055,.9))


def heading(s, t, y=120):
    v=enter(t)
    mark(118,y-9,27,v,v)
    text(s,188+14*(1-v),y,23,'medium',PEACH,v,4)


def hero(t, outro):
    camera('Ember', t+115 if outro else t)
    wash(0,1040,0,500,[(INK,.91 if outro else .79),(INK,.46),(INK,0)])
    wash(-150,0,1320,0,[(INK,.13),(INK,0)])
    show=enter(t,3,24)
    alpha=ramp(t,3,18)*(1-ramp(t,98,113) if not outro else 1)
    y=760 if not outro else 723
    mark(127,y-177+16*(1-show),49,alpha,show)
    text('re-cloud',116,y+(1-show)*42,184,'serif',WHITE,alpha,-7.3)
    v=enter(t,16,23)
    text('天光云影',130,y+95+18*(1-v),51,'light',WHITE,alpha*v,14)
    line(420,y+55,420,y+96,WHITE,.64*v*alpha,1.5)
    text('Blender 体积云插件',458,y+91+18*(1-v),34,'cn',WHITE,v*alpha,2)
    if outro:
        reveal=ramp(t,26,43)
        line(131,872,131+655*reveal,872,PEACH,.67*reveal)
        text('github.com/MyRemme/re-cloud',132,937,40,'din',WHITE,reveal,1.1)
        text('WINDOWS x64    /    NVIDIA CUDA',1798,938,23,'medium',WHITE,reveal,3,'right')
    else:
        box(0,0,W,H,'060E1B',1-ramp(t,0,17))


def wipe(t):
    # Leave 28 px between each label and the divider. Gate by position so
    # the type remains clear of the line even if the easing changes.
    x = W*ramp(t,5,52)
    before = ramp(t,1,10)*(1-ramp(x,1130,1585))
    after = ramp(x,326,788)
    return x, before, after


def compare(t):
    # Unmodified 1080p plates under a moving matteline.
    plate(REPO/'docs/v16/Ember_before.png')
    x,before,after=wipe(t)
    if x>0:
        canvas.save()
        canvas.clipRect(sk.Rect.MakeXYWH(0,0,x,H))
        plate(REPO/'docs/v16/Ember_after.png')
        canvas.restore()
    wash(0,H,0,590,[(INK,.79),(INK,.1),(INK,0)])
    if 0 < x < W:
        line(x,0,x,H,WHITE,.88,2.5)
        dot(x,H*.47,11,WHITE)
    text('原始光照',1790,950,40,'light',WHITE,before,5,'right')
    text('熔金晚霞',123,950,40,'light',WHITE,after,5)


def interface(t):
    air(t)
    heading('01    /    LIGHT',t+6)
    v=enter(t,0,19)
    panel=ui/'Ember_enhanced.png'
    if not panel.is_file() and proof:
        panel=REPO/'docs/v16/Blender.png'
    w=1230
    h=w*image(panel).height()/image(panel).width()
    x,y=608+(1-v)*98,(H-h)*.5
    box(x-1,y-1,w+2,h+2,WHITE,.24*v)
    original=panel.with_name('Ember_default.png')
    if original.is_file():
        plate(original,x,y,w,h,v)
        plate(panel,x,y,w,h,v*ramp(t,22,29))
    else:
        plate(panel,x,y,w,h,v)
    text('调整光色',112,447+28*(1-v),86,'light',WHITE,v,4)
    text('无需重烘',112,568+28*(1-v),86,'light',WHITE,v,4)
    line(119,640,119+121*v,640,PEACH,v,3)
    text('透光与层次',118,722,36,'cn',MUTED,enter(t,4),2)
    text('80%' if t>=26 else '0%',363,726,52,'din',PEACH,enter(t,5),1)
    if original.is_file():
        # Bracket the actual slider, without painting over the controls.
        fade=ramp(t,13,22)*(1-ramp(t,47,56))
        sx=x+w*.681
        sy=y+h*.559
        line(sx-24,sy,sx-8,sy,PEACH,fade,2)
        dot(sx-27,sy,5,PEACH,fade)
    text('BLENDER     +     OPENVDB',119,951,21,'din',MUTED,v,4)


def wind_index(slot, t):
    return min(47, max(0, t-(0,34,67)[slot]))


def wind(t):
    air(t,'122C45','56506B')
    heading('02    /    WIND',t)
    v=enter(t,0,17)
    text('风场驱动云层',113,292+(1-v)*30,82,'light',WHITE,v,6)
    text('局部风向   /   阵风   /   高度曲线',1804,284,30,'cn',WHITE,v,2,'right')
    names=('盛夏积云','天空之塔','暮色流云')
    for i,name in enumerate(names):
        a=enter(t,2+4*i,21)
        x=118+570*i
        y=384+(1-a)*82
        # Play each take once. The source starts and ends on distinct poses.
        index = wind_index(i, t)
        plate(work/'Aurelia_Wind'/f'{i*48+index:04d}.png',x,y,545,310,a)
        line(x,y+333,x+545,y+333,WHITE,.35*a,1)
        line(x,y+333,x+545*index/47,y+333,PEACH,a,2)
        text(name,x,y+406,41,'cn',WHITE,a,3)
        text(f'0{i+1}',x+545,y+405,35,'italic',PEACH,a,0,'right')
    text('48 FRAMES     /     24 FPS',118,954,23,'din',MUTED,enter(t,7),3)
    for j in range(55):
        x=1015+14.5*j
        r=7+12*(.5+.5*sin(j*.27+t*.15))
        line(x,944-r,x,944+r,MUTED,.53,1.4)


def look(t, i):
    name, label, chips = LOOKS[i]
    camera(name,t)
    wash(0,1080,0,590,[(INK,.75),(INK,.13),(INK,0)])
    v=enter(t,1,14)
    text('03    /    COLOR      +      '+name.upper(),122,813,24,'medium',WHITE,v,4)
    text(label,114,936+(1-v)*30,92,'light',WHITE,v,10)
    for j,hue in enumerate(chips.split()):
        p=enter(t,3+1.7*j,13)
        box(1376+61*j,940-29*p,59,29*p,hue,p)


def sequence(t):
    air(t,'152F47','314B5C')
    heading('04    /    ANIMATION',t)
    v=enter(t)
    idx=min(95,max(0,t-9))
    x=680
    plate(work/'Timeline'/f'{idx:04d}.png',x,159+30*(1-v),1120,630,v)
    text('逐帧烘焙',110,457+(1-v)*32,88,'light',WHITE,v,3)
    text('日照与阵风随时间变化',119,558,35,'cn',WHITE,enter(t,3),1)
    text('VDB SEQUENCE     /     24 FPS',120,690,24,'din',MUTED,enter(t,6),3)
    text(f'{idx+1:03d}',119,939,83,'thin',WHITE,v)
    text('/   096',283,936,32,'din',MUTED,v,1)
    for j in range(96):
        x=440+j*14.3
        line(x,929,x,884 if j%8==0 else 909,PEACH if j<=idx else MUTED,v if j<=idx else v*.55,1.8)
    x=440+idx*14.3
    box(x-1,864,3,86,PEACH,v)
    dot(x,864,6,PEACH,v)


def delivery(t):
    air(t,'132439','403449')
    heading('05    /    DELIVERY',t)
    v=enter(t)
    text('多镜头交付',112,298+25*(1-v),82,'light',WHITE,v,5)
    text('共享缓存   /   中断续传',1801,289,32,'cn',WHITE,v,2,'right')
    for i,name in enumerate(('Ember','Azure','Lilac')):
        a=enter(t,i*5+5,16)
        x=119+582*i
        y=380+(1-a)*35
        plate(REPO/'docs/v16'/(name+'_after.png'),x,y,522,294,a)
        text('SHOT   0'+str(i+1),x,y+345,23,'medium',WHITE,a,2.2)
        text(name,x+522,y+345,26,'italic',WHITE,a,0,'right')
        p=ramp(t,21+4*i,52+4*i)
        base=x+261
        path=sk.Path()
        path.moveTo(base,749)
        path.cubicTo(base,847,960,765,960,866)
        part=sk.Path()
        m=sk.PathMeasure(path,False)
        if p>0 and m.getSegment(0,p*m.getLength(),part,True):
            canvas.drawPath(part,paint(PEACH,.92,2.25))
            pos=m.getPosTan(p*m.getLength())[0]
            dot(pos.x(),pos.y(),5,PEACH)
    a=enter(t,46,18)
    dot(960,866,11*a,PEACH,a,2)
    text('CloudBakes    /    OpenVDB',960,955,44,'din',WHITE,a,1.8,'center')


def frame(i):
    global canvas
    surface=sk.Surface(W,H)
    canvas=surface.getCanvas()
    canvas.clear(color(INK))
    if i < 115:
        hero(i,False)
    elif i < 173:
        compare(i-115)
    elif i < 231:
        interface(i-173)
    elif i < 346:
        wind(i-231)
    elif i < 404:
        look(i-346,0)
    elif i < 461:
        look(i-404,1)
    elif i < 519:
        look(i-461,2)
    elif i < 634:
        sequence(i-519)
    elif i < 749:
        delivery(i-634)
    else:
        hero(i-749,True)
    if 165 <= i < 173:
        box(0,0,W,H,INK,.87*ramp(i,165,173))
    if 511 <= i < 519:
        box(0,0,W,H,INK,.85*ramp(i,511,519))
    if 740 <= i < 755:
        box(0,0,W,H,INK,.7*(ramp(i,740,748)-ramp(i,749,755)))
    return surface.makeImageSnapshot()


def setup(args):
    global work,proof,shots,ui,jade
    work=args.work.resolve()
    jade=args.jade
    shots=work/args.shots
    ui=work/args.ui
    proof=args.proof


def rgba(i):
    return frame(i).toarray(colorType=sk.kRGBA_8888_ColorType).tobytes()


def frames(args):
    if args.jobs==1:
        yield from map(rgba,range(N))
        return
    from collections import deque
    from concurrent.futures import ProcessPoolExecutor
    # Bound the number of frames in memory and keep delivery in timeline order.
    with ProcessPoolExecutor(max_workers=args.jobs, initializer=setup, initargs=(args,)) as pool:
        pending=deque()
        for i in range(N):
            pending.append(pool.submit(rgba,i))
            if len(pending)>=2*args.jobs:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


def encode(args):
    import imageio_ffmpeg
    import wave
    if not args.music:
        raise ValueError('Provide the original 36 second cue')
    with wave.open(str(args.music),'rb') as w:
        assert abs(w.getnframes()/w.getframerate()-N/FPS)<.01
    for name,n in CAMERAS.items():
        plan=json.loads((source_folder(name)/'plan.json').read_bytes())
        assert (plan['frames'],plan['fps']) == (n,FPS)
        assert all((source_folder(name)/f'{i:04d}.png').is_file() for i in range(n))
    assert (ui/'Ember_enhanced.png').is_file()
    assert json.loads((ui/'report.json').read_bytes())['status']=='PASS'
    cmd=[imageio_ffmpeg.get_ffmpeg_exe(),'-n','-v','error','-f','rawvideo','-s','1920x1080',
         '-pix_fmt','rgba','-framerate',str(FPS),'-i','pipe:0','-i',str(args.music),
         '-map','0:v','-map','1:a','-c:v','libx264','-crf','15','-preset','medium','-threads','6',
         '-vf','scale=out_color_matrix=bt709:out_range=tv,format=yuv420p',
         '-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709',
         '-c:a','aac','-b:a','256k','-ar','48000','-movflags','+faststart',
         '-metadata','title=re-cloud | 天光云影','-t','36',str(args.output)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE) as encoder:
        start=time.monotonic()
        for i,pixels in enumerate(frames(args)):
            encoder.stdin.write(pixels)
            if i%48==0:
                print(f'{i}/{N}    {time.monotonic()-start:.1f}s',flush=True)
        encoder.stdin.close()
        if encoder.wait():
            raise RuntimeError('Movie export failed')
    print('Encoded',args.output,args.output.stat().st_size)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--work',type=Path,required=True)
    p.add_argument('--shots',default='film',help='Camera footage subdirectory')
    p.add_argument('--jade',help='Alternate Jade materialization under the work directory')
    p.add_argument('--ui',default='interface-c',help='Interface capture subdirectory')
    p.add_argument('--music',type=Path)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--proof',type=int,nargs='+')
    p.add_argument('--width',type=int,default=768,help='Proof width')
    p.add_argument('--jobs',type=int,default=4,choices=range(1,9))
    args=p.parse_args()
    setup(args)
    if proof:
        args.output.mkdir(parents=True,exist_ok=False)
        for i in proof:
            assert 0 <= i < N
            img=frame(i)
            if args.width!=W:
                img=img.resize(args.width,args.width*9//16,SAMPLE)
            img.save(str(args.output/f'{i:04d}.png'),sk.kPNG)
    else:
        encode(args)


if __name__=='__main__':
    main()
