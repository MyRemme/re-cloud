"""One decoder pass per cut, checking stream length and saving selected poster frames."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def verify(video,folder,*,extended=False):
    folder.mkdir(exist_ok=False,parents=True)
    seconds=36 if extended else 24
    indexes=([30,86,156,205,273,380,474,562,679,820] if extended else
             [30,86,144,202,265,317,383,425,530])
    select='+'.join('eq(n\\,%d)'%i for i in indexes)
    ff=os.environ['IMAGEIO_FFMPEG_EXE']
    proc=subprocess.run([ff,'-nostdin','-hide_banner','-xerror','-n','-nostats','-i',str(video),
        '-map','0:v:0','-vf','select='+select,'-fps_mode','vfr','-q:v','2',str(folder/'%02d.jpg'),
        '-map','0:v:0','-map','0:a:0','-af','volumedetect',
        '-stats_mux_pre:v:0',str(folder/'pts.txt'),'-stats_mux_pre_fmt:v:0','{n} {pts}',
        '-f','null','-'],
        stderr=subprocess.PIPE,check=False)
    log=proc.stderr.decode('utf-8',errors='replace')
    (folder/'streams.txt').write_text(log,encoding='utf8')
    if proc.returncode:raise RuntimeError(log[-800:])
    size='1920x1080' if 'wide' in video.name else '1080x1920'
    header=log.split('Stream mapping:')[0]
    assert size in header and '24 fps' in header and 'Video: h264' in header
    assert f'Duration: 00:00:{seconds:02d}.00' in header and 'Audio: aac' in header and '48000 Hz, stereo' in header
    assert len(list(folder.glob('*.jpg')))==len(indexes)
    peak=float(re.search(r'max_volume: (-?[\d.]+) dB',log).group(1))
    assert -30<peak<0
    pts=[list(map(int,s.split())) for s in (folder/'pts.txt').read_text().splitlines()]
    assert pts==[[i,i] for i in range(seconds*24)],(len(pts),pts[:3],pts[-3:])
    result=dict(name=video.name,size=size,sec=seconds,fps=24,frames=len(pts),peak_dbfs=peak,frames_checked=indexes,
                sha256=hashlib.sha256(video.read_bytes()).hexdigest(),bytes=video.stat().st_size)
    (folder/'review.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(result,flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('out',type=Path)
    p.add_argument('formats',nargs='+',choices=['wide','tall'])
    p.add_argument('--extended',action='store_true',help='Check the 36-second cuts')
    args=p.parse_intermixed_args()
    for name in args.formats:
        cut=name+('-36s' if args.extended else '')
        verify(args.out/f're-cloud-2.0.3-{cut}.mp4',args.out/f'checked-{cut}',extended=args.extended)
