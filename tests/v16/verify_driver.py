"""Exercise CUDA failure paths, real cloud-sea replacement and repeated previews."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bpy
import numpy as np
import openvdb

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

device = addon.device
retain, release = 'cuDevicePrimaryCtxRetain', 'cuDevicePrimaryCtxRelease_v2'
push, pop = 'cuCtxPushCurrent_v2', 'cuCtxPopCurrent_v2'
load, unload = 'cuModuleLoadData', 'cuModuleUnload'
memory, free = 'cuMemGetInfo_v2', 'cuMemFree_v2'


class FakeCUDA:
    def __init__(self, *failures):
        self.failures = failures
        self.calls = []
        self.freed = []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append(name)
            if name == free:
                self.freed.append(args[0].value)
            if name in self.failures:
                return 999
            if name == 'cuMemAlloc_v2':
                args[0]._obj.value = self.calls.count(name)
            elif name == memory:
                args[0]._obj.value = 2**30
            return 0
        return call

    def check(self):
        for acquired, cleanup in ((retain, release), (push, pop), (load, unload)):
            expected = self.calls.count(acquired) if acquired not in self.failures else 0
            assert self.calls.count(cleanup) == expected, (self.failures, cleanup, self.calls)
        assert sorted(self.freed) == list(range(1, self.calls.count('cuMemAlloc_v2')+1)), self.freed


def expect_error(first, operation):
    try:
        operation()
    except RuntimeError as exc:
        assert str(exc).startswith(first+' '), (first, exc)
        return exc
    raise AssertionError('Expected failure at '+first)


def close_twice(driver, fake):
    calls = fake.calls.copy()
    driver.close()
    assert fake.calls == calls, fake.calls


def lifecycle():
    cases = [(retain,), (push,), (load, pop), (memory,), (unload,), (pop,), (release,),
             (free, unload, pop, release), ()]
    for failures in cases:
        fake = FakeCUDA(*failures)
        with patch.object(device, 'WinDLL', return_value=fake):
            if failures and failures[0] in (retain, push, load):
                expect_error(failures[0], device.Driver)
            else:
                driver = device.Driver()
                driver.allocate(8)
                driver.allocate(16)
                if memory in failures:
                    expect_error(memory, driver.tidy)
                    driver.close()
                else:
                    driver.tidy()
                    driver.allocate(8)
                    assert driver.reuses == 1
                    if failures:
                        expect_error(failures[0], driver.close)
                    else:
                        driver.close()
                close_twice(driver, fake)
        fake.check()
    return len(cases)


def failed_bakes(root, recipe):
    first = 'cuMemcpyHtoD_v2'
    for shared in (False, True):
        fake = FakeCUDA(first, memory if shared else unload)
        with patch.object(device, 'WinDLL', return_value=fake):
            driver = device.Driver() if shared else None
            factory = (lambda: driver) if shared else None
            error = expect_error(first, lambda: addon.E.bake(recipe, root, True, device_factory=factory))
            assert (memory if shared else unload) in ' '.join(error.__notes__)
            if shared:
                assert memory in fake.calls
                driver.close()
                close_twice(driver, fake)
        fake.check()
        assert not list(root.glob('*.vdb'))


def cloud_sea(root):
    ctx = bpy.context
    settings = ctx.scene.ac_cloud
    settings.folder = str(root)
    settings.sea_count = 4
    settings.sea_lock = settings.sea_replace = True
    settings.sea_seed = 10

    def generate():
        addon.run(ctx, 'SEA_GENERATE')
        ctx.view_layer.update()

    def inventory():
        return tuple({item.session_uid for item in group}
                     for group in (bpy.data.collections, bpy.data.objects, bpy.data.volumes, bpy.data.materials))

    generate()
    layer, = [c for c in ctx.scene.collection.children if c.get('ac_cloud_sea')]
    original = inventory()
    files = {path: path.stat().st_mtime_ns for path in root.glob('Cloud_*.vdb')}
    assert files and len([ob for ob in layer.objects if ob.type == 'VOLUME']) == 4
    cmd = device.Driver.cmd
    upload = 'cuMemcpyHtoD_v2'
    for seed, first in ((11, unload), (12, upload)):
        settings.sea_seed = seed
        calls = []
        primary = RuntimeError(first + ' test failure')

        def inject(driver, name, *args):
            calls.append(name)
            if name == upload and first == upload:
                raise primary
            cmd(driver, name, *args)
            if name == unload:  # Unload for real before simulating the error.
                raise primary if first == unload else RuntimeError(unload + ' test failure')

        with patch.object(device.Driver, 'cmd', inject):
            error = expect_error(first, generate)
        assert error is primary
        if first == upload:
            assert unload in ' '.join(error.__notes__)
        assert calls[-3:] == [unload, pop, release] and calls.count(release) == 1
        assert inventory() == original and layer.name in ctx.scene.collection.children
        assert all(path.stat().st_mtime_ns == stamp for path, stamp in files.items())

    # The successful bakes preceding a close failure remain reusable.
    settings.sea_seed = 11
    with patch.object(device, 'Driver', side_effect=AssertionError('unexpected cache miss')):
        generate()
    assert len([o for o in ctx.scene.objects if o.type == 'VOLUME']) == 4
    assert not (original[2] & inventory()[2])
    return dict(close_failure=True, original_error_preserved=True, cached_retry=True)


def real_previews(root, recipe):
    paths = set()
    results = []
    for _ in range(2):
        path, hit = addon.E.bake(recipe, root, True, refresh=True)
        assert not hit and path not in paths
        paths.add(path)
        digests = {}
        for grid in openvdb.readAll(str(path))[0]:
            assert grid['recipe'] == recipe[2] and grid.activeVoxelCount() > 0
            field = np.empty(recipe[0]['dims'], dtype=np.float32)
            grid.copyToArray(field)
            assert np.isfinite(field).all()
            digests[grid.name] = hashlib.sha256(field).hexdigest()
        assert set(digests) == {'density', 'sunlight'}
        results.append(digests)
    assert results[0] == results[1]
    baseline = json.loads((here.parent/'v14'/'bench_140_a.json').read_bytes())['static96']
    return dict(previews=len(paths), fields=results[0], matches_v14=results[0] == baseline['hash'])


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-driver-') as tmp:
        sc = bpy.context.scene
        sc.ac_live = False
        sc.ac_cloud.preview = '96'
        plan = addon.E.plan(sc.ac_cloud, None, True)
        cases = lifecycle()
        failed_bakes(Path(tmp), plan)
        report = dict(status='PASS', lifecycle=cases, failed_bakes=2,
                      cloud_sea=cloud_sea(Path(tmp)/'sea'), **real_previews(Path(tmp), plan))
finally:
    addon.unregister()
(here/'driver_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
print('DRIVER PASS', report, flush=True)
