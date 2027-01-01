"""Alternate 1.7 and 1.8 under live background load. Four blocks of five measured pairs per build."""
import argparse
import csv
import gzip
import hashlib
from pathlib import Path
import subprocess
import sys

from analyze import audit, read, write, stats
from run import here, repo

CASES = ('single','instances16')
ORDER = ('AB','BA','BA','AB')


def run_block(blender, reference, block, executable):
    command = [sys.executable,'-B',str(here/'run.py'),blender,str(block),'--archive',str(executable),
               '--repeats','5','--cases',*CASES]
    subprocess.run(command,check=True)
    data = read(block/'run.json')
    assert data['status']=='PASS' and data['blender']==reference['blender']
    assert data['sha256']==reference['sha256']
    assert all(reference['scripts'][k]==v for k,v in data['scripts'].items())


def combine(directory):
    plan = read(directory/'plan.json')
    rows = []
    gpu = bytearray(b'block,build,case,t_ns,used_mib,gpu_pct,temp_c\n')
    block_stats = {}
    for index,pair in enumerate(ORDER,1):
        block_stats[index] = {}
        for build in pair:
            base = directory/(str(index)+build)
            actual = read(base/'run.json')
            assert actual['status']=='PASS' and actual['sha256']==plan[build]['sha256']
            block_stats[index][build] = {}
            for name in CASES:
                data,result = audit(base/name,5)
                assert result['stimulus']==plan['scenes'][name]
                rows.extend(dict(block=index, build=build, **r) for r in data)
                block_stats[index][build][name] = {m:result[m]['stable_ms']['median'] for m in ('cold','hit')}
                for line in (base/name/'memory.csv').read_bytes().splitlines()[1:]:
                    gpu.extend(f'{index},{build},{name},'.encode()+line+b'\n')
    result = dict(order=ORDER, warmups=32, measured=160, block_medians_ms=block_stats,
                  reference=plan['A']['sha256'], candidate=plan['B']['sha256'], criteria={}, results={})
    keys = ('first_ms','stable_ms','peak_mib','pre_mib','pre_gpu_pct','mean_gpu_pct','first_submit_ms',
            'poll_ms','wait_ms','worker_calc_ms','pre_temp_c')
    for name in CASES:
        comparison = result['results'][name] = {}
        for mode in ('cold','hit'):
            entry = comparison[mode] = {}
            for build in ('A','B'):
                selected = [r for r in rows if r['case']==name and r['mode']==mode and r['build']==build and r['index']]
                assert len(selected)==20
                entry[build] = {k:stats(float(r[k]) for r in selected) for k in keys}
            metric,limit = ('median',1.05) if name=='single' else ('p95',.8)
            old,new = [entry[b]['stable_ms'][metric] for b in ('A','B')]
            entry['metric'] = metric
            entry['change_pct'] = round(100*(new/old-1),3)
            result['criteria'][name+'_'+mode]=new<=limit*old
            print(name, mode, metric, old,new,entry['change_pct'],flush=True)
    result['status']='PASS' if all(result['criteria'].values()) else 'FAIL'
    with (directory/'blocks.csv').open('w',encoding='utf8',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=rows[0].keys(),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    (directory/'blocks-memory.csv.gz').write_bytes(gzip.compress(bytes(gpu),mtime=0))
    for name in ('blocks.csv','blocks-memory.csv.gz'):
        result[name+'_sha256']=hashlib.sha256((directory/name).read_bytes()).hexdigest()
    write(directory/'blocks.json',result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender')
    parser.add_argument('baseline',type=Path)
    parser.add_argument('candidate',type=Path)
    args = parser.parse_args()
    directory = args.candidate.resolve()/'crosscheck'
    directory.mkdir()
    run_a = read(args.baseline/'run.json')
    run_b = read(args.candidate/'run.json')
    data = read(args.baseline/'audit/summary.json')
    assert run_a['status']==run_b['status']=='PASS' and run_a['sha256']!=run_b['sha256']
    plan = dict(A=run_a,B=run_b,scenes={n:data['results'][n]['stimulus'] for n in CASES})
    write(directory/'plan.json',plan)
    for index,pair in enumerate(ORDER,1):
        for build in pair:
            run_block(args.blender,plan[build],directory/(str(index)+build),repo/plan[build]['archive'])
    results = combine(directory)
    raise SystemExit(int(results['status']!='PASS'))


if __name__=='__main__':
    main()
