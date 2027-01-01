"""Run with python -B test_pool.py. Fake CUDA only, no Blender, NumPy or PTX.

Load device.py from this directory or, if installed as a test in the repo,
from aurelia_clouds. Validate the real allocation lists against an independent
ledger of capacities and addresses. These are not hardware measurements.
"""
from collections import Counter
import ctypes
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load_driver():
    here = Path(__file__).resolve().parent
    path = here/'device.py'
    if not path.exists():
        path = next(p/'aurelia_clouds/device.py' for p in here.parents if (p/'aurelia_clouds/device.py').is_file())
    spec = importlib.util.spec_from_file_location('pool_driver', path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, numpy=SimpleNamespace(float32='float32')), \
            patch.object(ctypes, 'WinDLL', create=True, side_effect=AssertionError('real CUDA disabled')):
        spec.loader.exec_module(module)
    return module


device = load_driver()
MIB = 1024**2
ALLOC, FREE = 'cuMemAlloc_v2', 'cuMemFree_v2'
H2D, D2H = 'cuMemcpyHtoD_v2', 'cuMemcpyDtoH_v2'


class CUDA:
    def __init__(self):
        self.free = 4096*MIB
        self.calls = []
        self.owned = {}
        self.freed = []
        self.next = 1
        self.failures = {}
        self.transfers = []
        self.peak = 0

    def __getattr__(self, name):
        def call(*args):
            self.calls.append(name)
            failures = self.failures.get(name)
            status = failures.pop(0) if failures else 0
            if name == FREE:
                address = args[0].value
                self.freed.append(address)
                # Even a failed free must not be attempted twice.
                self.owned.pop(address)
            if status:
                return status
            if name == ALLOC:
                args[0]._obj.value = self.next
                self.owned[self.next] = args[1].value
                self.next += 1
                self.peak = max(self.peak, sum(self.owned.values()))
            elif name == 'cuMemGetInfo_v2':
                args[0]._obj.value = self.free
                args[1]._obj.value = 8192*MIB
            elif name in (H2D,D2H):
                address = args[int(name == D2H)].value
                self.transfers.append((name, address, args[-1].value))
            return 0
        return call


class Pool(unittest.TestCase):
    def driver(self, **options):
        cuda = CUDA()
        with patch.object(device, 'WinDLL', return_value=cuda):
            # The fake module loader accepts any bytes. Do not depend on PTX.
            driver = device.Driver(code='device.py', **options)
        self.addCleanup(self.finish, driver, cuda)
        return driver, cuda

    def finish(self, driver, cuda):
        driver.close()
        calls = cuda.calls.copy()
        driver.close()
        self.assertEqual(calls, cuda.calls)
        self.assertFalse(driver.allocations or driver.pool or cuda.owned)
        self.assertCountEqual(cuda.freed, range(1,cuda.next))
        for operation in ('cuDevicePrimaryCtxRetain','cuCtxPushCurrent_v2','cuModuleLoadData',
                          'cuModuleUnload','cuCtxPopCurrent_v2','cuDevicePrimaryCtxRelease_v2'):
            self.assertEqual(calls.count(operation), 1)

    def ledger(self, driver, cuda):
        blocks = driver.allocations + driver.pool
        self.assertCountEqual(((p.value, n) for n,p in blocks), cuda.owned.items())

    def test_legacy_default_and_small_arguments(self):
        legacy, cuda = self.driver()
        old = legacy.allocate(8*MIB)
        legacy.tidy()
        self.assertIsNot(legacy.allocate(4*MIB), old)
        self.assertEqual(legacy.reuses, 0)
        self.assertEqual(legacy.pool, [(8*MIB,old)])
        self.ledger(legacy, cuda)
        d, cuda = self.driver(preview_pool=True)
        grid, arg = d.allocate(8*MIB), d.allocate(512)
        d.tidy()
        self.assertIsNot(d.allocate(256), arg)
        self.assertIs(d.allocate(512), arg)
        self.assertEqual(d.pool, [(8*MIB, grid)])
        self.ledger(d,cuda)

    def test_smallest_fit_reuses_capacity_not_requested_length(self):
        d, cuda = self.driver(preview_pool=True)
        a,b,c = (d.allocate(n*MIB) for n in (16,6,8))
        d.tidy()
        self.assertIs(d.allocate(7*MIB), c)
        self.assertIs(d.allocate(6*MIB), b)
        self.assertIs(d.allocate(5*MIB), a)
        self.assertEqual(d.reuses, 3)
        self.assertEqual([n for n,_ in d.allocations], [8*MIB,6*MIB,16*MIB])
        self.ledger(d,cuda)
        d.tidy()
        self.assertIs(d.allocate(16*MIB), a)
        self.ledger(d,cuda)

    def test_evict_before_growing_and_never_free_live_buffers(self):
        d, cuda = self.driver(preview_pool=True)
        arg = d.allocate(128)
        small,medium,large = (d.allocate(n*MIB) for n in (2,3,5))
        d.tidy()
        self.assertIs(d.allocate(4*MIB), large)
        d.allocate(6*MIB)
        self.assertEqual(cuda.calls[-3:], [FREE,FREE,ALLOC])
        self.assertCountEqual(cuda.freed, [small.value, medium.value])
        self.assertEqual(d.pool, [(128,arg)])
        self.assertEqual(cuda.peak, 11*MIB+128)
        self.ledger(d,cuda)

    def test_oversize_transfer_and_retention_budget(self):
        d, cuda = self.driver(preview_pool=True)
        grid = d.allocate(16*MIB)
        d.tidy()
        arr = SimpleNamespace(flags=SimpleNamespace(c_contiguous=True), nbytes=4*MIB,
                              ctypes=SimpleNamespace(data=42))
        self.assertIs(d.upload(arr), grid)
        with patch.object(device.np, 'empty', create=True, return_value=arr):
            self.assertIs(d.read(grid, (MIB,)), arr)
        self.assertEqual(cuda.transfers, [(H2D,grid.value,4*MIB),(D2H,grid.value,4*MIB)])
        d.pool_limit = 8*MIB
        d.tidy()
        self.assertFalse(d.pool)
        d.allocate(4*MIB)
        cuda.free = 767*MIB
        d.tidy()
        self.assertFalse(d.pool)
        self.ledger(d,cuda)

    def test_retry_after_oom_and_failing_retry(self):
        d, cuda = self.driver(preview_pool=True)
        arg = d.allocate(128)
        d.tidy()
        cuda.failures[ALLOC] = [2,0]
        active = d.allocate(4*MIB)
        self.assertEqual(cuda.calls[-3:], [ALLOC,FREE,ALLOC])
        self.assertEqual(cuda.freed, [arg.value])
        cuda.failures[ALLOC] = [2,2]
        with self.assertRaisesRegex(RuntimeError, ALLOC+' returned CUDA status 2'):
            d.allocate(8*MIB)
        self.assertEqual(d.allocations, [(4*MIB, active)])
        self.ledger(d,cuda)

    def test_failed_early_free_is_not_retried(self):
        d, cuda = self.driver(preview_pool=True)
        a,b,c = (d.allocate(n*MIB) for n in (2,3,5))
        d.tidy()
        self.assertIs(d.allocate(5*MIB), c)
        cuda.failures[FREE] = [901,902]
        with self.assertRaisesRegex(RuntimeError, FREE+' returned CUDA status 901') as err:
            d.allocate(6*MIB)
        self.assertIn('902', ' '.join(err.exception.__notes__))
        self.assertCountEqual(cuda.freed, [a.value,b.value])
        self.assertEqual(cuda.calls.count(ALLOC), 3)
        self.ledger(d,cuda)

    def test_two_devices_and_repeated_adaptive_tasks(self):
        d, cuda = self.driver(device_index=0, preview_pool=True)
        other, second = self.driver(device_index=1, preview_pool=True)
        other.allocate(52*MIB)
        other.tidy()
        for length in [409600, 32*MIB, 24*MIB, 33*MIB, 17*MIB, 32*MIB]*3:
            d.allocate(256)
            for _ in range(3):
                d.allocate(length)
            self.ledger(d,cuda)
            d.tidy()
            self.assertFalse(d.allocations)
            self.ledger(d,cuda)
            self.ledger(other,second)
        self.assertEqual(cuda.peak, 3*33*MIB+256)
        self.assertEqual(Counter(cuda.calls)[ALLOC], 1+3*3)
        self.assertEqual(second.calls.count(ALLOC), 1)
        self.assertEqual(second.freed, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
