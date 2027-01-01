"""Verify CUDA selection in a disposable Blender session, including a simulated second GPU."""
import ctypes as c
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import bpy

if not bpy.app.background or '--factory-startup' not in sys.argv or bpy.data.filepath:
    raise RuntimeError('Use Blender -b --factory-startup with no .blend file')

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

ctx, sc = bpy.context, bpy.context.scene
device, pv, job = addon.device, addon.live.preview, addon.sequence.job


def act(action):
    return addon.run(ctx, action)


def fails(operation, message):
    try:
        operation()
    except (RuntimeError, ValueError) as exc:
        assert message in str(exc), (message, exc)
        return
    raise AssertionError('Missing error: '+message)


def poll_job():
    deadline = time.monotonic()+60.
    while job.active:
        assert time.monotonic() < deadline, job.status
        job.poll(ctx)
        time.sleep(.005)


def poll_preview(ob, previous, error=None):
    deadline = time.monotonic()+60.
    while True:
        pv.poll()
        assert time.monotonic() < deadline, pv.message
        if pv.failure:
            assert error and error in pv.message, pv.message
            return
        if ob.ac_cloud.key != previous and not pv.job:
            assert not error and ob.ac_cloud.snapshot == addon.snapshot(ob)
            return
        time.sleep(.006)


class SimulatedCards:
    """CUDA ordinals 0 and 1 have opaque handles 40 and 41, reversed NVML order."""
    def __init__(self):
        self.ordinals, self.retained, self.released = [], [], []
        self.buses = (b'0000:09:00.0', b'0000:02:00.0')
        self.fail_lookup = False

    def __getattr__(self, name):
        def call(*args):
            if name == 'cuDeviceGetCount':
                args[0]._obj.value = 2
            elif name == 'cuDeviceGetName':
                args[0].value = f'Fake GPU {args[2].value-40}'.encode()
            elif name == 'cuDeviceGet':
                i = args[1].value
                self.ordinals.append(i)
                if i not in (0, 1):
                    return 101
                args[0]._obj.value = 40+i
            elif name == 'cuDeviceGetPCIBusId':
                args[0].value = self.buses[args[2].value-40]
            elif name == 'nvmlDeviceGetHandleByPciBusId_v2':
                if self.fail_lookup:
                    return 6
                args[1]._obj.value = 2-self.buses.index(args[0].value)
            elif name == 'nvmlDeviceGetMemoryInfo':
                mem = args[1]._obj
                mem[0], mem[2] = args[0].value*8*2**30, 2**30
            elif name == 'cuDevicePrimaryCtxRetain':
                self.retained.append(args[1].value)
            elif name == 'cuDevicePrimaryCtxRelease_v2':
                self.released.append(args[0].value)
            elif name == 'cuMemcpyHtoD_v2':
                return 999  # Abort immediately after choosing the emulated device.
            elif name not in {'cuInit', 'cuDeviceGetName', 'cuDeviceGetAttribute', 'cuCtxPushCurrent_v2',
                              'cuCtxPopCurrent_v2', 'cuModuleLoadData', 'cuModuleUnload', 'cuMemAlloc_v2',
                              'cuMemGetInfo_v2', 'cuMemFree_v2', 'nvmlInit_v2', 'nvmlShutdown'}:
                raise AssertionError(name)
            return 0
        return call


def simulated_cards(ob):
    fake = SimulatedCards()
    with patch.object(device, 'WinDLL', return_value=fake):
        assert device.adapters() == ['Fake GPU 0','Fake GPU 1'] and not fake.retained
        fake.ordinals.clear()
        monitor = device.Monitor()
        assert '16.0 GiB' in monitor.sample(0)
        assert '8.0 GiB' in monitor.sample(1) and monitor.name == 'Fake GPU 1'
        assert bpy.ops.wm.context_set_int(data_path='scene.ac_device_index', value=1) == {'FINISHED'}
        assert sc.ac_device_index == 1
        assert 'GiB' not in monitor.sample(2)
        fake.fail_lookup = True
        assert 'GiB' not in monitor.sample(1)
        fake.fail_lookup = False
        assert '16.0 GiB' in monitor.sample(0)
        monitor.close()
        assert fake.ordinals == [0, 1, 2, 1, 0] and not fake.retained
        fails(lambda: device.Driver(device_index=-1), '设备索引')
        fails(lambda: device.Driver(device_index=2), 'CUDA 设备 2')
        assert not fake.retained
        sc.ac_device_index = 1
        sc.ac_cloud.sea_lock, sc.ac_cloud.sea_count = True, 4
        previous = ob.data
        ob.ac_cloud.seed += 1
        for action in ('PREVIEW', 'BAKE', 'SEA_GENERATE'):
            fails(lambda: act(action), 'cuMemcpyHtoD_v2')
            assert ob.data == previous
        assert fake.retained == fake.released == [41]*3
        assert fake.ordinals[-4:] == [2, 1, 1, 1]
    return dict(reversed_nvml=True, pci_error=True, invalid_rejected=True,
                retained=fake.retained, released=fake.released)


def simulated_transitions(ob):
    launched = []

    def process(args, **kwargs):
        launched.append(int(args[-1]))
        return SimpleNamespace(stdin=BytesIO(), poll=lambda: None, wait=lambda timeout: 0)

    def reply(worker, index):
        assert worker.job
        result = dict(device_index=index, path=bpy.path.abspath(ob.data.filepath),
                      dims=[80, 8, 8], key='obsolete', hit=False)
        (worker.root/'pending').write_text(json.dumps(result), encoding='utf8')
        (worker.root/'pending').replace(worker.root/'done.json')

    previous = ob.data
    with patch.object(addon.live.subprocess, 'Popen', process), patch.object(addon, 'assign_volume') as assign:
        sc.ac_live = sc.ac_adaptive = True
        pv.poll()
        assert launched == [1]
        old = pv.root
        reply(pv, 1)
        sc.ac_device_index = 0
        pv.poll()
        assert not old.exists() and launched == [1, 0] and pv.last_density is None
        reply(pv, 0)
        sc.ac_device_index = 1
        sc.ac_device_index = 0  # Two changes before the next timer tick.
        pv.poll()
        assert launched == [1, 0, 0]
        reply(pv, 1)
        fails(pv.poll, '设备不匹配')
        pv.stop()
        sc.ac_live = sc.ac_adaptive = False
        p = ob.ac_cloud
        p.weather_on = p.animate = True
        p.begin, p.end, p.seq_res, p.seq_sample = 1, 3, '64', 'FIXED'
        for action in ('SEQ_STILL', 'SEQ_START'):
            sc.ac_device_index = 1
            act(action)
            sc.ac_device_index = 1  # Reassigning the same index is not a switch.
            assert job.selection == addon.live.device_key(sc)
            reply(job.worker, 1)
            sc.ac_device_index = 0
            if action == 'SEQ_START':
                sc.ac_device_index = 1
            fails(lambda: job.poll(ctx), '设备已切换')
            assert not job.active and job.worker.proc is None
        assert launched == [1, 0, 0, 1, 1] and not assign.called and ob.data == previous
    return dict(process_indices=launched, stale_attached=False, round_trip_discarded=True, same_index_preserved=True)


def real_card(index, count):
    sc.ac_device_index = index
    label = device.monitor.sample(index)
    assert label.startswith(f'GPU {index} ') and 'GiB' in label, label
    model = device.adapters()[index]
    assert device.monitor.name == model and model
    addon.select(ctx, sc.objects['Cube'])
    sc.ac_cloud.seed = 900 + index*10
    sc.ac_cloud.preview = '96'
    calls, results = [], []
    cmd = device.Driver.cmd

    def observe(driver, name, *args):
        cmd(driver, name, *args)
        if name == 'cuCtxPushCurrent_v2':
            actual = c.c_int()
            cmd(driver, 'cuCtxGetDevice', c.byref(actual))
            assert driver.device_index == index and actual.value == driver.dev.value
            calls.append(index)

    def observer(worker):
        receive = worker.receive
        def collect():
            done = receive()
            if done and 'error' not in done[1]:
                assert not done[1]['hit'] and done[1]['device_index'] == index, done[1]
                results.append(done[1]['device_index'])
            return done
        return patch.object(worker, 'receive', collect)

    with patch.object(device.Driver, 'cmd', observe):
        act('NEW')
        ob = ctx.object
        p = ob.ac_cloud
        p.quality = '256'
        act('BAKE')
        assert calls == [index, index] and p.stage == 'BAKED'
    with observer(pv), observer(job.worker):
        sc.ac_live = True
        p.seed += 1
        poll_preview(ob, p.key)
        pv.stop()
        sc.ac_live = False
        assert p.stage == 'PREVIEW' and p.preview_level == 96
        # Even without a usable CUDA adapter, an unchanged preview stays reusable.
        key, path = p.key, ob.data.filepath
        sc.ac_device_index = count
        assert '复用缓存' in act('PREVIEW') and p.key == key and ob.data.filepath == path
        sc.ac_device_index = index
        act('SEQ_STILL')
        poll_job()
        assert p.stage == 'BAKED'
        p.weather_on = p.animate = True
        p.begin, p.end, p.seq_res, p.seq_sample = 1, 3, '64', 'FIXED'
        act('SEQ_START')
        poll_job()
        assert ob.data.is_sequence and job.n == 3 and job.hits == 0
        assert results == [index]*5
    manifest = (job.dest/'sequence.json').read_bytes()
    assert b'device_index' not in manifest
    sc.ac_device_index = count
    act('SEQ_LOAD')
    assert job.hits == 3 and (job.dest/'sequence.json').read_bytes() == manifest
    return ob, dict(index=index, model=model, panel=label, sync=calls, preview_still_frames=results,
                    cached_preview=True, verified_frames=job.hits)


def missing_card(ob, count):
    sc.ac_device_index = 0
    act('PREVIEW')  # Leave native sequence playback before exercising live preview.
    sc.ac_device_index = count
    message = f'CUDA 设备 {count}'
    assert 'GiB' not in device.monitor.sample(count)
    previous = ob.data
    ob.ac_cloud.seed += 1
    fails(lambda: act('PREVIEW'), message)
    sc.ac_live = True
    poll_preview(ob, ob.ac_cloud.key, error=message)
    sc.ac_live = False
    pv.stop()
    for action in ('SEQ_STILL', 'SEQ_START'):
        act(action)
        fails(poll_job, message)
        assert not job.active and ob.data == previous
    assert not (job.dest/'sequence.json').exists()
    return dict(index=count, sync_rejected=True, live_rejected=True,
                still_rejected=True, sequence_rejected=True)


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud-device-') as tmp:
        sc.ac_cloud.folder = tmp
        sc.ac_live = sc.ac_adaptive = False
        assert sc.ac_device_index == 0 and not sc.bl_rna.properties['ac_device_index'].is_animatable
        lib = device.WinDLL('nvcuda.dll')
        count = c.c_int()
        device.ok(lib.cuInit(0), 'cuInit')
        device.ok(lib.cuDeviceGetCount(c.byref(count)), 'cuDeviceGetCount')
        assert count.value > 0
        cards = []
        for index in range(min(count.value, 2)):
            ob, result = real_card(index, count.value)
            cards.append(result)
        missing = missing_card(ob, count.value)
        sc.ac_device_index = 0
        act('PREVIEW')
        routes = simulated_cards(ob)
        transitions = simulated_transitions(ob)
        report = dict(status='PASS', blender=bpy.app.version_string, cuda_count=count.value,
                      physical=cards, missing=missing, simulated=routes, switches=transitions)
finally:
    addon.unregister()

(here/'device_report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
print('DEVICE PASS', report, flush=True)
