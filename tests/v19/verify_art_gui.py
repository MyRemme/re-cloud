"""Exercise undo and redo in a separate factory Blender window on a 1.8.1 project."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
import package


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def launch(blender, workspace, name, flags, script, options):
    profile = workspace/name
    profile.mkdir()
    env = dict(os.environ, RE_CLOUD_ART_TEST=str(workspace), PYTHONUTF8='1',
               PYTHONDONTWRITEBYTECODE='1', TEMP=str(profile), TMP=str(profile))
    for key in ('RESOURCES', 'CONFIG', 'SCRIPTS', 'EXTENSIONS', 'DATAFILES'):
        folder = profile/key.lower()
        folder.mkdir()
        env['BLENDER_USER_'+key] = str(folder)
    startup = None
    if os.name == 'nt':
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
    command = [blender, '--factory-startup', '--disable-autoexec', *flags,
               '--python-exit-code', '1', '--python', str(here/script), '--', *options]
    with (workspace.parent/(name+'.log')).open('wb') as log:
        subprocess.run(command, check=True, cwd=root, env=env, startupinfo=startup,
                       stdout=log, stderr=subprocess.STDOUT, timeout=120)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender')
    parser.add_argument('--output', type=Path, required=True)
    package.add_arguments(parser)
    args = parser.parse_args()
    target = package.candidate(args)
    legacy = root/'re-cloud-1.8.1.zip'
    assert sha(legacy) == '22f5d4760e1e7b8224cd2e17796b6f2d04a3961a63f3c2ac6d3cda1703120fa1'
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    print('Art GUI output:', out, flush=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        workspace = Path(tmp)
        with zipfile.ZipFile(legacy) as archive:
            archive.extractall(workspace/'legacy')
        launch(args.blender, workspace, 'fixture', ['-b'], 'verify_recipe.py', ['--fixture', tmp])
        project = workspace/'旧工程.blend'
        files = [project, workspace/'缓存.vdb']
        before = {p.name: (p.stat().st_mtime_ns, sha(p)) for p in files}
        flags = ['--enable-event-simulate', '--window-geometry', '0', '20', '1540', '970', str(project)]
        launch(args.blender, workspace, 'window', flags, 'art_gui.py', target.args())
        report = json.loads((out/'gui_report.json').read_bytes())
        assert report['status'] == 'GUI_PASS' and target.report().items() <= report.items(), report
        assert b'Traceback (most recent call last)' not in (out/'window.log').read_bytes()
        assert before == {p.name: (p.stat().st_mtime_ns, sha(p)) for p in files}
        assert report['panel'] == 're-cloud' and report['draw_calls'] and report['test_expanded']
        assert sha(out/'Blender.png') == report['screenshot_sha256']
        for kind in ('LOOK', 'LAYER'):
            trial = report['trials'][kind]
            assert sha(out/trial['file']) == trial['sha256']
            assert trial['before'] == trial['undo'] != trial['redo'] == trial['applied']
        assert report['trials']['LOOK']['redo'] == report['trials']['LAYER']['before']
    report.update(status='PASS', legacy_sha256=sha(legacy), original_files=before, legacy_unchanged=True)
    (out/'gui_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    print('ART GUI UNDO + REDO PASS', out, flush=True)


if __name__ == '__main__':
    main()
