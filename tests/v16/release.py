"""Local release gate. Builds twice, runs factory Blender tests, checks packaging."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
archive = root/'re-cloud-1.6.0.zip'


def run(args, log, timeout=600):
    print('RUN', log.name, flush=True)
    with log.open('wb') as stream:
        result = subprocess.run(args, cwd=root, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        print(log.read_text(encoding='utf8',errors='replace')[-2500:])
        result.check_returncode()
    print('PASS', log.name, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender', nargs='?', default=os.environ.get('BLENDER_EXE','blender'))
    parser.add_argument('--legacy', action='store_true', help='Include the long 1.2 and 1.3 suites')
    parser.add_argument('--playback', action='store_true', help='Requires local Studio14, Studio15 and Studio16 .blend files')
    args = parser.parse_args()
    output = root/'releases'/'qa16'/'release_tests'
    output.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    for i in range(2):
        run([sys.executable,'tests/package.py'], output/f'package{i}.log')
        if not i:
            sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        assert sha == hashlib.sha256(archive.read_bytes()).hexdigest()
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None and len(z.namelist())==63
        assert all((root/name).read_bytes()==z.read(name) for name in z.namelist())
    stages = [('v16/verify_look','look_report'),
              ('v15/verify_fixes','fixes_report'), ('v15/verify_sampling','sampling_report'),
              ('v15/verify_long','long_report'), ('v15/verify_ui','ui_report'),
              ('v14/verify_animation','animation_report'),
              ('v14/verify_features','features_report')]
    if args.playback:
        stages.extend([('v14/playback','playback_report'),('v15/playback','playback_report'),
                       ('v16/playback','playback_report')])
    if args.legacy:
        stages.extend([('v16/regress','regr_v12_report'),('v16/regress','verify_v13_report')])
    report = dict(archive=archive.name, sha256=sha, files=63, tests={})
    run([sys.executable,'tests/v16/verify_install.py',args.blender], output/'install.log')
    report['tests']['install'] = json.loads((here/'install_report.json').read_bytes())
    for stage, name in stages:
        command = [args.blender,'-b','--factory-startup','--disable-autoexec',
                   '--python-exit-code','1','--python',f'tests/{stage}.py']
        if name=='verify_v13_report':
            command.extend(['--','--lighting'])
        path = here.parent/stage.split('/')[0]/(name+'.json')
        before = path.stat().st_mtime_ns if path.is_file() else None
        run(command, output/(path.parent.name+'_'+name+'.log'))
        assert path.stat().st_mtime_ns != before, f'{name} did not refresh'
        data = json.loads(path.read_bytes())
        if stage.endswith('regress'):
            assert data['failed']==0 and data['addon_version']==[1,6,0]
            data = {k:data[k] for k in ('passed','failed','total')}
        elif isinstance(data,dict) and 'status' in data:
            assert data['status']=='PASS'
        report['tests'][path.parent.name+'/'+name] = data
    report.update(status='PASS',seconds=round(time.monotonic()-start,2))
    (here/'release_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print('RELEASE PASS',sha,report['seconds'],flush=True)


if __name__=='__main__':
    main()
