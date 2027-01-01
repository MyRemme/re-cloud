"""Launch one isolated Solid viewport cross-check for an existing benchmark run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

here = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender')
    parser.add_argument('baseline', type=Path)
    args = parser.parse_args()
    base = args.baseline.resolve()
    meta = json.loads((base/'run.json').read_bytes())
    reference = json.loads((base/'instances16'/'grids.json').read_bytes())
    assert (base/'addon'/'aurelia_clouds'/'__init__.py').is_file()
    assert len(reference['initial']) == len(reference['final']) == 16
    out = base/'window'
    out.mkdir()
    print('Window trial:', out, flush=True)
    startup = None
    if os.name == 'nt':
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
    command = [args.blender, '--factory-startup', '--disable-autoexec', '--enable-event-simulate',
               '--window-geometry', '0', '20', '1540', '970', '--python-exit-code', '1',
               '--python', str(here/'window.py'), '--', str(base)]
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        env = dict(os.environ, PYTHONUTF8='1', TEMP=tmp, TMP=tmp, PYTHONDONTWRITEBYTECODE='1')
        for name in ('RESOURCES', 'CONFIG', 'SCRIPTS', 'EXTENSIONS', 'DATAFILES'):
            path = Path(tmp)/name.lower()
            path.mkdir()
            env['BLENDER_USER_'+name] = str(path)
        with (out/'run.log').open('wb') as log:
            subprocess.run(command, cwd=here.parents[1], env=env, startupinfo=startup, stdout=log,
                           stderr=subprocess.STDOUT, timeout=180, check=True)
    report = json.loads((out/'report.json').read_bytes())
    assert report['status'] in ('PASS', 'LIMITED'), report
    assert report['version'] == meta['version'] and report['archive_sha256'] == meta['sha256']
    assert report['final'] == reference['final'] and report['levels'] == [reference['preview']]*16
    assert report['first_observed_ns'] <= report['all_observed_ns']
    assert report['timer_registered'] and report['mode'] == 'SOLID'
    if report['status'] == 'LIMITED':
        print('LIMITED:', report['limitation'])
        return
    assert report['start_ns'] < report['first_draw_ns'] <= report['stable_draw_ns']
    assert report['draws'][-1]['attached'] == 16 and report['visible_centers'] == 16
    assert report['screenshot_sha256'] == hashlib.sha256((out/'viewport.png').read_bytes()).hexdigest()
    print('One POST_PIXEL trial, first/all (ms):', report['first_draw_ms'], report['stable_draw_ms'])


if __name__ == '__main__':
    main()
