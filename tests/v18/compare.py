"""Compare two frozen benchmark runs under the same scene and measurement protocol."""
import argparse
import csv
import hashlib
from pathlib import Path

from analyze import read, write, stats


def load(path):
    data = read(path/'audit'/'summary.json')
    proof = read(path/'proof'/'proof.json')
    run = read(path/'run.json')
    assert data['run'] == run and data['status'] == proof['status'] == run['status'] == 'PASS'
    assert run['sha256'] == proof['archive_sha256']
    for file, key in [('trials.csv','trials_sha256'), ('memory.csv.gz','memory_sha256')]:
        assert hashlib.sha256((path/'audit'/file).read_bytes()).hexdigest()==data[key]
    with (path/'audit'/'trials.csv').open(encoding='utf8', newline='') as stream:
        rows = [r for r in csv.DictReader(stream) if int(r['index'])]
    for case in run['cases']:
        for mode in ('cold','hit'):
            group = [r for r in rows if r['case']==case and r['mode']==mode]
            assert [int(r['index']) for r in group]==list(range(1,run['repeats']+1))
            for key in ('first_ms','stable_ms','peak_mib','reused','pre_gpu_pct'):
                if key in data['results'][case][mode]:
                    assert stats(float(r[key]) for r in group)==data['results'][case][mode][key]
    return run, data['results'], proof['studies']


def compare(reference, candidate):
    ref, a, originals = load(reference)
    test, b, proofs = load(candidate)
    assert ref['blender']==test['blender'] and ref['repeats']==test['repeats']>=20
    assert {'single','instances16'} <= set(b) <= set(a)
    assert all(ref['scripts'][k]==v for k,v in test['scripts'].items())
    report = dict(baseline=ref['sha256'], candidate=test['sha256'], samples_per_mode=test['repeats'],
                  results={}, criteria={})
    for case in b:
        left, right = a[case],b[case]
        assert left['stimulus']==right['stimulus'], (case,'different scenes, recipes or grids')
        for field in ('gpu','driver','gpu_index','total_mib','scope','interval_ms'):
            assert left['memory'][field]==right['memory'][field], (case,field)
        assert proofs[case].keys()==originals[case].keys()
        for shot, picture in proofs[case].items():
            for key in ('settings','camera','rgb_sha256','inputs_unchanged','objects','frame'):
                assert picture[key]==originals[case][shot][key], (case,shot,key)
        result = report['results'][case] = dict(matching_stimulus=True,matching_images=len(proofs[case]))
        for mode in ('cold','hit'):
            old, new = left[mode],right[mode]
            assert old['n']==new['n']==ref['repeats']
            entry = result[mode] = {}
            for key, q in [('first_ms','median'), ('first_ms','p95'), ('stable_ms','median'),
                           ('stable_ms','p95'), ('peak_mib','max'), ('pre_gpu_pct','median'),
                           ('pre_temp_c','median'), ('wait_ms','median'), ('poll_ms','median'),
                           ('worker_calc_ms','median'), ('first_submit_ms','median')]:
                if key not in old or key not in new:
                    continue
                x,y = old[key][q], new[key][q]
                entry[key+'_'+q] = dict(before=x, after=y, change_pct=round(100*(y/x-1),3) if x else None)
            if case=='instances16':
                report['criteria'][mode+'_instances16_p95'] = new['stable_ms']['p95'] <= .8*old['stable_ms']['p95']
            if case=='single':
                report['criteria'][mode+'_single_median'] = new['stable_ms']['median'] <= 1.05*old['stable_ms']['median']
            print(case,mode,'first median, stable median and P95 change %',
                  *(entry[k]['change_pct'] for k in ('first_ms_median','stable_ms_median','stable_ms_p95')))
    report['status'] = 'PASS' if all(report['criteria'].values()) else 'FAIL'
    return report


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('candidate', type=Path)
    args = parser.parse_args()
    result = compare(args.reference,args.candidate)
    write(args.candidate/'audit'/'comparison.json',result)
    print(result['status'],result['criteria'])
    raise SystemExit(int(result['status']!='PASS'))
