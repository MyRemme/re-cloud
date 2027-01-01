"""Headless checks of panel bindings and the actual timer callback with Blender RNA."""
from pathlib import Path
import json
import sys
import tempfile
import time
from types import SimpleNamespace

import bpy
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a

ctx=bpy.context
sc=ctx.scene
act=lambda code:a.run(ctx,code)
j=a.sequence.job

class Layout:
    def __init__(self):
        self.text=[]
        self.operators=[]
        self.menus=[]
        self.props=[]
    def menu(self,identifier,**kwargs):
        assert identifier == 'AC_MT_devices' and kwargs['text'].startswith('CUDA ')
        self.menus.append(identifier)
    def panel(self,*args,**kwargs):
        return self,self
    def box(self,*args,**kwargs):
        return self
    row=column=grid_flow=box
    def prop(self,obj,name,**kwargs):
        assert obj.bl_rna.properties.get(name) is not None,name
        self.props.append(name)
    def label(self,**kwargs):
        self.text.append(kwargs['text'])
    def template_curve_mapping(self,node,name,**kwargs):
        assert getattr(node,name) is not None
    def template_icon_view(self,obj,name,**kwargs):
        self.prop(obj,name)
    def progress(self,**kwargs):
        assert 0<=kwargs['factor']<=1
        self.text.append(kwargs['text'])
    def operator(self,op,**kwargs):
        assert op=='aurelia.cloud'
        item=SimpleNamespace()
        self.operators.append(item)
        return item

def draw(*expected):
    lay=Layout()
    a.AC_PT_main.draw(SimpleNamespace(layout=lay),ctx)
    assert lay.menus == ([] if a.sequence.job.active else ['AC_MT_devices'])
    assert set(expected).issubset({item.action for item in lay.operators}),expected
    return lay

def wait():
    deadline=time.monotonic()+45
    while j.active:
        assert time.monotonic()<deadline
        draw('SEQ_CANCEL')
        delay=j.callback()
        if delay is None:break
        time.sleep(min(.004,delay))
    assert not j.active and j.worker.proc is None

def run(td):
    sc.ac_cloud.folder=td
    sc.ac_cloud.preview='96'
    sc.ac_live=False
    sc.ac_open_sea=sc.ac_open_bool=sc.ac_open_cache=True
    draw('NEW','CACHE_SCAN','SEA_GENERATE','BATCH_CHECK','BATCH_EXPORT')
    act('NEW')
    ob=ctx.object
    p=ob.ac_cloud
    act('ART_盛夏积云')
    act('FX_GRAPH')
    act('FX_ADD')
    p.seq_res='96'
    p.end=5
    for mode in ('FIXED','SCENE','DEFORM'):
        p.seq_sample=mode
        layout=draw('SEQ_START','SEQ_LOAD','SEQ_ESTIMATE','SEQ_STILL')
        assert 'seq_sample' in layout.props
        if mode=='DEFORM':assert any('模型云' in text for text in layout.text)
    p.seq_sample='SCENE'
    act('SEQ_START')
    wait()
    assert ob.data.is_sequence,j.status
    act('CACHE_SCAN')
    layout=draw('PREVIEW','CACHE_SCAN')
    assert any('5 帧' in text and '序列' in text for text in layout.text)
    act('PREVIEW')
    j.start(ctx,ob,loading=True)
    wait()
    assert ob.data.is_sequence and j.hits==5,j.status
    act('PREVIEW')
    p.curve_tree.nodes.remove(p.curve_tree.nodes['密度'])
    layout=draw('FX_HEIGHT')
    assert any('曲线节点缺失' in text for text in layout.text)
    act('FX_HEIGHT')
    draw('FX_GRAPH')
    act('SEQ_START')
    a.sequence.before_load()
    assert not j.active and j.samples is None and j.worker.proc is None
    print('PANEL AND TIMER PASS',flush=True)
    (here/'ui_report.json').write_text(json.dumps(dict(status='PASS',modes=3,frames=5,headless=True)))

a.register()
try:
    with tempfile.TemporaryDirectory() as td:run(td)
finally:
    a.unregister()
