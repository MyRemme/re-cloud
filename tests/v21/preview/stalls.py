"""Offline T28c interval audit. Reads only timing.json and its adjacent result.json.

python -B tests/v21/preview/stalls.py RUN [RUN ...] --out NEW_DIRECTORY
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


STAGES = ('submit','receive','assign','cached_grids')
WORKER = ('accepted_ns','parsed_ns','solved_ns','written_ns','published_ns')


def check(test, label):
    if not test:
        raise ValueError(label)


def ms(ns):
    return round(ns/1e6,6) if ns is not None else None


def bounds(item):
    return item['start_ns'],item['end_ns']


def width(item):
    return item['end_ns']-item['start_ns']


def coverage(items, lo, hi):
    """Union of intervals intersecting [lo,hi], even for nested timings."""
    cursor, total = lo,0
    for begin,end in sorted(bounds(item) for item in items if item['end_ns']>lo and item['start_ns']<hi):
        total += max(0,min(hi,end)-max(begin,cursor))
        cursor = max(cursor,end)
    return total


def peak(intervals, *, cutoff=None, through=None):
    polls = intervals['poll']
    spans = [(i,p['start_ns'],min(p['end_ns'],cutoff) if cutoff is not None else p['end_ns'])
             for i,p in enumerate(polls) if (through is None or i<=through)
             and (cutoff is None or p['start_ns']<cutoff)]
    if not spans:
        return {}
    i,a,b = max(spans,key=lambda entry:entry[2]-entry[1])
    result = dict(index=i,start_ns=a,end_ns=b,ms=ms(b-a))
    covered = []
    for name in STAGES:
        if name in intervals:
            result[name+'_ms'] = ms(coverage(intervals[name],a,b))
            covered.extend(intervals[name])
        else:
            result[name+'_ms'] = None
    result['unclassified_ms'] = ms(b-a-coverage(covered,a,b))
    return result


def views(intervals, cutoff):
    updates = intervals['view_update']
    if not updates:
        return {}
    a,b = updates[0]['start_ns'],updates[-1]['end_ns']
    return dict(view_count=len(updates),view_total_ms=ms(coverage(updates,a,b)),
                view_longest_ms=ms(max(map(width,updates))),
                view_to_first_ms=ms(coverage(updates,a,cutoff)),
                graph_lookup_max_ms=ms(max(v['graph_ready_ns']-v['end_ns'] for v in updates)))


def gaps(intervals):
    polls = intervals['poll']
    if len(polls)<2:
        return {}
    pairs = list(zip(polls,polls[1:]))
    i = max(range(len(pairs)),key=lambda j:pairs[j][1]['start_ns']-pairs[j][0]['end_ns'])
    prev,nxt = pairs[i]
    a,b = prev['end_ns'],nxt['start_ns']
    result = dict(gap_after_poll=i,gap_start_ns=a,gap_end_ns=b,gap_ms=ms(b-a),
                  gap_requested_ms=ms(prev['delay_s']*1e9) if prev.get('delay_s') is not None else None,
                  period_max_ms=ms(max(q['start_ns']-p['start_ns'] for p,q in pairs)))
    for stage in ('observe','view_update','sleep'):
        result['gap_'+stage+'_ms'] = ms(coverage(intervals[stage],a,b)) if intervals[stage] else None
    result['gap_unclassified_ms'] = ms(b-a-coverage(intervals['observe']+intervals['sleep'],a,b))
    return result


def headers(ident, intervals, details, flags):
    if ident['phase']!='pool':
        return {}
    if 'cached_grids' not in intervals:
        return dict(cache_status='NOT_INSTRUMENTED')
    entries = intervals['cached_grids']
    for i,e in enumerate(entries):
        problems = []
        if e['result'] is not True:
            problems.append('miss' if e['result'] is False else 'exception')
        if any(e.get(k) is None for k in ('slot','object','scene_uid','object_uid')):
            problems.append('unknown_recipient')
        if problems:
            flags.append(dict(**ident,check=i,issues=problems))
        details.append(dict(**ident,check=i,**e,elapsed_ms=ms(width(e)),issues=','.join(problems)))
    return dict(cache_status='RECORDED',cache_count=len(entries),
                cache_total_ms=ms(coverage(entries,0,sys.maxsize)),
                cache_longest_ms=ms(max(map(width,entries),default=None)),
                cache_false=sum(e['result'] is False for e in entries),
                cache_exception=sum(e['result'] is None for e in entries))


def messages(ident, trace, row, worker, details, flags):
    iv = trace['intervals']
    sent = iv['submit']
    received = [s for s in iv['receive'] if s['request'] is not None]
    n = row['count']
    check(n==len(row['requests'])==len(sent)==len(received)>0,'IPC message count')
    result = dict(requests=n,empty_receives=len(iv['receive'])-n,hits=row['hits'])
    stages = None
    if ident['phase']=='pool':
        result['worker_status'] = (worker or {}).get('status','UNAVAILABLE')
        if result['worker_status']=='RECORDED':
            stages = trace['worker_requests']
            check(worker['pid']==row['worker_pid'] and len(stages)==n,'diagnostic worker PID or count')
        else:
            flags.append(dict(**ident,issues=['worker_unavailable'],reason=(worker or {}).get('reason')))
    elapsed = []
    for i,(submit,reply,request) in enumerate(zip(sent,received,row['requests'])):
        a,b = bounds(submit)
        c,d = bounds(reply)
        check(i==submit['request']==reply['request'] and a<=b<=c<=d,'IPC pairing')
        check(round((a-trace['start_ns'])/1e6,4)==request['submit_ms'] and
              round((d-trace['start_ns'])/1e6,4)<=request['received_ms'],'IPC timestamps')
        elapsed.append(d-a)
        item = dict(**ident,request=i,key=request['key'],request_level=max(request['dims']),hit=request['hit'],
                    submit_start_ns=a,submit_end_ns=b,receive_start_ns=c,receive_end_ns=d,
                    submit_ms=ms(b-a),between_calls_ms=ms(c-b),receive_ms=ms(d-c),submit_to_receive_ms=ms(d-a))
        if 'ipc' in iv:
            check(ident['phase']=='pool','unexpected IPC instrumentation')
            events = [v for v in iv['ipc'] if v['request']==i]
            dispatch = [v for v in events if v['end_ns']<=b]
            launch = 'worker_start' if i==0 and row['mode']=='cold' else 'worker_check'
            check([v['stage'] for v in dispatch]==[launch,'request_write','pipe_write','pipe_flush'],
                  'unexpected send operations')
            check(all(a<=v['start_ns']<=v['end_ns']<=d for v in events),'IPC interval')
            check(any(v['stage'] in ('response_replace','response_unlink') for v in events),
                  'missing response retirement')
            for op in (launch,'request_write','pipe_write','pipe_flush',
                       'response_exists','response_read','response_unlink','response_replace'):
                pieces = [v for v in events if v['stage']==op]
                if not pieces and op in ('response_unlink','response_replace'):
                    continue
                check(pieces, 'missing '+op)
                item[op+'_ms'] = ms(sum(width(v) for v in pieces))
                if op.startswith('response_'):
                    item[op+'_last_poll_ms'] = ms(coverage(pieces,c,d))
            item['submit_other_ms'] = ms(b-a-coverage(dispatch,a,b))
            item['receive_other_ms'] = ms(d-c-coverage(events,c,d))
        if stages is not None:
            stamps = stages[i]
            accepted,parsed,solved,written,published = [stamps[k] for k in WORKER]
            check(a<=accepted<=parsed<=solved<=written<=published and solved<=d,'worker timestamp order')
            item.update(**stamps,submit_end_to_accepted_ms=ms(accepted-b),worker_read_ms=ms(parsed-accepted),
                        worker_solve_ms=ms(solved-parsed),worker_write_ms=ms(written-solved),
                        worker_rename_ms=ms(published-written),published_to_receive_start_ms=ms(c-published))
        details.append(item)
    result.update(first_submit_to_receive_ms=ms(elapsed[0]),max_submit_to_receive_ms=ms(max(elapsed)),
                  median_submit_to_receive_ms=ms(statistics.median(elapsed)),slowest_request=elapsed.index(max(elapsed)))
    return result


def analyze(ident, trace, row, worker, requests, cache, flags):
    check(all(trace[k]==row[k] for k in ('start_ns','end_ns','mode','worker_pid','blender_pid')),
          'timing and result identity')
    iv = trace['intervals']
    check(ident['phase']=='pool' or 'cached_grids' not in iv,'unexpected header probe')
    check(iv['poll'] and iv['assign'] and iv['observe'],'missing intervals')
    for name,items in iv.items():
        check(all(t['start_ns']<=t['end_ns'] for t in items) and
              all(a['end_ns']<=b['start_ns'] for a,b in zip(items,items[1:])), 'unordered '+name)
    polls = iv['poll']
    first = iv['assign'][0]
    cutoff = first['start_ns']
    attach_index = next((i for i,p in enumerate(polls)
                        if p['start_ns']<=cutoff<=first['end_ns']<=p['end_ns']),None)
    check(attach_index is not None,'first assignment outside polls')
    result = dict(**ident,blender_pid=row['blender_pid'],worker_pid=row['worker_pid'],polls=len(polls),
                  start_ns=row['start_ns'],end_ns=row['end_ns'],first_ms=row['first_ms'],
                  first_final_ms=row['first_final_ms'],stable_ms=row['stable_ms'],assignments=len(iv['assign']),
                  trigger_ms=ms(width(iv['trigger'][0])),
                  first_assign_poll=attach_index,first_assign_start_ms=ms(cutoff-trace['start_ns']),
                  first_assign_end_ms=ms(first['end_ns']-trace['start_ns']),
                  observe_longest_ms=ms(max(map(width,iv['observe']))))
    longest = peak(iv)
    for key in ('start_ns','end_ns'):
        check(trace['longest_poll'][key]==longest[key],'peak poll timestamp')
    if ident['phase']!='window':
        check(len(polls)==row['polls'] and math.isclose(row['max_poll_ms'],longest['ms'],abs_tol=.000051),
              'poll count or maximum')
    for prefix,values in [('peak',longest), ('pre_assign',peak(iv,cutoff=cutoff)),
                          ('through_first',peak(iv,through=attach_index))]:
        result.update({prefix+'_'+k:v for k,v in values.items()})
    result.update(views(iv,trace['start_ns']+round(row['first_ms']*1e6)))
    result.update(gaps(iv))
    result.update(messages(ident,trace,row,worker,requests,flags))
    result.update(headers(ident,iv,cache,flags))
    return result


def read(path, hashes, root):
    raw = path.read_bytes()
    hashes[path.relative_to(root).as_posix()] = hashlib.sha256(raw).hexdigest()
    return json.loads(raw)


def csv_file(path, rows, required=()):
    columns = dict.fromkeys(field for row in rows for field in row)
    for field in required:
        columns.setdefault(field,None)
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(columns))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs',nargs='+',type=Path)
    parser.add_argument('--out',required=True,type=Path)
    args = parser.parse_args()
    roots = [p.resolve() for p in args.runs]
    out = args.out.resolve()
    if len({p.name for p in roots})!=len(roots) or any(root==out or root in out.parents for root in roots):
        parser.error('Use distinct run names and a separate new output directory')
    out.mkdir(parents=True,exist_ok=False)
    rows,requests,cache,flags,errors = [],[],[],[],[]
    hashes = {}
    for root in roots:
        files = hashes[root.name] = {}
        folders = sorted({p.parent for name in ('result.json','timing.json') for p in root.glob('*/*/*/'+name)})
        if not folders:
            errors.append(dict(run=root.name,reason='No pairs'))
        for folder in folders:
            try:
                t = read(folder/'timing.json',files,root)
                r = read(folder/'result.json',files,root)
                name = f"{t['phase']}-{t['index']:03d}"
                check(folder==root/t['arm']/f"{t['case']}-{t['level']}"/name,'directory identity')
                check(t['clock']=='perf_counter_ns' and r['status']=='PASS','result or clock')
                check([w['mode'] for w in t['rows']]==[w['mode'] for w in r['rows']]==['cold','hit'],'mode pair')
                details,checks,notes = [],[],[]
                pair = []
                for trace,row in zip(t['rows'],r['rows']):
                    ident = dict(run=root.name,phase=t['phase'],arm=t['arm'],case=t['case'],
                                 level=t['level'],index=t['index'],mode=row['mode'])
                    pair.append(analyze(ident,trace,row,t.get('worker'),details,checks,notes))
                rows.extend(pair)
                requests.extend(details)
                cache.extend(checks)
                flags.extend(notes)
            except (OSError,KeyError,ValueError,TypeError,IndexError) as exc:
                errors.append(dict(run=root.name,folder=folder.relative_to(root).as_posix(),reason=str(exc)))
    csv_file(out/'stalls.csv',rows,('run','worker_status','cache_status','cache_count','cache_total_ms',
                                   'cache_longest_ms','cache_false','cache_exception','view_total_ms'))
    csv_file(out/'requests.csv',requests,('run',*WORKER,'worker_read_ms','worker_solve_ms',
                                        'worker_write_ms','worker_rename_ms'))
    csv_file(out/'cache.csv',cache,('run','phase','arm','case','level','index','mode','check','slot','object',
                                   'scene_uid','object_uid','key','result','start_ns','end_ns','elapsed_ms','issues'))
    measured = sum(r.get('cache_status')=='RECORDED' for r in rows)
    report = dict(status='INCOMPLETE' if errors else 'VERIFIED',rows=len(rows),requests=len(requests),
                  phase_counts=dict(Counter(r['phase'] for r in rows)),header_probe_rows=measured,
                  observed_header_checks=len(cache) if measured else None,
                  anomalies=flags,errors=errors,source_sha256=hashes,notes=[
                      'Validates found pairs, not the completeness of a full benchmark. No timing inference from smoke runs.',
                      'All indices are zero-based except the original trial index. Timestamps are absolute perf_counter_ns.',
                      'peak is the longest poll. pre_assign clips the current poll at the first assign call.',
                      'through_first includes the entire first assignment poll. first_ms is evaluated visibility or a GUI draw.',
                      'Stage values are independent interval unions. Unclassified excludes the union of known stages.',
                      'Missing cache instrumentation is blank. Its work remains unclassified, including in early pool runs.',
                      'Trigger includes lamp rotation and initial view update. Subsequent explicit view updates are inside observation.',
                      'Poll gaps include observation and sleep. Do not sum nested columns.',
                      'Submit-to-receive includes both calls. Worker and main timings overlap. Handoff gaps are signed.',
                      'Only pool workers report read, solve including CUDA setup, write and rename. These are host times.'])
    with (out/'report.json').open('x',encoding='utf8') as stream:
        json.dump(report,stream,indent=2,ensure_ascii=False)
    print(report['status'],len(rows),'rows',len(requests),'requests',report['observed_header_checks'],'header checks',out)
    for issue in errors:
        print(issue)
    return int(bool(errors))


if __name__=='__main__':
    sys.exit(main())
