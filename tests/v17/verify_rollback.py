"""Upgrade a project, then restore its backup in a clean profile with the old add-on."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.dont_write_bytecode = True
here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(here.parent))
import package

PREVIOUS = '1.6.3'
INSTALL = here.parent/'v16'/'verify_install.py'


def profile_env(profile, previous):
    env = dict(os.environ, RE_CLOUD_TEST_ROOT=str(profile), PREVIOUS_ADDON=previous,
               AURELIA_TEST_ICONS='1', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    for key, name in [('RESOURCES', '.'), ('SCRIPTS', 'scripts'), ('CONFIG', 'config'),
                      ('EXTENSIONS', 'extensions'), ('DATAFILES', 'datafiles')]:
        path = profile/name
        path.mkdir(parents=True, exist_ok=True)
        env['BLENDER_USER_'+key] = str(path)
    return env


def snapshot(folder):
    paths = [folder/'old.blend', *(folder/'Volume').rglob('*')]
    return {path.relative_to(folder).as_posix(): (path.stat().st_mtime_ns,
                                                    hashlib.sha256(path.read_bytes()).hexdigest())
            for path in paths if path.is_file()}


def rollback(project):
    import bpy
    previous = os.environ['PREVIOUS_ADDON']
    old_zip = root/f're-cloud-{previous}.zip'
    profile = Path(os.environ['RE_CLOUD_TEST_ROOT']).resolve()
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    for kind in ('SCRIPTS', 'CONFIG'):
        assert Path(bpy.utils.user_resource(kind)).resolve().is_relative_to(profile)
    assert 'aurelia_clouds' not in sys.modules
    assert bpy.ops.preferences.addon_install(filepath=str(old_zip)) == {'FINISHED'}
    bpy.ops.preferences.addon_refresh()
    assert bpy.ops.preferences.addon_enable(module='aurelia_clouds') == {'FINISHED'}
    import aurelia_clouds as addon
    module = Path(addon.__file__).resolve()
    assert module.is_relative_to(profile)
    package.require_version(addon.bl_info['version'], module, previous)
    with zipfile.ZipFile(old_zip) as archive:
        for name in archive.namelist():
            assert (module.parents[1]/name).read_bytes() == archive.read(name)

    ctx = bpy.context
    assert bpy.ops.wm.open_mainfile(filepath=str(project/'old.blend'), load_ui=False,
                                    use_scripts=False) == {'FINISHED'}
    ob = ctx.object
    assert ob.ac_cloud.curve_tree and ob.ac_cloud.seq_sample == 'FIXED' and not ob.ac_cloud.look_on
    manifest, = (project/'Volume').rglob('sequence.json')
    job = addon.sequence.job
    assert bpy.ops.aurelia.cloud(action='SEQ_LOAD') == {'FINISHED'}
    deadline = time.monotonic()+45
    while job.active:
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.004)
    assert job.hits == job.n == 5, job.status
    assert job.dest.resolve() == manifest.parent and ob.data.is_sequence
    # This counter includes all verified frame bytes, even on cache hits.
    assert job.written == sum(path.stat().st_size for path in manifest.parent.glob('Cloud_*.vdb'))
    assert ob.data.frame_duration == 5
    frames = [1, 2, 3, 4, 5, 6]
    for i in frames:
        ctx.scene.frame_set(i)
        grids = ob.evaluated_get(ctx.evaluated_depsgraph_get()).data.grids
        grids.load()
        assert not grids.error_message and {g.name for g in grids} == {'density', 'sunlight'}
        path = Path(bpy.path.abspath(grids.frame_filepath)).resolve()
        assert path == manifest.parent/addon.sequence.frame_name(i if i <= 5 else 1), path
    result = dict(blender=bpy.app.version_string, rollback=previous, hits=job.hits,
                  frames=job.n, verified_bytes=job.written, playback=frames, clean_profile=True)
    assert bpy.ops.preferences.addon_disable(module='aurelia_clouds') == {'FINISHED'}
    assert not hasattr(bpy.types.Object, 'ac_cloud') and job.worker.proc is None
    (profile/'rollback.json').write_text(json.dumps(result), encoding='utf8')


def launch(blender, target, tmp, previous=PREVIOUS, *, log=None, saved_preferences=False):
    old_zip = root/f're-cloud-{previous}.zip'
    streams = dict(stdout=log, stderr=subprocess.STDOUT) if log is not None else {}
    base = [blender, '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1', '--python']
    # Keep Blender imports, bytecode, both installations and all project data outside the checkout.
    script = Path(__file__).resolve()
    for src in [script, INSTALL, here.parent/'package.py', old_zip, *package.release_files()]:
        dest = tmp/src.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    working, backup, fresh = tmp/'working', tmp/'backup', tmp/'fresh'
    env = profile_env(working, previous)

    def step(name):
        command = base.copy()
        options = target.args()
        if saved_preferences and name in ('upgrade', 'reopen'):
            options.append('--saved-preferences')
            if name == 'reopen':
                assert (working/'config'/'userpref.blend').is_file()
                command.remove('--factory-startup')
        subprocess.run([*command, str(tmp/INSTALL.relative_to(root)), '--', name, *options],
                       env=env, check=True, timeout=180, **streams)

    step('before')
    original = snapshot(working)
    manifest, = (working/'Volume').rglob('sequence.json')
    frames = sorted(manifest.parent.glob('Cloud_*.vdb'))
    assert len(frames) == 5
    preserved = {path.relative_to(working).as_posix() for path in [working/'old.blend', manifest, *frames]}
    shutil.copytree(working/'Volume', backup/'Volume')
    shutil.copy2(working/'old.blend', backup/'old.blend')
    assert snapshot(backup) == original

    step('upgrade')
    step('reopen')
    upgrade = json.loads((working/'reopen.json').read_bytes())
    assert upgrade['status'] == 'PASS' and upgrade['previous'] == previous
    assert target.report().items() <= upgrade.items() and (working/'new.blend').is_file()
    current = snapshot(working)
    assert all(current[name] == original[name] for name in preserved)
    # Keep the upgraded project separate. Restore the original paths even for absolute VDB links.
    working.rename(tmp/'upgraded')
    backup.rename(working)
    assert snapshot(working) == original
    subprocess.run([*base, str(tmp/script.relative_to(root)), '--', str(working)],
                   env=profile_env(fresh, previous), check=True, timeout=180, **streams)
    result = json.loads((fresh/'rollback.json').read_bytes())
    assert snapshot(working) == original
    assert result['rollback'] == previous and result['blender'] == upgrade['blender']
    return dict(status='PASS', **result, previous_sha256=hashlib.sha256((tmp/old_zip.name).read_bytes()).hexdigest(),
                upgrade=upgrade, restored_unchanged=True, upgrade_preserved_original=True,
                original_sha256={name: original[name][1] for name in sorted(preserved)})


if __name__ == '__main__':
    if 'bpy' in sys.modules:
        rollback(Path(sys.argv[sys.argv.index('--')+1]).resolve())
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        package.add_arguments(parser)
        parser.add_argument('blender', nargs='?', default=os.environ.get('BLENDER_EXE', 'blender'))
        args = parser.parse_args()
        with tempfile.TemporaryDirectory(prefix='re-cloud-rollback-') as directory:
            report = launch(args.blender, package.candidate(args), Path(directory).resolve())
        (here/'rollback_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
        print('ROLLBACK PASS', report['upgrade']['version'], '->', report['rollback'], report['hits'], 'hits')
