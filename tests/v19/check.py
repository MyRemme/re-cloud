"""Serial 1.9 integration tests against one immutable candidate in isolated Blender profiles."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
sys.path.insert(0, str(root/'tools'))
import package
from verify_handoff import verify


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


def run(blender, out, target):
    out.mkdir(parents=True, exist_ok=False)
    report = dict(status='RUNNING', package=target.report(), tests={})
    summary = out/'summary.json'
    save(summary, report)

    def step(name, command, result):
        print('RUN', name, out, flush=True)
        with tempfile.TemporaryDirectory(dir=out) as directory, (out/(name+'.log')).open('xb') as log:
            env = dict(os.environ, TEMP=directory, TMP=directory, PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
            for key in ('RESOURCES', 'CONFIG', 'SCRIPTS', 'DATAFILES', 'EXTENSIONS'):
                folder = Path(directory)/key
                folder.mkdir()
                env['BLENDER_USER_'+key] = str(folder)
            subprocess.run(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=600)
        data = json.loads(result.read_bytes())
        assert data['status'] == 'PASS', data
        assert report.setdefault('blender', data['blender']) == data['blender']
        report['tests'][name] = data
        save(summary, report)
        print('PASS', name, data['blender'], flush=True)
        return data

    background = [blender, '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1', '--python']
    try:
        batch = step('batch', [*background, here/'verify_batch.py', '--', *target.args(),
                               '--output', out/'batch'], out/'batch/batch_report.json')
        assert batch['package'] == target.report()
        files, size = verify(out/'batch/sample')
        assert files == batch['unique_files']+len(batch['shots']) and size == batch['bytes']
        report['receiver'] = dict(files=files, cache_bytes=size)
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            with zipfile.ZipFile(target.archive) as z:
                z.extractall(tmp)
            script = Path(tmp)/'tests/v19/verify_device.py'
            script.parent.mkdir(parents=True)
            shutil.copyfile(here/script.name, script)
            step('device', [*background, script], script.with_name('device_report.json'))
        recipe = step('recipe', [*background, here/'verify_recipe.py', '--', '--archive', target.archive,
                                 '--report', out/'recipe.json'], out/'recipe.json')
        assert recipe['archive_sha256'] == target.sha256
        gui = step('undo', [sys.executable, '-B', here/'verify_art_gui.py', blender, *target.args(),
                            '--output', out/'gui'], out/'gui/gui_report.json')
        assert target.report().items() <= gui.items()
        package.verify(target.archive, target.sha256)
    except BaseException:
        report['status'] = 'FAIL'
        raise
    else:
        report['status'] = 'PASS'
    finally:
        save(summary, report)
    print(package.VERSION_TEXT, 'PASS', report['blender'], target.sha256, flush=True)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender', type=Path)
    parser.add_argument('output', type=Path)
    package.add_arguments(parser)
    args = parser.parse_args()
    run(args.blender.resolve(strict=True), args.output.resolve(), package.candidate(args))
