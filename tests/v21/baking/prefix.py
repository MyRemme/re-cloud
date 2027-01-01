"""Offline T29 resume analysis. Keep trace diagnosis separate from plain totals.

python -B tests/v21/baking/prefix.py RUN [RUN ...] --out NEW_DIR
python -B tests/v21/baking/prefix.py FAILED_RUN --incomplete 7 --out NEW_DIAGNOSTIC_DIR

By default each build requires complete 20-repeat plain and trace evidence.
The modes may be in separate directories. A failed run is only accepted by
explicit request. Its completed trace prefix is never pooled with formal runs.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
if __package__:
    from . import audit
else:
    import audit


PARTS = ('gap','dispatch','startup_wait','request_wait','request_read','solve','publish','await_poll',
         'exists','read_text','unlink','replace','receive_other')
DETAILS = ('receive','raw_plan','raw_vdb_read','raw_digest','raw_solve_other','empty_poll',
           'dispatch_overlap','receive_overlap')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def raw(root, meta, mode):
    run = meta['runs'][mode]
    if 'raw' in run:
        return root/run['raw']
    folder = root/meta.get('raw','.')/mode
    return folder if folder.exists() or 'raw' in meta else root/'raw'/mode


def inputs(root, diagnostic):
    meta = audit.read(root/'summary.json')
    require(meta['repeats']==20 and meta['warmups']==1 and meta['clock']=='perf_counter_ns',
            f'{root}: expected 20 repeats and one warmup')
    if diagnostic:
        require(meta['status']=='FAIL' and {'plain','trace'}<=meta['runs'].keys(),
                '--incomplete needs a failed run with complete plain and partial trace')
        plain = meta['runs']['plain']
        folder = raw(root,meta,'plain')
        result = audit.read(folder/'result.json')
        require(result==plain['result'] and result['status']=='PASS','incomplete plain result')
        dims,grid_hash,_ = audit.grids(folder,result,False)
        audit.trials(folder,plain,dict(mode='plain'),20,dims,grid_hash)
        folder = raw(root,meta,'trace')
        audit.grids(folder,result,False)
        rows = lines(folder)
        require(len(rows)>=3*(diagnostic+1),'missing diagnostic rows')
        for j,row in enumerate(rows[:3*(diagnostic+1)]):
            case = tuple(audit.HITS)[j%3]
            require((row['index'],row['case'],row['frames'],row['reused'])==(j//3,case,48,audit.HITS[case])
                    and row['grids_sha256']==grid_hash,'diagnostic row order or grids')
            if case=='resume':
                audit.trace(folder,row,dims)
        host = [audit.hardware(plain),meta['device'],meta['blender_sha256'],meta['drive']]
    else:
        info,_,_ = audit.audit(root/'summary.json')
        host = info['hardware']
        mode = next((m for m in ('plain','trace') if m in meta['runs']),None)
        require(mode,f'{root}: no timing evidence')
        result = meta['runs'][mode]['result']
    identity = dict(version='.'.join(map(str,result['version'])),sha256=meta['sha256'],
                    status='incomplete' if diagnostic else 'complete')
    cohort = audit.fingerprint([host,meta['scripts'],result['fixture'],result['grid_values_sha256']])
    return identity,cohort,result,meta


def lines(folder):
    return [json.loads(line) for line in (folder/'rows.jsonl').read_bytes().splitlines()]


def prefix(folder, row, ident):
    base = f"resume-{row['index']:03d}"
    m,w = [audit.read(folder/f'{base}-{side}.json') for side in ('main','worker')]
    begin,end = m['send'][0][0],m['receive'][15][1]
    require(row['start_ns']<=begin<end<=row['end_ns'] and w['pid']==row['pid'],'trace identity or clock')
    io = [x for x in m['response_io'] if begin<=x[1]<=x[2]<=end]
    empty = [(u,v) for name,u,v in m['spans'] if name=='empty_poll' and begin<=u<=v<=end]
    evidence = dict(**ident,pid=w['pid'],send=m['send'][:16],requests=w['requests'][:16],
                    receive=m['receive'][:16],response_io=io,empty_poll=empty)
    prev = begin
    ns = Counter()
    for j,(send,req,reply) in enumerate(zip(evidence['send'],evidence['requests'],evidence['receive'],strict=True)):
        a,b,token,batch = send
        c,d,returned,hits = reply
        require(token==returned==j and batch==hits==1 and prev<=a<=b<=c<=d,'expected one hit per request')
        accepted,parsed,solved,published = (req[k] for k in ('accepted','parsed','solved','published'))
        require(a<=accepted<=parsed<=solved<=published and solved<=d,'worker clock order')
        # Give the two main calls priority at cross-process boundaries. A worker
        # can accept before flush returns or finish rename after the parent polls.
        x,y,z,t = [min(c,max(b,q)) for q in (accepted,parsed,solved,published)]
        ns['gap'] += a-prev
        ns['dispatch'] += b-a
        ns['startup_wait' if j==0 else 'request_wait'] += x-b
        ns['request_read'] += y-x
        ns['solve'] += z-y
        ns['publish'] += t-z
        ns['await_poll'] += c-t
        ns['dispatch_overlap'] += max(0,min(b,published)-accepted)
        ns['receive_overlap'] += max(0,published-max(c,accepted))
        ns['receive'] += d-c
        ns['receive_other'] += d-c
        operations = [(op,u,v) for op,u,v in io if c<=u<=v<=d]
        names = [op for op,_,_ in operations]
        require(names in (['exists','read_text','unlink'],['exists','read_text','replace']),
                'unexpected successful receive operations')
        cursor = c
        for op,u,v in operations:
            require(cursor<=u,'overlapping receive operations')
            ns[op] += v-u
            ns['receive_other'] -= v-u
            cursor = v
        names = [name for name,*_ in req['spans']]
        require(all(names.count(k)==1 for k in ('plan','vdb_read','digest')) and
                not any(k.startswith('cuda_') or k=='vdb_write' for k in names),'unexpected reuse path')
        ns['raw_solve_other'] += solved-parsed
        for name,u,v,_ in req['spans']:
            if name in ('plan','vdb_read','digest'):
                ns['raw_'+name] += v-u
                ns['raw_solve_other'] -= v-u
        prev = d
    ns['empty_poll'] = sum(v-u for u,v in empty)
    ns['prefix'] = end-begin
    require(sum(ns[k] for k in PARTS)==ns['prefix'] and min(ns.values())>=0,'prefix breakdown')
    result = dict(**ident,first_dispatch_ns=begin,received_16_ns=end,empty_polls=len(empty),
                  **{k+'_ms':ns[k]/1e6 for k in ('prefix',*PARTS,*DETAILS)})
    return result,evidence


def collect(roots, diagnostic):
    builds = {}
    for root in roots:
        ident,cohort,result,meta = inputs(root,diagnostic)
        group = builds.setdefault(ident['sha256'],dict(ident=ident,cohort=cohort,result=result,paths={}))
        require(group['cohort']==cohort and group['result']==result,'incompatible plain/trace data')
        for mode in ('plain','trace'):
            if mode in meta['runs']:
                require(mode not in group['paths'],f'duplicate {mode} mode for {ident["version"]}')
                group['paths'][mode] = raw(root,meta,mode)
    require(len({g['cohort'] for g in builds.values()})==1,'different hardware, scripts, fixture or decoded values')
    rounds,summary,raw_rows,pairs,counts = [],[],[],[],[]
    for g in builds.values():
        ident,paths = g['ident'],g['paths']
        require(set(paths)=={'plain','trace'},f'missing plain or trace for {ident["version"]}')
        plain = {(r['index'],r['case']):r['ms']['total'] for r in lines(paths['plain'])}
        comparisons = []
        for i in range(1,21):
            cold,resume = plain[i,'cold'],plain[i,'resume']
            comparisons.append(dict(**ident,index=i,cold_ms=cold,resume_ms=resume,
                                    delta_ms=resume-cold,slower=int(resume>cold)))
        pairs.extend(comparisons)
        counts.append(dict(**ident,plain_pairs=len(comparisons),slower=sum(r['slower'] for r in comparisons)))
        rows = lines(paths['trace'])
        group = []
        for i in range(1,(diagnostic or 20)+1):
            row = rows[i*3+2]
            require(row['case']=='resume' and row['index']==i,'resume row mismatch')
            one,evidence = prefix(paths['trace'],row,dict(**ident,index=i))
            group.append(one)
            raw_rows.append(evidence)
        rounds.extend(group)
        for stage in ('prefix',*PARTS,*DETAILS):
            values = audit.stats([r[stage+'_ms'] for r in group])
            role = 'total' if stage=='prefix' else 'part' if stage in PARTS else 'detail'
            summary.append(dict(**ident,stage=stage,role=role,n=values['n'],
                                median_ms=values['median'],p95_ms=values['p95']))
    return rounds,summary,raw_rows,pairs,counts


def main():
    p = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('runs',type=Path,nargs='+')
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--incomplete',type=int,metavar='N',help='diagnostic only, first N complete trace rounds of one failed run')
    args = p.parse_args()
    roots = [d.resolve() for d in args.runs]
    out = args.out.resolve()
    if args.incomplete is not None and (not 1<=args.incomplete<20 or len(roots)!=1):
        p.error('diagnostics require one failed run and 1 to 19 trace rounds')
    if out.exists() or any(out.is_relative_to(d) for d in roots):
        p.error('choose a new output folder outside the runs')
    try:
        rounds,summary,evidence,pairs,counts = collect(roots,args.incomplete)
    except (ValueError,KeyError,TypeError,ArithmeticError,IndexError,OSError,AttributeError) as exc:
        p.error(f'invalid evidence: {exc}')
    out.mkdir(parents=True,exist_ok=False)
    for name,rows in [('rounds',rounds),('summary',summary),('plain_pairs',pairs),('plain',counts)]:
        audit.write(out/(name+'.csv'),rows)
    with (out/'raw.jsonl').open('x',encoding='utf8') as f:
        for item in evidence:
            f.write(json.dumps(item,separators=(',',':'))+'\n')
    report = dict(status=rounds[0]['status'],trace_repeats=args.incomplete or 20,plain=counts,notes=[
        'Trace starts at dispatch 1 and ends at completed receive 16. Warmups excluded. P95 uses nearest rank.',
        'Only part rows sum to each round total. Medians and quantiles are computed independently.',
        'Dispatch and successful receive take precedence over overlapping worker timestamps. Raw clocks retained in ns.',
        'Startup wait follows dispatch 1. Await poll includes delays to a successful receive, including retries.',
        'Receive parts count successful calls only. Empty polls and raw solve details overlap other stages.',
        'Plain compares whole 48-frame totals paired by index. An incomplete run remains diagnostic only.'])
    (out/'prefix.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report['status'],out,len(rounds),'trace rounds',counts)


if __name__=='__main__':
    main()
