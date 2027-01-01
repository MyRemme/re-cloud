"""Export measured data, screenshots and a self-contained Chinese report for offline review."""
import argparse
from html import escape
import hashlib
from pathlib import Path
import shutil

from analyze import read


LABELS = dict(single='单朵云',instances16='16 实例',sea30='30 朵云海',sequence48='48 帧序列')
STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f1f5f7;color:#16334b;font:16px/1.65 system-ui,"Microsoft YaHei",sans-serif}
main{width:min(1120px,94vw);margin:2em auto 5em}header{padding:2.4em;background:#102c44;color:white;border-radius:16px}
header p{margin:.4em auto 0;color:#c0d6e6}h1{font-size:clamp(22px,3vw,36px);letter-spacing:.04em;line-height:1.35;margin:.4em 0}
h2{font-size:21px;margin:1.4em 0 .4em}header small{color:#8ce2d4;letter-spacing:.12em}
nav{margin:1.3em 0;display:flex;flex-wrap:wrap;gap:1em}a{color:#036672;text-underline-offset:.25em}
.note{font-size:14px;color:#455f72}section{background:white;border-radius:14px;padding:1em 1.6em;margin:1em 0}
section h2{margin-top:0}table{font-variant-numeric:tabular-nums;font-size:15px;width:100%;border-collapse:collapse;white-space:nowrap}
th,td{padding:12px 9px;text-align:right;border-bottom:1px solid #dfebed}th:first-child,td:first-child{text-align:left}
thead{color:#4a677a;font-size:14px}.bar{width:28%}.track{height:14px;background:#f1f5f7;border-radius:3px;overflow:hidden}
.track i{display:block;background:#aad6e2;height:100%;position:relative}.track b{display:block;background:#0b7c83;height:100%}
.key{display:inline-block;width:18px;height:10px;margin:0 4px 0 16px}.wrap{overflow-x:auto}.gallery{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
figure{margin:0}figcaption{font-size:14px;margin-bottom:8px;color:#455f72}img{width:100%;border-radius:7px;display:block}
summary{cursor:pointer;font-weight:600;padding-bottom:12px}details+details{margin-top:12px;border-top:1px solid #dfebed;padding-top:12px}
.report>input{accent-color:#0b7c83}.report>label{cursor:pointer;padding:5px 18px 5px 3px}
#hit:checked~.cold,#cold:checked~.hit{display:none}.positive{color:#0b7762}code{overflow-wrap:anywhere;font-size:12px}
@media(max-width:740px){main{margin-top:1em}header,section{padding:1em}.bar{display:none}.gallery{grid-template-columns:1fr}td,th{padding:8px 5px}}
"""


def copy_proofs(base, dest):
    result = read(base/'proof/proof.json')
    assert result['status']=='PASS'
    shutil.copyfile(base/'proof/proof.json',dest/'proof.json')
    output = []
    for name, images in result['studies'].items():
        figures = []
        for state, item in images.items():
            filename = item['file']
            source = base/'proof'/filename
            assert source.parent==base/'proof'
            assert hashlib.sha256(source.read_bytes()).hexdigest()==item['png_sha256']
            shutil.copyfile(source,dest/filename)
            label = {'initial':'转灯前','cold':'转灯后 · 冷启动','hit':'转灯后 · 命中缓存'}.get(state,'第 '+state+' 帧')
            figures.append(f'<figure><figcaption>{label}</figcaption><a href="{filename}" target="_blank">'
                           f'<img alt="{LABELS[name]} {label}" src="{filename}" width="640"></a></figure>')
        detail = '三个帧位' if name=='sequence48' else '冷启动与命中图的 RGB 一致'
        output.append(f'<details open><summary>{LABELS[name]}　{detail}</summary>'
                      f'<div class="gallery">{"".join(figures)}</div></details>')
    return ''.join(output)


def timing(results, mode, comparison):
    peak = max(x[mode]['stable_ms']['p95'] for x in results.values())
    rows = []
    compare_label = '<th>稳定 P95 变化</th>' if comparison else ''
    for name, group in results.items():
        data = group[mode]
        first, stable = data['first_ms'],data['stable_ms']
        median, tail = stable['median'], stable['p95']
        memory = data['peak_mib']['max']
        denominator = 48 if name=='sequence48' else int(data['requests']['median'])
        delta = ''
        if comparison:
            change = comparison['results'][name][mode]['stable_ms_p95']['change_pct']
            color = 'positive' if change < 0 else ''
            delta = f'<td class="{color}">{change:+.1f}%</td>'
        rows.append(f"""<tr><th>{LABELS[name]}</th>
<td>{first['median']:,.1f}</td><td>{first['p95']:,.1f}</td>
<td class="bar"><div class="track"><i style="width:{100*tail/peak:.3f}%"><b style="width:{100*median/tail:.3f}%"></b></i></div></td>
<td>{median:,.1f}</td><td><strong>{tail:,.1f}</strong></td>{delta}
<td>{int(data['reused']['median'])} / {denominator}</td><td>{memory:,.0f}</td></tr>""")
    return f"""<div class="{mode} wrap"><table><thead><tr><th>场景</th><th>首次中位</th><th>首次 P95</th>
<th class="bar">稳定用时</th><th>稳定中位</th><th>稳定 P95</th>{compare_label}<th>复用</th><th>整卡峰值</th>
</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"""


def export(base, dest):
    data = read(base/'audit/summary.json')
    assert data['status']=='PASS' and data['run']==read(base/'run.json')
    dest.mkdir(parents=True,exist_ok=False)
    for p in (base/'audit').glob('*'):
        if p.is_file():
            shutil.copyfile(p,dest/p.name)
    comparison = read(dest/'comparison.json') if (dest/'comparison.json').is_file() else None
    proof = copy_proofs(base,dest)
    run = data['run']
    version = '.'.join(map(str,run['version']))
    groups = data['results']
    info = groups['single']['memory']
    title = 'T14　共享太阳灯优化复测' if comparison else 'T13　预览与烘焙性能基线'
    window = ''
    if (base/'window/report.json').exists():
        gui = read(base/'window/report.json')
        assert gui['archive_sha256']==run['sha256']
        shutil.copyfile(base/'window/report.json', dest/'window.json')
        if gui['status']=='PASS':
            screenshot = base/'window/viewport.png'
            assert hashlib.sha256(screenshot.read_bytes()).hexdigest()==gui['screenshot_sha256']
            shutil.copyfile(screenshot,dest/'viewport.png')
            window = f"""<section><h2>16 实例 · 实体视口复验</h2>
<p>独立窗口单次观察，首个与全部更新后的绘制时间分别为 {gui['first_draw_ms']:,.1f} 和 {gui['stable_draw_ms']:,.1f} 毫秒。
<a href="window.json">事件与网格记录</a>。此项单独计时，不计入表中分位数。</p>
<a href="viewport.png"><img src="viewport.png" alt="实体视口中 16 朵体积云"></a></section>"""
        else:
            window = '<p><a href="window.json">窗口复验受限</a>　'+escape(gui['limitation'])+'</p>'
    links = '<a href="comparison.json">同机对照</a>' if comparison else ''
    cross = base/'crosscheck'
    if (cross/'blocks.json').exists():
        blocks = read(cross/'blocks.json')
        assert blocks['candidate']==run['sha256']
        for filename in ('blocks.csv','blocks-memory.csv.gz'):
            src = cross/filename
            assert hashlib.sha256(src.read_bytes()).hexdigest()==blocks[filename+'_sha256']
            shutil.copyfile(src, dest/filename)
        shutil.copyfile(cross/'blocks.json', dest/'blocks.json')
        links += '<a href="blocks.json">交叉复测</a><a href="blocks.csv">交替测量 CSV</a>'
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>{STYLE}</style><main><header><small>RE-CLOUD　/　{version}　·　{data['samples']} 次计时</small>
<h1>{title}</h1><p>{escape(run['blender'])}　·　{escape(info['gpu'])}　·　驱动 {escape(info['driver'])}</p>
<p>预热一组后，各场景用相同输入测量 {run['repeats']} 组冷启动和命中缓存。</p></header>
<nav><a href="summary.json">汇总与配置</a><a href="trials.csv">逐轮耗时 CSV</a><a href="memory.csv.gz">显存原始采样</a>
<a href="proof.json">图像与机位</a>{links}</nav>
<section class="report"><h2>从操作到可读取新网格</h2>
<input type="radio" name="mode" id="cold" checked><label for="cold">冷启动</label>
<input type="radio" name="mode" id="hit"><label for="hit">命中缓存</label>
<span class="note">用时单位为毫秒 <i class="key" style="background:#0b7c83"></i>中位数
<i class="key" style="background:#aad6e2"></i>P95</span>
{timing(groups,'cold',comparison)}{timing(groups,'hit',comparison)}
<p class="note">三种静态场景统一使用 160 体素，转动太阳灯后按插件返回的间隔轮询。首次指第一朵新云已挂接并刷新依赖图，稳定指所有目标已更新。48 帧序列使用 64 体素，完成后一次挂接。视口绘制与成图耗时另计。</p>
<p class="note">复用列表示预览请求中的缓存命中数或序列的复用帧数。共享实例首次计算后，同轮其余请求也可以命中。
显存单位为 MiB，按 20 毫秒间隔记录每轮计时窗口中整卡最高读数，包含背景应用，短暂峰值可能漏采。</p></section>
<section><h2>原生画面对照</h2><p class="note">可展开各组并点击图片查看原图。Cycles CPU · 640 × 360 · 8 采样 · 种子 13。这些图只用于比较计时样本。</p>
{proof}</section>{window}<p class="note">{escape(run['archive'])}　SHA-256 <code>{run['sha256']}</code></p></main></html>"""
    (dest/'index.html').write_text(html,encoding='utf8',newline='\n')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    export(args.directory,args.output)
