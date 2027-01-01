"""T28 isolated A/B preview acceptance draft for Windows. New output only.

python -B tests/v21/preview/run.py BLENDER_EXE NEW_OUTPUT_DIR \
    --baseline T27.zip --candidate T28.zip --repeats 20 --window
Repeat with a distinct output directory and the frozen T26.zip baseline.
Smoke only: --cases single --levels 384 --repeats 1 --window

Timing uses the real background polling interval and evaluated VDB bindings.
Window cross-checks observe a Solid viewport POST_PIXEL, not rendered pixels.
The probe pair runs separately and never contributes to performance quantiles.
Each pair's timing.json records main thread intervals and gaps. Only the pool
diagnostic includes worker request boundaries, when available at shutdown.
"""
import argparse
import ast
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import zipfile

from monitor import Sampler, align

here = Path(__file__).resolve().parent
legacy = next(p/'tests'/'v18' for p in here.parents if (p/'tests'/'v18'/'bench.py').is_file())
cases = ('single','instances16','sea30')
arms = ('baseline','candidate')


def dump(path, obj):
    path.write_text(json.dumps(obj,indent=2,ensure_ascii=False)+'\n', encoding='utf8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scripts():
    files = [here/name for name in ('run.py','monitor.py','measure.py','probe.py')]
    return {path.name:sha(path) for path in [*files, legacy/'bench.py', legacy/'memory.py']}


def archive(zip_path, destination):
    digest = sha(zip_path)
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        assert len(names) == len(set(names))
        assert all(name.startswith('aurelia_clouds/') and '..' not in Path(name).parts for name in names)
        source = z.read('aurelia_clouds/__init__.py')
        version, = (ast.literal_eval(n.value)['version'] for n in ast.parse(source).body
                    if isinstance(n, ast.Assign) and any(isinstance(t,ast.Name) and t.id=='bl_info' for t in n.targets))
        z.extractall(destination)
        assert all((destination/n).read_bytes() == z.read(n) for n in names if not n.endswith('/'))
    return dict(archive=zip_path.name, version=list(version), sha256=digest)


def load_memory():
    spec = importlib.util.spec_from_file_location('t13_memory',legacy/'memory.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def schedule(n, pool_pairs, window):
    yield 'warmup', 0, arms
    for i in range(1,n+1):
        yield 'timed', i, arms if i%2 else arms[::-1]
    for i in range(1,pool_pairs+1):
        yield 'pool', i, arms if i%2 else arms[::-1]
    if window:
        yield 'window', 1, arms


def merge_worker_times(out, scratch):
    # The worker's usual shutdown deadline still applies. Missing diagnostic
    # timestamps never change the acceptance checks or the original result.
    path = out/'timing.json'
    trace = json.loads(path.read_bytes())
    names = ('accepted_ns','parsed_ns','solved_ns','written_ns','published_ns')
    try:
        raw = json.loads((Path(scratch)/'worker-phases.json').read_bytes())
        requests = raw['stages']
        if any(row['worker_pid']!=raw['pid'] for row in trace['rows']):
            raise ValueError('Unexpected worker PID')
        if len(requests)!=sum(len(row['intervals']['submit']) for row in trace['rows']):
            raise ValueError('Worker stages unavailable or incomplete')
        if any(len(item)!=len(names) or sorted(item)!=item for item in requests):
            raise ValueError('Worker timestamps out of order')
        stamps = iter(requests)
        for row in trace['rows']:
            row['worker_requests'] = [dict(zip(names,next(stamps))) for _ in row['intervals']['submit']]
        trace['worker'] = dict(status='RECORDED',pid=raw['pid'],notes=[
            'Accepted follows reading the preview command. Process startup and pipe wait precede it.',
            'Parsed includes request file read and JSON decode. Solved includes planning, CUDA init, bake or cache hit.',
            'Written includes response encoding and file write. Published follows rename, including retries.',
            'Host wall time only. These are not CUDA kernel timings. Request order matches submits within each mode.'])
    except (OSError,ValueError,TypeError,KeyError) as exc:
        trace['worker'] = dict(status='UNAVAILABLE',reason=str(exc))
    path.write_text(json.dumps(trace),encoding='utf8')


def run_pair(args, meta, sampler, job, out):
    out.mkdir(parents=True)
    dump(out/'job.json', job)
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        env = dict(os.environ, TEMP=scratch, TMP=scratch, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        for suffix in ('RESOURCES','CONFIG','SCRIPTS','DATAFILES','EXTENSIONS'):
            d = Path(scratch)/suffix.lower()
            d.mkdir()
            env['BLENDER_USER_'+suffix] = str(d)
        gui = job['phase'] == 'window'
        flags = ['--enable-event-simulate','--window-geometry','0','20','1540','970'] if gui else ['-b']
        command = [str(args.blender), *flags, '--factory-startup', '--disable-autoexec',
                   '--python-exit-code','1','--python',str(here/'measure.py'),'--',str(out)]
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        with (out/'run.log').open('wb') as log, subprocess.Popen(command, cwd=scratch, env=env,
                startupinfo=startup, stdout=log, stderr=subprocess.STDOUT) as proc:
            try:
                samples = sampler.collect(proc, timeout=900)
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                raise
            if proc.returncode:
                raise RuntimeError(f'Blender exit {proc.returncode}. See {out / "run.log"}')
        if job['phase']=='pool' and (out/'timing.json').is_file():
            merge_worker_times(out,scratch)
    result = json.loads((out/'result.json').read_bytes())
    assert result['status'] == 'PASS' and [r['mode'] for r in result['rows']] == ['cold','hit']
    assert all(r['blender_pid'] == proc.pid for r in result['rows'])
    for key in ('blender','rotation','seed'):
        assert meta.setdefault(key, result[key]) == result[key]
    align(out, samples, result['rows'], args.interval_ms)
    dump(out/'result.json', result)
    return result


def dist(values):
    usable = sorted(v for v in values if v is not None)
    # Keep sparse metrics explicit. Never replace unavailable process memory with zero.
    if len(usable) != len(values) or not usable:
        return dict(n=len(usable), median=None, p95=None, maximum=None)
    return dict(n=len(usable), median=statistics.median(usable),
                p95=usable[math.ceil(.95*len(usable))-1], maximum=usable[-1])


def summarize(rows):
    summary = {}
    for arm in arms:
        for mode in ('cold','hit'):
            group = [r for r in rows if r['arm'] == arm and r['mode'] == mode]
            times = [r for r in group if r['phase'] == 'timed']
            profile = [r['pool'] for r in group if r['phase'] == 'pool']
            result = summary[arm+'/'+mode] = {}
            for key in ('first_ms','first_final_ms','stable_ms','max_poll_ms','poll_ms','wait_ms',
                        'first_submit_ms','worker_calc_ms','assign_ms','hits','relights','count'):
                result[key] = dist([r[key] for r in times])
            result['limited_card_trials'] = sum(r['memory']['card_limited'] for r in times)
            for src in ('card','worker_nvml','worker_dedicated','blender_nvml','blender_dedicated'):
                data = [r['memory'][src] for r in times]
                result[src+'_peak_bytes'] = dist([r['peak_bytes'] for r in data])
                result[src+'_samples'] = dist([r['samples'] for r in data])
                result[src+'_max_gap_ms'] = dist([r['max_gap_ms'] if r['samples'] else None for r in data])
            result['card_delta_bytes'] = dist([r['memory']['card']['peak_minus_idle_bytes'] for r in times])
            result['probe_only'] = {key:dist([r[key] for r in profile]) for key in profile[0]}
            result['window_only'] = [{k:r[k] for k in ('first_ms','first_final_ms','stable_ms','visible_centers')}
                                     for r in group if r['phase']=='window']
    for mode in ('cold','hit'):
        base, candidate = [summary[arm+'/'+mode] for arm in arms]
        compare = summary['comparison/'+mode] = {}
        for key in ('stable_ms','first_ms','first_final_ms','card_peak_bytes','card_delta_bytes',
                    'worker_nvml_peak_bytes','worker_dedicated_peak_bytes',
                    'blender_nvml_peak_bytes','blender_dedicated_peak_bytes'):
            ratios = {}
            for metric in ('median','p95','maximum'):
                x, y = base[key][metric], candidate[key][metric]
                ratios[metric] = y/x if x is not None and x>0 and y is not None else None
            compare[key+'_ratio'] = ratios
        compare['retest_over_5pct'] = any(compare[k+'_ratio']['median'] > 1.05
                                         for k in ('first_ms','first_final_ms','stable_ms'))
    return summary


def discard_successful_cold(out, row):
    # Only files this pair actually wrote in its newly created directory.
    cold = out/'cold'
    for key in {item['key'] for item in row['requests']}:
        file = cold/('Preview_'+key+'.vdb')
        assert file.resolve().parent == cold and not file.is_symlink()
        if file.is_file():
            file.unlink()


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('blender', type=Path)
    parser.add_argument('output', type=Path)
    for arm in arms:
        parser.add_argument('--'+arm, type=Path, required=True)
    parser.add_argument('--device', type=int, default=0)
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--interval-ms',type=int,choices=(5,10),default=10)
    parser.add_argument('--cases',nargs='+',choices=cases,default=cases)
    parser.add_argument('--levels',nargs='+',type=int,choices=(224,384),default=(224,384))
    parser.add_argument('--pool-pairs',type=int,default=1,help='Additional diagnostic pairs per arm')
    parser.add_argument('--window',action='store_true',help='Additional Solid POST_PIXEL pair per arm')
    parser.add_argument('--keep-all',action='store_true',help='Retain every successful cold VDB')
    args = parser.parse_args()
    if not __debug__ or os.name != 'nt' or sys.maxsize < 2**32:
        parser.error('Use 64-bit Windows Python without -O')
    if min(args.repeats,args.pool_pairs) < 1 or args.device < 0:
        parser.error('Need positive repetitions and nonnegative CUDA ordinal')
    if any(len(set(items)) != len(items) for items in (args.cases,args.levels)):
        parser.error('Duplicate case or level')
    args.blender = args.blender.resolve(strict=True)
    args.output = args.output.resolve()
    return args


def main():
    args = arguments()
    base = args.output
    base.mkdir(parents=True, exist_ok=False)
    packages = {arm:archive(getattr(args,arm),base/arm/'addon') for arm in arms}
    meta = dict(status='RUNNING', packages=packages, scripts=scripts(), cases=args.cases, levels=args.levels,
                repeats=args.repeats, pool_pairs=args.pool_pairs, window=args.window, warmup_pairs=1,
                blender_exe=str(args.blender), order='AB, BA, AB, BA', results={},
                limitations=[
                    'Cold means a fresh worker and empty output, not a cold OS, Blender or driver shader cache.',
                    'Hit reuses the child and prefilled VDBs. Scheduler history is reset before both poses.',
                    'First and stable use evaluated VDB attachment, not pixels. Only window_only uses Solid POST_PIXEL.',
                    'Wait, poll, assignment and worker times overlap. Worker elapsed excludes startup and CUDA init.',
                    'Card includes unrelated use. NVML by PID and Windows dedicated by PID+LUID are separate sources.',
                    'Process or short-lived peaks may be absent. Compare one source with comparable sampling only.',
                    'Probe-only Driver allocations exclude context, module, host cache and untracked memory.',
                    'Evidence collection is not automatic T28 acceptance. Check GPU noise, window and switching separately.'])
    try:
        with Sampler(load_memory(), args.device, args.interval_ms) as sampler:
            meta['device'] = sampler.meta
            for case in args.cases:
                for level in args.levels:
                    lane = case+'-'+str(level)
                    reference = None
                    rows = []
                    for phase,index,order in schedule(args.repeats,args.pool_pairs,args.window):
                        for arm in order:
                            assert scripts() == meta['scripts']
                            job = dict(**packages[arm], arm=arm, case=case, level=level, phase=phase, index=index,
                                       device=args.device, legacy=str(legacy))
                            out = base/arm/lane/f'{phase}-{index:03d}'
                            print('RUN',lane,phase,index,arm,flush=True)
                            meta['current'] = out.relative_to(base).as_posix()
                            dump(base/'summary.json', meta)
                            result = run_pair(args,meta,sampler,job,out)
                            checks = [result['initial'], result['rows'][0]['grids']]
                            if reference is None:
                                reference = checks
                            assert checks == reference, f'{out}: recipe or density/sunlight changed'
                            for trial in result['rows']:
                                row = dict(arm=arm,case=case,level=level,index=index,phase=phase,
                                           **{k:v for k,v in trial.items() if k not in ('grids','events','requests')})
                                rows.append(row)
                                with (base/'trials.jsonl').open('a',encoding='utf8') as f:
                                    f.write(json.dumps(row)+'\n')
                            if not args.keep_all and not (phase=='timed' and index==1):
                                discard_successful_cold(out, result['rows'][0])
                        meta['completed'] = dict(lane=lane, phase=phase, index=index)
                        dump(base/'summary.json', meta)
                    meta['results'][lane] = summarize(rows)
        assert scripts() == meta['scripts']
        for arm in arms:
            assert sha(getattr(args,arm)) == packages[arm]['sha256']
            with zipfile.ZipFile(getattr(args,arm)) as z:
                assert all((base/arm/'addon'/n).read_bytes()==z.read(n) for n in z.namelist() if not n.endswith('/'))
        meta.pop('current')
        meta['status'] = 'COLLECTED' if args.repeats>=20 else 'SMOKE'
    finally:
        if meta['status'] == 'RUNNING':
            meta['status'] = 'FAILED'
        dump(base/'summary.json', meta)
    print(meta['status'],base/'summary.json')


if __name__ == '__main__':
    main()
