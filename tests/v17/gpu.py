"""Run the local Blender/CUDA release gate, version tests and available playback studies.

Use --probe to inspect the environment and missing samples without running tests.
The default run writes gpu_report.json. Probes write a separate gpu_probe_report.json.
"""
import argparse
import csv
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
import package
from v16 import release


def output(*command):
    return subprocess.run(command, cwd=root, capture_output=True, check=True, timeout=30,
                          encoding='utf8', errors='replace').stdout


def nvrtc_version():
    # Match the standalone PTX builder's search order and primary DLL choice.
    if os.name != 'nt':
        raise OSError('NVRTC discovery requires Windows')
    sys.path.insert(0, str(root/'tools'))
    from compile_ptx import find_nvrtc_dir
    folder = find_nvrtc_dir().resolve()
    libraries = sorted(folder.glob('nvrtc64_*.dll'))
    dll = next((p for p in libraries if '.alt.' not in p.name.lower()), libraries[0])
    major, minor = ctypes.c_int(), ctypes.c_int()
    with os.add_dll_directory(str(folder)):
        status = ctypes.WinDLL(str(dll)).nvrtcVersion(ctypes.byref(major), ctypes.byref(minor))
    if status:
        raise RuntimeError(f'nvrtcVersion returned {status}')
    return f'{major.value}.{minor.value}'


def graphics_cards():
    table = output('nvidia-smi', '--query-gpu=index,name,driver_version', '--format=csv,noheader')
    return [dict(index=int(index), name=name, driver_version=version)
            for index, name, version in csv.reader(table.splitlines(), skipinitialspace=True)]


def blender_version(exe):
    match = re.search(r'^Blender (\d+\.\d+(?:\.\d+)?)', output(exe, '--version'), re.MULTILINE)
    if not match:
        raise ValueError('Unrecognized Blender version')
    return match[1]


def environment(exe):
    result = {}
    for name, read in [('blender', lambda: blender_version(exe)), ('gpus', graphics_cards),
                       ('nvrtc', nvrtc_version)]:
        try:
            result[name] = read()
        except (OSError, ValueError, RuntimeError, AttributeError, subprocess.SubprocessError) as exc:
            result[name] = None
            result.setdefault('unavailable', {})[name] = type(exc).__name__
    # The compiler used for the checked-in PTX can differ from local NVRTC.
    with (package.addon/'cumulus.ptx').open('rb') as stream:
        version = re.search(rb'Cuda compilation tools, release [\d.]+, V([\d.]+)', stream.read(1024))
    result['ptx_compiler'] = version[1].decode() if version else None
    return result


def playback_assets():
    studies = ('Ember', 'Azure', 'Lilac', 'Jade')
    missing = {}
    for version, shots in [('v14', ('Summer', 'Tower', 'Ribbon')), ('v15', ('Timeline',)),
                           ('v16', (*studies, *(s+'_base' for s in studies)))]:
        studio = 'Studio' + version[1:]
        paths = [f'{studio}/{shot}.blend' for shot in shots]
        absent = [p for p in paths if not (root/p).is_file()]
        if not any((root/studio/'CloudBakes').rglob('*.vdb')):
            absent.append(f'{studio}/CloudBakes/**/*.vdb')
        if version == 'v16':  # The light studies also reopen the previous timeline.
            absent.extend(missing['v15'])
        missing[version] = absent
    return missing


def stage(report, name, command, path, target=None, timeout=1200):
    entry = report['stages'][name] = dict(status='FAIL', report=path.relative_to(root).as_posix())
    directory = root/'releases'/'qa17'
    directory.mkdir(parents=True, exist_ok=True)
    before = path.stat().st_mtime_ns if path.exists() else None
    start = time.monotonic()
    release.run(command, directory/(name.replace('/', '_')+'.log'), timeout=timeout)
    if not path.is_file() or path.stat().st_mtime_ns == before:
        raise RuntimeError(f'{name} did not refresh its report')
    data = json.loads(path.read_bytes())
    if name == 'v14/playback':
        if set(data) != {'Summer','Tower','Ribbon'} or not all(s['frames'] == 48 for s in data.values()):
            raise RuntimeError('Incomplete wind studio playback')
    elif data.get('status') != 'PASS':
        raise RuntimeError(f'{name} did not pass')
    if target and not target.report().items() <= data.items():
        raise RuntimeError(f'{name} tested a different package')
    entry.update(status='PASS', seconds=round(time.monotonic()-start, 2))


def run(args, report, target):
    report.update(target.report())
    archive = ['--archive', str(target.archive)]
    stage(report, 'basic', [sys.executable, '-B', 'tests/v17/check.py', *archive],
          here/'check_report.json', target)
    command = [sys.executable, '-B', 'tests/v16/release.py', args.blender, *archive]
    if args.legacy:
        command.append('--legacy')
    stage(report, 'release', command, here.parent/'v16'/'release_report.json', target, timeout=7200)
    blender = [args.blender, '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1', '--python']
    for case in ('versions', 'handoff', 'migration'):
        stage(report, case, [*blender, f'tests/v17/verify_{case}.py'], here/(case+'_report.json'))
    for version in ('v14', 'v15', 'v16'):
        name = version + '/playback'
        if name in report['stages']:
            continue  # Explicitly skipped when the sample assets are absent.
        command = [*blender, 'tests/'+name+'.py']
        if version == 'v16':
            command.extend(['--', *target.args()])
        stage(report, name, command, here.parent/version/'playback_report.json',
              target if version == 'v16' else None)
    package.verify(target.archive, target.sha256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender', nargs='?', default=os.environ.get('BLENDER_EXE') or 'blender')
    parser.add_argument('--archive', type=Path, help='Read-only existing ZIP. Otherwise build in a temp directory')
    parser.add_argument('--probe', action='store_true', help='Only record versions and absent studio assets')
    parser.add_argument('--legacy', action='store_true', help='Also run the historical 1.2 and 1.3 suites')
    args = parser.parse_args()
    path = here/('gpu_probe_report.json' if args.probe else 'gpu_report.json')
    report = dict(status='FAIL', version=package.VERSION_TEXT, legacy=args.legacy, stages={})
    try:
        report['environment'] = environment(args.blender)
        print('ENVIRONMENT', report['environment'], flush=True)
        for version, missing in playback_assets().items():
            if missing:
                name = version + '/playback'
                report['stages'][name] = dict(status='SKIPPED', missing=missing)
                print('SKIPPED', name, 'missing', ', '.join(missing), flush=True)
        if args.probe:
            report['status'] = 'PROBED'
            return
        if not report['environment']['blender']:
            raise RuntimeError('Blender unavailable. Set BLENDER_EXE or pass the executable path.')
        with tempfile.TemporaryDirectory(prefix='re-cloud-gpu-') as tmp:
            target = package.verify(args.archive or package.build(Path(tmp)))
            run(args, report, target)
        report['status'] = 'PASS'
    finally:
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False)+'\n', encoding='utf8')
        print('GPU', report['status'], path.relative_to(root), flush=True)


if __name__ == '__main__':
    main()
