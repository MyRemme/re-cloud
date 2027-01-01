"""Sample GPU 0 independently of Blender. Run this module for a short smoke test.

    with Monitor(directory) as monitor:
        subprocess.run(command, check=True)

memory.csv uses the host perf_counter_ns clock for alignment with child processes.
The reported peak is the highest whole-device sample, including other applications.
"""
from contextlib import ExitStack
import csv
import ctypes as c
import json
import os
from pathlib import Path
from threading import Event, Thread
import time


INTERVAL_NS = 20_000_000
MIB = 1024**2
FIELDS = ('t_ns', 'used_mib', 'gpu_pct', 'temp_c')


class Memory(c.Structure):
    # nvmlMemory_t, for nvmlDeviceGetMemoryInfo (not the versioned v2 structure).
    _fields_ = [(key, c.c_ulonglong) for key in ('total', 'free', 'used')]


class Utilization(c.Structure):
    _fields_ = [('gpu', c.c_uint), ('memory', c.c_uint)]


def library():
    name = 'libnvidia-ml.so.1'
    if os.name == 'nt':
        name = str(Path(os.environ.get('SystemRoot', r'C:\Windows'))/'System32'/'nvml.dll')
    try:
        lib = c.CDLL(name)
        lib.nvmlErrorString.argtypes = [c.c_int]
        lib.nvmlErrorString.restype = c.c_char_p
        lib.nvmlInit_v2.argtypes = []
        lib.nvmlShutdown.argtypes = []
        lib.nvmlSystemGetDriverVersion.argtypes = [c.c_char_p, c.c_uint]
        lib.nvmlDeviceGetHandleByIndex_v2.argtypes = [c.c_uint, c.POINTER(c.c_void_p)]
        lib.nvmlDeviceGetName.argtypes = [c.c_void_p, c.c_char_p, c.c_uint]
        lib.nvmlDeviceGetMemoryInfo.argtypes = [c.c_void_p, c.POINTER(Memory)]
        lib.nvmlDeviceGetUtilizationRates.argtypes = [c.c_void_p, c.POINTER(Utilization)]
        lib.nvmlDeviceGetTemperature.argtypes = [c.c_void_p, c.c_int, c.POINTER(c.c_uint)]
        return lib
    except (OSError, AttributeError) as exc:
        raise RuntimeError(f'NVML 不可用，请检查 NVIDIA 驱动及 {name}') from exc


class Monitor:
    def __init__(self, directory):
        self.directory = Path(directory)

    def _check(self, function, *args):
        code = function(*args)
        if code:
            reason = self.lib.nvmlErrorString(code)
            message = reason.decode('utf8', 'replace') if reason else str(code)
            raise RuntimeError(f'NVML GPU 0 · {function.__name__} · {message}')

    def __enter__(self):
        self.directory.mkdir(exist_ok=True, parents=True)
        self.lib = library()
        with ExitStack() as resources:
            self._check(self.lib.nvmlInit_v2)
            resources.callback(self._check, self.lib.nvmlShutdown)
            self.device = c.c_void_p()
            self._check(self.lib.nvmlDeviceGetHandleByIndex_v2, 0, c.byref(self.device))
            gpu, driver = c.create_string_buffer(128), c.create_string_buffer(128)
            self._check(self.lib.nvmlDeviceGetName, self.device, gpu, len(gpu))
            self._check(self.lib.nvmlSystemGetDriverVersion, driver, len(driver))
            self.metadata = dict(
                source='NVML', gpu_index=0, gpu=gpu.value.decode(), driver=driver.value.decode(),
                clock='time.perf_counter_ns', interval_ms=INTERVAL_NS/1e6, samples=0, peak_mib=0,
                max_interval_ms=0, max_query_ms=0, scope='whole_device',
                notes=['整卡显存含驱动预留及其他进程占用，不能单独归因于 Blender。',
                       '时间戳取显存查询起止中点。调度抖动与驱动刷新周期可能使采样漏掉短时峰值。',
                       '利用率与温度仅供参考，驱动不支持时留空。'])
            stream = resources.enter_context((self.directory/'memory.csv').open('w', encoding='utf8', newline=''))
            self.writer = csv.writer(stream)
            self.writer.writerow(FIELDS)
            self.stop = Event()
            self.error = None
            self._sample()  # Bracket the entire subprocess, including startup.
            self.worker = Thread(target=self._run, name='nvml-sampler')
            self.worker.start()
            self.resources = resources.pop_all()
        return self

    def _sample(self):
        memory, util, temp = Memory(), Utilization(), c.c_uint()
        start = time.perf_counter_ns()
        self._check(self.lib.nvmlDeviceGetMemoryInfo, self.device, c.byref(memory))
        end = time.perf_counter_ns()
        if not memory.total or memory.used > memory.total:
            raise RuntimeError('NVML GPU 0 显存读数无效')
        stamp = (start+end)//2
        used = round(memory.used/MIB, 3)
        pct = None if self.lib.nvmlDeviceGetUtilizationRates(self.device, c.byref(util)) else util.gpu
        degrees = None if self.lib.nvmlDeviceGetTemperature(self.device, 0, c.byref(temp)) else temp.value
        self.writer.writerow((stamp, used, pct, degrees))
        meta = self.metadata
        if not meta['samples']:
            meta.update(first_ns=stamp, total_mib=round(memory.total/MIB, 3))
        else:
            meta['max_interval_ms'] = max(meta['max_interval_ms'], (stamp-meta['last_ns'])/1e6)
        meta['samples'] += 1
        meta['last_ns'] = stamp
        meta['peak_mib'] = max(meta['peak_mib'], used)
        meta['max_query_ms'] = max(meta['max_query_ms'], (end-start)/1e6)

    def _run(self):
        try:
            deadline = self.metadata['first_ns']+INTERVAL_NS
            while not self.stop.is_set():
                delay = deadline-time.perf_counter_ns()
                if delay > 0:
                    time.sleep(delay/1e9)
                if self.stop.is_set():
                    break
                self._sample()
                # Skip elapsed slots after a stall, never manufacture catch-up samples.
                elapsed = time.perf_counter_ns()-deadline
                deadline += (1+elapsed//INTERVAL_NS)*INTERVAL_NS
        except Exception as exc:
            self.error = exc

    def __exit__(self, exc_type, exc, traceback):
        self.stop.set()
        try:
            with self.resources:
                self.worker.join()
                if self.error is not None:
                    raise self.error
                self._sample()
            meta = self.metadata
            meta['mean_interval_ms'] = (meta['last_ns']-meta['first_ns'])/(meta['samples']-1)/1e6
            meta['status'] = 'PASS' if exc is None else 'ABORTED'
            text = json.dumps(meta, ensure_ascii=False, indent=2)
            (self.directory/'memory.json').write_text(text+'\n', encoding='utf8')
        except Exception as error:
            if exc is None:
                raise
            exc.add_note(f'显存监控同时失败 · {error}')


if __name__ == '__main__':
    import subprocess
    import sys
    import tempfile

    with tempfile.TemporaryDirectory(prefix='re-cloud-nvml-') as tmp:
        directory = Path(tmp)
        code = 'import time; print(time.perf_counter_ns()); time.sleep(1.25); print(time.perf_counter_ns())'
        with Monitor(directory):
            result = subprocess.run([sys.executable, '-B', '-c', code], check=True, capture_output=True)
        start, end = map(int, result.stdout.split())
        meta = json.loads((directory/'memory.json').read_bytes())
        with (directory/'memory.csv').open(encoding='utf8', newline='') as stream:
            rows = list(csv.DictReader(stream))
        stamps = [int(row['t_ns']) for row in rows]
        assert meta['samples'] == len(rows) and meta['status'] == 'PASS'
        assert stamps[0] <= start < end <= stamps[-1] and all(a < b for a,b in zip(stamps, stamps[1:]))
        assert sum(start <= t <= end for t in stamps) >= 20
        assert max(float(row['used_mib']) for row in rows) == meta['peak_mib'] <= meta['total_mib']
        print('NVML PASS', meta, rows[0])
