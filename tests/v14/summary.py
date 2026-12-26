"""Compare pooled values from two reversed run orders, omitting each cold frame."""
from pathlib import Path
import statistics,json,hashlib,zipfile
here=Path(__file__).resolve().parent
root=here.parents[1]
def read(stem):
    return json.loads((here/(stem+'.json')).read_text(encoding='utf8'))
def column(version,key):
    trials=[read(f'bench_{version}_{suffix}')[key] for suffix in ('a','b')]
    assert trials[0]['hash']==trials[1]['hash']
    ms=statistics.median([v for t in trials for v in t['runs'][1:]])
    return ms,' × '.join(map(str,trials[0]['dims'])),trials[0]['hash']
rows=[]
for size in (96,160,256,320):
    old,dims,fields=column('130','static'+str(size))
    cur,dims2,fields2=column('140','static'+str(size))
    wind,grid,_=column('140','wind'+str(size))
    assert fields==fields2 and dims==dims2
    rows.append(f'| {size} | {dims} | {old:.2f} | {cur:.2f} | {(cur/old-1)*100:+.1f}% | {grid} | {wind:.2f} |')
print(*rows,sep='\n')
for name in ('regr_v12_report','verify_v13_report'):
    assert read(name)['failed']==0
for name in ('animation_report','zip_report','gui_report'):
    assert read(name)['status']=='PASS'
archive=root/'re_cloud_1.4.0.zip'
with zipfile.ZipFile(archive) as z:
    assert len(z.namelist())==60 and z.testzip() is None
    assert all(z.read(n)==(root/n).read_bytes() for n in z.namelist())
print('zip',hashlib.sha256(archive.read_bytes()).hexdigest())
(here/'performance.md').write_text('''# 1.4.0 性能与一致性

Windows x64，Blender 5.2.2 LTS，RTX 4060 Laptop 8 GB。分别解压两个 ZIP 到临时目录。使用默认 Peak_0，先测 1.3 再测 1.4，第二轮次序相反。每轮每档运行九次，去掉首轮冷启动后取合计十六个样本的中位数，表中时间单位为毫秒。

测量从调用 bake 到 VDB 落盘。保持 CUDA 上下文，强制重算，包含密度、光照、量化和文件写入，不含界面、场景评估、规划、启动子进程或最终渲染。风场组逐帧前进，形态改变会影响网格比例和体素数，不能直接据此推断算法加速比。

| 长边 | 静态网格 | 1.3 静态 | 1.4 静态 | 耗时变化 | 风场网格 | 1.4 风场 |
| --- | --- | ---: | ---: | ---: | --- | ---: |
'''+'\n'.join(rows)+'''

逐档读回 density 和 sunlight 浮点数组，两个版本的静态网格尺寸和两通道摘要均一致。适用范围为以上测试云型与设置。不同显卡功耗、驱动、磁盘占用和场景复杂度会影响结果。

原始数据保存在 bench_130_a.json、bench_130_b.json、bench_140_a.json、bench_140_b.json。benchmark.py 的 --baseline 选择原始 1.3 安装包。
''',encoding='utf8')
