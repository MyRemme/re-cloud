"""Exercise a patch bump in a disposable tree. Add --blender PATH for real upgrade tests."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]


def check(work, blender):
    shutil.copytree(root/'aurelia_clouds', work/'aurelia_clouds', ignore=shutil.ignore_patterns('__pycache__'))
    for script in ('package.py', 'v16/release.py', 'v16/verify_install.py', 'v16/verify_gui.py'):
        dest = work/'tests'/script
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root/'tests'/script, dest)

    subprocess.run([sys.executable, 'tests/package.py'], cwd=work, check=True)
    old = next(work.glob('re-cloud-*.zip'))
    previous = old.stem.removeprefix('re-cloud-')
    version = tuple(map(int, previous.split('.')))
    bumped = (*version[:2], version[2]+1)
    expected = '.'.join(map(str, bumped))
    init = work/'aurelia_clouds/__init__.py'
    data = init.read_bytes()
    init.write_bytes(data.replace(str(version).encode(), str(bumped).encode(), 1))

    # Import the copied tools only after the edit. Never build in the working tree.
    sys.path.insert(0, str(work/'tests/v16'))
    import release
    assert release.root == work and release.package.VERSION == bumped
    target = release.build_twice(work)
    assert target.archive == work/f're-cloud-{expected}.zip'
    assert target.report()['version'] == expected and target.files == len(release.package.release_files())
    assert (work/'package0.log').read_bytes() == (work/'package1.log').read_bytes()
    parser = argparse.ArgumentParser()
    release.package.add_arguments(parser)
    assert release.package.candidate(parser.parse_args(target.args())) == target
    # Cross-toolchain consumers can verify a supplied artifact without rebuilding it.
    verify = [sys.executable, '-B', 'tests/package.py', '--verify', str(target.archive), '--sha256']
    stamp = target.archive.stat().st_mtime_ns
    subprocess.run([*verify, target.sha256], cwd=work, check=True, stdout=subprocess.PIPE)
    wrong_digest = subprocess.run([*verify, '0'*64], cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert wrong_digest.returncode and b'expected SHA-256' in wrong_digest.stdout
    assert target.archive.stat().st_mtime_ns == stamp

    # Relabel the old package so a filename-only check would pass.
    wrong = work/'stale'/target.archive.name
    wrong.parent.mkdir()
    shutil.copyfile(old, wrong)
    for script in ('release', 'verify_install', 'verify_gui'):
        proc = subprocess.run([sys.executable, f'tests/v16/{script}.py', 'unused-blender', '--archive', str(wrong)],
                              cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.returncode != 0 and f'expected version {expected}, got {previous}'.encode() in proc.stdout, proc.stdout
        assert wrong.read_bytes() == old.read_bytes()
    try:
        release.package.verify(target.archive, '0'*64)
    except ValueError as exc:
        assert 'expected SHA-256' in str(exc)
    else:
        raise AssertionError('Mismatched ZIP digest was accepted')

    if blender:
        for name in ('re-cloud-1.4.0.zip', 'tests/v15/fixtures/re_cloud_1.5.0.zip'):
            (work/name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root/name, work/name)
        subprocess.run([sys.executable, 'tests/v16/verify_install.py', blender, *target.args()], cwd=work, check=True)
        results = json.loads((work/'tests/v16/install_report.json').read_bytes())
        assert set(results) == {'1.4.0','1.5.0'}
        for result in results.values():
            assert result['status'] == 'PASS' and target.report().items() <= result.items()
            assert result['runtime_version'] == list(bumped)
            assert result['module'] == 'scripts/addons/aurelia_clouds/__init__.py'
    print('PATCH BUMP PASS', previous, '->', expected, 'upgrades', 'PASS' if blender else 'SKIPPED')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--blender', help='Also test both upgrade and reopen paths in isolated Blender profiles')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='re-cloud-package-') as tmp:
        check(Path(tmp).resolve(), args.blender)
