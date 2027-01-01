"""Run isolated 1.7+ preview/sequence measurements on one GPU. Always create a new output tree."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

from memory import Monitor

here = Path(__file__).resolve().parent
repo = here.parents[1]
sys.path.insert(0, str(here.parent))
import package

CASES = ('single', 'instances16', 'sea30', 'sequence48')
BASE_SHA = 'e9703961c97c6c99a22a9c3dee646e514679e78883709ce4b4ca87a3566d8155'


def isolated(base):
    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    for suffix in ('RESOURCES','CONFIG','SCRIPTS','DATAFILES','EXTENSIONS'):
        folder = base/'profile'/suffix.lower()
        folder.mkdir(parents=True, exist_ok=True)
        env['BLENDER_USER_'+suffix] = str(folder)
    return env


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender')
    parser.add_argument('output', type=Path)
    parser.add_argument('--archive', type=Path, default=repo/'re-cloud-1.7.0.zip')
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--cases', nargs='+', choices=CASES, default=CASES)
    args = parser.parse_args()
    assert 1 <= args.repeats <= 500 and len(args.cases) == len(set(args.cases))
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    digest = hashlib.sha256(args.archive.read_bytes()).hexdigest()
    # The frozen baseline can be run even after a later candidate changes the working tree.
    if digest != BASE_SHA:
        package.verify(args.archive)
    with zipfile.ZipFile(args.archive) as archive:
        version = package.read_version(archive.read('aurelia_clouds/__init__.py'))
        archive.extractall(dest/'addon')
    env = isolated(dest)
    meta = dict(status='RUNNING', archive=args.archive.name, version=list(version), sha256=digest,
                repeats=args.repeats, cases=args.cases, warmup_pairs=1, clock='perf_counter_ns',
                blender=subprocess.check_output([args.blender,'--version'],env=env).decode('utf8','replace').splitlines()[0],
                scripts={})
    def update():
        (dest/'run.json').write_text(json.dumps(meta,indent=2)+'\n', encoding='utf8')
    update()
    try:
        for case in args.cases:
            folder = dest/case
            folder.mkdir()
            for script in ['bench.py','memory.py','run.py']+(['bench_sequence.py'] if case=='sequence48' else []):
                path = here/script
                sha = hashlib.sha256(path.read_bytes()).hexdigest()
                assert meta['scripts'].setdefault(script,sha) == sha, 'Do not edit the running benchmark'
            update()
            print('RUN', case, dest, flush=True)
            command = [args.blender,'-b','--factory-startup','--disable-autoexec','--python-exit-code','1',
                       '--python',str(here/'bench.py'),'--',str(dest),case,str(args.repeats)]
            with Monitor(folder), (folder/'run.log').open('wb') as log:
                process = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=env,
                                         cwd=repo, timeout=1800)
            if process.returncode:
                print((folder/'run.log').read_text(encoding='utf8',errors='replace')[-2500:])
                process.check_returncode()
            assert len((folder/'trials.jsonl').read_text(encoding='utf8').splitlines()) == 2*(args.repeats+1)
            print('PASS', case, flush=True)
        assert digest == hashlib.sha256(args.archive.read_bytes()).hexdigest()
        meta['status'] = 'PASS'
    finally:
        if meta['status'] != 'PASS':
            meta['status'] = 'FAILED'
        update()


if __name__ == '__main__':
    run()
