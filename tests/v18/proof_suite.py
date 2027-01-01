"""Render fixed validation stills outside the timed intervals. Require repeatable cache results."""
import argparse
import hashlib
from pathlib import Path
import subprocess

from analyze import read, write
from run import here, isolated


def render(blender, root, dest, name, frame=None):
    source, out = root/(name+'.blend'), dest/(root.name+'_'+(name if frame is None else str(frame)))
    print('Rendering', out.name, flush=True)
    image = out.with_suffix('.png')
    command = [blender,'-b','--factory-startup','--disable-autoexec','--python-exit-code','1',
               '--python',str(here/'proof.py'),'--',str(source),str(image)]
    if frame is not None:
        command.append(str(frame))
    with out.with_suffix('.log').open('wb') as log:
        subprocess.run(command, check=True, stdout=log, stderr=subprocess.STDOUT,
                       env=isolated(dest), timeout=300)
    report = read(out.with_suffix('.json'))
    assert report['status']=='PASS' and report['inputs_unchanged']
    assert report['objects']=={'single':1,'instances16':16,'sea30':30,'sequence48':1}[root.name]
    assert hashlib.sha256(image.read_bytes()).hexdigest() == report['png_sha256']
    for ob in report['volumes'].values():
        assert ob['grids']==['density','sunlight']
        if frame is not None:
            assert ob['sequence'] and Path(ob['vdb']).name==f'Cloud_{frame:05d}.vdb'
    if frame is not None:
        assert report['frame']==frame
    fields = ('objects','frame','settings','camera','rgb_sha256','png_sha256','inputs_unchanged',
              'luma_mean','luma_std','foreground_fraction')
    return dict(file=image.name, **{k:report[k] for k in fields})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--compare', type=Path)
    args = parser.parse_args()
    base = args.directory.resolve()
    run = read(base/'run.json')
    assert run['status']=='PASS'
    dest = base/'proof'
    dest.mkdir(exist_ok=True)
    results = {}
    for case in run['cases']:
        folder = base/case
        if case=='sequence48':
            frames = {str(i):render(args.blender, folder, dest, case, i) for i in (1,24,48)}
            assert len({x['rgb_sha256'] for x in frames.values()}) == 3
        else:
            frames = {n:render(args.blender, folder, dest, n) for n in ('initial','cold','hit')}
            a,b,c = (frames[k] for k in ('initial','cold','hit'))
            assert a['rgb_sha256'] != b['rgb_sha256'] == c['rgb_sha256'], case
            assert a['camera']==b['camera']==c['camera'] and b['settings']==c['settings']
        results[case] = frames
    if args.compare:
        ref = read(args.compare/'proof'/'proof.json')
        assert ref['status']=='PASS'
        for case, shots in results.items():
            for name, shot in shots.items():
                target = ref['studies'][case][name]
                for attr in ('settings','camera','rgb_sha256'):
                    assert shot[attr] == target[attr], (case, name, attr)
    write(dest/'proof.json', dict(status='PASS', archive_sha256=run['sha256'],
          reference_sha256=ref['archive_sha256'] if args.compare else None,studies=results))
    print('PROOF PASS', dest)


if __name__=='__main__':
    main()
