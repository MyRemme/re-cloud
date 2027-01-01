"""Local release gate. Builds twice, runs factory Blender tests, checks packaging."""
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import os
import subprocess
import sys
import time

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
import package


def build_twice(output, archive=None):
    # An explicitly supplied ZIP is an input. Never replace it, even on a mismatch.
    target = package.verify(archive) if archive is not None else None
    with TemporaryDirectory() as tmp:
        for i in range(2):
            with (output/f'package{i}.log').open('w', encoding='utf8') as log, redirect_stdout(log):
                path = package.build(Path(tmp) if archive is not None else root)
            built = package.verify(path, target.sha256 if target else None)
            if target is None:
                target = built
    print('PACKAGE PASS', target.report(), flush=True)
    return target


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
    parser.add_argument('--archive', type=Path, help='Check an existing ZIP against two fresh builds')
    parser.add_argument('--legacy', action='store_true', help='Include the long 1.2 and 1.3 suites')
    parser.add_argument('--playback', action='store_true', help='Requires local Studio14, Studio15 and Studio16 .blend files')
    args = parser.parse_args()
    output = root/'releases'/'qa16'/'release_tests'
    output.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    target = build_twice(output, args.archive)
    stages = [('v16/verify_cache','cache_report'),
              ('v16/verify_cloudsea_scope','cloudsea_scope_report'),
              ('v16/verify_look','look_report'),
              ('v16/verify_sun_queue','sun_queue_report'),
              ('v16/verify_take_recovery','take_recovery_report'),
              ('v16/verify_animation_edits','animation_edits_report'),
              ('v16/verify_driver','driver_report'),
              ('v15/verify_fixes','fixes_report'), ('v15/verify_sampling','sampling_report'),
              ('v15/verify_long','long_report'), ('v15/verify_ui','ui_report'),
              ('v14/verify_animation','animation_report'),
              ('v14/verify_features','features_report')]
    if args.playback:
        stages.extend([('v14/playback','playback_report'),('v15/playback','playback_report'),
                       ('v16/playback','playback_report')])
    if args.legacy:
        stages.extend([('v16/regress','regr_v12_report'),('v16/regress','verify_v13_report')])
    report = dict(**target.report(), tests={})
    run([sys.executable,'tests/v16/verify_install.py',args.blender,*target.args()], output/'install.log')
    report['tests']['install'] = json.loads((here/'install_report.json').read_bytes())
    for result in report['tests']['install'].values():
        assert result['status']=='PASS' and target.report().items() <= result.items(), result
    for stage, name in stages:
        command = [args.blender,'-b','--factory-startup','--disable-autoexec',
                   '--python-exit-code','1','--python',f'tests/{stage}.py']
        if stage in ('v16/regress','v16/playback'):
            command.extend(['--',*target.args()])
            if name=='verify_v13_report':
                command.append('--lighting')
        path = here.parent/stage.split('/')[0]/(name+'.json')
        before = path.stat().st_mtime_ns if path.is_file() else None
        run(command, output/(path.parent.name+'_'+name+'.log'))
        assert path.stat().st_mtime_ns != before, f'{name} did not refresh'
        data = json.loads(path.read_bytes())
        if stage.endswith('regress'):
            package.require_version(data['addon_version'], path)
            assert data['failed']==0
            data = {k:data[k] for k in ('addon_version','passed','failed','total')}
        elif stage=='v16/playback':
            assert data['status']=='PASS' and target.report().items() <= data.items(), data
        elif isinstance(data,dict) and 'status' in data:
            assert data['status']=='PASS'
        report['tests'][path.parent.name+'/'+name] = data
    report.update(status='PASS',seconds=round(time.monotonic()-start,2))
    (here/'release_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print('RELEASE PASS',package.VERSION_TEXT,target.sha256,report['seconds'],flush=True)


if __name__=='__main__':
    main()
