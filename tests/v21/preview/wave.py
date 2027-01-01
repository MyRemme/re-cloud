"""Offline T28 light-change audit. Only summary.json and per-pair result.json are read.

python -B wave.py RUN [RUN ...] --output NEW_DIR [--baseline SHA_PREFIX] [--reverse]

The older package version is the reference by default. For two different builds
with equal versions, the first run's order for that SHA pair determines direction.
Use --baseline to pin a package by SHA, independent of the input arm or run order.
Results stay separate per run, case, level, cold/hit and timed/Solid-window phase.
"""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys


ARMS = ('baseline','candidate')
MODES = ('cold','hit')
SLOTS = {'single':1,'instances16':16,'sea30':30}
STAGES = (64,80,224,384)
MEASURES = ('first_change_ms','half_change_ms','all_change_ms','first_to_half_ms',
            'first_to_all_ms','first_full_event_ms','last_full_event_ms','first_ms',
            'first_final_ms','stable_ms','mean_old_after_first_ms','old_at_first_full',
            'old_at_first_final','old_at_1000ms')


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_bytes())


def fingerprint(values):
    return hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def ms(value):
    return round(value,4)


def record(directory, meta, lane, role, case, level, phase, index):
    path = directory/role/lane/f'{phase}-{index:03d}'/'result.json'
    data = read(path)
    require(data['status']=='PASS' and [r['mode'] for r in data['rows']]==list(MODES), f'{path}: incomplete')
    require(all(data[k]==meta[k] for k in ('seed','rotation','blender')),f'{path}: fixture mismatch')
    cold,hot = data['rows']
    require(cold['end_ns']<hot['start_ns'] and
            all(cold[k]==hot[k] for k in ('grids','worker_pid','blender_pid')), f'{path}: cold/hit mismatch')
    original, target = data['initial'], cold['grids']
    require(len(original)==len(target)==SLOTS[case], f'{path}: slot count')
    for i,(before,after) in enumerate(zip(original,target)):
        require(before['key']!=after['key'] and before['sunlight']!=after['sunlight'] and
                all(before[k]==after[k] for k in ('profile','seed','density')),f'{path}: slot {i} light-only input')
    return data


def wave(row, original, identifiers, slot_log, known):
    n = len(original)
    level = identifiers['level']
    require(ms((row['end_ns']-row['start_ns'])/1e6)==row['stable_ms'], 'timer mismatch')
    require(0<row['first_ms']<=row['first_final_ms']<=row['stable_ms'],'milestone order')
    if identifiers['phase']=='window':
        require(row['visible_centers']==n, 'not all objects in the window')
    responses = {}
    requests = row['requests']
    require(row['count']==len(requests)>0 and row['hits']==sum(r['hit'] for r in requests),'request count')
    require((row['hits']==len(requests))==(row['mode']=='hit'),'unexpected cache mode')
    for item in requests:
        responses.setdefault((max(item['dims']),item['key']),item['received_ms'])
    histories = [[] for _ in original]
    previous = 0
    for event in row['events']:
        i,ts,key,size = [event[k] for k in ('slot','observed_ms','key','level')]
        require(type(i) is int and 0<=i<n and previous<=ts<=row['stable_ms'],'slot or event time')
        require(key!=original[i]['key'],f'slot {i} returned to its old key')
        require(size in (STAGES if level==384 else (224,)),f'slot {i} unexpected level {size}')
        require(responses.get((size,key),math.inf)<=ts,f'slot {i} no matching reply before attachment')
        require(known.setdefault((i,size),key)==key,f'slot {i} inconsistent target key at {size}')
        if size==level:
            require(key==row['grids'][i]['key'],f'slot {i} wrong final recipe')
        histories[i].append(event)
        previous = ts
    missing = [i for i,h in enumerate(histories) if not h]
    require(not missing, f'unupdated slots {missing}')
    first, full = [], []
    for i,h in enumerate(histories):
        last = h[-1]
        require(last['level']==level and not last['provisional'] and last['key']==row['grids'][i]['key'],
                f'slot {i} final level or key mismatch')
        first.append(h[0]['observed_ms'])
        full.append(next(e['observed_ms'] for e in h if e['level']==level and not e['provisional']))
    ordered = sorted(first)
    half = (n+1)//2
    start,mid,end = ordered[0],ordered[half-1],ordered[-1]
    require(start<=row['first_ms'] and min(full)<=row['first_final_ms'], 'milestone before observed attachment')
    if identifiers['phase']=='window':
        require((start,min(full))==(row['first_ms'],row['first_final_ms']), 'draw timestamps do not match')
    for i,h in enumerate(histories):
        slot_log.append(dict(**identifiers,slot=i,first_level=h[0]['level'],first_change_ms=first[i],
                    old_after_first_ms=ms(first[i]-start),first_full_event_ms=full[i],
                    first_key=h[0]['key'],old_key=original[i]['key'],last_key=h[-1]['key'],
                    levels='/'.join(str(e['level']) for e in h),
                    observed_ms='/'.join(str(e['observed_ms']) for e in h)))
    first_levels = Counter(h[0]['level'] for h in histories)
    all_levels = Counter(e['level'] for e in row['events'])
    later = lambda t:sum(value>t for value in first)
    result = dict(**identifiers, slots=n, threshold=half, start_ns=row['start_ns'],end_ns=row['end_ns'],
                  first_change_ms=start,half_change_ms=mid,all_change_ms=end,
                  first_to_half_ms=ms(mid-start),first_to_all_ms=ms(end-start),
                  first_full_event_ms=min(full),last_full_event_ms=max(full),
                  first_ms=row['first_ms'],first_final_ms=row['first_final_ms'],stable_ms=row['stable_ms'],
                  old_at_first_change=later(start),old_at_first_full=later(min(full)),
                  old_at_first_final=later(row['first_final_ms']),old_at_1000ms=later(1000.),
                  mean_old_after_first_ms=ms(sum(t-start for t in first)/n),
                  old_slot_ms=ms(sum(t-start for t in first)),unupdated=0,events=len(row['events']),
                  last_keys_sha256=fingerprint([h[-1]['key'] for h in histories]))
    for size in STAGES:
        result[f'first_{size}']=first_levels[size]
        result[f'events_{size}']=all_levels[size]
    return result


def orientation(meta, options, orders):
    packages = meta['packages']
    hashes = [packages[r]['sha256'] for r in ARMS]
    require(all(len(h)==64 for h in hashes) and hashes[0]!=hashes[1],'need two distinct package SHA-256 values')
    if options.baseline:
        matched = [h for h in hashes if h.startswith(options.baseline.lower())]
        require(len(matched)==1,'--baseline must match exactly one package in each run')
        chosen = matched[0]
    else:
        older = min(ARMS,key=lambda k:packages[k]['version'])
        chosen = orders.setdefault(tuple(sorted(hashes)),packages[older]['sha256'])
    swapped = (chosen!=hashes[0]) != options.reverse
    return dict(zip(ARMS,ARMS[::-1] if swapped else ARMS))


def pair(a,b):
    require(a['last_keys_sha256']==b['last_keys_sha256'],'different final slot keys across arms')
    fields = ('run','case','level','phase','mode','index')
    require(all(a[k]==b[k] for k in fields),'unpaired measurement')
    result = {k:a[k] for k in fields}
    result.update(baseline_sha=a['package_sha'],candidate_sha=b['package_sha'],
                  first_package='baseline' if a['start_ns']<b['start_ns'] else 'candidate',
                  last_keys_sha256=a['last_keys_sha256'])
    for k in MEASURES:
        result[k+'_baseline']=a[k]
        result[k+'_candidate']=b[k]
        result[k+'_delta']=ms(b[k]-a[k])
    return result


def stats(values):
    n = len(values)
    return dict(median=round(statistics.median(values),5),
                p95=sorted(values)[math.ceil(.95*n)-1],maximum=max(values))


def describe(rows, pairs, phase, mode):
    both = [p for p in pairs if p['phase']==phase and p['mode']==mode]
    report = dict(n=len(both),first_package=dict(Counter(p['first_package'] for p in both)))
    for arm in ARMS:
        selected = [r for r in rows if r['phase']==phase and r['mode']==mode and r['arm']==arm]
        require([r['index'] for r in selected]==list(range(1,len(both)+1)),'missing paired index')
        report[arm] = dict(first_levels={str(k):sum(r[f'first_{k}'] for r in selected) for k in STAGES},
                           event_levels={str(k):sum(r[f'events_{k}'] for r in selected) for k in STAGES})
        for k in MEASURES:
            values = [r[k] for r in selected]
            report[arm][k]=stats(values) if phase=='timed' else values[0]
    change = report['paired_candidate_minus_baseline'] = {}
    for key in MEASURES:
        deltas = [p[key+'_delta'] for p in both]
        if phase=='window':
            change[key]=deltas[0]
            continue
        a,b = [report[k][key]['median'] for k in ARMS]
        change[key]=dict(median_delta=round(statistics.median(deltas),5),
                         lower=sum(v<0 for v in deltas),equal=deltas.count(0),higher=sum(v>0 for v in deltas),
                         median_change_pct=round(100*(b/a-1),4) if a>0 else None)
    return report


def audit_lane(root,meta,case,level,roles):
    lane = f'{case}-{level}'
    rows,pairs,slots = [],[],[]
    first_digest = None
    known = {}
    phases = [('warmup',[0]),('timed',range(1,meta['repeats']+1)),
              ('pool',range(1,meta['pool_pairs']+1))]
    if meta['window']:
        phases.append(('window',[1]))
    require(lane in meta['results'] and meta['warmup_pairs']==1 and meta['pool_pairs']>=1,'missing lane or probe')
    for phase,indices in phases:
        for index in indices:
            observed = {}
            for arm in ARMS:
                role = roles[arm]
                data = record(root,meta,lane,role,case,level,phase,index)
                grids = fingerprint([data['initial'],data['rows'][0]['grids']])
                first_digest = first_digest or grids
                require(grids==first_digest, f'{arm} {phase} {index}: inconsistent paired initial/final grids')
                for row in data['rows']:
                    ident = dict(run=root.name,case=case,level=level,phase=phase,mode=row['mode'],index=index,
                                 arm=arm,input_arm=role,package_sha=meta['packages'][role]['sha256'])
                    try:
                        w = wave(row,data['initial'],ident,slots,known)
                    except (KeyError,TypeError,ValueError) as exc:
                        raise ValueError(f"{role}/{phase}-{index:03d}/{row['mode']}: {exc}") from exc
                    observed[arm,row['mode']] = w
                    rows.append(w)
            for mode in MODES:
                pairs.append(pair(observed['baseline',mode],observed['candidate',mode]))
    summary = dict(status='VERIFIED', slots=SLOTS[case], unupdated=0, old_key_returns=0,
                   final_keys_equal=True,grid_fingerprint=first_digest,
                   final_keys_sha256=rows[0]['last_keys_sha256'],
                   timed={m:describe(rows,pairs,'timed',m) for m in MODES},
                   window={m:describe(rows,pairs,'window',m) for m in MODES} if meta['window'] else None)
    return summary, rows,pairs,slots


def write_csv(path, rows):
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(rows[0]) if rows else ['run'])
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs',type=Path,nargs='+')
    parser.add_argument('--baseline',help='Reference SHA-256 or unambiguous prefix')
    parser.add_argument('--reverse',action='store_true',help='Invert the normalized package comparison')
    parser.add_argument('--output','--out',type=Path,required=True)
    args = parser.parse_args()
    roots = [path.resolve() for path in args.runs]
    out = args.output.resolve()
    if len({r.name for r in roots})!=len(roots) or any(out==r or r in out.parents for r in roots):
        parser.error('Use unique input names and a separate, new output directory')
    out.mkdir(parents=True,exist_ok=False)
    rows,pairs,slots = [],[],[]
    errors,orders,fixtures = [],{},{}
    summary = dict(status='VERIFIED', runs={}, errors=errors, notes=[
        'All times start at the same lamp change. First, half (ceil N/2), and all changes use the first event per slot.',
        'Old light is inferred until the first new recipe on that slot. It is not a measured radiance or scanout time.',
        'First full event precedes or equals the reported first_final_ms after evaluation. Stable is the reported final milestone.',
        'Window is Solid POST_PIXEL, separate from timed background samples. Warmup and pool diagnostics are CSV only.',
        'Deltas pair the same run, scene, level, phase, mode and index. Negative time deltas mean a faster candidate.',
        'P95 uses nearest rank. No VDB contents, live processes, telemetry or source files are accessed.'])
    for root in roots:
        try:
            meta = read(root/'summary.json')
            require(meta['status']=='COLLECTED' and meta['repeats']>=20,'incomplete formal run: '+meta['status'])
            roles = orientation(meta,args,orders)
            entry = summary['runs'][root.name] = dict(input_arms=roles, blender=meta['blender'],
                     rotation=meta['rotation'], seed=meta['seed'],repeats=meta['repeats'],
                     packages={k:meta['packages'][v] for k,v in roles.items()},lanes={})
            for case in meta['cases']:
                for level in meta['levels']:
                    lane=f'{case}-{level}'
                    try:
                        report,r,p,s=audit_lane(root,meta,case,level,roles)
                        fixture = (lane,meta['seed'],fingerprint(meta['rotation']))
                        require(fixtures.setdefault(fixture,report['grid_fingerprint'])==report['grid_fingerprint'],
                                'cross-run initial or target hash mismatch')
                        entry['lanes'][lane]=report
                        rows.extend(r)
                        pairs.extend(p)
                        slots.extend(s)
                    except (KeyError,TypeError,ValueError,IndexError,OSError,ArithmeticError) as exc:
                        entry['lanes'][lane] = dict(status='INCOMPLETE')
                        errors.append(dict(run=root.name,lane=lane,reason=str(exc)))
        except (KeyError,TypeError,ValueError,IndexError,OSError,ArithmeticError) as exc:
            errors.append(dict(run=root.name,reason=str(exc)))
    if errors:
        summary['status']='INCOMPLETE'
    for name,items in [('waves',rows),('pairs',pairs),('slots',slots)]:
        write_csv(out/(name+'.csv'),items)
    with (out/'wave.json').open('x',encoding='utf8') as f:
        json.dump(summary,f,indent=2,ensure_ascii=False,allow_nan=False)
    print(summary['status'],out/'wave.json')
    for error in errors:
        print(error)
    return int(bool(errors))


if __name__=='__main__':
    sys.exit(main())
