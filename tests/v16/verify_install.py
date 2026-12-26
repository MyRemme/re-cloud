"""Run with system Python and a blender.exe path. Never touch a user's Blender profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile

here=Path(__file__).resolve().parent
root=here.parents[1]

def launch(blender,previous):
    # A separate Blender user root for every test, including addon_install.
    with tempfile.TemporaryDirectory(prefix='re-cloud-install-') as tmp:
        profile=Path(tmp)
        env=dict(os.environ,RE_CLOUD_TEST_ROOT=tmp,PREVIOUS_ADDON=previous,AURELIA_TEST_ICONS='1',PYTHONUTF8='1')
        for key,dirname in [('RESOURCES','.'),('SCRIPTS','scripts'),('CONFIG','config'),
                            ('EXTENSIONS','extensions'),('DATAFILES','datafiles')]:
            path=profile/dirname
            path.mkdir(exist_ok=True)
            env['BLENDER_USER_'+key]=str(path)
        for step in ('before','upgrade','reopen'):
            subprocess.run([blender,'-b','--factory-startup','--disable-autoexec','--python-exit-code',
                            '1','--python',str(Path(__file__).resolve()),'--',step],
                           check=True,env=env,timeout=180)

def installed_test(step):
    import bpy
    import addon_utils
    profile=Path(os.environ['RE_CLOUD_TEST_ROOT']).resolve()
    for kind in ('SCRIPTS','CONFIG'):
        dest=Path(bpy.utils.user_resource(kind)).resolve()
        assert dest.is_relative_to(profile),(kind,dest)
    previous=os.environ['PREVIOUS_ADDON']
    version=previous if step=='before' else '1.6.0'
    archive=(root/'tests/v15/fixtures/re_cloud_1.5.0.zip' if version=='1.5.0' else root/f're-cloud-{version}.zip')
    if step!='reopen':
        assert bpy.ops.preferences.addon_install(filepath=str(archive), overwrite=True)=={'FINISHED'}
        bpy.ops.preferences.addon_refresh()
    assert bpy.ops.preferences.addon_enable(module='aurelia_clouds')=={'FINISHED'}
    import aurelia_clouds as a
    assert addon_utils.check('aurelia_clouds')[1]
    assert Path(a.__file__).resolve().is_relative_to(profile)
    assert a.bl_info['version']==tuple(map(int,version.split('.')))
    assert a.AC_PT_main.bl_label==a.bl_info['name'] and a.AC_PT_main.bl_category==('re_cloud' if version=='1.5.0' else 're-cloud')
    assert len(a._previews)==42
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert len(z.namelist())=={'1.4.0':60,'1.5.0':62,'1.6.0':63}[version]
        for name in z.namelist():
            assert (Path(a.__file__).parents[1]/name).read_bytes()==z.read(name)
            if step!='before':
                assert (root/name).read_bytes()==z.read(name)
    def wait():
        deadline=time.monotonic()+45
        while a.sequence.job.active:
            assert time.monotonic()<deadline
            a.sequence.job.poll(bpy.context)
            time.sleep(.004)
    def command(code):
        assert bpy.ops.aurelia.cloud(action=code)=={'FINISHED'}
    def playback(ob):
        for i in [1,3,5,6]:
            ctx.scene.frame_set(i)
            ev=ob.evaluated_get(ctx.evaluated_depsgraph_get()).data
            ev.grids.load()
            assert {g.name for g in ev.grids}=={'density','sunlight'}
            assert Path(ev.grids.frame_filepath).name==a.sequence.frame_name(i if i<=5 else 1)
    ctx=bpy.context
    old=profile/'old.blend'
    new=profile/'new.blend'
    if step=='before':
        sc=ctx.scene
        sc.ac_live=False
        sc.ac_cloud.folder=str(profile/'Volume')
        command('NEW')
        ob=ctx.object
        command('ART_盛夏积云')
        command('FX_GRAPH')
        ob.ac_cloud.end=5
        ob.ac_cloud.seq_res='128'
        command('SEQ_START')
        wait()
        playback(ob)
        sc.ac_cloud.folder='//Volume/'
        bpy.ops.wm.save_as_mainfile(filepath=str(old))
    else:
        assert a.bl_info['name']=='re-cloud · 天光云影'
        bpy.ops.wm.open_mainfile(filepath=str(old if step=='upgrade' else new),load_ui=False,use_scripts=False)
        ob=ctx.object
        p=ob.ac_cloud
        assert p.curve_tree and p.seq_sample==('FIXED' if step=='upgrade' else 'SCENE')
        playback(ob)
        if step=='upgrade':
            assert not p.look_on and p.painted==a.paint_signature(p)
            command('LOOK_AZURE')
            assert p.look_on and p.look_style=='AZURE'
        else:
            assert p.look_on and p.look_style=='AZURE' and p.look_mix==.625
            assert ob.active_material.node_tree.nodes['AC16 Blend'].inputs[1].default_value[0]==.625
        command('PREVIEW')
        command('SEQ_LOAD')
        wait()
        assert ob.data.is_sequence and a.sequence.job.hits==5
        if step=='upgrade':
            command('PREVIEW')
            p.seq_sample='SCENE'
            command('FX_ADD')
            for f,x in ((1,-2),(5,2)):
                r=p.regions[0].target
                r.location.x=x
                r.keyframe_insert(data_path='location',frame=f)
            command('SEQ_START')
            wait()
            playback(ob)
            assert ob.data.filepath.startswith('//')
            p.look_mix=.625
            command('LOOK_UPDATE')
            assert ob.active_material.get(a.atmosphere.MARKER)
            assert p.painted==a.paint_signature(p)
            bpy.ops.wm.save_as_mainfile(filepath=str(new))
        else:
            playback(ob)
            command('SEQ_START')
            wait()
            assert a.sequence.job.hits==5
            (here/f'install_from_{previous}.json').write_text(json.dumps(dict(status='PASS',version=version,previous=previous,
                legacy_frames=5,upgraded_frames=5,style=p.look_style,mix=p.look_mix,icons=len(a._previews),archive=archive.name),indent=2))
    assert bpy.ops.preferences.addon_disable(module='aurelia_clouds')=={'FINISHED'}
    assert not hasattr(bpy.types.Object,'ac_cloud') and a.sequence.job.worker.proc is None
    print('INSTALL PASS',step,version,flush=True)

if __name__=='__main__':
    if 'bpy' in sys.modules:
        installed_test(sys.argv[-1])
    else:
        blender=sys.argv[1] if len(sys.argv)>1 else os.environ['BLENDER_EXE']
        results={}
        for previous in ('1.4.0','1.5.0'):
            launch(blender,previous)
            results[previous]=json.loads((here/f'install_from_{previous}.json').read_bytes())
        (here/'install_report.json').write_text(json.dumps(results,indent=2))
