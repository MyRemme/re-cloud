"""Regression cases distilled from observed failures in the 1.4.0 release."""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import bpy

here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parents[1]))
import aurelia_clouds as a

ctx=bpy.context
sc=ctx.scene
act=lambda code:a.run(ctx,code)
j=a.sequence.job
checks=[]

def passed(case):
    checks.append(case)
    print('PASS',case,flush=True)

def finish():
    deadline=time.monotonic()+40
    while j.active:
        assert time.monotonic()<deadline,j.status
        j.poll(ctx)
        time.sleep(.004)

def reject_load(ob):
    original=ob.data
    try:
        act('SEQ_LOAD')
        finish()
    except (RuntimeError,ValueError,OSError) as exc:
        print('EXPECTED',str(exc),flush=True)
    else:
        raise AssertionError('Bad take was accepted')
    assert ob.data==original and not j.active and j.worker.proc is None

def run(tmp):
    sc.ac_live=False
    sc.ac_cloud.folder=str(tmp)
    sc.ac_cloud.preview='96'
    act('NEW')
    ob=ctx.object
    p=ob.ac_cloud
    act('ART_盛夏积云')
    p.seq_res='96'
    p.begin,p.end=3,8
    sc.frame_set(3)
    act('FX_GRAPH')
    tree=p.curve_tree
    tree.nodes.remove(tree.nodes['密度'])
    assert a.cloud_status(sc,ob)[1]=='ERROR'
    act('FX_HEIGHT')
    assert not p.curve_tree
    act('PREVIEW')
    assert a.cloud_status(sc,ob)[1]=='NONE'
    passed('damaged_curve_panel_recovery')

    sc.ac_sun=bpy.data.objects['Light']
    sc.ac_sun.data.type='SUN'
    sc.ac_sun.rotation_euler=(0,1,0)
    p.follow_sun=True
    act('PREVIEW')
    old=p.key
    act('SUN')
    act('PREVIEW')
    assert old==p.key
    passed('manual_sun_live_disabled')

    p.quality='256'
    previous=ob.data
    act('SEQ_STILL')
    sc.ac_cloud.folder=str(tmp/'other')
    finish()
    assert ob.data==previous and p.stage=='PREVIEW',j.status
    sc.ac_cloud.folder=str(tmp)
    passed('still_changed_folder')
    act('SEQ_STILL')
    sc.ac_sun.rotation_euler.y=.2
    ctx.view_layer.update()
    finish()
    assert ob.data==previous and p.stage=='PREVIEW',j.status
    passed('still_changed_sun')

    act('SEQ_START')
    finish()
    assert ob.data.is_sequence,j.status
    directory=j.dest
    files=[directory/a.sequence.frame_name(i) for i in range(1,7)]
    manifest=directory/'sequence.json'
    # Repaint without switching the grid sequence back to a still.
    sc.ac_live=True
    p.gain=1.88
    a.live.preview.poll()
    assert ob.data.is_sequence and p.painted==a.paint_signature(p)
    sc.ac_live=False
    passed('sequence_repaint')
    act('PREVIEW')
    good_manifest=manifest.read_bytes()
    manifest.write_text('broken')
    reject_load(ob)
    manifest.write_bytes(good_manifest)
    passed('reject_broken_manifest')
    meta=json.loads(good_manifest)
    meta['count']+=1
    manifest.write_text(json.dumps(meta))
    reject_load(ob)
    manifest.write_bytes(good_manifest)
    passed('reject_wrong_count')
    shutil.copyfile(files[0],files[2])
    reject_load(ob)
    act('SEQ_START')
    finish()
    assert j.hits==5 and j.dest==directory and ob.data.is_sequence,j.status
    passed('repair_swapped_frame')
    act('PREVIEW')
    blob=bytearray(files[3].read_bytes())
    blob[len(blob)//2]^=1
    files[3].write_bytes(blob)
    reject_load(ob)
    act('SEQ_START')
    finish()
    assert j.hits==5 and ob.data.is_sequence,j.status
    passed('repair_same_size_corruption')
    act('PREVIEW')
    files[4].unlink()
    reject_load(ob)
    act('SEQ_START')
    finish()
    assert j.hits==5 and ob.data.is_sequence
    passed('repair_missing_frame')
    act('PREVIEW')
    # Legacy manifest has no checksums or per-frame recipes.
    meta=json.loads(manifest.read_bytes())
    manifest.write_text(json.dumps({k:meta[k] for k in ('count','start','loop','dims','key','bytes')}))
    act('SEQ_LOAD')
    finish()
    assert ob.data.is_sequence
    act('PREVIEW')
    shutil.copyfile(files[0],files[5])
    reject_load(ob)
    passed('legacy_load_and_verify')
    act('SEQ_START')
    sc.ac_cloud.folder=str(tmp/'other')
    finish()
    assert not ob.data.is_sequence,j.status
    sc.ac_cloud.folder=str(tmp)
    passed('sequence_changed_folder')
    act('SEQ_LOAD')
    finish()
    assert ob.data.is_sequence
    p.resume=False
    act('SEQ_START')
    finish()
    assert j.dest!=directory and not j.hits and all(f.exists() for f in files)
    passed('force_new_take')
    act('PREVIEW')
    p.resume=True
    act('SEQ_START')
    finish()
    assert j.hits==6 and j.dest!=directory
    passed('resume_forced_take')
    directories=(directory,j.dest)
    stats=a.cache_mgr.scan_cache(tmp,bpy.data)
    assert stats['sequence_count']==2 and stats['sequence_frames']==12
    assert stats['sequence_bytes']==sum(f.stat().st_size for d in directories for f in d.glob('*.vdb'))
    assert '12 帧' in act('CACHE_SCAN')
    act('CACHE_CLEAN')
    assert a.cache_mgr.scan_cache(tmp,bpy.data)['sequence_frames']==12
    passed('sequence_storage_and_cleanup')

    bg=ob.copy()
    sc.collection.objects.link(bg)
    old_material=bg.active_material
    old_color=tuple(old_material.node_tree.nodes['AC Color'].color_ramp.elements[1].color)
    p.gain=.41
    act('PREVIEW')
    assert bg.data.is_sequence and not ob.data.is_sequence
    assert ob.active_material!=old_material
    assert tuple(old_material.node_tree.nodes['AC Color'].color_ramp.elements[1].color)==old_color
    passed('shared_volume_material_isolation')
    act('BAKE')
    assert a._baked_vdb_valid(ob,p)
    baked=ob.data.filepath
    ob.data.filepath=str(files[0])
    assert not a._baked_vdb_valid(ob,p)
    ob.data.filepath=baked
    passed('mismatched_export_rejected')

    act('SEQ_START')
    replacement=ob.data.copy()
    ob.data=replacement
    try:finish()
    except ValueError:pass
    assert not j.active and j.worker.proc is None and ob.data==replacement
    passed('volume_replaced')
    # Removing the origin cannot leave a worker or a timer behind.
    act('SEQ_START')
    bpy.data.objects.remove(ob,do_unlink=True)
    try:finish()
    except ValueError:pass
    assert not j.active and j.worker.proc is None
    passed('deleted_object_cleanup')

    previews=tmp/'cache'
    previews.mkdir()
    sample=next(tmp.glob('Preview_*.vdb'))
    first=previews/(sample.stem+'_00000001.vdb')
    second=previews/(sample.stem+'_00000002.vdb')
    stale=previews/sample.name
    for file in (first,second,stale):shutil.copyfile(sample,file)
    unknown=previews/'Preview_free.vdb'
    if a.bl_info['version']>=(1,6,2):unknown.touch()
    blend=SimpleNamespace(volumes=[SimpleNamespace(filepath='//cache/'+first.name,is_sequence=True)],
                          filepath=str(tmp/'example.blend'))
    assert a.cache_mgr.scan_cache(previews,blend)['unreferenced_preview_count']==1
    assert a.cache_mgr.clean_unused_previews(previews,blend)['deleted']==1
    assert first.exists() and second.exists() and not stale.exists()
    if a.bl_info['version']>=(1,6,2):assert unknown.exists()
    passed('protect_numbered_previews')

a.register()
try:
    with tempfile.TemporaryDirectory() as td:run(Path(td))
finally:
    a.unregister()
assert not bpy.app.timers.is_registered(j.callback)
assert a.sequence.before_load not in bpy.app.handlers.load_pre
(here/'fixes_report.json').write_text(json.dumps(checks,indent=2))
print('FIXES PASS',len(checks))
