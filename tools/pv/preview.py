"""Export the README motion preview from the approved MP4. Requires FFmpeg, Pillow, NumPy.

The five clips have separate locked palettes. Video frame IDs refer to the
24 fps MP4. Output is 8 fps, one continuously timed 77-frame GIF.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
from PIL import Image


CLIPS = [('Ember', 57, 101), ('Wipe', 118, 168), ('Azure', 354, 398),
         ('Jade', 412, 456), ('Lilac', 469, 513)]
# The 24 -> 8 fps conversion chooses the middle frame in each triple.
IDS = [i for _, first, last in CLIPS for i in range(first+1, last+1, 3)]
FIRST = 62
ROI = (12, 57, 148, 107)
DITHERS = ('sierra2_4a','floyd_steinberg','sierra3','bayer','none','fine','diffuse','subtle','mixed','uniform','lowcontrast')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def graph(dither, shots=True, *, native=False, sky=0, clip=None):
    select = '+'.join(f'between(n,{a},{b})' for _,a,b in CLIPS)
    lengths = [(b-a+1)//3 for _,a,b in CLIPS] if shots else [len(IDS)]
    if clip is not None:
        lengths=[lengths[clip]]
        shots=False
    outs = ''.join(f'[s{i}]' for i in range(len(lengths)))
    feeds = f'split={len(lengths)}{outs}' if shots else 'null[s0]'
    parts = [f"select='{select}',setpts=N/(24*TB),fps=8,scale=640:360:flags=lanczos,{feeds}"]
    if native:
        parts = [f"format=rgb24,{feeds}"]
    start = 0
    for k,n in enumerate(lengths):
        mode = dither if dither != 'bayer' else 'bayer:bayer_scale=3'
        noise=''
        if dither in ('fine','diffuse','subtle'):
            # Static, uncorrelated luma perturbation breaks up contouring.
            mode = {'fine':'bayer:bayer_scale=4','diffuse':'sierra2_4a','subtle':'bayer:bayer_scale=5'}[dither]
            noise='format=gbrp,noise=alls=5:allf=u:all_seed=42,format=rgb24,'
        enrich = ''
        colors = 256
        if dither in ('mixed','uniform','lowcontrast'):
            colors = (160,160,128,128,256)[clip]
            mode = 'bayer:bayer_scale=4'
            if clip==4:
                mode={'mixed':'bayer:bayer_scale=4','uniform':'none','lowcontrast':'bayer:bayer_scale=5'}[dither]
                amount={'mixed':7,'uniform':12,'lowcontrast':10}[dither]
                noise=f'format=gbrp,noise=alls={amount}:allf=u:c0_seed=41:c1_seed=41:c2_seed=41,format=rgb24,'
            else:
                noise='format=gbrp,noise=alls=4:allf=u:all_seed=42,format=rgb24,'
        if (k==4 or clip==4) and sky:
            enrich = (f'split=2[body][region];[region]crop=146:58:6:55,'
                      f'scale=640:{sky}:flags=neighbor[boost];[body][boost]vstack,')
        if clip==4 and sky and dither in ('mixed','uniform','lowcontrast'):
            enrich = (f'split=3[body][region][upper];[region]crop=146:58:6:55,'
                      f'scale=640:{sky}:flags=neighbor[boost];'
                      f'[upper]crop=335:122:158:0,scale=640:270:flags=neighbor[halo];'
                      f'[body][boost][halo]vstack=inputs=3,')
        parts.extend([
            f'[s{k}]trim=start_frame={start}:end_frame={start+n},setpts=PTS-STARTPTS,split[a{k}][b{k}]',
            f'[b{k}]{enrich}palettegen=stats_mode=full:max_colors={colors}:reserve_transparent=1[p{k}]',
            f'[a{k}]{noise}null[d{k}];[d{k}][p{k}]paletteuse=dither={mode}:diff_mode=rectangle[v{k}]'])
        start += n
    join = ''.join(f'[v{k}]' for k in range(len(lengths)))
    if clip is None:
        parts.append(join+f'concat=n={len(lengths)}:v=1:a=0,settb=1/8,setpts=N,format=pal8[out]')
    else:
        parts.append(join+'null[out]')
    return ';'.join(parts)


def export(ff, video, dst, mode, source, sky, clip=None):
    inp = ['-f','image2pipe','-framerate','8','-c:v','png','-i','pipe:0'] if source else ['-i',str(video)]
    subprocess.run([str(ff),'-hide_banner','-loglevel','error','-n','-threads','2',*inp,
                    '-filter_complex_threads','2','-filter_complex',graph(mode,native=bool(source),sky=sky,clip=clip),'-map','[out]',
                    '-an','-r','8','-loop','0',str(dst)],input=source,check=True)


def merge(clips, path):
    """Remux FFmpeg's compressed GIF blocks without re-quantizing the pixels."""
    def end(data, i):
        while data[i]:
            i += 1 + data[i]
        return i+1
    number = 0
    output=bytearray()
    for p in clips:
        data=p.read_bytes()
        assert data[:6]==b'GIF89a' and data[10]&128
        i=13+(6<<(data[10]&7))
        colors=data[13:i]
        if not output:
            output+=data[:i]+b'\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00'
        while data[i]!=59:
            if data[i]==33:
                stop=end(data,i+2)
                if data[i+1]==249:
                    ctrl=bytearray(data[i:stop])
                    ctrl[4:6]=(13-number%2).to_bytes(2,'little')
                    output+=ctrl
                i=stop
                continue
            assert data[i]==44
            desc=bytearray(data[i:i+10])
            i+=10
            if desc[9]&128:
                stop=i+(6<<(desc[9]&7))
                output+=desc+data[i:stop]
                i=stop
            else:
                desc[9]=(desc[9]&120)|128|(data[10]&7)
                output+=desc+colors
            stop=end(data,i+1)
            output+=data[i:stop]
            i=stop
            number+=1
    assert number==len(IDS)
    path.write_bytes(output+b';')
    with Image.open(path) as full:
        n=0
        for p in clips:
            with Image.open(p) as part:
                for j in range(part.n_frames):
                    part.seek(j)
                    full.seek(n)
                    assert part.convert('RGB').tobytes()==full.convert('RGB').tobytes()
                    n+=1
        assert n==full.n_frames==len(IDS)


def measurements(path, refs):
    """Compare decoded RGB, not palette indices. Row jumps use the max over RGB."""
    previous = prev_ref = None
    rows = []
    duration = 0
    with Image.open(path) as anim:
        assert anim.n_frames==len(IDS)==77 and anim.size==(640,360) and anim.info['loop']==0
        for i,frame in enumerate(IDS):
            anim.seek(i)
            duration += anim.info['duration']
            pixels = np.asarray(anim.convert('RGB'),np.float32)
            x,y,u,v = ROI
            patch = pixels[y:v,x:u]
            means = patch.mean(axis=1)
            row = dict(frame=i,source=frame,step=float(abs(np.diff(means,axis=0)).max()))
            if refs is not None:
                ref = refs[i]
                row['mae'] = float(abs(pixels-ref).mean())
                sky = ref[y:v,x:u]
                row['ref_step'] = float(abs(np.diff(sky.mean(axis=1),axis=0)).max())
                row['row_mae'] = float(abs(means-sky.mean(axis=1)).mean())
            if i>FIRST:
                row['time'] = float(abs(patch-previous).mean())
                if refs is not None:
                    row['ref_time'] = float(abs(sky-prev_ref).mean())
                    row['temporal_error'] = float(abs((patch-previous)-(sky-prev_ref)).mean())
            if refs is not None:
                prev_ref = sky
            previous = patch
            rows.append(row)
    assert abs(duration-9625)<=10
    data = dict(file=path.name,sha256=sha(path),bytes=path.stat().st_size,duration_ms=duration,rows=rows)
    lilac = rows[FIRST:]
    data['max_step'] = max(r['step'] for r in lilac)
    data['sample'] = [round(rows[i]['step'],3) for i in (68,69,72)]
    if refs is not None:
        data['sky_error'] = float(np.mean([r['row_mae'] for r in lilac]))
        data['temporal_error'] = float(np.mean([r['temporal_error'] for r in lilac[1:]]))
        data['all_error'] = float(np.mean([r['mae'] for r in rows]))
    print(path.name,data['bytes'],data['sample'],*[round(data.get(k,0),3) for k in
          ('max_step','sky_error','temporal_error','all_error')],flush=True)
    return data


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('video',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--old',type=Path,required=True)
    p.add_argument('--ffmpeg',type=Path,required=True)
    p.add_argument('--modes',choices=DITHERS,nargs='+',default=DITHERS[:4])
    p.add_argument('--source',type=Path)
    p.add_argument('--sky',type=int,default=0)
    p.add_argument('--split',action='store_true')
    args=p.parse_args()
    if args.split and args.source:
        # Stop before the dip to black. Keep the sample IDs used to judge the sky.
        IDS[-1] = 510
    src=None
    if args.source:
        src=b''.join((args.source/f'{i:04d}.png').read_bytes() for i in IDS)
    report=dict(mp4=sha(args.video),ids=IDS,roi=ROI,variants=[])
    out=args.output
    out.mkdir(exist_ok=False,parents=True)
    # Same Lanczos + fps conversion for every reference, measured before quantization.
    select='+'.join(f'between(n,{a},{b})' for _,a,b in CLIPS)
    cmd=[str(args.ffmpeg),'-loglevel','error','-nostdin','-threads','2','-i',str(args.video),
         '-vf',f"select='{select}',setpts=N/(24*TB),fps=8,scale=640:360:flags=lanczos",
         '-an','-pix_fmt','rgb24','-f','rawvideo','pipe:1']
    data=subprocess.check_output(cmd)
    refs=np.frombuffer(data,np.uint8).reshape(77,360,640,3).astype(np.float32)
    if args.source:
        refs=np.stack([np.asarray(Image.open(args.source/f'{i:04d}.png').convert('RGB'),np.float32) for i in IDS])
        report['sky_boost']=args.sky
    report['old']=measurements(args.old,refs)
    for mode in args.modes:
        path=out/(mode+'.gif')
        if args.split:
            assert args.source
            clips=[]
            for k,(name,a,b) in enumerate(CLIPS):
                part=out/(mode+'-'+name+'.gif')
                seq=b''.join((args.source/f'{i:04d}.png').read_bytes() for i in IDS if a<=i<=b)
                export(args.ffmpeg,args.video,part,mode,seq,args.sky,k)
                clips.append(part)
            merge(clips,path)
        else:
            export(args.ffmpeg,args.video,path,mode,src,args.sky)
        report['variants'].append(measurements(path,refs))
        (out/'review.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    assert sha(args.video)==report['mp4'] and sha(args.old)==report['old']['sha256']


if __name__=='__main__':
    main()
