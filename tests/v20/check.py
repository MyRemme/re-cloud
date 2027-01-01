"""Exercise the 2.0 regressions in factory Blender processes running an extracted candidate."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
import package

CASES = ('sequence', 'deform', 'interleaved', 'conflicts', 'receipt', 'layers', 'sync', 'palette', 'preview', 'scheduler')
BASE = ('sequence', 'deform', 'conflicts', 'layers', 'sync', 'preview')
OLD_SHA = '0ee5816f821de9c47df476e6ba8729b60394eaa4af7e5a73449e1341fb65818b'


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False)+'\n', encoding='utf8')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(args):
    out = args.output.resolve()
    if args.baseline:
        archive = root/'re-cloud-1.9.0.zip'
        assert digest(archive) == OLD_SHA
        target = dict(archive=archive.name, sha256=OLD_SHA, version='1.9.0', files=68)
    else:
        candidate = package.candidate(args)
        archive, target = candidate.archive, candidate.report()
    cases = BASE if args.baseline else CASES
    out.mkdir(parents=True, exist_ok=False)
    result = dict(status='RUNNING', baseline=args.baseline, package=target, tests={}, seconds={})
    summary = out/'summary.json'
    write(summary, result)
    try:
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            tree = Path(tmp)/'tree'
            with zipfile.ZipFile(archive) as bundle:
                assert len(bundle.namelist()) == target['files']
                bundle.extractall(tree)
                before = {p: digest(tree/p) for p in bundle.namelist()}
            (tree/'tools').mkdir()
            shutil.copyfile(root/'tools/verify_handoff.py', tree/'tools/verify_handoff.py')
            for case in cases:
                print('RUN', case, flush=True)
                src = (here.parent/'v18' if case == 'scheduler' else here)/f'verify_{case}.py'
                script = tree/src.relative_to(root)
                script.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, script)
                dest = out/(case+'.json')
                env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
                with tempfile.TemporaryDirectory(dir=tmp) as profile:
                    for key in ('RESOURCES','CONFIG','SCRIPTS','DATAFILES','EXTENSIONS'):
                        d = Path(profile)/key
                        d.mkdir()
                        env['BLENDER_USER_'+key] = str(d)
                    env.update(TEMP=profile, TMP=profile)
                    command = [args.blender, '-b', '--factory-startup', '--disable-autoexec',
                               '--python-exit-code', '1', '--python', script]
                    if case != 'scheduler':
                        command.extend(['--', '--report', dest])
                    if args.baseline:
                        command.append('--baseline')
                    start = time.monotonic()
                    with (out/(case+'.log')).open('xb') as log:
                        subprocess.run(command, cwd=tree, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       timeout=600, check=True)
                    result['seconds'][case] = round(time.monotonic()-start, 3)
                if case == 'scheduler':
                    shutil.copyfile(script.with_name('scheduler_report.json'), dest)
                data = json.loads(dest.read_bytes())
                assert '.'.join(map(str, data['version'])) == target['version']
                assert result.setdefault('blender', data['blender']) == data['blender']
                if args.baseline:
                    assert data['status'] == 'REPRODUCED' or (data['baseline'] and data['status'] == 'PASS')
                    if case == 'preview':
                        assert all(data['checks'][name]['stale_attached'] for name in ('path','volume','provisional'))
                    if case == 'conflicts':
                        assert data['reproduced']
                else:
                    assert data['status'] == 'PASS' and not data.get('baseline')
                assert all(digest(tree/p) == sha for p, sha in before.items())
                result['tests'][case] = data
                print(case, 'REPRODUCED' if args.baseline else 'PASS', result['blender'], flush=True)
                write(summary, result)
        assert digest(archive) == target['sha256']
        result['status'] = 'REPRODUCED' if args.baseline else 'PASS'
    except BaseException:
        result['status'] = 'FAIL'
        raise
    finally:
        write(summary, result)
    print(result['status'], len(cases), target['sha256'], summary, flush=True)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--baseline', action='store_true', help='Assert the six original 1.9.0 failures')
    package.add_arguments(parser)
    arguments = parser.parse_args()
    arguments.blender = arguments.blender.resolve(strict=True)
    run(arguments)
