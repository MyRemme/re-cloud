"""Run one Blender compatibility row in a new directory, preserving earlier evidence."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(here.parent))
import package
from v16 import verify_install
from v17 import verify_rollback
from run import BASE_SHA

if package.VERSION >= (2, 0, 0):
    PREVIOUS = '1.9.0'
    BASE_SHA = '0ee5816f821de9c47df476e6ba8729b60394eaa4af7e5a73449e1341fb65818b'
elif package.VERSION >= (1, 9, 0):
    PREVIOUS = '1.8.1'
    BASE_SHA = '22f5d4760e1e7b8224cd2e17796b6f2d04a3961a63f3c2ac6d3cda1703120fa1'
else:
    PREVIOUS = '1.7.0'
OLD_ZIP = root/f're-cloud-{PREVIOUS}.zip'


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


def previous_package():
    digest = hashlib.sha256(OLD_ZIP.read_bytes()).hexdigest()
    if digest != BASE_SHA:
        raise ValueError(f'{OLD_ZIP.name} differs from the {PREVIOUS} baseline: {digest}')
    with zipfile.ZipFile(OLD_ZIP) as archive:
        package.require_version(package.read_version(archive.read('aurelia_clouds/__init__.py')),
                                OLD_ZIP, PREVIOUS)
        assert len(archive.namelist()) == verify_install.OLD_FILES[PREVIOUS]
    return dict(archive=OLD_ZIP.name, version=PREVIOUS, sha256=digest)


def window(blender, target, out, log):
    # The GUI launcher creates separate temporary profiles for the packaged
    # add-on and the relocated handoff. Do not reuse installation profiles.
    folder = out/'gui'
    command = [sys.executable, '-B', str(here.parent/'v17'/'verify_gui.py'), str(blender),
               '--output', str(folder), *target.args()]
    subprocess.run(command, check=True, timeout=420, cwd=root, stdout=log,
                   stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONUTF8='1'))
    gui = json.loads((folder/'gui_report.json').read_bytes())
    assert gui['original_sequence_draws'] > 0 and gui['draw_calls'] > 0
    assert gui['source_unchanged'] and [job['hits'] for job in gui['jobs']] == [0, 0, 5]
    assert gui['native']['without_addon'] and gui['native']['frames'] == [1, 2, 3, 4, 5]
    return gui


def run(blender, target, out):
    old = previous_package()
    out.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(target.archive) as archive:
        ptx = hashlib.sha256(archive.read('aurelia_clouds/cumulus.ptx')).hexdigest()
    report = dict(status='RUNNING', **target.report(), previous=old, ptx_sha256=ptx, tests={})
    path = out/'compatibility.json'
    save(path, report)
    for name in ('fresh', 'upgrade', 'gui'):
        print('RUN', name, out, flush=True)
        logfile = out/(name+'.log')
        try:
            with logfile.open('xb') as log:
                if name == 'gui':
                    result = window(blender, target, out, log)
                elif name == 'upgrade':
                    with tempfile.TemporaryDirectory(prefix='re-cloud-restore-') as tmp:
                        restore = verify_rollback.launch(blender, target, Path(tmp).resolve(), PREVIOUS,
                                                         log=log, saved_preferences=True)
                    result = restore.pop('upgrade')
                    assert result['auto_enabled_on_restart']
                    assert result['reopened'] and result['legacy_frames'] == result['upgraded_frames'] == 5
                    assert restore['hits'] == result['hits'] == 5 and restore['previous_sha256'] == BASE_SHA
                    assert restore['restored_unchanged'] and restore['upgrade_preserved_original']
                    result['restore_backup'] = restore
                    save(out/'upgrade.json', result)
                else:
                    result = verify_install.launch(blender, None, target, log=log)
                    assert result['clean_profile'] and result['frames'] == 5 and result['hits'] == 0
                    save(out/'fresh.json', result)
            assert target.report().items() <= result.items() and result['status'] == 'PASS', result
            assert result['runtime_version'] == list(package.VERSION)
            assert report.setdefault('blender', result['blender']) == result['blender']
            report['tests'][name] = result
            print('PASS', name, result['blender'], flush=True)
        except Exception as exc:
            # A failed installation must not conceal an independent UI result.
            with logfile.open('a', encoding='utf8') as log:
                traceback.print_exc(file=log)
            report['tests'][name] = dict(status='FAIL', error=type(exc).__name__, log=logfile.name)
            print('FAIL', name, logfile, flush=True)
            print(logfile.read_text(encoding='utf8', errors='replace')[-2000:], flush=True)
        save(path, report)
    report['status'] = 'FAIL'
    try:
        package.verify(target.archive, target.sha256)
        assert previous_package() == old
        failed = [name for name, result in report['tests'].items() if result['status'] != 'PASS']
        if failed:
            raise SystemExit(f'Compatibility failed in {", ".join(failed)}. See {path}')
        report['status'] = 'PASS'
    finally:
        save(path, report)
    print('COMPATIBILITY PASS', report['blender'], target.sha256, path, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender', type=Path, help='Path to the Blender executable')
    parser.add_argument('output', type=Path, help='New, non-existing evidence directory')
    package.add_arguments(parser)
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run without -O so installation and UI assertions are active')
    target = package.candidate(args)
    run(args.blender.resolve(strict=True), target, args.output.resolve())
