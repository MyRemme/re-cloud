"""T29 supplemental CUDA host-call diagnostics. Not a performance gate.

python -B launch.py BLENDER BASE.zip BASE_OUT --sha256 BASE_SHA --repeats 3
python -B launch.py BLENDER NEXT.zip NEXT_OUT --sha256 NEXT_SHA --repeats 3 --against BASE_OUT

Use the same executable, GPU, drive, probe and repeat count. Every output must
be new. The original runner owns run/ (including both trace-*/trace.json files).
Only the private probe/worker_trace.py copy receives extra instrumentation.
Times are host durations, not GPU event times. Synchronization includes waiting
for GPU work. Extra Python calls and timestamps perturb these measurements.
"""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import runpy
import statistics
import subprocess
import sys


HERE = Path(__file__).resolve().parent
ANCHOR = runpy.run_path(str(HERE/'run.py'))
SCRIPTS = ('run.py','measure.py','worker_trace.py')
LANES = ('sync','worker')
KERNELS = ('puffs','illuminate')
LOOKUP,LAUNCH,SYNC = 'cuModuleGetFunction','cuLaunchKernel','cuCtxSynchronize'
APIS = {LOOKUP:'lookup',LAUNCH:'launch',SYNC:'sync'}
METRICS = ('run_ns','lookup_ns','launch_ns','sync_ns','other_ns','lookup_count','launch_count','sync_count')

# The original install() wraps the inner run below with its existing cuda_*
# span. Keep the new calls nested in that span, never as overlapping spans in
# the original flat log. Record only strings and integers until the final save.
EXTRA = '''

_install_stages = install


def install(engine, driver, vdb, *, worker=False):
    command, run = driver.cmd, driver.run
    window = None

    def kernel(dev, name, n, *args):
        nonlocal window
        if current is None:
            return run(dev, name, n, *args)
        assert window is None
        window = dict(kernel=name, voxels=n, calls=[])
        current.setdefault('launch_windows', []).append(window)
        try:
            return run(dev, name, n, *args)
        finally:
            window = None

    def timed(dev, name, *args):
        if window is None or name not in ('cuModuleGetFunction','cuLaunchKernel','cuCtxSynchronize'):
            return command(dev, name, *args)
        start = clock()
        result = command(dev, name, *args)
        end = clock()
        window['calls'].append([name, start, end])
        return result

    driver.cmd, driver.run = timed, kernel
    _install_stages(engine, driver, vdb, worker=worker)
'''


def sources():
    files = {name:(HERE/name).read_bytes() for name in SCRIPTS}
    files['worker_trace.py'] += EXTRA.encode('utf8')
    compile(files['worker_trace.py'],'worker_trace.py','exec')
    return files


def check(ok, message):
    if not ok:
        raise ValueError(message)


def window_stats(ident, span, window, voxels, needs_lookup, calls):
    name,start,end,_ = span
    kernel = window['kernel']
    check(name=='cuda_'+kernel and window['voxels']==voxels and end>start, 'wrong kernel or run span')
    chunks = math.ceil(voxels/(1024*1024))
    expected = ([LOOKUP] if needs_lookup else [])+[LAUNCH,SYNC]*chunks
    check([item[0] for item in window['calls']]==expected,
          f"unexpected CUDA calls in {ident['lane']}/{ident['label']}/{kernel}")
    last = start
    times,counts = Counter(),Counter()
    for i,(api,a,b) in enumerate(window['calls']):
        check(last<=a<=b<=end, 'non-monotonic call or outside Driver.run')
        last = b
        times[api] += b-a
        counts[api] += 1
        calls.append(dict(**ident,kernel=kernel,call_index=i,api=api,start_ns=a,end_ns=b,duration_ns=b-a))
    result = dict(**ident,kernel=kernel,voxels=voxels,start_ns=start,end_ns=end,
                  run_ns=end-start,other_ns=end-start-sum(times.values()))
    for api,label in APIS.items():
        result[label+'_count'] = counts[api]
        result[label+'_ns'] = times[api]
    return result


def collect(root, scripts, repeats, device, blender_sha):
    # Re-read all rows, traces, recipes and grids via the original no-write
    # preflight/summarize path. Never import code from an earlier experiment.
    meta = dict(scripts=scripts,repeats=repeats,device=device,blender_sha256=blender_sha,drive=root.drive)
    run = ANCHOR['preflight'](root/'run',meta,{'trace-'+lane for lane in LANES})
    ev = run['evidence']
    version = tuple(ev['version'])
    check(version in ((2,0,2),(2,0,3)) and ev['fixture']['level']==384 and
          ev['fixture']['noise']=='warp_seed', 'expected 2.0.2 or 2.0.3 and the 384 noise fixture')
    calls,windows,seeds = [],[],[]
    hashes = {}
    for lane in LANES:
        folder = root/'run'/('trace-'+lane)
        raw = (folder/'trace.json').read_bytes()
        hashes[lane] = hashlib.sha256(raw).hexdigest()
        requests = json.loads(raw)['requests']
        samples = json.loads((folder/'samples.json').read_bytes())
        for j,(row,request) in enumerate(zip(samples,requests,strict=True)):
            spans = [s for s in request['spans'] if s[0] in ('cuda_puffs','cuda_illuminate')]
            sections = request['launch_windows']
            check([s['kernel'] for s in sections]==list(KERNELS), 'missing or extra Driver.run')
            if row['phase']=='noise':
                check(row['seed']==101+row['index'] and row['sdf_hit'], 'unexpected noise sample')
            ident = dict(version='.'.join(map(str,version)),sha256=run['sha256'],lane=lane,
                         phase=row['phase'],label=row['label'],seed=row['seed'],recipe=row['key'])
            # A synchronous BAKE creates a new driver. Only the 2.0.3 worker
            # retains the resolved function handles after its first request.
            lookup = lane=='sync' or version==(2,0,2) or j==0
            results = [window_stats(ident,span,window,math.prod(row['dims']),lookup,calls)
                       for span,window in zip(spans,sections,strict=True)]
            windows.extend(results)
            seeds.append(dict(**ident,kernel='both',**{k:sum(r[k] for r in results) for k in METRICS}))
    return run,hashes,calls,windows,seeds


def summarize(rows, repeats):
    summary = {}
    for lane in LANES:
        summary[lane] = {}
        for kernel in (*KERNELS,'both'):
            group = [r for r in rows if r['phase']=='noise' and r['lane']==lane and r['kernel']==kernel]
            check(len(group)==repeats, 'incomplete noise group')
            values = {}
            for k in METRICS:
                data = [r[k] for r in group]
                values[k] = dict(total=sum(data),median=statistics.median(data),min=min(data),max=max(data))
            summary[lane][kernel] = values
    return summary


def paired(old, new):
    rows = []
    for a,b in zip(old,new,strict=True):
        tags = {k:b[k] for k in ('lane','phase','label','seed','recipe','kernel')}
        check(all(a[k]==v for k,v in tags.items()), 'different seed, kernel, recipe or lane')
        row = dict(**tags,baseline_sha=a['sha256'],candidate_sha=b['sha256'])
        for k in METRICS:
            row[k+'_baseline'],row[k+'_candidate'],row[k+'_delta'] = a[k],b[k],b[k]-a[k]
        rows.append(row)
    return rows


def write_csv(path, rows):
    with path.open('x',encoding='utf-8-sig',newline='') as stream:
        out = csv.DictWriter(stream,fieldnames=list(rows[0]))
        out.writeheader()
        out.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('blender',type=Path)
    parser.add_argument('archive',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--sha256',required=True,type=str.lower)
    parser.add_argument('--repeats',type=int,default=3)
    parser.add_argument('--device',type=int,default=0)
    parser.add_argument('--against',type=Path)
    args = parser.parse_args()
    check(__debug__ and sys.platform=='win32' and sys.version_info>=(3,11), 'use Windows Python 3.11+ without -O')
    check(1<=args.repeats<=500 and args.device>=0, 'invalid repeat count or CUDA device')
    sha = ANCHOR['sha']
    check(sha(args.archive)==args.sha256, 'archive digest mismatch')
    files = sources()
    scripts = {k:hashlib.sha256(v).hexdigest() for k,v in files.items()}
    signature = sha(Path(__file__))
    conditions = (scripts,args.repeats,args.device,sha(args.blender))
    root = args.output.resolve()
    if args.against:
        previous = args.against.resolve(strict=True)
        check(not root.is_relative_to(previous), 'new output must be outside the baseline')
        old = json.loads((previous/'report.json').read_bytes())
        check(old['status']=='PASS' and old['probe_sha256']==signature, 'diagnostic probe mismatch')
        prior,digests,_,old_windows,old_seeds = collect(previous,*conditions)
        check(old['raw_sha256']==digests and old['sha256']==prior['sha256'] and
              old['noise']==summarize(old_windows+old_seeds,args.repeats), 'baseline records changed')
    root.mkdir(parents=True,exist_ok=False)
    probe = root/'probe'
    probe.mkdir()
    for name,data in files.items():
        (probe/name).write_bytes(data)
    command = [sys.executable,'-I','-B',str(probe/'run.py'),str(args.blender.resolve()),
               str(args.archive.resolve()),str(root/'run'),'--sha256',args.sha256,
               '--device',str(args.device),'--repeats',str(args.repeats),'--modes','trace',
               '--lanes',*LANES,'--reason','T29 supplemental CUDA host call diagnostic']
    if args.against:
        command.extend(['--against',str(previous/'run')])
    subprocess.run(command,cwd=root,check=True)
    run,hashes,calls,windows,seeds = collect(root,*conditions)
    check(run['sha256']==args.sha256 and signature==sha(Path(__file__)) and files==sources(),
          'input or probe changed during the run')
    report = dict(status='PASS',purpose='supplemental host diagnostics only',sha256=run['sha256'],
                  version=run['evidence']['version'],probe_sha256=signature,scripts=scripts,
                  raw_sha256=hashes,device=args.device,blender_sha256=conditions[-1],
                  repeats=args.repeats,noise=summarize(windows+seeds,args.repeats),
                  notes=['All host times use perf_counter_ns. Synchronization includes waiting for device work.',
                         'Other is the Driver.run remainder including the Python probe and argument handling.',
                         'Both sums the two kernel windows, not the request duration. Only noise enters the summary.',
                         'CSV includes warm-up and invalidation rows. Match by label and lane, not seed alone.'])
    if args.against:
        report['against_sha256'] = prior['sha256']
        write_csv(root/'paired.csv',paired(old_windows+old_seeds,windows+seeds))
    write_csv(root/'calls.csv',calls)
    write_csv(root/'windows.csv',windows)
    write_csv(root/'seeds.csv',seeds)
    ANCHOR['dump'](root/'report.json',report)
    print('LAUNCH DIAGNOSTIC PASS',len(calls),'calls',len(windows),'windows',len(seeds),'requests')


if __name__=='__main__':
    main()
