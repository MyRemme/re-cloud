"""Run the ZIP in a temporary add-on root, never modify user preferences."""
import bpy,sys,zipfile,json,time,tempfile
from pathlib import Path
here=Path(__file__).resolve().parent
archive=here.parents[1]/'re-cloud-1.4.0.zip'
with tempfile.TemporaryDirectory() as d:
    with zipfile.ZipFile(archive) as z:z.extractall(d)
    sys.path.insert(0,d)
    import aurelia_clouds as a
    a.register()
    assert Path(a.__file__).is_relative_to(d)
    assert a.bl_info['version']==(1,4,0)
    assert a.bl_info['name']=='re-cloud · 风生云起'
    assert a.AC_PT_main.bl_label==a.bl_info['name']
    assert a.AC_PT_main.bl_category=='re-cloud'
    sc=bpy.context.scene
    sc.ac_cloud.folder=str(Path(d)/'VDB')
    a.run(bpy.context,'NEW')
    ob=bpy.context.object
    assert ob.active_material.name.startswith('re-cloud · ')
    a.run(bpy.context,'ART_盛夏积云')
    a.run(bpy.context,'FX_GRAPH')
    ob.ac_cloud.end=5
    ob.ac_cloud.seq_res='128'
    a.run(bpy.context,'SEQ_START')
    j=a.sequence.job
    while j.active:
        j.poll(bpy.context)
        time.sleep(.01)
    assert ob.data.is_sequence and ob.data.frame_duration==5
    a.run(bpy.context,'PREVIEW')
    a.run(bpy.context,'SEQ_LOAD')
    for i in (1,2,5,6):
        sc.frame_set(i)
        data=ob.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        data.grids.load()
        assert len(data.grids)==2
    a.unregister()
    print('ZIP PASS',archive)
    (here/'zip_report.json').write_text(json.dumps(dict(status='PASS',version='1.4.0',sequence=5,source=archive.name),indent=2))
