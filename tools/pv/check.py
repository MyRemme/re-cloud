"""Verify the decoded PV. Save an audio listening copy and frames for visual review."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import wave

import imageio_ffmpeg
import numpy as np
import skia as sk

from film import CAMERAS, FPS, N, H, W, wind_index, wipe, font

checks = (0,24,72,114,*range(127,135),139,*range(151,160),198,223,250,*range(275,284),*range(323,332),
          364,403,404,*range(430,435),460,461,499,541,592,677,714,742,804,863)
cuts = [0,115,173,231,346,404,461,519,634,749,864]


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--jade')
    parser.add_argument('--shots',default='film')
    args=parser.parse_args()
    work,out=args.work,args.output
    out.mkdir(parents=True,exist_ok=False)
    video=args.video.resolve(strict=True)
    ff=[imageio_ffmpeg.get_ffmpeg_exe(),'-nostdin','-hide_banner','-threads','2','-i',str(video)]
    report={'video':video.name,'sha256':sha(video),'shots':{},'wind':[], 'cuts':cuts}
    f=font('light',40)
    def extent(s):
        return sum(f.measureText(ch) for ch in s)+5*(len(s)-1)
    clearances=[]
    for t in range(58):
        x,left_off,right_on=wipe(t)
        if left_off>0:
            clearances.append(1790-extent('原始光照')-x)
        if right_on>0:
            clearances.append(x-123-extent('熔金晚霞'))
    report['min_text_clearance_px']=min(clearances)
    assert min(clearances)>=28
    for k,n in CAMERAS.items():
        folder=work/(args.jade if args.jade and k=='Jade' else args.shots)/k
        plan=folder/'plan.json'
        data=json.loads(plan.read_bytes())
        assert (data['frames'],data['fps'])==(n,FPS)
        for group in data.get('replacements', []):
            assert sha(folder/group['file'])==group['after']['sha256']
        poses=set()
        for i in range(n):
            info=json.loads((folder/f'{i:04d}.json').read_bytes())
            assert info['frame']==i and info['plan']==sha(plan)
            assert info['sha256']==sha(folder/f'{i:04d}.png')
            poses.add(str(info['camera']))
        assert len(poses)==n
        report['shots'][k]={'frames':n,'unique_camera_poses':len(poses),'plan':data}
    audio=out/'listen.wav'
    a=subprocess.run(ff+['-vn','-c:a','pcm_s16le',str(audio)],check=True,capture_output=True)
    log=a.stderr.decode(errors='replace')
    (out/'streams.txt').write_text(log,encoding='utf8')
    assert re.search(r'Video: h264.*1920x1080.*24 fps',log)
    assert re.search(r'Audio: aac.*48000 Hz, stereo',log)
    with wave.open(str(audio),'rb') as w:
        duration=w.getnframes()/w.getframerate()
        assert abs(duration-N/FPS)<.03 and w.getnchannels()==2
        sample=np.frombuffer(w.readframes(w.getnframes()),'<i2').astype(np.float32)/32768
        report['audio']={'seconds':duration,'peak':float(abs(sample).max()),
                         'rms':float(np.sqrt(np.mean(sample**2)))}
        assert .005<report['audio']['rms']<.75
    for slot in range(3):
        ids=[wind_index(slot,t)+slot*48 for t in range(115)]
        assert np.isin(np.diff(ids),[0,1]).all() and len(set(ids))==48
        report['wind'].append(ids)
    count=0
    changes=[]
    rectangles=[]
    prior=None
    with subprocess.Popen(ff+['-v','error','-an','-threads','2','-fps_mode','passthrough',
                              '-f','rawvideo','-pix_fmt','rgb24','pipe:1'],stdout=subprocess.PIPE) as dec:
        while True:
            buf=dec.stdout.read(W*H*3)
            if not buf:
                break
            rgb=np.frombuffer(buf,dtype='u1').reshape(H,W,3)
            shrink=rgb[::5,::5].astype(np.int16)
            if prior is not None:
                changes.append(float(np.abs(shrink-prior).mean()))
            prior=shrink
            if count in checks:
                img=sk.Image.fromarray(
                     np.dstack((rgb,np.full((H,W),255,dtype=np.uint8))),colorType=sk.kRGBA_8888_ColorType)
                img.save(str(out/f'{count:04d}.png'),sk.kPNG)
            if 231<=count<346:
                current=[rgb[384:694,x:x+545].astype(np.int16) for x in (118,688,1258)]
                if count>231:
                    rectangles.append([round(float(np.mean(abs(x-y))),5) for x,y in zip(current,old)])
                old=current
            count+=1
        assert not dec.wait()
    assert count==N and len(changes)==N-1
    report['video_seconds']=count/FPS
    report['frames']=count
    report['wind_rgb_mad']=rectangles
    report['change_rgb_mad']=[round(v,5) for v in changes]
    for i in [279,327]:
        change=rectangles[i-232]
        assert max(change)<4, (i,change)
    report['status']='PASS'
    (out/'review.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print('PASS',report['frames'],report['sha256'],report['audio'])
    print('wind cuts',rectangles[47],rectangles[95])


if __name__=='__main__':
    main()
