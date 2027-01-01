"""Host-side samples on the CUDA ordinal's PCI device, independent of Blender."""
import csv
import ctypes as c
import statistics
import time

clock = time.perf_counter_ns
u32 = c.c_uint32
ptr = c.c_void_p


class Process(c.Structure):
    _fields_ = [('pid',u32), ('used',c.c_uint64), ('gpu_instance',u32), ('compute_instance',u32)]


class Raw(c.Structure):
    # PDH_RAW_COUNTER (FILETIME is two aligned DWORDs).
    _fields_ = [('status',u32), ('time',u32*2), ('first',c.c_int64),
                ('second',c.c_int64), ('multi',u32)]


class Item(c.Structure):
    _fields_ = [('name',c.c_wchar_p), ('value',Raw)]


def checked(fn, *args):
    result = fn(*args)
    if result:
        raise RuntimeError(f'{fn.__name__} failed ({result})')


class Dedicated:
    """Optional WDDM source. Never aggregate adapters by PID alone."""
    def __init__(self, cuda, dev):
        self.query = ptr()
        luid, mask = c.create_string_buffer(8), u32()
        checked(cuda.cuDeviceGetLuid, luid, c.byref(mask), dev)
        if not mask.value or mask.value.bit_count() != 1:
            raise ValueError('No unique Windows device node')
        self.adapter = (int.from_bytes(luid.raw,'little'), mask.value.bit_length()-1)
        self.lib = lib = c.WinDLL('pdh.dll')
        self.counter = ptr()
        checked(lib.PdhOpenQueryW, None, c.c_size_t(0), c.byref(self.query))
        try:
            checked(lib.PdhAddEnglishCounterW, self.query, r'\GPU Process Memory(*)\Dedicated Usage',
                    c.c_size_t(0), c.byref(self.counter))
        except Exception:
            self.close()
            raise

    def close(self):
        self.lib.PdhCloseQuery(self.query)

    def read(self):
        lib = self.lib
        if lib.PdhCollectQueryData(self.query):
            return {}
        size, count = u32(), u32()
        get = lib.PdhGetRawCounterArrayW
        result = get(self.counter, c.byref(size), c.byref(count), None)
        if (result & 0xffffffff) != 0x800007d2 or not size.value:  # PDH_MORE_DATA
            return {}
        buf = c.create_string_buffer(size.value)
        if get(self.counter, c.byref(size), c.byref(count), buf):
            return {}
        data = {}
        items = c.cast(buf, c.POINTER(Item))
        for index in range(count.value):
            item = items[index]
            bits = (item.name or '').lower().split('_')
            if len(bits) != 7 or bits[::2][:2] != ['pid','luid'] or bits[5] != 'phys':
                continue
            if item.value.status not in (0,1) or item.value.first < 0:
                continue
            try:
                pid = int(bits[1])
                adapter = ((int(bits[3],16)<<32) | int(bits[4],16), int(bits[6]))
            except ValueError:
                continue
            if adapter == self.adapter:
                data[pid] = max(item.value.first, data.get(pid, 0))
        return data


class Sampler:
    def __init__(self, legacy, device, interval):
        self.legacy, self.interval = legacy, interval
        self.gpu = ptr()
        self.nv = legacy.library()
        self.dedicated = None
        self.process = []
        self.meta = dict(cuda_ordinal=device, interval_ms=interval, clock='perf_counter_ns')

    def __enter__(self):
        cuda, dev, bus = c.WinDLL('nvcuda.dll'), c.c_int(), c.create_string_buffer(48)
        checked(cuda.cuInit, 0)
        checked(cuda.cuDeviceGet, c.byref(dev), self.meta['cuda_ordinal'])
        checked(cuda.cuDeviceGetPCIBusId, bus, len(bus), dev)
        nv = self.nv
        checked(nv.nvmlInit_v2)
        try:
            checked(nv.nvmlDeviceGetHandleByPciBusId_v2, bus, c.byref(self.gpu))
            name, version = c.create_string_buffer(160), c.create_string_buffer(160)
            checked(nv.nvmlDeviceGetName, self.gpu, name, len(name))
            checked(nv.nvmlSystemGetDriverVersion, version, len(version))
            self.meta.update(pci=bus.value.decode(), name=name.value.decode(), driver=version.value.decode())
            for kind in ('Compute','Graphics'):
                for v in ('v3','v2'):
                    fn = getattr(nv, f'nvmlDeviceGet{kind}RunningProcesses_{v}', None)
                    if fn is not None:
                        self.process.append(fn)
                        break
            self.meta['process_api'] = [fn.__name__ for fn in self.process]
            try:
                self.dedicated = Dedicated(cuda, dev)
                self.meta['pdh_adapter'] = self.dedicated.adapter
            except (RuntimeError, AttributeError, OSError, ValueError) as exc:
                self.meta['pdh_unavailable'] = str(exc)
            return self
        except BaseException:
            nv.nvmlShutdown()
            raise

    def __exit__(self, *args):
        if self.dedicated:
            self.dedicated.close()
        self.nv.nvmlShutdown()

    def process_bytes(self):
        data = {}
        for fn in self.process:
            n = u32(64)
            table = (Process*n.value)()
            result = fn(self.gpu, c.byref(n), table)
            if result == 7:  # NVML_ERROR_INSUFFICIENT_SIZE
                table = (Process*n.value)()
                result = fn(self.gpu, c.byref(n), table)
            if result:
                continue
            for item in table[:n.value]:
                if item.used < 2**63:  # WDDM can return NVML_VALUE_NOT_AVAILABLE.
                    data[item.pid] = max(item.used, data.get(item.pid, 0))
        return data

    def sample(self):
        nv, h = self.nv, self.gpu
        memory, util, temp = self.legacy.Memory(), self.legacy.Utilization(), u32()
        t0 = clock()
        checked(nv.nvmlDeviceGetMemoryInfo, h, c.byref(memory))
        t1 = clock()
        if not memory.total or memory.used > memory.total:
            raise RuntimeError('Invalid device memory sample')
        processes = self.process_bytes()
        t2 = clock()
        dedicated = self.dedicated.read() if self.dedicated else {}
        t3 = clock()
        busy = None if nv.nvmlDeviceGetUtilizationRates(h, c.byref(util)) else util.gpu
        degrees = None if nv.nvmlDeviceGetTemperature(h, 0, c.byref(temp)) else temp.value
        return ((t0+t1)//2, memory.used, (t1+t2)//2, processes, (t2+t3)//2, dedicated,
                busy, degrees, (clock()-t0)/1e6)

    def collect(self, proc, timeout):
        # The supervisor owns the clock. No IPC on the add-on's critical path.
        samples = []
        deadline = clock()
        finish = deadline + timeout*10**9
        interval = self.interval*10**6
        while True:
            samples.append(self.sample())
            if proc.poll() is not None:
                return samples
            now = clock()
            if now > finish:
                raise TimeoutError('Blender preview run exceeded its limit')
            deadline += max(1, 1+(now-deadline)//interval)*interval
            time.sleep(max(0, deadline-clock())/1e9)


def stats(points, t0, t1):
    prior = [v for t,v in points if t0-500_000_000 <= t < t0 and v is not None]
    values = [(t,v) for t,v in points if t0 <= t <= t1 and v is not None]
    times = [t0, *(t for t,_ in values), t1]
    gap = max(b-a for a,b in zip(times,times[1:]))/1e6
    peak = max((v for _,v in values), default=None)
    idle = statistics.median(prior) if prior else None
    return dict(samples=len(values), idle_samples=len(prior), max_gap_ms=round(gap,3),
                idle_median_bytes=idle, peak_bytes=peak,
                peak_minus_idle_bytes=None if idle is None or peak is None else peak-idle)


def align(out, samples, rows, interval):
    # Suppress data for every process outside this single cold/hit pair.
    assert len({r['worker_pid'] for r in rows}) == len({r['blender_pid'] for r in rows}) == 1
    worker, blender = rows[0]['worker_pid'], rows[0]['blender_pid']
    assert worker != blender
    with (out/'memory.csv').open('w', newline='', encoding='utf8') as stream:
        csv_out = csv.writer(stream)
        csv_out.writerow(['card_ns','card_bytes','nvml_ns','worker_nvml','blender_nvml','pdh_ns',
                          'worker_dedicated','blender_dedicated','util_pct','temp_c','query_ms'])
        for t,mem,u,nv,v,pdh,*rest in samples:
            csv_out.writerow([t,mem,u,nv.get(worker),nv.get(blender),v,pdh.get(worker),pdh.get(blender),*rest])
    for trial in rows:
        t0,t1 = trial['start_ns'], trial['end_ns']
        assert samples[0][0] <= t0-500_000_000 < t1 <= samples[-1][0]
        result = {'card':stats([(r[0],r[1]) for r in samples], t0,t1)}
        for name, pid in [('worker',worker), ('blender',blender)]:
            for src, i in [('nvml',2), ('dedicated',4)]:
                result[name+'_'+src] = stats([(r[i],r[i+1].get(pid)) for r in samples], t0,t1)
        card = result['card']
        result['card_limited'] = card['samples'] < 3 or card['max_gap_ms'] > max(4*interval, 40)
        trial['memory'] = result
