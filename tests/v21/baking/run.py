"""T29 Windows harness. Use the SAME scripts and frozen SHA-256 for each build.

python -B run.py <blender.exe> <package.zip> <new-output> --sha256 <pinned-digest> --repeats 20 --long
python -B run.py <blender.exe> <next.zip> <new-output> --sha256 <digest> --repeats 20 --long --against <prior-output> [--against <baseline>]

Use alternating baseline/candidate blocks on the same idle machine and drive.
--modes plain trace (or trace plain) controls ordering. Only plain measures
end-to-end performance. Trace is diagnostic. Always retain failed runs.
--long also runs the 252-frame recovery check in its own unmodified process.
--keep retains all successful VDB fixtures too, at additional disk cost.
--against accepts a run directory or its summary JSON. For relocated evidence,
set "raw" to the modes' parent or runs[mode].raw to that mode's directory.
Relative paths are resolved beside the summary, never from its original name.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
PACKAGE = 'aurelia_clouds'


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


def patch_code(name, source):
    # Refuse to silently collect different stages after a worker rewrite.
    edits = {
        'preview_worker.py': [
            ('    from aurelia_worker.device import Driver',
             '    from aurelia_worker.device import Driver\n'
             '    from aurelia_worker import worker_trace as trace\n'
             '    trace.install(engine, take, Driver, openvdb)'),
            ('        try:\n            job = json.loads(',
             '        trace.begin()\n        try:\n            job = json.loads('),
            ('            result = worker_request(job, solve)',
             "            trace.mark('parsed')\n            result = worker_request(job, solve)\n"
             "            trace.mark('solved')"),
            ("                tmp.replace(root/'done.json')",
             "                tmp.replace(root/'done.json')\n                trace.mark('published')"),
        ],
        'engine.py': [
            ('            arr=dev.read(addr,shape)',
             "            arr=dev.read(addr,shape)\n            if '_t29' in globals(): pack_start = _t29.clock()"),
            ('            grids.append(grid)',
             "            grids.append(grid)\n            if '_t29' in globals(): _t29.span('pack_'+name, pack_start)"),
            ('                os.replace(tmp,path)',
             "                if '_t29' in globals(): move_start = _t29.clock()\n"
             "                os.replace(tmp,path)\n"
             "                if '_t29' in globals(): _t29.span('vdb_rename', move_start)"),
        ],
    }
    for old, new in edits[name]:
        if source.count(old) != 1:
            raise RuntimeError(f'Review T29 probe before running {name}: {old!r}')
        source = source.replace(old, new)
    compile(source, name, 'exec')
    return source


def setup(archive, expected, work, mode):
    with zipfile.ZipFile(archive) as z:
        assert sha(archive) == expected and z.testzip() is None
        assert len(set(z.namelist())) == len(z.namelist())
        for entry in z.namelist():
            parts = entry.split('/')
            assert parts[0] == PACKAGE and '..' not in parts and '\\' not in entry and ':' not in entry
        z.extractall(work)
    addon = work/PACKAGE
    assert (addon/'__init__.py').is_file()
    if mode != 'trace':
        return {}
    assert not (addon/'worker_trace.py').exists()
    shutil.copyfile(HERE/'worker_trace.py', addon/'worker_trace.py')
    probes = {}
    for name in ('preview_worker.py', 'engine.py'):
        path = addon/name
        text = patch_code(name, path.read_text(encoding='utf8'))
        path.write_text(text, encoding='utf8', newline='\n')
        probes[name] = sha(path)
    return probes


def environment(work):
    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    env.pop('RC_T29', None)
    for suffix in ('RESOURCES', 'CONFIG', 'SCRIPTS', 'DATAFILES', 'EXTENSIONS'):
        path = work/'profile'/suffix.lower()
        path.mkdir(parents=True)
        env['BLENDER_USER_'+suffix] = str(path)
    temp = work/'temp'
    temp.mkdir()
    env['TEMP'] = env['TMP'] = str(temp)
    return env


def gpu_state():
    fields = 'index,name,driver_version,pstate,temperature.gpu,utilization.gpu,memory.used,pci.bus_id,uuid'
    try:
        lines = subprocess.check_output(['nvidia-smi', '--query-gpu='+fields, '--format=csv,noheader'],
                                        text=True, timeout=15).splitlines()
        return [dict(zip(fields.split(','), row.split(', '), strict=True)) for row in lines]
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return dict(unavailable=type(exc).__name__)


def stats(values):
    return dict(n=len(values), median=statistics.median(values),
                maximum=max(values), p95=sorted(values)[math.ceil(.95*len(values))-1])


def summarize(path, repeats):
    rows = [json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]
    result = {}
    for case, hits in [('cold', 0), ('hit', 48), ('resume', 16)]:
        group = [r for r in rows if r['case'] == case]
        assert [r['index'] for r in group] == list(range(repeats+1))
        assert all(r['reused'] == hits and r['frames'] == 48 for r in group)
        keys = set(group[1]['ms'])
        assert all(set(r['ms']) == keys for r in group)
        result[case] = {k:stats([r['ms'][k] for r in group[1:]]) for k in sorted(keys)}
    return result


def hardware(run, side):
    data = run.get(side)
    keys = ('index','name','driver_version','uuid')
    if not isinstance(data, list) or not data or not all(
            isinstance(g, dict) and all(g.get(k) not in (None,'') for k in keys) for g in data):
        raise ValueError(f'Missing GPU identity in {side} sample')
    return [tuple(g[k] for k in keys) for g in data]


def preflight(prior, meta):
    report = prior if prior.is_file() else prior/'summary.json'
    other = json.loads(report.read_bytes())
    if other.get('status') != 'PASS':
        raise ValueError(f'{report}: expected a successful baseline')
    for field in ('scripts', 'repeats', 'device', 'blender_sha256', 'drive'):
        if meta[field] != other.get(field):
            raise ValueError(f'{report}: incompatible {field}')
    for mode in meta['modes']:
        if mode not in other['modes'] or mode not in other['runs']:
            raise ValueError(f'{report}: missing baseline mode {mode}')
        run = other['runs'][mode]
        for side in ('before','after'):
            hardware(run, side)
        if 'raw' in run:
            folder = report.parent/run['raw']
        elif 'raw' in other:
            folder = report.parent/other['raw']/mode
        else:
            folder = report.parent/mode
            if not folder.exists():
                folder = report.parent/'raw'/mode
        result = json.loads((folder/'result.json').read_bytes())
        if result.get('status') != 'PASS' or result != run['result']:
            raise ValueError(f'{folder}: result.json disagrees with {report}')
        if sha(folder/'grids.json') != result['grids_sha256']:
            raise ValueError(f'{folder}: grids.json digest mismatch')
        if mode != 'long' and summarize(folder/'rows.jsonl',meta['repeats']) != run['ms']:
            raise ValueError(f'{folder}: timings disagree with {report}')
    return other


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('blender', type=Path)
    p.add_argument('archive', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--sha256', required=True, type=str.lower)
    p.add_argument('--repeats', type=int, default=20)
    p.add_argument('--modes', nargs='+', choices=['plain','trace'], default=['plain','trace'])
    p.add_argument('--device', type=int, default=0)
    p.add_argument('--against', type=Path, action='append', default=[])
    p.add_argument('--allow-recipe-change', action='store_true',
                   help='Only for a reviewed recipe namespace change. Decoded grids must still match exactly.')
    p.add_argument('--long', action='store_true')
    p.add_argument('--keep', action='store_true')
    args = p.parse_args()
    if not __debug__ or sys.platform != 'win32' or sys.version_info < (3,11):
        raise RuntimeError('Run without -O on Windows with Python 3.11 or newer')
    assert 1 <= args.repeats <= 500 and len(set(args.modes)) == len(args.modes)
    assert args.device >= 0 and args.blender.is_file() and sha(args.archive) == args.sha256
    out = args.output.resolve()
    modes = args.modes + (['long'] if args.long else [])
    meta = dict(status='RUNNING', archive=args.archive.name, sha256=args.sha256,
                scripts={p:sha(HERE/p) for p in ('run.py','bench.py','worker_trace.py')},
                repeats=args.repeats, warmups=1, modes=modes, device=args.device,
                clock='perf_counter_ns', p95='nearest rank', runs={}, comparisons=[])
    meta['blender_sha256'] = sha(args.blender)
    meta['drive'] = out.drive
    report = out/'summary.json'
    previous = [preflight(prior,meta) for prior in args.against]

    def verify_inputs():
        assert sha(args.archive) == args.sha256
        assert all(sha(HERE/k) == v for k,v in meta['scripts'].items())

    out.mkdir(parents=True, exist_ok=False)
    dump(report, meta)
    try:
        for mode in modes:
            verify_inputs()
            folder = out/mode
            work = folder/'work'
            work.mkdir(parents=True)
            run = meta['runs'][mode] = dict(probes=setup(args.archive, args.sha256, work, mode))
            command = [str(args.blender.resolve()), '-b', '--factory-startup', '--disable-autoexec',
                       '--python-exit-code', '1', '--python', str(HERE/'bench.py'), '--',
                       str(work), mode, str(args.repeats), str(args.device)]
            run['before'] = gpu_state()
            for other in previous:
                if hardware(run,'before') != hardware(other['runs'][mode],'before'):
                    raise ValueError(f'{mode}: baseline GPU or driver differs')
            dump(report, meta)
            with (folder/'run.log').open('xb') as log:
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                               env=environment(work), cwd=work, check=True, timeout=1800+args.repeats*180)
            run['after'] = gpu_state()
            run['result'] = json.loads((folder/'result.json').read_text(encoding='utf8'))
            assert run['result']['status'] == 'PASS'
            if mode != 'long':
                run['ms'] = summarize(folder/'rows.jsonl', args.repeats)
                if mode != modes[0]:
                    assert run['result'] == meta['runs'][modes[0]]['result'], 'Trace changed the fixture or grids'
            dump(report, meta)
        for other in previous:
            comparison = dict(sha256=other['sha256'], delta_ms={}, changed_recipes=[])
            for mode, run in meta['runs'].items():
                old = other['runs'][mode]
                for field in ('blender','adapter','fixture','grid_values_sha256'):
                    assert run['result'][field] == old['result'][field], (mode, field)
                if run['result']['grids_sha256'] != old['result']['grids_sha256']:
                    comparison['changed_recipes'].append(mode)
                    assert args.allow_recipe_change, 'Check recipe namespace change and PTX digest'
                for side in ('before','after'):
                    assert hardware(run,side) == hardware(old,side), (mode,side)
                if mode == 'long':
                    continue
                assert run['ms'].keys() == old['ms'].keys()
                for case,stage in run['ms'].items():
                    assert stage.keys() == old['ms'][case].keys(), (mode, case, stage.keys() ^ old['ms'][case].keys())
                comparison['delta_ms'][mode] = {
                    case: {key: {q:v[q]-old['ms'][case][key][q] for q in ('median','p95')}
                           for key,v in stage.items()}
                    for case,stage in run['ms'].items()}
            meta['comparisons'].append(comparison)
        verify_inputs()
        meta['status'] = 'PASS'
        dump(report, meta)
        if not args.keep:
            for mode in modes:
                shutil.rmtree(out/mode/'work')
        print(report)
    except BaseException:
        meta['status'] = 'FAIL'
        dump(report, meta)
        raise


if __name__ == '__main__':
    main()
