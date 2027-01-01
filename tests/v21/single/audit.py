"""Offline T29 review. Recompute each complete run from its own raw records.

python -B audit.py BASE_OUT NEXT_OUT [MORE_OUT ...] --out NEW_DIRECTORY

Never launches the benchmark. Only the new destination is written. Supply
matching modes, lanes and repeat counts. Runs are never pooled or reordered.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import runpy
import statistics

HERE = Path(__file__).resolve().parent
# Load our sibling, never a module from a benchmark directory. preflight calls
# summarize(save=False), including the raw span, grid and samples.json checks.
RUN = runpy.run_path(str(HERE/'run.py'))
TAGS = {f'{mode}-{lane}' for mode in ('plain','trace') for lane in ('sync','worker')}
SCRIPTS = ('run.py','measure.py','worker_trace.py')
FIELDS = ('density','sunlight')
STAGES = ('total','sdf','htod','dtoh','cuda','cuda_puffs','cuda_illuminate','cuda_init','cuda_cleanup',
          'pack','pack_density','pack_sunlight','vdb_io','vdb_write','vdb_metadata','vdb_rename',
          'attach','view_update','native_read','plan','submit','queue_wait','request_read',
          'response_publish','poll_and_read','other')


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False).encode()).hexdigest()


def is_sha(value):
    return isinstance(value,str) and bool(re.fullmatch('[0-9a-f]{64}',value))


def schedule(n):
    yield 'warm',0,384,100,False
    yield 'warm',1,384,101,True
    for i in range(1,n+1):
        yield 'noise',i,384,101+i,True
    yield 'dual',0,256,800,False
    yield 'dual',1,384,801,True
    yield 'dual',2,256,802,True
    yield 'inflate',0,384,801,False
    yield 'deform',0,384,801,False
    yield 'deform',1,384,803,True


def fixture(evidence):
    f = evidence['fixture']
    p = f['controls']
    check((f['model'],f['subdivision'],f['level'],f['noise'],f['dual']) ==
          ('Suzanne',3,384,'warp_seed',[256,384,256]), 'fixture')
    check(p['seed']==13 and p['warp_on'] is True and p['warp_gain']==1 and p['inflate']==0,
          'initial noise controls')
    src = evidence['source']
    check(src['outline']['triangles']>30000 and src['outline']['sha256']!=f['deformed']['sha256'],
          'missing subdivision or mesh change')
    for mesh in (src['source'],src['outline'],f['deformed']):
        check(mesh['vertices']>0 and mesh['triangles']>0 and is_sha(mesh['sha256']), 'geometry')
    check(evidence['adapter'] and is_sha(evidence['ptx_sha256']), 'adapter or PTX')
    return {k:evidence[k] for k in ('blender','adapter','source','fixture','grid_values_sha256',
                                    'recipes_sha256','ptx_sha256')}


def validate(rows, n, evidence, worker):
    initial = evidence['source']['outline']['sha256']
    changed = evidence['fixture']['deformed']['sha256']
    packets, sequence = {}, {}
    check(len({row['key'] for row in rows})==n+8, 'duplicate recipe')
    check(len({row['pid'] for row in rows})==1 and rows[0]['pid']>0, 'process changed')
    ticks = ['start'] + (['submitted','received','attach_start'] if worker else []) + ['attached','updated','end']
    last = 0
    for r,expected in zip(rows,schedule(n),strict=True):
        phase,index,level,seed,hit = expected
        label = f'{phase}-{index:03d}'
        check((r['label'],r['phase'],r['index'],r['seed'])==(label,phase,index,seed)
              and r['sdf_hit'] is hit, label+' schedule or SDF hit')
        ts = [r['ns'][key] for key in ticks]
        check(ts==sorted(ts) and last<=ts[0]<ts[-1], label+' clock')
        last = ts[-1]
        dims, key, grids = r['dims'], r['sdf_key'], r['grids']
        mesh = changed if phase=='deform' else initial
        check(len(dims)==3 and min(dims)>0 and max(dims)==level and grids['dims']==dims
              and len(key)==6 and key[:2]==[mesh,dims], label+' mesh or resolution')
        if worker:
            stamp = r['outline']
            check(len(stamp)==3 and is_sha(stamp[1]) and packets.setdefault(mesh,stamp)==stamp,
                  label+' outline packet changed')
        check(set(grids)=={'dims',*FIELDS} and grids['density']['basis']==grids['sunlight']['basis'],
              label+' grid names or transforms')
        for field in FIELDS:
            g = grids[field]
            check(is_sha(g['sha256']) and 0<g['active']<=math.prod(dims) and g['peak']>0 and
                  all(0<=a<=b<d for a,b,d in zip(*g['bounds'],dims,strict=True)), label+' '+field)
        sequence[label] = key
    large, small = sequence['dual-001'],sequence['dual-000']
    check(small==sequence['dual-002']!=large and all(r['sdf_key']==large for r in rows[:n+2]),
          'dual resolution or fixed SDF')
    check(sequence['inflate-000']!=large and sequence['deform-000']==sequence['deform-001'],
          'inflate or deform invalidation')
    if worker:
        check(packets[initial][1]!=packets[changed][1], 'stale outline packet')
    for field in FIELDS:
        values = [r['grids'][field]['sha256'] for r in rows]
        check(len(set(values[:n+2]))==n+2 and len(set([values[-5],*values[-3:]]))==4,
              field+' unchanged after perturbation')
    return digest(sequence)


def durations(row, trace):
    times = dict(row['ms'])
    check(all(math.isfinite(v) and v>=0 for v in times.values()), 'invalid duration')
    if trace:
        for name in ('htod','dtoh'):
            check(row['transfer_bytes'][name]>0 and row['counts'][name]>0, name+' absent')
        times['cuda'] = sum(v for k,v in times.items() if k.startswith('cuda_') and
                            k not in ('cuda_init','cuda_cleanup'))
        times['pack'] = times['pack_density'] + times['pack_sunlight']
        times['vdb_io'] = sum(times[k] for k in ('vdb_write','vdb_metadata','vdb_rename'))
    return {k+'_ms':times[k] for k in dict.fromkeys((*STAGES,*sorted(times))) if k in times}


def summarize(times):
    n = len(times)
    out = {}
    for key in times[0]:
        values = sorted(row[key] for row in times)
        out[key] = dict(median=statistics.median(values), p95=values[math.ceil(.95*n)-1], max=values[-1])
    return out


def collect(directories):
    check(__debug__, 'run without -O to enable run.py assertions')
    first = json.loads((directories[0]/'summary.json').read_bytes())
    tags = set(first['runs'])
    n = first['repeats']
    check(tags and tags<=TAGS and 1<=n<=500 and first['device']>=0 and is_sha(first['blender_sha256']),
          'invalid lane, device, Blender or repeat count')
    meta = {k:first[k] for k in ('device','drive','blender_sha256','repeats')}
    meta['scripts'] = {name:RUN['sha'](HERE/name) for name in SCRIPTS}
    common = fixture(first['evidence'])
    report = dict(status='VERIFIED' if n>=20 else 'SMOKE', **meta, evidence=common, runs={},
        notes=['Only noise rows enter statistics. P95 uses nearest rank. Runs are independent.',
               'Plain is wall time. Trace is diagnostic. Worker is a single 384 request, not an interactive preview.',
               'CUDA counts synchronized kernel calls only. HtoD, DtoH, initialization and cleanup are separate.',
               'CUDA, pack and VDB I/O sum their own components per sample. Do not add them again.',
               'Device identity is limited to CUDA ordinal and model. Missing measurements are blank.'])
    samples, summary = [], []
    for directory in directories:
        name = directory.name
        check(name and name not in report['runs'], 'duplicate or empty run name')
        try:
            run = RUN['preflight'](directory,meta,tags)
            check(is_sha(run['sha256']) and run['warmups']==2 and run['clock']=='perf_counter_ns'
                  and run['p95']=='nearest rank', 'archive or method')
            current = fixture(run['evidence'])
            for key in common:
                check(current[key]==common[key], 'inconsistent '+key)
            version = '.'.join(map(str,run['evidence']['version']))
            record = report['runs'][name] = dict(version=version,sha256=run['sha256'],
                                                   summary_sha256=RUN['sha'](directory/'summary.json'),lanes={})
            for tag in sorted(tags):
                mode,lane = tag.split('-')
                rows = json.loads((directory/tag/'samples.json').read_bytes())
                signature = validate(rows,n,common,lane=='worker')
                check(signature==report.setdefault('sdf_sequence_sha256',signature), tag+' SDF sequence')
                ident = dict(run=name,version=version,sha256=run['sha256'],mode=mode,lane=lane)
                timed = []
                for row in rows:
                    times = durations(row,mode=='trace')
                    if row['phase']=='noise':
                        timed.append(times)
                    info = dict(**ident,label=row['label'],phase=row['phase'],index=row['index'],seed=row['seed'],
                                dims='x'.join(map(str,row['dims'])),sdf_hit=row['sdf_hit'],recipe=row['key'],
                                mesh_sha256=row['sdf_key'][0],sdf_key_sha256=digest(row['sdf_key']),
                                start_ns=row['ns']['start'],end_ns=row['ns']['end'],pid=row['pid'])
                    for field in FIELDS:
                        info[field+'_sha256'] = row['grids'][field]['sha256']
                    for direction in ('htod','dtoh'):
                        info[direction+'_bytes'] = row.get('transfer_bytes',{}).get(direction)
                        info[direction+'_count'] = row.get('counts',{}).get(direction)
                    samples.append(dict(**info,**times))
                stats = summarize(timed)
                record['lanes'][tag] = dict(rows=len(rows),noise=len(timed),ms=stats)
                for q in ('median','p95','max'):
                    summary.append(dict(**ident,n=len(timed),statistic=q,**{k:v[q] for k,v in stats.items()}))
        except (AssertionError,KeyError,TypeError,ValueError,IndexError,OSError) as exc:
            raise ValueError(f'{name} failed T29 verification: {exc!r}') from exc
    return report,samples,summary


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs',nargs='+',type=Path)
    parser.add_argument('--out',required=True,type=Path)
    args = parser.parse_args()
    paths = [p.resolve(strict=True) for p in args.runs]
    out = args.out.resolve()
    check(all(not out.is_relative_to(p) for p in paths), 'output must be outside the input directories')
    report,samples,summary = collect(paths)
    out.mkdir(parents=True,exist_ok=False)
    for name,data in [('samples.csv',samples),('summary.csv',summary)]:
        fields = dict.fromkeys(k for row in data for k in row)
        with (out/name).open('x',encoding='utf-8-sig',newline='') as stream:
            writer = csv.DictWriter(stream,fieldnames=list(fields))
            writer.writeheader()
            writer.writerows(data)
    RUN['dump'](out/'audit.json',report)
    print(report['status'],len(paths),'runs',len(samples),'samples',len(summary),'summary rows')


if __name__=='__main__':
    main()
