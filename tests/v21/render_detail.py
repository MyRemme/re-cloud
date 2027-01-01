"""T27 locked EEVEE studies. Run with system Python, not inside an open Blender.

python -B render_detail.py OUTPUT --blender BLENDER --baseline-sha256 T26_SHA \
    --archive NEW_ZIP [--study Ember] [--detail .7] [--legacy-import]
python -B render_detail.py OUTPUT --audit

The technical checks do not decide art quality. Review each enhanced image at
native size alongside default, including the independently measured regions.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import zipfile

sys.dont_write_bytecode = True
script = Path(__file__).resolve()
repo = next(p for p in script.parents if (p/'tests/package.py').is_file())
sys.path[:0] = [str(script.parent), str(repo/'tests/v19'), str(repo/'tests')]
from render_recipe import sha, shot, write

legacy = repo/'releases/qa16/1.6.3'
gallery = legacy/'showcase'
locks = {
    'Ember': ('82edc8d67e2db250d24b7f0e144872e529041ce924b85bd6460b0e6f2d8616c3',
              '5beb0c81b95935558d81be2d022d3fd3e0d338ceeaf8a8b227ed10ba97f0e768'),
    'Azure': ('d93adf85155a2cb808cb835f55064a6ef81d7496659b773a4da082fff2544945',
              '67eff9ca23d7ed28bfd6c35abb7584f90949d65200a7a95ade3d1376f37c65da'),
    'Lilac': ('2cc422c0e9b8792e40d81dba7354b11a1f4154495190a7e978e271b2111c1c72',
              '4c240d43142f4994625c422b8c06624ff2b4b886ef01fe418c8dbf66f2a90995'),
    'Jade': ('66286eafe9417126ecb410b103933df8c4cc348257a8b6957ba90e73765a7734',
             '1f0732925aae56702e951f6ac2110a5454141f91ebd5e50df72aa92314aed022'),
}
modes = ('baseline', 'candidate', 'native')


def read(path):
    return json.loads(path.read_bytes())


def reference(name):
    path = gallery/f'{name}_EEVEE_restore.json'
    assert sha(path) == locks[name][1], path
    old = read(path)
    assert old['status'] == 'PASS' and old['vdb_unchanged'] and old['scene'] == name
    return old


def inputs(studio, name, old):
    expect = {name+'_base.blend': locks[name][0]}
    expect.update({'CloudBakes/'+k:v for k,v in old['vdb_sha256'].items()})
    result = {}
    for key, digest in expect.items():
        file = studio/key
        stat = file.stat()
        assert sha(file) == digest, key
        result[key] = dict(sha256=digest, bytes=stat.st_size, mtime_ns=stat.st_mtime_ns)
    return result


def render(mode, name, studio, out, detail, legacy_import, addon=None):
    import bpy
    ctx = bpy.context
    old = reference(name)
    before = inputs(studio, name, old)
    saved = studio/(name+'_enhanced.blend')
    recipe = out/(name+'_v1.look.json')
    project = studio/(name+'_base.blend') if addon else saved
    assert bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False, use_scripts=False) == {'FINISHED'}
    sc = ctx.scene
    clouds = [ob for ob in sc.objects if ob.type == 'VOLUME']
    active = ctx.object
    assert len(clouds) == old['objects'] and active in clouds
    volumes = {ob.name:ob.data for ob in clouds}
    assert len(set(volumes.values())) == old['volumes']
    paths = {Path(bpy.path.abspath(v.filepath)).resolve() for v in volumes.values()}
    assert paths == {studio/'CloudBakes'/n for n in old['vdb_sha256']}
    for v in set(volumes.values()):
        assert v.filepath.startswith('//') and not v.is_sequence
        v.grids.load()
        assert not v.grids.error_message and {g.name for g in v.grids} == {'density','sunlight'}
    if addon:
        sc.ac_live = False
        sc.ac_look_selection = True
        for obj in list(ctx.selected_objects):
            obj.select_set(False)
        for ob in clouds:
            p = ob.ac_cloud
            assert p.is_cloud and not p.look_on and not p.lock_light and p.light_mode == 'BAKED'
            assert p.painted == addon.paint_signature(p)
            if mode == 'candidate':
                assert p.look_detail == 0, 'An old project must start with enhancement disabled'
            ob.select_set(True)
        ctx.view_layer.objects.active = active
        active.ac_cloud.look_fast = False
        sc.render.engine = 'BLENDER_EEVEE'
        sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = 1280,720,100
        sc.render.image_settings.file_format = 'PNG'
        sc.render.image_settings.color_mode = 'RGB'
        sc.render.image_settings.color_depth = '8'
        sc.render.use_file_extension = sc.render.use_persistent_data = True
        sc.eevee.taa_render_samples = 256
        sc.eevee.volumetric_tile_size = '1'
        sc.eevee.volumetric_samples = 64
    else:
        assert 'aurelia_clouds' not in sys.modules and not hasattr(bpy.types.Object, 'ac_cloud')
    ctx.view_layer.update()
    sun, = [ob.data for ob in sc.objects if ob.type == 'LIGHT']

    def extras():
        return dict(sun_color=list(sun.color), sun_angle=sun.angle,
                    camera_shift=[sc.camera.data.shift_x, sc.camera.data.shift_y],
                    sensor=sc.camera.data.sensor_width, gamma=sc.view_settings.gamma,
                    dither=sc.render.dither_intensity, transparent=sc.render.film_transparent)

    fixed = extras()
    rows = []

    def check():
        ctx.view_layer.update()
        assert ctx.object == active and set(ctx.selected_objects) == set(clouds)
        assert sc.render.resolution_percentage == 100 and shot(sc, clouds) == old['shot']
        assert extras() == fixed
        assert {o.name:o.data for o in sc.objects if o.type == 'VOLUME'} == volumes
        assert set(studio.rglob('*.vdb')) == paths and inputs(studio, name, old) == before

    def frame(label, level=0):
        check()
        enabled = label not in ('original','off')
        for obj in clouds:
            assert bool(obj.active_material.get('ac_tone_v16')) == enabled, (label, obj.name)
            if addon:
                p = obj.ac_cloud
                assert p.painted == addon.paint_signature(p) and p.look_on == enabled, obj.name
                if enabled:
                    assert p.look_style == name.upper() and not p.look_fast
                if mode == 'candidate':
                    assert abs(p.look_detail-level) < 1e-6, (label, obj.name, p.look_detail)
        image = out/f'{name}_{label}.png'
        assert not image.exists()
        sc.render.filepath = str(image)
        start = time.perf_counter()
        assert bpy.ops.render.render(write_still=True) == {'FINISHED'}
        seconds = round(time.perf_counter()-start, 4)
        check()
        rows.append(dict(label=label, detail=level, image=image.name, sha256=sha(image),
                         seconds=seconds, objects=len(clouds), materials=len({o.active_material for o in clouds})))
        print('T27', name, label, seconds, flush=True)

    def act(choice):
        assert bpy.ops.aurelia.cloud(action='LOOK_'+choice) == {'FINISHED'}

    def enhance(value):
        # Use the ordinary repaint path for the full selection. Calling
        # repaint(ob) separately would unnecessarily split shared prototypes.
        for ob in clouds:
            ob.ac_cloud.look_detail = value
        act('SYNC')

    check()
    if mode == 'baseline':
        frame('original')
        act(name.upper())
        assert bpy.ops.aurelia.recipe_export(filepath=str(recipe),kind='LOOK') == {'FINISHED'}
        data = read(recipe)
        assert data['version'] == 1 and data['kind'] == 'LOOK' and len(data['values']) == 11
        frame('baseline')
    elif mode == 'candidate':
        act(name.upper())
        frame('default')
        enhance(detail)
        frame('enhanced', detail)
        sc.render.filepath = '//renders/'+name
        ctx.preferences.filepaths.save_version = 0
        ctx.preferences.filepaths.file_preview_type = 'NONE'
        assert bpy.ops.wm.save_as_mainfile(filepath=str(saved),copy=True,relative_remap=False) == {'FINISHED'}
        enhance(0)
        frame('restored')
        if legacy_import:
            enhance(detail)
            assert bpy.ops.aurelia.recipe_import(filepath=str(recipe),kind='LOOK') == {'FINISHED'}
            frame('legacy')
        act('TOGGLE')
        frame('off')
    else:
        frame('native', detail)
    check()
    return dict(blender=bpy.app.version_string, build=bpy.app.build_hash.decode(), renders=rows,
                shot=shot(sc, clouds), extra=fixed, inputs=before, vdb_unchanged=True,
                saved_sha256=sha(saved) if mode != 'baseline' else None,
                version=list(addon.bl_info['version']) if addon else None,
                legacy_recipe_sha256=sha(recipe), addon_loaded=bool(addon))


def worker(mode, name, tmp, out, detail, legacy_import):
    import bpy
    assert bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert mode in modes and 0 < detail <= 1
    args = (mode, name, tmp/'Studio16', out, detail, legacy_import)
    if mode == 'native':
        result = render(*args)
        result['archive_sha256'] = None
    else:
        archive = tmp/(mode+'.zip')
        with tempfile.TemporaryDirectory(dir=tmp) as folder:
            with zipfile.ZipFile(archive) as z:
                z.extractall(folder)
            sys.path.insert(0, folder)
            import aurelia_clouds as addon
            assert Path(addon.__file__).resolve().is_relative_to(Path(folder).resolve())
            addon.register()
            try:
                with patch.object(addon.E, 'bake', side_effect=AssertionError('Unexpected VDB bake')):
                    result = render(*args, addon)
            finally:
                addon.unregister()
        result['archive_sha256'] = sha(archive)
    write(out/(mode+'.json'), result)


def audit(out, name, plan):
    from measure_detail import compare
    old = reference(name)
    records = [read(out/(mode+'.json')) for mode in modes]
    baseline, candidate, native = records
    for mode, data in zip(modes, records):
        assert data['shot'] == old['shot'] and data['vdb_unchanged']
        for k in ('extra','blender','build','inputs','legacy_recipe_sha256'):
            assert data[k] == baseline[k], (name, mode, k)
        assert data['addon_loaded'] == (mode != 'native')
        if mode != 'native':
            assert data['archive_sha256'] == plan[mode]['sha256']
            assert '.'.join(map(str,data['version'])) == plan[mode]['version']
        else:
            assert data['version'] is None and data['archive_sha256'] is None
    assert candidate['saved_sha256'] == native['saved_sha256'] and candidate['saved_sha256']
    assert sha(out/(name+'_v1.look.json')) == baseline['legacy_recipe_sha256']
    rows = [r for data in records for r in data['renders']]
    labels = ['original', 'baseline', 'default', 'enhanced', 'restored']
    if plan['legacy_import']:
        labels.append('legacy')
    labels += ['off', 'native']
    assert [r['label'] for r in rows] == labels
    for row in rows:
        assert row['objects'] == old['objects'] and row['image'] == f"{name}_{row['label']}.png"
        assert row['detail'] == (plan['detail'] if row['label'] in ('enhanced','native') else 0)
    measured = compare(name, out, rows, gallery, old)
    return dict(**measured, blender=baseline['blender'], build=baseline['build'], renders=rows,
                shot=old['shot'], extra=baseline['extra'], inputs=baseline['inputs'],
                native_without_addon=True, saved_sha256=candidate['saved_sha256'],
                legacy_recipe_sha256=baseline['legacy_recipe_sha256'], vdb_unchanged=True)


def run_study(name, out, plan, archives, source, blender):
    old = reference(name)
    before = inputs(source, name, old)
    out.mkdir()
    with tempfile.TemporaryDirectory(dir=out) as folder:
        tmp = Path(folder)
        studio = tmp/'Studio16'
        (studio/'CloudBakes').mkdir(parents=True)
        for file in before:
            shutil.copy2(source/file, studio/file)
        copies = inputs(studio, name, old)
        for role, path in archives.items():
            copy = tmp/(role+'.zip')
            shutil.copyfile(path, copy)
            assert sha(copy) == plan[role]['sha256']
        for mode in modes:
            user = tmp/mode
            user.mkdir()
            env = dict(os.environ, TEMP=str(user), TMP=str(user), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
            for key in ('RESOURCES','SCRIPTS','CONFIG','EXTENSIONS','DATAFILES'):
                path = user/key
                path.mkdir()
                env['BLENDER_USER_'+key] = str(path)
            command = [str(blender), '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code','1',
                       '--python',str(script),'--',mode,name,str(tmp),str(out),str(plan['detail']),
                       str(int(plan['legacy_import']))]
            print('RUN', name, mode, flush=True)
            with (out/(mode+'.log')).open('xb') as log:
                subprocess.run(command, cwd=repo, stdout=log, stderr=subprocess.STDOUT, env=env,
                               check=True, timeout=1200)
            assert inputs(studio, name, old) == copies
    assert inputs(source, name, old) == before
    report = audit(out, name, plan)
    write(out/'report.json', report)
    print(name, report['technical_status'], report['comparisons']['enhanced_vs_default'], flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--blender')
    parser.add_argument('--study', choices=['all',*locks], default='all')
    parser.add_argument('--detail', type=float, default=.7)
    parser.add_argument('--legacy-import', action='store_true', help='Also load the old v1 recipe over the enhanced look')
    parser.add_argument('--baseline-archive', type=Path, default=repo/'re-cloud-2.0.0.zip')
    parser.add_argument('--baseline-sha256')
    parser.add_argument('--source', type=Path, default=legacy/'work-eevee/Studio16')
    parser.add_argument('--audit', action='store_true', help='Recheck completed PNGs and reports without Blender')
    import package
    package.add_arguments(parser)
    args = parser.parse_args()
    out = args.directory.resolve()
    scripts = {p.name:sha(p) for p in (script, script.with_name('measure_detail.py'),repo/'tests/v19/render_recipe.py')}
    if args.audit:
        plan = read(out/'plan.json')
        assert plan['scripts'] == scripts
        results = {name:audit(out/name, name, plan) for name in plan['studies']}
        assert all(read(out/name/'report.json') == report for name,report in results.items())
    else:
        if not args.blender or not args.baseline_sha256 or not 0 < args.detail <= 1:
            parser.error('Provide --blender, --baseline-sha256 and 0 < --detail <= 1')
        blender = Path(shutil.which(args.blender) or args.blender).resolve(strict=True)
        target = package.candidate(args)
        base = args.baseline_archive.resolve(strict=True)
        assert sha(base) == args.baseline_sha256 and args.baseline_sha256 != target.sha256
        with zipfile.ZipFile(base) as z:
            assert package.read_version(z.read('aurelia_clouds/__init__.py')) == (2,0,0)
            assert len(z.namelist()) == 68 and z.testzip() is None
        source = args.source.resolve(strict=True)
        if out.is_relative_to(legacy) or out.is_relative_to(source):
            raise ValueError('Use a new output directory outside historical assets')
        studies = list(locks) if args.study == 'all' else [args.study]
        plan = dict(studies=studies, detail=args.detail, legacy_import=args.legacy_import, scripts=scripts,
                    baseline=dict(archive=base.name, version='2.0.0', sha256=args.baseline_sha256),
                    candidate=target.report(), inputs={n:inputs(source, n, reference(n)) for n in studies})
        out.mkdir(parents=True, exist_ok=False)
        write(out/'plan.json', plan)
        archives = dict(baseline=base, candidate=target.archive)
        results = {name:run_study(name, out/name, plan, archives, source, blender) for name in studies}
        assert all(sha(path) == plan[role]['sha256'] for role,path in archives.items())
        assert plan['inputs'] == {n:inputs(source,n,reference(n)) for n in studies}
    assert len({(r['blender'],r['build']) for r in results.values()}) == 1
    failed = {n:r['failures'] for n,r in results.items() if r['failures']}
    summary = dict(technical_status='FAIL' if failed else 'PASS', visual_review='REQUIRED',
                   failures=failed, plan=plan, studies=results)
    if args.audit:
        assert read(out/'report.json') == summary
    else:
        write(out/'report.json', summary)
    print(summary['technical_status'], 'Independent visual review required', out, flush=True)
    if failed:
        raise SystemExit(str(failed))


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without -O')
    if '--' in sys.argv and '--python' in sys.argv:
        mode, name, tmp, out, detail, flag = sys.argv[sys.argv.index('--')+1:]
        worker(mode, name, Path(tmp), Path(out), float(detail), bool(int(flag)))
    else:
        main()
