"""Reopen all four saved shots without re-cloud. Recolor the 1.5 demo in memory."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zipfile

import bpy

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0,str(here.parent))
import package

parser = argparse.ArgumentParser(description=__doc__)
package.add_arguments(parser)
target = package.candidate(parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else []))
out = root/'Studio16'
ctx = bpy.context
result = dict(**target.report(), studies={})


def load(path):
    assert bpy.ops.wm.open_mainfile(filepath=str(path),load_ui=False,use_scripts=False)=={'FINISHED'}


def clouds():
    return [o for o in ctx.scene.objects if o.type=='VOLUME']


def check(data):
    data.grids.load()
    assert not data.grids.error_message
    assert {g.name for g in data.grids}=={'density','sunlight'}


def snapshot():
    return {o.name:(o.data.filepath,tuple(tuple(row) for row in o.matrix_world)) for o in clouds()}


for key in ('Ember','Azure','Lilac','Jade'):
    load(out/(key+'_base.blend'))
    assert not hasattr(bpy.types.Object,'ac_cloud')
    src = snapshot()
    assert all(len(ob.active_material.node_tree.nodes)==9 for ob in clouds())
    load(out/(key+'.blend'))
    assert not hasattr(bpy.types.Object,'ac_cloud')
    assert snapshot()==src
    obs = clouds()
    volumes = {o.data for o in obs}
    for v in volumes:
        assert v.filepath.startswith('//') and Path(bpy.path.abspath(v.filepath)).resolve().is_relative_to(out)
        check(v)
    for ob in obs:
        nodes = ob.active_material.node_tree.nodes
        assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Air']
    result['studies'][key] = dict(objects=len(obs),grids=len(volumes),materials=len({o.active_material for o in obs}))
    print('NATIVE PASS',key,result['studies'][key],flush=True)

old = root/'Studio15'/'Timeline.blend'
digest = hashlib.sha256(old.read_bytes()).hexdigest()
with tempfile.TemporaryDirectory() as tmp:
    with zipfile.ZipFile(target.archive) as archive:
        archive.extractall(tmp)
    sys.path.insert(0,tmp)
    import aurelia_clouds as a
    assert Path(a.__file__).resolve().is_relative_to(Path(tmp).resolve())
    package.require_version(a.bl_info['version'],a.__file__)
    result['runtime_version'] = list(a.bl_info['version'])
    a.register()
    try:
        for key in result['studies']:
            load(out/(key+'.blend'))
            assert all(o.ac_cloud.look_on and o.ac_cloud.look_style==key.upper() for o in clouds())
            assert all(o.ac_cloud.painted==a.paint_signature(o.ac_cloud) for o in clouds())
            assert all(a.snapshot(o)==o.ac_cloud.snapshot for o in clouds())
        load(old)
        sc = ctx.scene
        ob = ctx.object
        assert ob.data.is_sequence and ob.data.users==7 and not ob.ac_cloud.look_on
        bg = [o for o in clouds() if o!=ob]
        data = ob.data
        mat = ob.active_material
        assert not mat.get(a.atmosphere.MARKER)
        a.run(ctx,'LOOK_LILAC')
        assert ob.data!=data and ob.active_material!=mat
        assert all(o.data==data and o.active_material==mat for o in bg)
        assert not mat.get(a.atmosphere.MARKER)
        assert ob.data.is_sequence and ob.active_material.get(a.atmosphere.MARKER)
        for i in range(1,98):
            sc.frame_set(i)
            dg = ctx.evaluated_depsgraph_get()
            for o in (ob,bg[0]):
                v = o.evaluated_get(dg).data
                check(v)
                assert Path(v.grids.frame_filepath).name==a.sequence.frame_name((i-1)%96+1)
        a.run(ctx,'LOOK_TOGGLE')
        assert not ob.active_material.get(a.atmosphere.MARKER)
        assert digest==hashlib.sha256(old.read_bytes()).hexdigest()
        result.update(status='PASS',frames=96,repeat=True,untouched_backgrounds=len(bg))
    finally:
        a.unregister()

(here/'playback_report.json').write_text(json.dumps(result,indent=2))
print('REOPEN AND SEQUENCE PASS',flush=True)
