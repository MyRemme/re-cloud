"""T15. Render four locked v1.6.3 studies. Repeat the command to resume a partial run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

here = Path(__file__).resolve().parent
repo = here.parents[1]
v16 = here.parent/'v16'
sys.path.insert(0, str(v16))
from measure import difference, image
from verify_restore import check, package

legacy = repo/'releases'/'qa16'/'1.6.3'
legacy_sha = '6c19c1d29db04adf3d0f68fdad5a1cc2938278b6673395e09eaf10cfedfacfe9'
studies = ('Ember', 'Azure', 'Lilac', 'Jade')
labels = ('before', 'repeat', 'after', 'fast', 'restored')
# Each tuple gives the output, historical folder, engine, samples and EEVEE tile divisor.
plans = (('regression', 'render', 'CYCLES', 16, None),
         ('regression', 'render', 'EEVEE', 16, '2'),
         ('showcase', 'showcase', 'EEVEE', 256, '1'))
locks = ('camera', 'lens', 'sun', 'energy', 'world', 'volumes', 'resolution',
         'frame', 'transform', 'look', 'exposure')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def snapshot(source, paths):
    result = {}
    for relative in sorted(paths):
        path = source/relative
        stat = path.stat()
        result[relative] = dict(sha256=sha(path), bytes=stat.st_size, mtime_ns=stat.st_mtime_ns)
    return result


def load(path):
    return json.loads(path.read_bytes())


def write(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    temp.replace(path)


def jobs():
    for folder, old, engine, samples, tile in plans:
        for name in studies:
            prefix = name+('_EEVEE' if tile else '')
            yield dict(name=name, prefix=prefix, key=folder+'/'+prefix, reader=legacy/old,
                       folder=folder, engine=engine, samples=samples, tile=tile)


def references(source):
    """Fail before launching Blender if any historical shot, PNG or required grid is missing."""
    logs, hashes, locked, expected = {}, {}, {}, {}
    for job in jobs():
        name, prefix = job['name'], job['prefix']
        path = job['reader']/(prefix+'_restore.json')
        log = load(path)
        shot = log['shot']
        assert log['archive_sha256'] == legacy_sha and log['addon_version'] == [1, 6, 3]
        assert log['scene'] == name and log['mode'] == 'restore' and log['status'] == 'PASS'
        assert log['vdb_unchanged'] and len(log['vdb_sha256']) == log['volumes'] > 0
        assert shot['engine'] == log['engine'] == ('BLENDER_EEVEE' if job['tile'] else 'CYCLES')
        assert shot['samples'] == job['samples'] and shot['resolution'] == [1280, 720]
        assert shot.get('volumetric_tile_size') == job['tile']
        fields = {key: shot[key] for key in locks}
        assert locked.setdefault(name, fields) == fields
        assert [r['label'] for r in log['renders']] == list(labels)
        for row in log['renders']:
            assert row['image'] == prefix+'_'+row['label']+'.png'
            assert sha(job['reader']/row['image']) == row['sha256']
        if job['folder'] == 'showcase':
            assert shot['volumetric_samples'] == 64
            for filename, digest in log['vdb_sha256'].items():
                assert Path(filename).name == filename and filename.endswith('.vdb')
                assert expected.setdefault('CloudBakes/'+filename, digest) == digest
        logs[job['key']] = log
        hashes[job['key']] = sha(path)
    # The 16-sample historical VDBs were rebuilt for the showcase. Use only
    # that retained set, and compare the older outputs as decoded RGB images.
    files = snapshot(source, list(expected)+[name+'_base.blend' for name in studies])
    assert all(files[k]['sha256'] == digest for k, digest in expected.items())
    for job in jobs():
        name = job['name']
        assert logs[job['key']]['vdb_sha256'].keys() == logs['showcase/'+name+'_EEVEE']['vdb_sha256'].keys()
    return logs, hashes, files


def audit(directory, job, target, logs):
    old = logs[job['key']]
    retained = logs['showcase/'+job['name']+'_EEVEE']
    log, result = check(directory, target, job['name'], old['engine'])
    # The first 1.6.3 regression logs did not record the 64 depth steps.
    expected = dict(old['shot'])
    if job['tile']:
        expected.setdefault('volumetric_samples', 64)
    assert log['shot'] == expected, 'Camera, light, world, placement, exposure or sampling changed'
    assert all(log[key] == old[key] for key in ('blender', 'objects', 'materials', 'volumes'))
    assert log['vdb_sha256'] == retained['vdb_sha256'] and log['total_bytes'] == retained['total_bytes']
    for row, previous in zip(log['renders'], old['renders'], strict=True):
        current = image(directory, row)
        original = image(job['reader'], previous)
        assert current.shape == original.shape
        result['images'][row['label']].update(seconds=row['seconds'], reference_sha256=previous['sha256'],
                                             vs_163=difference(original, current))
    result.update(status='PASS', blender=log['blender'], archive_sha256=log['archive_sha256'],
                  shot_locked=True, shot=log['shot'], objects=log['objects'], materials=log['materials'],
                  vdb_sha256=log['vdb_sha256'], vdb_unchanged=log['vdb_unchanged'],
                  same_vdb_as_historical_render=log['vdb_sha256'] == old['vdb_sha256'],
                  log_sha256=sha(directory/(job['prefix']+'_restore.json')))
    return result


def launch(blender, target, studio, destination, job):
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        env = dict(os.environ, TEMP=tmp, TMP=tmp, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        for name in ('RESOURCES', 'SCRIPTS', 'CONFIG', 'EXTENSIONS', 'DATAFILES'):
            path = Path(tmp)/name.lower()
            path.mkdir()
            env['BLENDER_USER_'+name] = str(path)
        stage = Path(tmp)/'frames'
        command = [str(blender), '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1',
                   '--python', str(v16/'render.py'), '--', '--source', str(studio), '--out', str(stage),
                   '--archive', str(target.archive), '--study', job['name'], '--mode', 'restore', '--also-fast',
                   '--width', '1280', '--engine', job['engine'], '--samples', str(job['samples']), '--step', '.8']
        if job['tile']:
            command.extend(['--eevee-tile-size', job['tile'], '--eevee-steps', '64'])
        with (destination/(job['prefix']+'.log')).open('wb') as log:
            subprocess.run(command, cwd=repo, stdout=log, stderr=subprocess.STDOUT, env=env,
                           check=True, timeout=600)
        # No previous PNG or JSON can satisfy a missing output from this process.
        for suffix in [*(label+'.png' for label in labels), 'restore.json']:
            name = job['prefix']+'_'+suffix
            shutil.copyfile(stage/name, destination/name)


def run(args):
    target = package.candidate(args)
    blender = Path(shutil.which(args.blender) or args.blender).resolve(strict=True)
    source, out = args.source.resolve(), args.directory.resolve()
    if out.is_relative_to(legacy) or out.is_relative_to(source):
        raise ValueError('Choose an output directory separate from the historical assets')
    logs, hashes, files = references(source)
    viewer = here/'render_view.html'
    scripts = (Path(__file__).resolve(), v16/'render.py', v16/'measure.py', v16/'verify_restore.py',
               here.parent/'package.py', viewer)
    inputs = dict(archive=target.report(), blender=str(blender), executable_sha256=sha(blender),
                  scripts={p.name: sha(p) for p in scripts}, source=str(source), files=files,
                  reference_archive_sha256=legacy_sha, reference_logs=hashes)
    out.mkdir(parents=True, exist_ok=True)
    path = out/'report.json'
    if path.is_file():
        report = load(path)
        if report.get('inputs') != inputs:
            raise ValueError('Inputs changed since the checkpoint. Choose a new T15 directory.')
    else:
        if any(out.iterdir()):
            raise ValueError('Cannot resume without a matching report.json')
        report = dict(inputs=inputs, groups={}, units='Absolute differences in decoded RGB8 values',
                      reference='1.6.3 render and showcase, using the retained showcase VDBs')
    report.update(status='RUNNING', resumed=[], inputs_unchanged=False)
    report.pop('error', None)
    write(path, report)
    try:
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            # No Blender process opens the historical projects or their cache.
            studio = Path(tmp)/'Studio16'
            (studio/'CloudBakes').mkdir(parents=True)
            for relative in files:
                shutil.copy2(source/relative, studio/relative)
            copies = snapshot(studio, files)
            assert all(copies[k]['sha256'] == v['sha256'] for k,v in files.items())
            for job in jobs():
                key = job['key']
                folder = out/job['folder']
                folder.mkdir(exist_ok=True)
                if key in report['groups']:
                    try:
                        result = audit(folder, job, target, logs)
                        if result == report['groups'][key]:
                            report['resumed'].append(key)
                            print('RECHECK PASS', key, flush=True)
                            continue
                    except (OSError, ValueError, KeyError, TypeError, AssertionError):
                        pass
                # Invalidate a partial group before replacing any of its files.
                report['groups'].pop(key, None)
                report['current'] = key
                write(path, report)
                print('RENDER', key, flush=True)
                launch(blender, target, studio, folder, job)
                report['groups'][key] = audit(folder, job, target, logs)
                write(path, report)
            assert snapshot(studio, files) == copies, 'The working projects or grids changed'
        assert snapshot(source, files) == files, 'Historical asset digest or modification time changed'
        assert sha(target.archive) == target.sha256
        assert all(sha(p) == inputs['scripts'][p.name] for p in scripts)
        assert set(report['groups']) == {job['key'] for job in jobs()}
        (out/'index.html').write_text(viewer.read_text(encoding='utf8').replace('{{VERSION}}',package.VERSION_TEXT),
                                      encoding='utf8',newline='\n')
        report.update(status='PASS', inputs_unchanged=True)
        report.pop('current', None)
    except BaseException as exc:
        report.update(status='FAIL', error=repr(exc))
        raise
    finally:
        write(path, report)
    print('T15 PASS', path, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blender')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--source', type=Path, required=True)
    package.add_arguments(parser)
    run(parser.parse_args())
