"""Run a packaged 1.7+ build in an isolated Blender window, then reopen the handoff."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
import package

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('blender', nargs='?', default=os.environ.get('BLENDER_EXE', 'blender'))
parser.add_argument('--output', type=Path, help='New output directory. Never reuse a prior report.')
package.add_arguments(parser)
args = parser.parse_args()
target = package.candidate(args)
# Retained evidence inherits the review folder's permissions on Windows.
# Only short-lived workspaces use private temporary directory permissions.
run = (args.output or root/'releases'/'qa17'/'ui'/('run-'+uuid.uuid4().hex[:8])).resolve()
run.mkdir(parents=True, exist_ok=False)
print('GUI output:', run, flush=True)


def launch(flags, options, timeout):
    with tempfile.TemporaryDirectory(dir=run) as tmp:
        env = dict(os.environ, RE_CLOUD_GUI_RUN=str(run), RE_CLOUD_GUI_PARENT=str(run.parent),
                   PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', TEMP=tmp, TMP=tmp)
        for name in ('RESOURCES', 'SCRIPTS', 'CONFIG', 'EXTENSIONS', 'DATAFILES'):
            path = Path(tmp)/name.lower()
            path.mkdir()
            env['BLENDER_USER_'+name] = str(path)
        startup = None
        if os.name == 'nt':
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
        subprocess.run([args.blender, '--factory-startup', '--disable-autoexec', *flags,
                        '--python-exit-code', '1', '--python', str(here/'gui.py'), '--', *options],
                       startupinfo=startup, env=env, cwd=root, check=True, timeout=timeout)


launch(['--enable-event-simulate', '--window-geometry', '0', '20', '1540', '970'], target.args(), 300)
report = json.loads((run/'gui_report.json').read_bytes())
assert target.report().items() <= report.items(), report
assert report['status'] == 'GUI_PASS' and report['panel'] == 're-cloud', report
assert report['shading'] == 'SOLID' and report['original_sequence_draws'] and 'panel_failure' not in report
assert report['original_sha256'] == hashlib.sha256((run/'Sidebar.png').read_bytes()).hexdigest()
assert report['draw_calls'] and report['test_expanded'] and 'widget_failure' not in report, report
assert [job['hits'] for job in report['jobs']] == [0, 0, 5], report
assert report['screenshot_sha256'] == hashlib.sha256((run/'Blender.png').read_bytes()).hexdigest()

# The GUI's cache, extracted add-on and preferences have already been removed.
project = run/report['handoff']/'Clouds.blend'
assert project.is_file() and project.resolve().is_relative_to(run)
launch(['-b', str(project)], ['--native'], 90)
native = json.loads((run/'native.json').read_bytes())
assert native['blender'] == report['blender']
assert native['frames'] == [1, 2, 3, 4, 5] and native['without_addon']
report.update(native=native, status='PASS')
(run/'gui_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
print('GUI + NATIVE PASS', run, flush=True)
