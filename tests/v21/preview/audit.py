"""Read-only T28 recomputation, using the reports and raw CSVs, without Blender.

python -B audit.py RUN [RUN ...] --output NEW_DIR [--window GUI_RUN [GUI_RUN ...]]
Separate GUI runs can be one-pair smoke runs with --window. Only their window
observations are used. Each main run keeps its own independent statistics.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys


ARMS = ('baseline', 'candidate')
MODES = ('cold', 'hit')
COUNT = dict(single=1, instances16=16, sea30=30)
TIMES = ('first_ms', 'first_final_ms', 'stable_ms', 'max_poll_ms')
SOURCES = dict(card=('card_ns', 'card_bytes'), worker_nvml=('nvml_ns','worker_nvml'),
               worker_dedicated=('pdh_ns','worker_dedicated'), blender_nvml=('nvml_ns','blender_nvml'),
               blender_dedicated=('pdh_ns','blender_dedicated'))
MIB = 1024**2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def hex_id(value, length=64):
    return isinstance(value, str) and len(value)==length and re.fullmatch('[0-9a-f]+',value)


def stats(values):
    data = sorted(x for x in values if x is not None)
    if not data or len(data) != len(values):
        return dict(n=len(data), median=None, p95=None, maximum=None)
    return dict(n=len(data), median=statistics.median(data),
                p95=data[math.ceil(.95*len(data))-1], maximum=data[-1])


def points(path):
    data = {k:[] for k in SOURCES}
    with path.open(encoding='utf-8-sig',newline='') as stream:
        for line in csv.DictReader(stream):
            for name,(t,v) in SOURCES.items():
                stamp, amount = int(line[t]), int(line[v]) if line[v] else None
                require(not data[name] or stamp > data[name][-1][0], 'unordered CSV '+name)
                require(amount is None or amount >= 0, 'negative GPU sample')
                data[name].append((stamp,amount))
    return data


def check_memory(row, raw, interval):
    a,b = row['start_ns'], row['end_ns']
    require(raw['card'][0][0] <= a-500_000_000 and raw['card'][-1][0] >= b, 'CSV does not bracket trial')
    flat = {}
    for name,series in raw.items():
        idle = [v for t,v in series if a-500_000_000 <= t < a and v is not None]
        active = [(t,v) for t,v in series if a <= t <= b and v is not None]
        stamps = [t for t,_ in active]
        peak = max((v for _,v in active), default=None)
        base = statistics.median(idle) if idle else None
        delta = peak-base if base is not None and peak is not None else None
        inner = max((y-x for x,y in zip(stamps,stamps[1:])),default=0)
        gap = max(inner,stamps[0]-a,b-stamps[-1]) if stamps else b-a
        computed = dict(samples=len(active), idle_samples=len(idle), max_gap_ms=round(gap/1e6,3),
                        peak_bytes=peak,idle_median_bytes=base,peak_minus_idle_bytes=delta)
        require(computed == row['memory'][name], 'CSV differs from reported memory for '+name)
        # Internal gaps exclude worker startup. Edge gaps remain separately visible.
        flat.update({name+'_samples':len(stamps), name+'_peak_bytes':peak,
                     name+'_gap_ms':computed['max_gap_ms'] if stamps else None,
                     name+'_inner_ms':round(inner/1e6,3) if len(stamps)>1 else None})
        if name == 'card':
            limited = len(active)<3 or computed['max_gap_ms']>max(4*interval,40)
            require(limited == row['memory']['card_limited'], 'incorrect card coverage flag')
            flat.update(card_limited=limited,card_idle_bytes=base,card_delta_bytes=delta)
    return flat


def check_grids(initial, final, case):
    require(len(initial)==len(final)==COUNT[case], 'grid/object count')
    for before,after in zip(initial,final):
        for item in (before,after):
            require(hex_id(item['key'],20) and hex_id(item['density']) and hex_id(item['sunlight']),
                    'malformed key or decoded digest')
        require(all(before[k]==after[k] for k in ('profile','seed','density')), 'relight changed density or input')
        require(before['key']!=after['key'] and before['sunlight']!=after['sunlight'], 'unchanged relight')
    for grids in (initial,final):
        require(len({g['key'] for g in grids})==(30 if case=='sea30' else 1), 'unexpected sharing')
        if case != 'sea30':
            require(all((g['seed'],g['profile'])==(13,'Peak_0') for g in grids), 'single/instance fixture')


def check_cache(folder, initial, final):
    # T28a has no persistent hash caches. T28b records both source and hit keys.
    paths = [folder/(k+'-fields.json') for k in ('initial','hits')]
    if not any(p.exists() for p in paths):
        return False
    for path,grids in zip(paths,(initial,final)):
        cache = read(path)
        require(set(cache)=={g['key'] for g in grids}, 'fixture key set')
        for g in grids:
            (mtime,sha),fields = cache[g['key']]
            require(mtime>0 and hex_id(sha) and fields=={k:g[k] for k in ('density','sunlight')},
                    'fixture cache differs from decoded hashes')
    return True


def check_requests(row, phase, level, device):
    gui = phase=='window'
    lo,hi = row['start_ns'],row['end_ns']
    stable = row['stable_ms']
    require(0 < lo < hi and round((hi-lo)/1e6,4)==stable, 'elapsed time')
    require(0 < row['first_ms'] <= row['first_final_ms'] <= stable, 'milestone ordering')
    if gui:
        require(row['visible_centers']==len(row['grids']) and min(row['viewport'])>0, 'viewport coverage')
        require(row['max_poll_ms'] is None and row['polls'] is None, 'GUI tagged as timed')
    else:
        require(0 < row['max_poll_ms'] <= row['poll_ms'] <= stable+.001 and row['polls']>0, 'poll timing')
    reqs = row['requests']
    require(len(reqs)==row['count']>0 and row['first_submit_ms']==reqs[0]['submit_ms'], 'request count/start')
    require(row['hits']==sum(q['hit'] for q in reqs) and row['relights']==sum(q['relight'] for q in reqs),
            'hit/relight counts')
    require((row['hits']==len(reqs))==(row['mode']=='hit'), 'cold/hit classification')
    require(round(sum(q['elapsed'] for q in reqs)*1000,4)==row['worker_calc_ms'], 'worker elapsed')
    returned, cursor = {}, 0
    for q in reqs:
        require(cursor <= q['submit_ms'] <= q['received_ms'] <= stable and q['elapsed']>=0,'IPC ordering')
        cursor = q['received_ms']
        require(q['device_index']==(None if q['hit'] else device), 'worker device')
        require(len(q['dims'])==3 and min(q['dims'])>0 and hex_id(q['key'],20), 'request shape')
        require(('pool_probe' in q)==(phase=='pool'), 'unexpected diagnostic worker')
        returned.setdefault((q['key'],max(q['dims'])),cursor)
    latest, previous, first_final = {}, 0, None
    for event in row['events']:
        i,t,k,n = (event[x] for x in ('slot','observed_ms','key','level'))
        require(0 <= i < len(row['grids']) and previous <= t <= stable, 'attachment order')
        require(n in ((64,80,224,384) if level==384 else (224,)) and returned.get((k,n),math.inf)<=t,
                'attachment has no matching worker response')
        if n==level and not event['provisional']:
            require(row['grids'][i]['key']==k, 'final recipe mismatch')
            if first_final is None:
                first_final = t
        latest[i] = (n,k,event['provisional'])
        previous = t
    require(latest=={i:(level,g['key'],False) for i,g in enumerate(row['grids'])}, 'missing final slot')
    # In background observed_ms precedes depsgraph evaluation. GUI stamps the draw itself.
    require(row['events'][0]['observed_ms']<=row['first_ms'] and first_final<=row['first_final_ms'],
            'milestone predates an attachment')
    if gui:
        require((row['events'][0]['observed_ms'],first_final)==(row['first_ms'],row['first_final_ms']),
                'draw milestone mismatch')
    if phase=='pool':
        probes = [q['pool_probe'] for q in reqs]
        require(all(p['pid']==row['worker_pid'] and p['active_end_bytes']==0 for p in probes),'pool PID/live bytes')
        totals = {k:max(p[k] for p in probes) for k in ('combined_peak_bytes','retained_peak_bytes','active_peak_bytes')}
        totals.update(retained_end_bytes=probes[-1]['retained_end_bytes'],
                      allocate_calls=sum(p['allocate_calls'] for p in probes),pool_hits=sum(p['pool_hits'] for p in probes))
        require(totals==row['pool'] and bool(totals['allocate_calls'])==(row['mode']=='cold'), 'pool accounting')


def schedule(meta):
    yield 'warmup',0,ARMS
    for phase,count in [('timed',meta['repeats']),('pool',meta['pool_pairs'])]:
        for i in range(1,count+1):
            yield phase,i,ARMS if i%2 else ARMS[::-1]
    if meta['window']:
        yield 'window',1,ARMS


def read_lane(root, meta, case, level, trials):
    lane = f'{case}-{level}'
    interval = meta['device']['interval_ms']
    device = meta['device']['cuda_ordinal']
    by_id = {}
    for t in trials:
        key = (t['arm'],t['phase'],t['index'],t['mode'])
        require(key not in by_id, f'duplicate trial {key}')
        by_id[key] = t
    expected = [(arm,phase,i,m) for phase,i,order in schedule(meta) for arm in order for m in MODES]
    require(list(by_id)==expected, f'expected {len(expected)} ordered AB/BA records, got {len(trials)}')
    reference, rows, last_end = None, [], 0
    cached = {}
    for phase,i,order in schedule(meta):
        for arm in order:
            folder = root/arm/lane/f'{phase}-{i:03d}'
            job = read(folder/'job.json')
            for key,value in dict(**meta['packages'][arm], arm=arm, phase=phase, index=i, case=case,
                                  level=level, device=device).items():
                require(job[key]==value, f'{folder.name} job metadata {key}')
            pair = read(folder/'result.json')
            require(pair['status']=='PASS' and [w['mode'] for w in pair['rows']]==list(MODES),'incomplete pair')
            require(all(pair[k]==meta[k] for k in ('blender','rotation','seed')), 'fixture mismatch')
            cold,hit = pair['rows']
            require(all(cold[k]==hit[k] for k in ('blender_pid','worker_pid','grids')), 'worker restart or hot grid change')
            require(cold['blender_pid']!=cold['worker_pid'] and min(cold['blender_pid'],cold['worker_pid'])>0, 'PID')
            check_grids(pair['initial'],cold['grids'],case)
            fingerprint = digest([pair['initial'],cold['grids']])
            reference = reference or fingerprint
            require(fingerprint==reference, 'cross-arm or repeat grid mismatch')
            if phase=='warmup':
                cached[arm]=check_cache(folder.parent,pair['initial'],cold['grids'])
            raw = points(folder/'memory.csv')
            for w in pair['rows']:
                key = arm,phase,i,w['mode']
                try:
                    trimmed = {k:v for k,v in w.items() if k not in ('grids','events','requests')}
                    require(by_id[key]==dict(trimmed,case=case,level=level,arm=arm,index=i,phase=phase),
                            'trials.jsonl and result.json disagree')
                    require(w['start_ns']>last_end,'overlapping or reordered trials')
                    last_end = w['end_ns']
                    check_requests(w,phase,level,device)
                    memory = check_memory(w,raw,interval)
                except (KeyError,ValueError,IndexError,TypeError) as exc:
                    raise ValueError(f'{key} {exc}') from exc
                rows.append(dict(run=root.name,case=case,level=level,arm=arm,index=i,phase=phase,mode=w['mode'],
                                 **{k:w.get(k) for k in (*TIMES,'count','hits','relights','start_ns','end_ns',
                                                        'blender_pid','worker_pid','visible_centers')},
                                 pool_bytes=w.get('pool',{}).get('combined_peak_bytes'), **memory))
    require(cached['baseline']==cached['candidate'], 'only one side supplied cached fixture hashes')
    return rows, reference, cached['baseline']


def verified_summary(rows, supplied):
    # Check the original aggregates before computing our own comparisons.
    for arm in ARMS:
        for mode in MODES:
            key = arm+'/'+mode
            group = [r for r in rows if r['arm']==arm and r['mode']==mode]
            timed = [r for r in group if r['phase']=='timed']
            result = supplied[key]
            for field in (*TIMES,'count','hits','relights','card_delta_bytes'):
                require(stats([r[field] for r in timed])==result[field], f'{key} summary {field}')
            for src in SOURCES:
                for suffix,field in [('_samples','_samples'),('_peak_bytes','_peak_bytes'),('_gap_ms','_max_gap_ms')]:
                    require(stats([r[src+suffix] for r in timed])==result[src+field], f'{key} summary {src+field}')
            require(sum(r['card_limited'] for r in timed)==result['limited_card_trials'], 'limited card trials')
            require(stats([r['pool_bytes'] for r in group if r['phase']=='pool'])==
                    result['probe_only']['combined_peak_bytes'], 'pool summary')
            require([{k:r[k] for k in (*TIMES[:3],'visible_centers')} for r in group if r['phase']=='window']
                    ==result['window_only'], 'window summary')
    for mode in MODES:
        old = supplied['comparison/'+mode]
        for metric in TIMES[:3]:
            a,b = [supplied[arm+'/'+mode][metric] for arm in ARMS]
            for field in ('median','p95','maximum'):
                require(old[metric+'_ratio'][field]==b[field]/a[field], 'reported time ratio')
        require(old['retest_over_5pct']==any(old[k+'_ratio']['median']>1.05 for k in TIMES[:3]), 'retest flag')


def identity(meta):
    keys = ('packages','scripts','blender','seed','rotation')
    device = ('cuda_ordinal','interval_ms','clock','pci','name','driver')
    return digest([[meta[k] for k in keys],[meta['device'][k] for k in device]])


def load(root):
    meta = read(root/'summary.json')
    require(meta['status'] in ('COLLECTED','SMOKE'), 'report status '+str(meta['status']))
    require(meta['warmup_pairs']==1 and meta['pool_pairs']>=1 and meta['repeats']>=1,'sample counts')
    require(meta['seed']==13 and meta['rotation']==[[.92,-.21,.14],[.92,-.21,1.24]], 'pose or seed')
    require(meta['device']['clock']=='perf_counter_ns' and meta['device']['interval_ms']>0, 'clock')
    require(all(hex_id(meta['packages'][arm]['sha256']) for arm in ARMS),'package SHA')
    lanes = [(case,level) for case in meta['cases'] for level in meta['levels']]
    require(lanes and len(lanes)==len(set(lanes)) and all(c in COUNT and l in (224,384) for c,l in lanes),
            'unknown or duplicate scene/quality')
    require(set(meta['results'])=={f'{c}-{l}' for c,l in lanes}, 'missing or extra summary lane')
    with (root/'trials.jsonl').open(encoding='utf-8-sig') as stream:
        trials = [json.loads(line) for line in stream if line.strip()]
    require(all((r['case'],r['level']) in lanes for r in trials),'unexpected trial lane')
    result = {}
    for case,level in lanes:
        lane = f'{case}-{level}'
        try:
            selected = [r for r in trials if (r['case'],r['level'])==(case,level)]
            rows, grids, cache = read_lane(root,meta,case,level,selected)
            verified_summary(rows,meta['results'][lane])
            result[lane] = dict(key=(identity(meta),lane,grids), rows=rows, cache=cache)
        except (OSError,ValueError,KeyError,IndexError,TypeError,ArithmeticError) as exc:
            result[lane] = dict(error=str(exc))
    return meta,result


def compare(rows, interval, table):
    performance, timing, poll = {}, [], []
    for mode in MODES:
        result = performance[mode] = {}
        values = {}
        for arm in ARMS:
            group = [r for r in rows if r['arm']==arm and r['mode']==mode and r['phase']=='timed']
            values[arm] = {k:stats([r[k] for r in group]) for k in TIMES}
            memory = {}
            for src in SOURCES:
                peaks = [r[src+'_peak_bytes'] for r in group]
                short = sum(r[src+'_samples']<3 for r in group)
                gaps = sum((r[src+'_inner_ms'] or 0)>max(40,4*interval) for r in group)
                n = sum(x is not None for x in peaks)
                status = ('UNAVAILABLE' if not n else 'PARTIAL' if n<len(group) else
                          'LIMITED' if short or gaps or (src=='card' and any(r['card_limited'] for r in group))
                          else 'AVAILABLE')
                memory[src] = dict(status=status,n=n,under_three=short,internal_gaps=gaps)
                values[arm][src+'_MiB'] = stats([None if x is None else x/MIB for x in peaks])
            values[arm]['card_delta_MiB']=stats([r['card_delta_bytes']/MIB if r['card_delta_bytes'] is not None else None
                                                 for r in group])
            pool = [r['pool_bytes']/MIB for r in rows if r['arm']==arm and r['mode']==mode and r['phase']=='pool']
            values[arm]['pool_probe_MiB']=stats(pool)
            result[arm] = dict(times={k:values[arm][k] for k in TIMES}, memory=memory,
                               limited_card_trials=sum(r['card_limited'] for r in group))
        result['delta_pct'] = {}
        for metric,a in values['baseline'].items():
            b = values['candidate'][metric]
            delta = {}
            info = dict(run=rows[0]['run'],case=rows[0]['case'],level=rows[0]['level'],mode=mode,metric=metric,
                        baseline_n=a['n'],candidate_n=b['n'])
            for field in ('median','p95','maximum'):
                x,y = a[field],b[field]
                delta[field] = round(100*(y/x-1),5) if x is not None and x>0 and y is not None else None
                info.update({field+'_baseline':x,field+'_candidate':y,field+'_change_pct':delta[field]})
            if metric in TIMES:
                flag = b['median']/a['median']>1.05
                if flag:
                    (timing if metric in TIMES[:3] else poll).append(mode+'/'+metric)
                info.update(median_over_5pct=flag)
                result['delta_pct'][metric] = delta
            for src in SOURCES:
                if metric == src+'_MiB':
                    for arm in ARMS:
                        info[arm+'_availability']=result[arm]['memory'][src]['status']
                        result[arm]['memory'][src]['peak_MiB']=values[arm][metric]
            table.append(info)
    return dict(performance=performance, retest_over_5pct=timing, max_poll_over_5pct=poll)


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open('x',encoding='utf-8-sig',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=fields or ['run'])
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs',type=Path,nargs='+')
    parser.add_argument('--window',type=Path,nargs='+',action='extend',default=[])
    parser.add_argument('--output','--out',type=Path,required=True)
    args = parser.parse_args()
    roots = [p.resolve() for p in args.runs]
    extras = [p.resolve() for p in args.window]
    if len(roots)!=len(set(roots)) or len({p.name for p in set(roots+extras)})!=len(set(roots+extras)):
        parser.error('Use unique input directory names')
    out = args.output.resolve()
    if any(out==r or r in out.parents for r in roots+extras):
        parser.error('Output must be separate from source reports')
    out.mkdir(parents=True,exist_ok=False)
    errors, loaded, windows, records, table = [], {}, {}, [], []
    report = dict(status='VERIFIED',runs={},errors=errors,notes=[
        'Audits recorded decoded hashes and telemetry only. No VDB payload is opened.',
        'Timed pairs only, nearest rank P95. Warmups, probes and Solid window draws are separate.',
        'Positive timing change means slower. Retest covers three milestones. Longest poll alerts are separate.',
        'GPU sample maxima are lower bounds. PID gaps can include worker startup. No source substitution.',
        'Process memory availability and quality are per source. Pool is diagnostic logical allocation capacity.'])
    for root in dict.fromkeys(roots+extras):
        try:
            meta,lanes = loaded[root] = load(root)
        except (OSError,ValueError,KeyError,TypeError,IndexError,ArithmeticError) as exc:
            errors.append(dict(run=root.name,reason=str(exc)))
            continue
        for lane,data in lanes.items():
            if 'error' in data:
                errors.append(dict(run=root.name,lane=lane,reason=data['error']))
                continue
            if root in extras and meta['window']:
                windows.setdefault(data['key'],[]).append(root)
    used = set()
    for root in roots:
        if root not in loaded:
            report['runs'][root.name] = dict(status='INCOMPLETE')
            continue
        meta,lanes = loaded[root]
        full = meta['status']=='COLLECTED' and meta['repeats']>=20
        entry = report['runs'][root.name] = dict(status='VERIFIED' if full else 'SMOKE',
              packages={k:meta['packages'][k]['sha256'] for k in ARMS},blender=meta['blender'],
              device=meta['device'],identity=identity(meta),repeats=meta['repeats'],lanes={})
        for lane,data in lanes.items():
            row = entry['lanes'][lane] = dict(status='INCOMPLETE')
            if 'error' in data:
                entry['status']='INCOMPLETE'
                continue
            sources = [root] if meta['window'] else windows.get(data['key'],[])
            if len(sources)>1 or (extras and not sources):
                errors.append(dict(run=root.name,lane=lane,reason='missing or ambiguous matching window run'))
                entry['status']='INCOMPLETE'
                continue
            rows = data['rows']
            records.extend(rows)
            row.update(status='VERIFIED' if full else 'SMOKE', grid_fingerprint=data['key'][2],
                       fixture_hashes_checked=data['cache'], audited_rows=len(rows),window=None)
            if sources:
                source = sources[0]
                used.add(source)
                gui = [r for r in loaded[source][1][lane]['rows'] if r['phase']=='window']
                if source != root:
                    records.extend(gui)
                row['window'] = dict(run=source.name, readings={r['arm']+'/'+r['mode']:
                     {k:r[k] for k in (*TIMES[:3],'visible_centers')} for r in gui})
            if full:
                row.update(compare(rows, meta['device']['interval_ms'], table))
            elif report['status']=='VERIFIED':
                report['status']='SMOKE'
    for source in set(extras)-used:
        errors.append(dict(run=source.name,reason='unused window source'))
    if errors:
        report['status']='INCOMPLETE'
    write_csv(out/'trials.csv',records)
    write_csv(out/'comparison.csv',table)
    with (out/'audit.json').open('x',encoding='utf8') as stream:
        json.dump(report,stream,indent=2,ensure_ascii=False,allow_nan=False)
    print(report['status'],out/'audit.json')
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__=='__main__':
    sys.exit(main())
