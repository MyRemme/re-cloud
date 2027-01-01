"""Audit timer intervals and NVML samples and preserve warmups separately."""
import argparse
from bisect import bisect_left, bisect_right
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import median


def read(path):
    return json.loads(path.read_bytes())


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n', encoding='utf8', newline='\n')


def stats(values):
    seq = sorted(values)
    return dict(median=round(median(seq),3), p95=round(seq[math.ceil(.95*len(seq))-1],3),
                min=round(seq[0],3), max=round(seq[-1],3))


def audit(folder, count):
    case = folder.name
    meta = read(folder/'memory.json')
    assert meta['status'] == 'PASS' and meta['scope'] == 'whole_device'
    with (folder/'memory.csv').open(encoding='utf8',newline='') as file:
        samples = list(csv.DictReader(file))
    clock = [int(row['t_ns']) for row in samples]
    memory = [float(row['used_mib']) for row in samples]
    assert len(clock) == meta['samples'] and max(memory) == meta['peak_mib']
    assert all(a < b for a,b in zip(clock, clock[1:]))
    trials = [json.loads(s) for s in (folder/'trials.jsonl').read_text(encoding='utf8').splitlines()]
    assert [(r['index'],r['mode']) for r in trials] == [
        (i,m) for i in range(count+1) for m in ('cold','hit')]
    assert all(a['end_ns'] < b['start_ns'] for a,b in zip(trials,trials[1:]))
    if case == 'sequence48':
        proof = read(folder/'sequence48.json')
        assert proof['status'] == 'PASS' and proof['runs'] == trials
        assert len({row['recipe_sha256'] for row in trials}) == 1
        assert {row['manifest_sha256'] for row in trials if row['mode']=='hit'} == {trials[0]['manifest_sha256']}
        stimulus = {k:proof[k] for k in ('frames','resolution','art','seed','sampling','fps','operation')}
        stimulus['recipe_sha256'] = trials[0]['recipe_sha256']
    else:
        proof = read(folder/'grids.json')
        n = {'single':1,'instances16':16,'sea30':30}[case]
        assert len(proof['initial']) == n and proof['initial'].keys() == proof['final'].keys()
        assert all(proof['initial'][k]['sunlight'] != v['sunlight'] for k,v in proof['final'].items())
        stimulus = {k:proof[k] for k in ('rotation','seed','preview')}
        stimulus.update(objects=n, unique=len({v['key'] for v in proof['final'].values()}),
                        unchanged_density=sum(proof['initial'][k]['density']==v['density']
                                              for k,v in proof['final'].items()),
                        grid_sha256=hashlib.sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest())
    for r in trials:
        start, end = r['start_ns'], r['end_ns']
        assert r['case']==case and 0 < r['first_ms'] <= r['stable_ms']
        assert abs((end-start)/1e6-r['stable_ms']) < .001
        if case == 'sequence48':
            assert r['frames']==48 and r['reused']==(0 if r['mode']=='cold' else 48)
            assert r['first_file_ms'] <= r['first_ms'] == r['stable_ms']
        else:
            assert r['applied']==n and r['grids_match'] and r['unique']==stimulus['unique']
            assert r['reused']==r['requests']-(r['unique'] if r['mode']=='cold' else 0)
            assert r['first_submit_ms'] < r['first_ms']
        lo, hi = bisect_left(clock,start), bisect_right(clock,end)
        assert 0 < lo < hi < len(clock), 'No in-window GPU samples'
        usage = [float(x['gpu_pct']) for x in samples[lo:hi] if x['gpu_pct']]
        r.update(gpu_samples=hi-lo, pre_mib=memory[lo-1], peak_mib=max(memory[lo:hi]),
                 pre_gpu_pct=samples[lo-1]['gpu_pct'], pre_temp_c=samples[lo-1]['temp_c'],
                 mean_gpu_pct=round(sum(usage)/len(usage),2) if usage else None)
    modes = {}
    for mode in ('cold','hit'):
        data = [r for r in trials if r['index'] and r['mode']==mode]
        keys = ['first_ms','stable_ms','peak_mib','pre_mib','gpu_samples','mean_gpu_pct',
                'pre_gpu_pct','pre_temp_c','reused','requests','worker_calc_ms','first_submit_ms',
                'wait_ms','response_ms','poll_ms','assign_ms','first_file_ms','relights','polls','poll_count']
        modes[mode] = dict(n=len(data), **{k:stats(float(r[k]) for r in data)
              for k in keys if all(r.get(k) not in (None,'') for r in data)})
    return trials, dict(stimulus=stimulus, memory=meta, **modes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    base = args.directory
    run = read(base/'run.json')
    assert run['status']=='PASS' and run['repeats']>=20
    assert len(set(run['cases'])) == len(run['cases'])
    dest = args.output or base/'audit'
    dest.mkdir(parents=True, exist_ok=True)
    rows, results = [], {}
    memory_data = bytearray(b'case,t_ns,used_mib,gpu_pct,temp_c\n')
    for name in run['cases']:
        folder = base/name
        data, group = audit(folder, run['repeats'])
        rows.extend(data)
        results[name] = group
        for line in (folder/'memory.csv').read_bytes().splitlines()[1:]:
            memory_data.extend(name.encode()+b','+line+b'\n')
        if name != 'sequence48':
            write(dest/(name+'_grids.json'),read(folder/'grids.json'))
        for mode in ('cold','hit'):
            s = group[mode]
            print(name, mode, 'first, stable median/P95 ms, peak MiB',
                  *[s[k][q] for k in ('first_ms','stable_ms') for q in ('median','p95')],
                  s['peak_mib']['max'], 'pre GPU %', s.get('pre_gpu_pct',{}).get('median'))
    raw = dest/'trials.csv'
    with raw.open('w',newline='',encoding='utf8') as stream:
        fields = list(dict.fromkeys(k for r in rows for k in r))
        writer = csv.DictWriter(stream, fieldnames=fields,lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    log = dest/'memory.csv.gz'
    log.write_bytes(gzip.compress(bytes(memory_data),mtime=0))
    write(dest/'summary.json',dict(status='PASS',run=run, statistics='median and nearest rank P95, index 0 excluded',
          samples=sum(bool(r['index']) for r in rows), trials_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
          memory_sha256=hashlib.sha256(log.read_bytes()).hexdigest(), results=results))


if __name__ == '__main__':
    main()
