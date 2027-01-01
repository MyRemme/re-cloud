"""Cross-check T28 timing windows against timestamped Blender PID observations.

PID samples use the Windows performance counter in ns, just as perf_counter_ns.
No matching sample is unknown. Extra PIDs indicate coexistence only.
"""
import argparse
import csv
import json
from pathlib import Path
from statistics import median


def records(log):
    with log.open(encoding='ascii') as stream:
        obs=[(int(r['clock_ns']), set(map(int, filter(None,r['blender_pids'].split('|')))))
             for r in csv.DictReader(stream)]
    assert obs and all(x[0]<y[0] for x,y in zip(obs,obs[1:]))
    return obs


def run(root, obs, dest):
    meta=json.loads((root/'summary.json').read_bytes())
    assert meta['status']=='COLLECTED'
    rows = []
    target = sorted(meta['packages'],key=lambda k:meta['packages'][k]['version'])
    for raw in (root/'trials.jsonl').read_bytes().splitlines():
        r=json.loads(raw)
        if r['phase'] not in ('timed','window'):
            continue
        launch = r['blender_pid']
        observations = [ids for t,ids in obs if r['start_ns']<=t<=r['end_ns']]
        external=set.union(set(),*observations)-{launch,r['worker_pid']}
        state='extra' if external else 'observed' if any(launch in x for x in observations) else 'unknown'
        rows.append(dict(run=root.name,case=r['case'],phase=r['phase'],mode=r['mode'],index=r['index'],
                         arm=r['arm'],sha=meta['packages'][r['arm']]['sha256'],samples=len(observations),
                         state=state,extra=len(external),first_ms=r['first_ms'],stable_ms=r['stable_ms']))
    dest.extend(rows)
    for case in meta['cases']:
        for mode in ('cold','hit'):
            data=[r for r in rows if r['case']==case and r['phase']=='timed' and r['mode']==mode]
            assert len(data)==2*meta['repeats']
            idx=[i for i in range(1,meta['repeats']+1) if
                 sum(r['index']==i and r['state']=='observed' for r in data)==2]
            samples=[[r for r in data if r['arm']==arm and r['index'] in idx] for arm in target]
            # Restricted descriptive medians only. Keep all trials in the primary table.
            values=[round(median(r[k] for r in group),2) for k in ('first_ms','stable_ms')
                    for group in samples if group]
            print(root.name,case,mode,'extra/unknown',
                  [sum(x['state']==s for x in data) for s in ('extra','unknown')],
                  'pairs observed without other PID',len(idx),'first/steady medians',values)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('log',type=Path)
    p.add_argument('runs',nargs='+',type=Path)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    observations=records(args.log)
    output=[]
    for directory in args.runs:
        run(directory,observations,output)
    with args.out.open('x',encoding='utf8',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=list(output[0]))
        w.writeheader()
        w.writerows(output)
