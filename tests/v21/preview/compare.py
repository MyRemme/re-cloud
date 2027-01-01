"""Join verified T28 audit, wave and optional stalls exports without Blender.

python -B tests/v21/preview/compare.py AUDIT_DIRECTORY --out NEW_DIRECTORY

Input arms in trials/stalls follow the collector. Only wave.json establishes
the comparison direction. Generate all tables before creating the destination.
"""
import argparse
import csv
import json
import math
from pathlib import Path
import re
from statistics import median

ARMS = ('baseline', 'candidate')
MODES = ('cold', 'hit')
STATS = ('median', 'p95', 'maximum')
TIMES = ('first_ms', 'half_change_ms', 'all_change_ms', 'first_final_ms',
         'stable_ms', 'max_poll_ms', 'count', 'old_at_1000ms')
MILESTONES = ('first_ms', 'first_final_ms', 'stable_ms')
MEMORY = ('worker_dedicated', 'blender_dedicated', 'card')
LABELS = dict(single='单云', instances16='16 实例', sea30='30 朵云海', cold='冷启动', hit='命中',
              median='中位', p95='P95', maximum='最大')


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def verified(path):
    data = json.loads(path.read_bytes())
    require(data['status']=='VERIFIED' and not data['errors'] and data['runs'], path.name+' 未通过正式审计')
    return data['runs']


def index_csv(path, arm='arm'):
    data = {}
    with path.open(encoding='utf-8-sig',newline='') as stream:
        for r in csv.DictReader(stream):
            key = (r['run'], r['case'], int(r['level']), r['phase'], r['mode'], int(r['index']), r[arm])
            require(key not in data and None not in r and None not in r.values(), f'{path.name} 行重复或缺列 {key}')
            data[key] = r
    return data


def equal(a,b):
    return a is b if a is None or b is None else math.isclose(float(a),float(b),rel_tol=0,abs_tol=.000051)


def distribution(values):
    # Match audit.py. A partial set is reported as a count, never imputed.
    data = sorted(x for x in values if x is not None)
    if not data or len(data) != len(values):
        return dict.fromkeys(STATS)
    return dict(median=median(data),p95=data[math.ceil(.95*len(data))-1],maximum=data[-1])


def join(key,trial,wave,stall,arm,package,lane):
    require(wave['arm']==arm and wave['package_sha']==package, f'包方向不一致 {key}')
    require(wave['last_keys_sha256']==lane['final_keys_sha256'] and int(wave['slots'])==lane['slots']
            and int(wave['unupdated'])==0, f'云对象或最终网格不一致 {key}')
    for source in (wave,stall):
        if source is None:
            continue
        require(all(trial[k]==source[k] for k in ('start_ns','end_ns')) and
                all(equal(trial[k],source[k]) for k in MILESTONES), f'跨表时间不一致 {key}')
    start,end = int(trial['start_ns']),int(trial['end_ns'])
    require(start<end and equal((end-start)/1e6,trial['stable_ms']), f'总耗时不一致 {key}')
    r = {k:float(wave[k]) for k in (*MILESTONES,'half_change_ms','all_change_ms')}
    r.update(count=int(trial['count']),old_at_1000ms=int(wave['old_at_1000ms']),
             max_poll_ms=float(trial['max_poll_ms']) if trial['max_poll_ms'] else None)
    require(0<r['first_ms']<=r['first_final_ms']<=r['stable_ms'] and
            0<=float(wave['first_change_ms'])<=r['half_change_ms']<=r['all_change_ms']<=r['stable_ms']
            and 0<=r['old_at_1000ms']<=lane['slots'] and r['count']>0, f'换光时间或数量无效 {key}')
    if stall is not None:
        peak = float(stall['peak_ms'])
        require(all(stall[k]==trial[k] for k in ('worker_pid','blender_pid','hits'))
                and int(stall['requests'])==r['count'], f'进程或请求不一致 {key}')
        require(equal(peak,(int(stall['peak_end_ns'])-int(stall['peak_start_ns']))/1e6)
                and (r['max_poll_ms'] is None or equal(peak,r['max_poll_ms'])), f'最长轮询不一致 {key}')
        if r['max_poll_ms'] is None:
            r['max_poll_ms'] = peak
    require((key[3]=='window' and r['max_poll_ms'] is None) or
            (r['max_poll_ms'] is not None and math.isfinite(r['max_poll_ms']) and r['max_poll_ms']>=0),
            f'轮询时间无效 {key}')
    for src in MEMORY:
        samples = int(trial[src+'_samples'])
        value = trial[src+'_peak_bytes']
        require(samples>=0 and (samples>0)==bool(value) and (not value or int(value)>=0), f'显存采样不一致 {key}')
        r[src+'_MiB'] = int(value)/2**20 if value else None
        r[src+'_samples'] = samples
    return r


def summarize(rows, audit, wave, phase, mode, arm, original):
    expected = wave[phase][mode]
    require(len(rows)==expected['n'], '轮数与 wave.json 不一致')
    stats = {k:distribution([r[k] for r in rows]) for k in TIMES}
    for k in (*MILESTONES,'half_change_ms','all_change_ms','old_at_1000ms'):
        value = expected[arm][k]
        require(all(equal(stats[k][q],value[q] if phase=='timed' else value) for q in STATS),
                f'换光统计与 wave.json 不一致 {k}')
    if phase=='timed':
        reference = audit['performance'][mode][original]
        for k in (*MILESTONES,'max_poll_ms'):
            require(all(equal(stats[k][q],reference['times'][k][q]) for q in STATS),
                    f'时间统计与 audit.json 不一致 {k}')
    memory = {}
    for src in MEMORY:
        key = src+'_MiB'
        values = [r[key] for r in rows]
        n = sum(x is not None for x in values)
        stats[key] = distribution(values)
        memory[src+'_n_'+arm] = n
        memory[src+'_samples_'+arm] = sum(r[src+'_samples'] for r in rows)
        status = ''
        if phase=='timed':
            ref = reference['memory'][src]
            require(n==ref['n'] and all(equal(stats[key][q],ref['peak_MiB'][q]) for q in STATS),
                    f'显存统计与 audit.json 不一致 {src}')
            status = ref['status']
        memory[src+'_status_'+arm] = status
    return stats,memory


def compare(runs, wave, trials, waves, stalls=None):
    require(runs.keys()==wave.keys(), '审计批次不一致')
    require(trials.keys()==waves.keys() and (stalls is None or trials.keys()==stalls.keys()),
            '原始行数或配对标识不一致')
    groups = []
    checked = 0
    for run,meta in runs.items():
        require(not re.search(r'[\\/:|\r\n]',run), '批次名无效')
        w = wave[run]
        roles = w['input_arms']
        require(meta['status']=='VERIFIED' and set(roles)==set(roles.values())==set(ARMS)
                and meta['blender']==w['blender'] and meta['repeats']==w['repeats']>=20
                and meta['lanes'].keys()==w['lanes'].keys(), run+' 批次元数据不一致')
        sha = {a:w['packages'][a]['sha256'] for a in ARMS}
        require(len(set(sha.values()))==2 and all(re.fullmatch('[0-9a-f]{64}',sha[a]) and
                sha[a]==meta['packages'][roles[a]] for a in ARMS), run+' SHA-256 不一致')
        for name, lane in meta['lanes'].items():
            case,level = name.rsplit('-',1)
            wl = w['lanes'][name]
            require(lane['status']==wl['status']=='VERIFIED' and lane['grid_fingerprint']==wl['grid_fingerprint']
                    and wl['final_keys_equal'] and bool(lane['window'])==bool(wl['window']), run+' 网格或窗口不一致')
            n = meta['repeats']
            window = int(bool(wl['window']))
            pool,extra = divmod(lane['audited_rows'],4)
            pool -= 1+n+window
            require(not extra and pool>=1 and re.fullmatch(r'[A-Za-z0-9_]+',case), run+' 场景或审计行数无效')
            info = dict(run=run,case=case,level=int(level),baseline_sha=sha['baseline'],
                        candidate_sha=sha['candidate'],baseline_input_arm=roles['baseline'])
            for phase,count in [('warmup',1), ('pool',pool), ('timed',n), ('window',window)]:
                if not count:
                    continue
                for mode in MODES:
                    results, memory = {}, {}
                    for arm in ARMS:
                        rows = []
                        for idx in range(count):
                            key = (run,case,int(level),phase,mode,0 if phase=='warmup' else idx+1,roles[arm])
                            require(key in trials, f'缺少原始行 {key}')
                            rows.append(join(key,trials[key],waves[key],stalls[key] if stalls is not None else None,
                                             arm,sha[arm],wl))
                            checked += 1
                        if phase in ('timed','window'):
                            results[arm],counts = summarize(rows,lane,wl,phase,mode,arm,roles[arm])
                            memory.update(counts)
                    if results:
                        groups.append((dict(**info,phase=phase,mode=mode,pairs=count),results,memory))
    require(checked==len(trials) and groups, '有未归属的原始行')
    return groups


def collect(root):
    stalls = root/'stalls'/'stalls.csv'
    return compare(verified(root/'audit.json'),verified(root/'wave'/'wave.json'),
                   index_csv(root/'trials.csv'),index_csv(root/'wave'/'waves.csv','input_arm'),
                   index_csv(stalls) if stalls.is_file() else None)


def cells(stats,key,q):
    a,b = [stats[arm][key][q] for arm in ARMS]
    delta = b-a if a is not None and b is not None else None
    return a,b,delta,100*delta/a if delta is not None and a else None


def table(groups,memory=False):
    keys = [src+'_MiB' for src in MEMORY] if memory else TIMES
    for info,stats,counts in groups:
        for q in STATS:
            row = dict(**info,statistic=q)
            for key in keys:
                for suffix,value in zip(('baseline','candidate','delta','change_pct'),cells(stats,key,q)):
                    row[key+'_'+suffix] = None if value is None else round(value,6)
            if memory:
                row.update(counts)
            yield row


def display(stats,key,q):
    a,b,d,p = cells(stats,key,q)
    def number(x):
        if x is None:
            return ''
        digits = 3 if key.endswith('_MiB') else 1
        return f'{x:.{digits}f}'.rstrip('0').rstrip('.')
    if a is None and b is None:
        return ''
    change = '' if not d else f' ({p:+.1f}%)' if p is not None else f' ({d:+g})'
    return f'{number(a)}→{number(b)}{change}'


def markdown(groups):
    lines = ['# T28 预览对照','',
             '方向采用换光审计的基线 → 候选。各批次独立统计，括号内为同一统计量的相对变化。基线为零时列绝对差，相等时省略变化。',
             'P95 取最近秩。预热与显存池诊断仅用于核对。实窗为一次 Solid 视口观测，CSV 的三个统计量均为该次读数。','',
             '|批次|场景|档位|基线 SHA|候选 SHA|正式配对|',
             '|---|---|---:|---|---|---:|']
    for info,_,_ in groups:
        if info['phase']=='timed' and info['mode']=='cold':
            case = LABELS.get(info['case'],info['case'])
            lines.append(f"|{info['run']}|{case}|{info['level']}|{info['baseline_sha'][:12]}|{info['candidate_sha'][:12]}|{info['pairs']}|")
    lines += ['', '时间单位为毫秒。首显和首个终档含观测确认，半数与末朵按每朵云首次换光事件计算。旧光为 1 秒时尚未换光的云数。',
              '显存为各轮采样峰值，单位为 MiB。进程列采用 WDDM 专用显存，整卡包含其他进程。可用数按轮计，星号表示审计标记采样受限。轮次不全时统计量留空。']
    for phase,title in [('timed','正式采集'),('window','实窗观测')]:
        data = [r for r in groups if r[0]['phase']==phase]
        if not data:
            continue
        for memory in (False,True):
            cols = (['Worker 专用','可用','Blender 专用','可用','整卡','可用'] if memory else
                    ['首显','半数换光','末朵换光','首个终档','全稳','最长轮询','请求数','旧光'])
            lines += ['', '## '+title+('显存' if memory else '时间与请求'), '',
                      '|批次及档位|缓存|统计|'+'|'.join(cols)+'|','|---|---|---|'+'---:|'*len(cols)]
            for info,stats,counts in data:
                for q in (STATS if phase=='timed' else ('median',)):
                    label = LABELS.get(info['case'],info['case'])
                    row = [f"{info['run']} {label} {info['level']}", LABELS[info['mode']],
                           LABELS[q] if phase=='timed' else '单次']
                    if memory:
                        for src in MEMORY:
                            row.append(display(stats,src+'_MiB',q))
                            row.append('→'.join(str(counts[src+'_n_'+arm])+('＊' if
                                counts[src+'_status_'+arm]=='LIMITED' else '') for arm in ARMS))
                    else:
                        row.extend(display(stats,k,q) for k in TIMES)
                    lines.append('|'+'|'.join(row)+'|')
    return '\n'.join(lines)+'\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('audit',type=Path)
    parser.add_argument('--out','--output',type=Path,required=True)
    args = parser.parse_args()
    groups = collect(args.audit)
    text = markdown(groups)
    files = {'timing.csv':list(table(groups)), 'memory.csv':list(table(groups,True))}
    args.out.mkdir(parents=True,exist_ok=False)
    for name,rows in files.items():
        with (args.out/name).open('x',encoding='utf-8-sig',newline='') as stream:
            writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    (args.out/'summary.md').write_text(text,encoding='utf8')
    print(f'已核对 {len(groups)} 组，输出 timing.csv、memory.csv 和 summary.md')


if __name__=='__main__':
    main()
