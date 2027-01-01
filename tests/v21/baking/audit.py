"""Offline T29 audit. No Blender, GPU, VDB or benchmark module imports.

python -B tests/v21/baking/audit.py RUN [RUN ...] --out NEW_DIRECTORY [--long]
Each input can contain plain, trace or recovery results separately. --long
requires at least one recovery report. Runs and sample classes are never pooled.
"""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys


HITS = {'cold':0,'hit':48,'resume':16}
BASE = {'total','submit','finish_poll','final_view_update','native_read'}
IO = ('exists','read_text','unlink','replace')


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj):
    return sha(json.dumps(obj,sort_keys=True).encode())


def valid(value,n=64):
    return isinstance(value,str) and len(value)==n and re.fullmatch('[0-9a-f]+',value)


def read(path):
    return json.loads(path.read_bytes())


def hardware(run):
    def devices(side):
        cards = run[side]
        check(isinstance(cards,list) and cards,'missing GPU snapshot '+side)
        return [{k:c[k] for k in ('index','name','driver_version','pci.bus_id','uuid')} for c in cards]
    cards = devices('before')
    check(cards==devices('after') and all(str(v).strip() not in ('','None','N/A')
          for c in cards for v in c.values()),'GPU or driver changed or unavailable')
    check(len({g['uuid'] for g in cards})==len(cards),'duplicate GPU identity')
    return cards


def grids(folder, result, long):
    raw = (folder/'grids.json').read_bytes()
    check(sha(raw)==result['grids_sha256'],'grids.json SHA-256')
    data = json.loads(raw)
    frames,dims = data['frames'],data['dims']
    fx = result['fixture']
    expected = ('SCENE',100,252) if long else ('FIXED',1,48)
    check((fx['mode'],fx['start'],fx['count'])==expected and data['mode']==fx['mode'] and
          (fx['seed'],fx['art'],fx['preview'],fx['res'])==(13,'盛夏积云',96,64),'fixture')
    check(fx['fps']==24 and (fx['motion']==[[100,-6],[226,6],[352,-6]] if long else
          fx['replay_prefix']==16 and fx['cold']=='empty take, new worker'),'animation fixture')
    cam = fx['camera']
    check(cam['lens']>0 and len(cam['matrix'])==4 and
          all(len(v)==4 and all(map(math.isfinite,v)) for v in cam['matrix']),'camera fixture')
    check(len(frames)==fx['count'] and len(dims)==3 and min(dims)>0 and max(dims)==64,'frame count or grid size')
    check(valid(data['key'],20) and valid(fx['profiles_sha256']) and valid(result['ptx_sha256']),'asset digest')
    values,keys = [],[]
    for frame in frames:
        check(valid(frame['recipe'],20),'frame recipe')
        keys.append(frame['recipe'])
        pair = [frame['density'],frame['sunlight']]
        for g in pair:
            check(valid(g['sha256']) and 0<g['active']<=math.prod(dims) and len(g['basis'])==4 and
                  all(len(p)==3 and all(map(math.isfinite,p)) for p in g['basis']),'decoded grid metadata')
        check(pair[0]['basis']==pair[1]['basis'],'channel transforms differ')
        values.append(pair)
    check(fingerprint(dict(dims=dims,frames=values))==result['grid_values_sha256'],'decoded field hashes')
    return dims,fingerprint(data),fingerprint([data['key'],keys])


def recovery(result):
    r = result['recovery']
    check(r['worker_exit_code'] not in (None,0) and 8<=r['preserved']<252 and r['rejected_bad_load'] is True,
          'worker interruption or invalid load')
    check(r['faults']==dict(missing=[1,33,130],short=[31,65,251],same_size=[32,64,252]) and
          (r['untouched'],r['repaired'],r['verified_load'],r['decoded_twice'])==(243,9,252,252) and
          r['native_frames']==[100,226,351,352],'252-frame repair and native playback')
    return r


def trace(folder,row,dims):
    prefix = f"{row['case']}-{row['index']:03d}"
    main,worker = [read(folder/(prefix+'-'+name+'.json')) for name in ('main','worker')]
    totals,counts,sizes = Counter(),Counter(),Counter()
    start,end = row['start_ns'],row['end_ns']
    check(worker['pid']==row['pid'] and len(worker['requests'])==row['messages'],'worker identity')
    check(start<=worker['installed']<=worker['requests'][0]['accepted'] and
          worker['requests'][-1]['published']<=worker['shutdown']<=end,'worker lifetime')
    ticks = main['ticks']
    check(len(ticks)==row['polls']>0 and len(ticks)==len(main['sleeps']),'poll count')
    previous,progress,delay = start+round(row['ms']['submit']*1e6),0,.02
    finish = start+round(row['ms']['finish_poll']*1e6)
    for (a,b,n,next_delay),(s,t,target) in zip(ticks,main['sleeps']):
        check(previous<=s<=t==a<=b<=finish and progress<=n<=48 and target==delay,'poll order')
        totals['time_asleep'] += t-s
        totals['sleep_overshoot'] += max(0,t-s-target*1e9)
        previous,progress,delay = b,n,next_delay
    check(progress==48 and delay is None,'unfinished final poll')
    totals['last_tick'] = ticks[-1][1]-ticks[-1][0]
    receives = [(a,b) for a,b,_,_ in main['receive']]
    progress = {b:offset+batch for (_,b,_,_),(_,_,offset,batch)
                in zip(main['receive'],main['send'],strict=True)}
    for name,a,b in main['spans']:
        check(start<=a<=b<=finish,'invalid main interval')
        totals['main_'+name] += b-a
        if name=='empty_poll':
            receives.append((a,b))
    check({'main_spawn','main_stop','main_ensure_files','main_attach'}<=totals.keys() and
          ('main_manifest' in totals)==(row['case']!='hit'),'missing main stage or unexpected republish')
    check(len(receives)==len(ticks),'missing or extra receive')
    current = 0
    for (a,b,n,_),(u,v) in zip(ticks,sorted(receives)):
        current = progress.get(v,current)
        check(a<=u<=v<=b and current==n,'poll progress or receive ordering')
    if 'response_io' in main:
        files = Counter()
        for op in IO:
            totals['response_'+op] = 0
        for name,a,b in main['response_io']:
            check(name in IO and any(u<=a<=b<=v for u,v in receives),'response operation outside receive')
            totals['response_'+name] += b-a
            files[name] += 1
        check(files['exists']==len(receives) and files['read_text']>=len(main['receive']) and
              files['read_text']>=max(files['unlink'],files['replace']) and
              files['unlink']+files['replace']>=len(main['receive']),
              'missing response file operations')
    frame = reused = 0
    last_reply = start
    for i,(send,req,reply) in enumerate(zip(main['send'],worker['requests'],main['receive'],strict=True)):
        a,b,offset,batch = send
        c,d,token,hits = reply
        accepted,parsed,solved,published = (req[k] for k in ('accepted','parsed','solved','published'))
        check(last_reply<=a<=b<=c<=d<=end and a<=accepted<=parsed<=solved<=d and
              solved<=published<=end,'request or response order')
        check(frame==offset==token and batch>0 and hits==max(0,min(batch,row['reused']-frame)),
              'wrong frame range or reuse prefix')
        frame += batch
        reused += hits
        if i:
            totals['next_send_gap'] += a-last_reply
        last_reply = d
        totals['request_write_pipe'] += b-a
        totals['request_wait' if i else 'first_startup_wait'] += max(0,accepted-b)
        totals['request_read'] += parsed-accepted
        totals['response_write_rename'] += published-solved
        totals['await_poll'] += max(0,c-published)
        totals['response_read_unlink'] += d-c
        cursor,measured = parsed,0
        for name,u,v,size in req['spans']:
            check(cursor<=u<=v<=solved and size>=0,'overlapping worker spans')
            cursor = v
            measured += v-u
            totals[name] += v-u
            counts[name] += 1
            sizes[name] += size
        totals['worker_other'] += solved-parsed-measured
    fresh = frame-reused
    check(frame==48 and reused==row['reused'] and dict(counts)==row['counts'],'trace totals')
    check(all(counts[k]==fresh for k in ('vdb_write','vdb_rename','pack_density','pack_sunlight','cuda_illuminate'))
          and counts['cuda_puffs']+counts['cuda_weather_puffs']==fresh and counts['digest']==48 and
          counts['cuda_init']==int(fresh>0),'kernel, file or digest counts')
    check(counts['htod']==3*fresh and counts['dtoh']==2*fresh and sizes['dtoh']==8*fresh*math.prod(dims)
          and bool(sizes['htod'])==bool(fresh) and row['copy_bytes']=={k:sizes[k] for k in ('htod','dtoh')},
          'transfer counts or byte totals')
    for k in ('next_send_gap','request_wait','main_empty_poll','main_manifest'):
        totals[k] += 0
    check(set(totals)==set(row['ms'])-BASE,'trace stage set differs')
    for k,ns in totals.items():
        check(math.isclose(ns/1e6,row['ms'][k],abs_tol=1e-9,rel_tol=1e-12),'duration mismatch '+k)


def stats(values):
    return dict(n=len(values),median=statistics.median(values),maximum=max(values),
                p95=sorted(values)[math.ceil(.95*len(values))-1])


def scope(k):
    if k in BASE:
        return 'cumulative' if k in ('total','finish_poll') else 'main'
    if k in ('response_exists','response_read_text','response_unlink','response_replace'):
        return 'nested_receive'
    if k in ('main_spawn','first_startup_wait','cuda_init'):
        return 'startup'
    if k in ('await_poll','time_asleep','sleep_overshoot','last_tick','main_empty_poll'):
        return 'poll'
    if k.startswith(('response_','request_')) or k=='next_send_gap':
        return 'ipc'
    return 'main' if k.startswith('main_') else 'worker'


def trials(folder,run,ident,n,dims,grid_hash):
    data = [json.loads(line) for line in (folder/'rows.jsonl').read_bytes().splitlines()]
    check(len(data)==3*(n+1),'row count')
    samples,summary = [],[]
    last = 0
    for j,row in enumerate(data):
        case,i = tuple(HITS)[j%3],j//3
        check((row['case'],row['index'],row['frames'],row['reused'])==(case,i,48,HITS[case]),'trial order or hits')
        check(row['grids_sha256']==grid_hash and valid(row['manifest_sha256']),'row fingerprint')
        if case=='hit':
            check(all(row[k]==data[j-1][k] for k in ('manifest_sha256','bytes')),'cache changed on hit')
        reused,written = row['reused_bytes'],row['written_bytes']
        check(min(reused,written)>=0 and reused+written==row['bytes'] and (reused>0)==(case!='cold')
              and (written>0)==(case!='hit'),'byte accounting')
        t = row['ms']
        check(last<=row['start_ns']<row['end_ns'] and row['polls']>0 and
              all(math.isfinite(v) and v>=0 for v in t.values()),'trial timing')
        last = row['end_ns']
        check(t['total']==(last-row['start_ns'])/1e6 and t['submit']<=t['finish_poll'] and
              math.isclose(t['total'],t['finish_poll']+t['final_view_update']+t['native_read'],abs_tol=1e-8),
              'total or cumulative timing')
        if ident['mode']=='trace':
            trace(folder,row,dims)
        else:
            check(set(t)==BASE,'unexpected plain trace stages')
        samples.append(dict(**ident,case=case,index=i,warmup=int(i==0),
                        **{k:row.get(k) for k in ('start_ns','end_ns','pid','polls','messages','frames','reused','bytes',
                                                  'reused_bytes','written_bytes','manifest_sha256')},
                        **{k+'_bytes':v for k,v in row.get('copy_bytes',{}).items()},
                        **{k+'_ms':v for k,v in t.items()}))
    check(set(run['ms'])==set(HITS),'case summary')
    for case in HITS:
        group = [r['ms'] for r in data if r['case']==case]
        check(all(r.keys()==run['ms'][case].keys() for r in group),'stage coverage')
        for k in sorted(group[0]):
            values = stats([r[k] for r in group[1:]])
            check(values==run['ms'][case][k],case+' summary '+k)
            summary.append(dict(**ident,case=case,stage=k,scope=scope(k),**values))
    return samples,summary


def audit(path):
    root = path.parent
    meta = read(path)
    check(meta['status']=='PASS' and meta['clock']=='perf_counter_ns' and meta['warmups']==1,'unfinished run')
    n = meta['repeats']
    check(1<=n<=500 and meta['p95']=='nearest rank' and meta['modes'] and len(meta['modes'])==len(meta['runs']) and
          set(meta['modes'])==set(meta['runs'])<={'plain','trace','long'},'mode list')
    check(valid(meta['sha256']) and valid(meta['blender_sha256']) and
          all(valid(meta['scripts'][k]) for k in ('run.py','worker_trace.py','bench.py')),'input hashes')
    name = root.name if path.name=='summary.json' else path.stem
    samples,summary = [],[]
    info = dict(run=name,archive=meta['sha256'],scripts=meta['scripts'],repeats=n,modes={})
    for mode,run in meta['runs'].items():
        folder = root/run['raw'] if 'raw' in run else root/meta.get('raw','.')/mode
        if not folder.exists() and 'raw' not in run and 'raw' not in meta:
            folder = root/'raw'/mode
        result = read(folder/'result.json')
        check(result==run['result'] and result['status']=='PASS','embedded result differs')
        check(set(run['probes'])==({'engine.py','preview_worker.py'} if mode=='trace' else set())
              and all(valid(v) for v in run['probes'].values()),'trace instrumentation hashes')
        cards = hardware(run)
        check(0<=meta['device']<len(cards) and any(g['name']==result['adapter'] for g in cards),
              'adapter absent from GPU inventory')
        host = dict(cards=cards,adapter=result['adapter'],ordinal=meta['device'],blender=result['blender'],
                    binary=meta['blender_sha256'],drive=meta['drive'])
        check(host==info.setdefault('hardware',host) and result['version']==info.setdefault('version',result['version']),
              'hardware or package version changed between modes')
        dims,grid_hash,recipe = grids(folder,result,mode=='long')
        signature = dict(fixture=fingerprint(result['fixture']),recipe=recipe,values=result['grid_values_sha256'],
                         ptx=result['ptx_sha256'],grids=result['grids_sha256'])
        info['modes'][mode]=signature
        if mode=='long':
            info['recovery']=recovery(result)
            continue
        category = 'formal' if n>=20 else 'smoke'
        ident = dict(run=name,mode=mode,series=category,
                     cohort=fingerprint([host,meta['scripts'],signature['fixture'],n])[:16])
        rows,stats_rows = trials(folder,run,ident,n,dims,grid_hash)
        samples.extend(rows)
        summary.extend(stats_rows)
    if 'plain' in meta['runs'] and 'trace' in meta['runs']:
        check(meta['runs']['plain']['result']==meta['runs']['trace']['result'],'probe changed output')
    return info,samples,summary


def write(path,rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('x',encoding='utf-8-sig',newline='') as stream:
        w = csv.DictWriter(stream,fieldnames=fields or ['run'])
        w.writeheader()
        w.writerows(rows)


def compare(summary):
    wide = {}
    for r in summary:
        key = {k:r[k] for k in ('series','cohort','mode','case','scope','stage','n')}
        line = wide.setdefault(tuple(key.values()),key)
        for q in ('median','p95'):
            line[r['run']+'.'+q+'_ms'] = r[q]
    return list(wide.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs',nargs='+',type=Path)
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--long',action='store_true')
    parser.add_argument('--allow-recipe-change',action='store_true',help='Allow new keys only with identical decoded fields')
    args = parser.parse_args()
    paths = [p.resolve() if p.is_file() else p.resolve()/'summary.json' for p in args.runs]
    out = args.out.resolve()
    if any(out.is_relative_to(p.parent) for p in paths):
        parser.error('Choose a separate new output directory')
    out.mkdir(parents=True,exist_ok=False)
    runs,errors,samples,summary = [],[],[],[]
    for path in paths:
        try:
            info,rows,stages = audit(path)
            check(all(info['run']!=r['run'] for r in runs),'duplicate run label')
            runs.append(info)
            samples.extend(rows)
            summary.extend(stages)
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError,OSError,AttributeError) as exc:
            errors.append(f'{path.parent.name}: {exc}')
    if args.long and not any('recovery' in r for r in runs):
        errors.append('missing long recovery result')
    for kind in ('FIXED','SCENE'):
        signatures = [s for r in runs for m,s in r['modes'].items() if (m=='long')==(kind=='SCENE')]
        for key in ('fixture','values','recipe'):
            if key=='recipe' and args.allow_recipe_change:
                continue
            if len({s[key] for s in signatures})>1:
                errors.append(kind+' inconsistent '+key)
    write(out/'samples.csv',samples)
    write(out/'stages.csv',summary)
    write(out/'comparison.csv',compare(summary))
    report = dict(status='INCOMPLETE' if errors else 'VERIFIED',runs=runs,errors=errors,
                  allow_recipe_change=args.allow_recipe_change, notes=[
                  'Times are ms. Stats exclude index 0. Fewer than 20 repeats are smoke only. Never pool rows across runs.',
                  'Cohorts require identical hardware, scripts, fixture and repeats. CUDA ordinal and model cannot disambiguate identical cards.',
                  'Only plain measures end-to-end performance. Finish poll includes submission. Main and worker overlap.',
                  'Sleep, polling and IPC waits overlap. Response file operations are inside successful or empty receives.',
                  'Worker solve spans are disjoint. Startup wait follows the first send. CUDA initialization is separate.',
                  'Verifies reported hashes and raw timings, not VDB payloads. Long recovery is correctness-only.'])
    with (out/'audit.json').open('x',encoding='utf8') as stream:
        json.dump(report,stream,ensure_ascii=False,indent=2,allow_nan=False)
    print(report['status'],out,len(samples),'samples',len(summary),'stage summaries')
    for issue in errors:
        print(issue)
    return int(bool(errors))


if __name__=='__main__':
    sys.exit(main())
