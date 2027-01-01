"""Compare local receipt costs in private test directories. No add-on data involved.

One response at a time, alternating method order. Treat the results as a file
operation probe only. T29 uses the real worker for complete sequence timings.
"""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics
import tempfile
from time import perf_counter_ns as clock


def run(root, mode, trial):
    # Match the worker's publication step. A later response cannot be
    # published until after a new request is dispatched.
    folder=root/mode
    folder.mkdir(exist_ok=True)
    tmp,done,used = (folder/k for k in ('pending','done.json','received'))
    assert (mode=='recycle' or not tmp.exists()) and not done.exists()
    value=dict(sequence=trial, path='Preview_'+'a'*20+'.vdb', payload='x'*340)
    payload=json.dumps(value)
    begin=clock()
    tmp.write_text(payload,encoding='utf8')
    written=clock()
    tmp.replace(done)
    published=clock()
    assert done.exists()
    result=json.loads(done.read_text(encoding='utf8'))
    read=clock()
    if mode=='unlink':
        done.unlink()
    else:
        done.replace(used if mode=='replace' else tmp)
    end=clock()
    assert not done.exists() and value==result
    assert tmp.exists()==(mode=='recycle')
    if mode=='recycle':
        assert json.loads(tmp.read_text(encoding='utf8'))==result
    if mode=='replace':
        assert json.loads(used.read_text(encoding='utf8'))==result
    return dict(index=trial,mode=mode,write_ms=(written-begin)/1e6,publish_ms=(published-written)/1e6,
                read_ms=(read-published)/1e6,retire_ms=(end-read)/1e6,total_ms=(end-begin)/1e6)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    p.add_argument('--repeats',type=int,default=60)
    args=p.parse_args()
    assert __debug__ and args.repeats>=20
    args.output.mkdir(exist_ok=False)
    rows=[]
    modes=['unlink','replace','recycle']
    with tempfile.TemporaryDirectory(dir=args.output) as dest:
        for i in range(args.repeats+1):
            order=modes[i%3:]+modes[:i%3]
            for mode in order[::1 if i%2 else -1]:
                rows.append(run(Path(dest),mode,i))
    with (args.output/'times.csv').open('x',newline='',encoding='utf8') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for mode in modes:
        group=sorted(r['retire_ms'] for r in rows if r['mode']==mode and r['index'])
        print(mode,len(group),statistics.median(group),group[math.ceil(len(group)*.95)-1],max(group))


if __name__=='__main__':
    main()
