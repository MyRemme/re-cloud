"""Run with system Python and a blender.exe path. Never touch a user's Blender profile."""
import argparse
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
sys.dont_write_bytecode=True
sys.path.insert(0, str(here.parent))
import package

OLD_FILES={'1.4.0':60,'1.5.0':62,'1.6.1':63,'1.6.3':63,'1.7.0':66,'1.8.1':66,'1.9.0':68}

def launch(blender,previous,target,*,log=None):
    """Pass previous=None for a clean install without any earlier package."""
    # A separate Blender user root for every test, including addon_install.
    with tempfile.TemporaryDirectory(prefix='re-cloud-install-') as tmp:
        profile=Path(tmp)
        env=dict(os.environ,RE_CLOUD_TEST_ROOT=tmp,PREVIOUS_ADDON=previous or '',AURELIA_TEST_ICONS='1',
                 PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',TEMP=tmp,TMP=tmp)
        for key,dirname in [('RESOURCES','.'),('SCRIPTS','scripts'),('CONFIG','config'),
                            ('EXTENSIONS','extensions'),('DATAFILES','datafiles')]:
            path=profile/dirname
            path.mkdir(exist_ok=True)
            env['BLENDER_USER_'+key]=str(path)
        steps=('fresh',) if previous is None else ('before','upgrade','reopen')
        for step in steps:
            subprocess.run([blender,'-b','--factory-startup','--disable-autoexec','--python-exit-code',
                            '1','--python',str(Path(__file__).resolve()),'--',step,*target.args()],
                           check=True,env=env,timeout=180,stdout=log,stderr=subprocess.STDOUT if log else None)
        # Only accept the final step's report from this exact profile.
        result=json.loads((profile/(steps[-1]+'.json')).read_bytes())
        assert result['previous']==previous and target.report().items() <= result.items(), result
        return result

def installed_test(step,target,*,saved_preferences=False):
    import bpy
    import addon_utils
    profile=Path(os.environ['RE_CLOUD_TEST_ROOT']).resolve()
    for kind in ('SCRIPTS','CONFIG'):
        dest=Path(bpy.utils.user_resource(kind)).resolve()
        assert dest.is_relative_to(profile),(kind,dest)
    previous=os.environ.get('PREVIOUS_ADDON') or None
    if saved_preferences:
        assert step in ('upgrade','reopen') and previous
        assert ('--factory-startup' in sys.argv)==(step=='upgrade')
        assert Path(bpy.utils.user_resource('CONFIG')).resolve()==profile/'config'
        bpy.context.preferences.use_preferences_save=False
    if step=='fresh':
        assert previous is None and 'aurelia_clouds' not in sys.modules
        assert not (profile/'scripts'/'addons'/'aurelia_clouds').exists()
        assert not hasattr(bpy.types.Object,'ac_cloud')
    version=previous if step=='before' else package.VERSION_TEXT
    archive=target.archive
    if step=='before':
        archive=root/'tests/v15/fixtures/re_cloud_1.5.0.zip' if previous=='1.5.0' else root/f're-cloud-{previous}.zip'
    if step!='reopen':
        assert bpy.ops.preferences.addon_install(filepath=str(archive), overwrite=True)=={'FINISHED'}
        bpy.ops.preferences.addon_refresh()
    if saved_preferences and step=='reopen':
        # Check before importing anything from the add-on or calling an enable operator.
        assert (profile/'config'/'userpref.blend').is_file()
        assert 'aurelia_clouds' in sys.modules and addon_utils.check('aurelia_clouds')==(True,True)
        assert hasattr(bpy.types.Object,'ac_cloud')
    else:
        assert bpy.ops.preferences.addon_enable(module='aurelia_clouds')=={'FINISHED'}
    import aurelia_clouds as a
    assert addon_utils.check('aurelia_clouds')[1]
    module=Path(a.__file__).resolve().relative_to(profile)
    package.require_version(a.bl_info['version'],module,version)
    assert a.AC_PT_main.bl_label==a.bl_info['name'] and a.AC_PT_main.bl_category==('re_cloud' if version=='1.5.0' else 're-cloud')
    assert len(a._previews)==42
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert len(z.namelist())==(OLD_FILES[previous] if step=='before' else target.files)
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
    report=dict(**target.report(),blender=bpy.app.version_string,previous=previous,module=module.as_posix(),
                runtime_version=list(a.bl_info['version']),icons=len(a._previews))
    if step in ('before','fresh'):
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
        if step=='fresh':
            assert ob.data.is_sequence and ob.data.frame_duration==a.sequence.job.n==5
            assert a.sequence.job.hits==0 and a.sequence.job.dest.is_relative_to(profile/'Volume')
            report.update(frames=a.sequence.job.n,hits=a.sequence.job.hits,clean_profile=True)
        else:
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
            if saved_preferences:
                assert bpy.ops.wm.save_userpref()=={'FINISHED'}
                assert (profile/'config'/'userpref.blend').is_file()
                print('INSTALL PASS preferences saved in isolated profile',flush=True)
                return
        else:
            playback(ob)
            command('SEQ_START')
            wait()
            assert a.sequence.job.hits==5
            report.update(legacy_frames=5,upgraded_frames=5,style=p.look_style,mix=p.look_mix,
                          reopened=True,hits=a.sequence.job.hits)
            if saved_preferences:
                report['auto_enabled_on_restart']=True
    assert bpy.ops.preferences.addon_disable(module='aurelia_clouds')=={'FINISHED'}
    assert not hasattr(bpy.types.Object,'ac_cloud') and a.sequence.job.worker.proc is None
    if step in ('fresh','reopen'):
        report['status']='PASS'
        (profile/(step+'.json')).write_text(json.dumps(report,indent=2),encoding='utf8')
    print('INSTALL PASS',step,version,flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    package.add_arguments(parser)
    if 'bpy' in sys.modules:
        parser.add_argument('step',choices=('before','upgrade','reopen','fresh'))
        parser.add_argument('--saved-preferences',action='store_true')
        args=parser.parse_args(sys.argv[sys.argv.index('--')+1:])
        installed_test(args.step,package.candidate(args),saved_preferences=args.saved_preferences)
    else:
        parser.add_argument('blender',nargs='?',default=os.environ.get('BLENDER_EXE','blender'))
        args=parser.parse_args()
        target=package.candidate(args)
        results={}
        previous_versions=['1.4.0','1.5.0']
        for version in ('1.6.1','1.6.3','1.7.0','1.8.1','1.9.0'):
            if (root/f're-cloud-{version}.zip').is_file() and package.VERSION > tuple(map(int, version.split('.'))):
                previous_versions.append(version)
        for previous in previous_versions:
            results[previous]=launch(args.blender,previous,target)
            (here/f'install_from_{previous}.json').write_text(json.dumps(results[previous],indent=2),encoding='utf8')
        (here/'install_report.json').write_text(json.dumps(results,indent=2),encoding='utf8')
