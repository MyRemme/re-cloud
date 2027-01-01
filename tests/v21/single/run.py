"""T29 single-frame 384 noise test. Run each pinned ZIP in a new directory.

python -B run.py BLENDER.EXE BASE.zip BASE_OUT --sha256 BASE_SHA --repeats 20
python -B run.py BLENDER.EXE NEXT.zip NEXT_OUT --sha256 NEXT_SHA --repeats 20 --against BASE_OUT

Use --repeats 1 for a smoke test. Reverse the order in a second block on the
same machine and drive before interpreting small changes. Compare total wall
time from plain only. Trace is an independent diagnostic process. No telemetry
is polled. Record driver configuration and background load separately.

sync is the real BAKE command. worker sends just the final 384 request to the
persistent preview worker, with native assignment. It excludes interactive
debounce, lower-resolution stages and GUI presentation. Neither is SEQ_STILL.
"""
import argparse
from collections import Counter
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


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False)+'\n',encoding='utf8')


def instrument(name, text):
    # Only the private trace copy is patched. Re-audit rather than silently
    # omitting a phase if a candidate moves a boundary.
    changes = {
        'preview_worker.py': [
            ('    from aurelia_worker.device import Driver',
             '    from aurelia_worker.device import Driver\n'
             '    from aurelia_worker import worker_trace as probe\n'
             '    probe.install(engine, Driver, openvdb, worker=True)'),
            ('        try:\n            job = json.loads(',
             '        probe.begin()\n        try:\n            job = json.loads('),
            ('            result = worker_request(job, solve)',
             "            probe.mark('parsed')\n            result = worker_request(job, solve)\n"
             "            probe.mark('solved')"),
            ("                tmp.replace(root/'done.json')",
             "                tmp.replace(root/'done.json')\n                probe.finish()"),
        ],
        'engine.py': [
            ('            arr=dev.read(addr,shape)',
             "            arr=dev.read(addr,shape)\n            if '_single_probe' in globals(): pack_start=_single_probe.clock()"),
            ('            grids.append(grid)',
             "            grids.append(grid)\n            if '_single_probe' in globals(): _single_probe.span('pack_'+name, pack_start)"),
            ('                os.replace(tmp,path)',
             "                if '_single_probe' in globals(): move_start=_single_probe.clock()\n"
             "                os.replace(tmp,path)\n"
             "                if '_single_probe' in globals(): _single_probe.span('vdb_rename', move_start)"),
        ],
    }
    for old, new in changes[name]:
        if text.count(old) != 1:
            raise RuntimeError(f'Review probe for {name}: {old!r}')
        text = text.replace(old, new)
    compile(text,name,'exec')
    return text


def setup(args, work, trace, worker):
    assert sha(args.archive) == args.sha256
    with zipfile.ZipFile(args.archive) as archive:
        names = archive.namelist()
        assert archive.testzip() is None and len(names) == len(set(names))
        for name in names:
            assert name.startswith('aurelia_clouds/') and '..' not in name.split('/')
            assert '\\' not in name and ':' not in name
        archive.extractall(work)
    addon = work/'aurelia_clouds'
    assert (addon/'__init__.py').is_file()
    modified = {}
    if trace:
        assert not (addon/'worker_trace.py').exists()
        shutil.copyfile(HERE/'worker_trace.py', addon/'worker_trace.py')
        files = ['engine.py'] + (['preview_worker.py'] if worker else [])
        for name in files:
            path = addon/name
            path.write_text(instrument(name,path.read_text(encoding='utf8')), encoding='utf8', newline='\n')
            modified[name] = sha(path)
    return modified


def isolated(work):
    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
               RC_T29_SINGLE=str(work.parent/'trace.json'))
    for suffix in ('RESOURCES','CONFIG','SCRIPTS','DATAFILES','EXTENSIONS'):
        path = work/'profile'/suffix.lower()
        path.mkdir(parents=True)
        env['BLENDER_USER_'+suffix] = str(path)
    temp = work/'tmp'
    temp.mkdir()
    env['TEMP'] = env['TMP'] = str(temp)
    return env


def measure_spans(row, req, worker):
    t = row['ns']
    ns, counts, copies = Counter(), Counter(), Counter()
    assert req['sdf_hit'] == req['same_array'] == row['sdf_hit']
    assert req['sdf_key'] == row['sdf_key'] and req['sdf_bytes'] == 4*math.prod(row['dims'])
    if worker:
        assert t['start'] <= req['start'] <= req['parsed'] <= req['solved'] <= t['received']
        assert req['solved'] <= req['end']
        ns['request_read'] = req['parsed']-req['start']
        ns['response_publish'] = req['end']-req['solved']
        ns['queue_wait'] = max(0,req['start']-t['submitted'])
        ns['poll_and_read'] = max(0,t['received']-req['end'])
        last, stop = req['parsed'], req['solved']
    else:
        last, stop = req['start'], req['end']
    for name, start, end, size in req['spans']:
        assert last <= start <= end <= stop, (name, start, end, last, stop)
        ns['other'] += start-last
        ns[name] += end-start
        counts[name] += 1
        if size:
            copies[name] += size
        last = end
    ns['other'] += stop-last
    for name in ('sdf','cuda_puffs','cuda_illuminate','pack_density','pack_sunlight',
                 'vdb_write','vdb_metadata','vdb_rename'):
        assert counts[name] == 1, (row['label'],name,counts)
    assert counts['htod'] and counts['dtoh'] and (worker or counts['attach'] == 1)
    row['transfer_bytes'] = dict(copies)
    row['counts'] = dict(counts)
    return ns


def summarize(directory, repeats, worker, trace, evidence, *, save=True):
    rows = [json.loads(line) for line in (directory/'rows.jsonl').read_text(encoding='utf8').splitlines()]
    grids = json.loads((directory/'grids.json').read_bytes())
    recipes = {r['label']:r['key'] for r in rows}
    assert len(rows) == len(grids) == len(recipes) == repeats+8
    assert all(grids[r['label']]==r['grids'] and not r['disk_hit'] and not r['relight'] for r in rows)
    for key,values in [('grid_values_sha256',grids),('recipes_sha256',recipes)]:
        assert hashlib.sha256(json.dumps(values,sort_keys=True,allow_nan=False).encode()).hexdigest()==evidence[key]
    if trace:
        log = json.loads((directory/'trace.json').read_text(encoding='utf8'))
        assert len(log['requests']) == len(rows) and all(row['pid'] == log['pid'] for row in rows)
    for i,row in enumerate(rows):
        t = row['ns']
        ns = dict(total=t['end']-t['start'], view_update=t['updated']-t['attached'],
                  native_read=t['end']-t['updated'])
        if worker:
            ns.update(submit=t['submitted']-t['start'], attach=t['attached']-t['attach_start'])
        if trace:
            ns.update(measure_spans(row, log['requests'][i], worker))
        row['ms'] = {k:v/1e6 for k,v in ns.items()}
    if save:
        dump(directory/'samples.json', rows)
    else:
        assert json.loads((directory/'samples.json').read_bytes()) == rows
    timed = [row for row in rows if row['phase'] == 'noise']
    assert [row['index'] for row in timed] == list(range(1,repeats+1))
    assert all(row['sdf_hit'] and max(row['dims']) == 384 for row in timed)
    keys = set(timed[0]['ms'])
    assert all(set(row['ms']) == keys for row in timed)
    summary = {}
    for key in sorted(keys):
        data = sorted(row['ms'][key] for row in timed)
        summary[key] = dict(n=len(data), median=statistics.median(data),
                            p95=data[math.ceil(.95*len(data))-1], max=data[-1])
    return summary


def preflight(directory, meta, tags):
    prior = json.loads((directory/'summary.json').read_bytes())
    assert prior['status']=='PASS' and set(prior['runs']) == tags
    for key in ('repeats','device','scripts','blender_sha256','drive'):
        assert prior[key] == meta[key], key
    for tag,run in prior['runs'].items():
        folder = directory/tag
        mode,lane = tag.split('-')
        result = json.loads((folder/'result.json').read_bytes())
        assert result == prior['evidence'] and result['status']=='PASS'
        assert run['ms']==summarize(folder,meta['repeats'],lane=='worker',mode=='trace',result,save=False)
    return prior


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('blender',type=Path)
    parser.add_argument('archive',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--sha256',required=True,type=str.lower)
    parser.add_argument('--device',type=int,default=0)
    parser.add_argument('--repeats',type=int,default=20)
    parser.add_argument('--modes',nargs='+',choices=('plain','trace'),default=('plain','trace'))
    parser.add_argument('--lanes',nargs='+',choices=('sync','worker'),default=('sync','worker'))
    parser.add_argument('--against',type=Path,action='append',default=[])
    parser.add_argument('--keep',action='store_true',help='Keep VDBs and private package copies on success')
    parser.add_argument('--reason',default='',help='Record why a repeat was run')
    args = parser.parse_args()
    if not __debug__ or sys.platform != 'win32' or sys.version_info < (3,11):
        raise RuntimeError('Run without -O on Windows with Python 3.11 or newer')
    assert args.blender.is_file() and sha(args.archive) == args.sha256
    assert 1 <= args.repeats <= 500 and args.device >= 0
    assert all(len(set(group)) == len(group) for group in (args.modes,args.lanes))
    out = args.output.resolve()
    report = out/'summary.json'
    meta = dict(status='RUNNING', archive=args.archive.name, sha256=args.sha256, reason=args.reason,
                blender_sha256=sha(args.blender), drive=out.drive,
                scripts={p:sha(HERE/p) for p in ('run.py','measure.py','worker_trace.py')},
                repeats=args.repeats, device=args.device, warmups=2, clock='perf_counter_ns',
                p95='nearest rank', runs={}, comparisons=[])
    tags = {mode+'-'+lane for mode in args.modes for lane in args.lanes}
    previous = [preflight(path,meta,tags) for path in args.against]
    out.mkdir(parents=True,exist_ok=False)
    dump(report,meta)
    try:
        for mode in args.modes:
            for lane in args.lanes:
                tag = mode+'-'+lane
                folder = out/tag
                work = folder/'work'
                work.mkdir(parents=True)
                trace, worker = mode=='trace', lane=='worker'
                run = meta['runs'][tag] = dict(probes=setup(args,work,trace,worker))
                dump(report,meta)
                command = [str(args.blender.resolve()),'-b','--factory-startup','--disable-autoexec',
                           '--python-exit-code','1','--python',str(HERE/'measure.py'),'--',
                           str(work),mode,lane,str(args.repeats),str(args.device)]
                with (folder/'run.log').open('xb') as log:
                    subprocess.run(command,env=isolated(work),cwd=work,stdout=log,stderr=subprocess.STDOUT,
                                   check=True,timeout=1200+args.repeats*180)
                result = json.loads((folder/'result.json').read_text(encoding='utf8'))
                assert result['status'] == 'PASS'
                run['ms'] = summarize(folder,args.repeats,worker,trace,result)
                if 'evidence' in meta:
                    assert result == meta['evidence'], f'Different settings, source or grids in {tag}'
                else:
                    meta['evidence'] = result
                dump(report,meta)
        for prior in previous:
            for key in ('blender','adapter','source','grid_values_sha256','fixture','recipes_sha256','ptx_sha256'):
                assert prior['evidence'][key] == meta['evidence'][key], key
            comparison = dict(sha256=prior['sha256'], delta_ms={},
                              same_recipes=prior['evidence']['recipes_sha256']==meta['evidence']['recipes_sha256'])
            for tag,run in meta['runs'].items():
                old = prior['runs'][tag]['ms']
                comparison['delta_ms'][tag] = {k:{q:v[q]-old[k][q] for q in ('median','p95','max')}
                                               for k,v in run['ms'].items() if k in old}
            meta['comparisons'].append(comparison)
        assert sha(args.archive) == args.sha256
        assert all(sha(HERE/name)==digest for name,digest in meta['scripts'].items())
        if not args.keep:
            for tag in meta['runs']:
                shutil.rmtree(out/tag/'work')
        meta['status'] = 'PASS'
        dump(report,meta)
        print(report)
    except BaseException:
        meta['status'] = 'FAIL'
        dump(report,meta)
        raise


if __name__ == '__main__':
    main()
