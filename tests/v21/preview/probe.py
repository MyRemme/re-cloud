"""Optional diagnostic worker entry point. Never used for the timed samples.

Pass the real preview_worker.py path, followed by its unmodified arguments.
The CUDA driver accounts for logical buffer capacities, excluding context,
modules, allocator overhead, host density arrays and non-Driver allocations.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import time


def instrument(driver):
    stats = {}
    previous = dict(active=0, retained=0)
    allocate, tidy, flush = driver.allocate, driver.tidy, driver.flush

    def observe(dev):
        # Require the actual length of a retained allocation (not the most
        # recent requested length) if a future pool starts using best-fit.
        active = sum(int(n) for n, _ in dev.allocations)
        retained = sum(int(n) for n, _ in dev.pool)
        previous.update(active=active, retained=retained)
        for field, value in [('active', active), ('retained', retained), ('combined', active+retained)]:
            key = field+'_peak_bytes'
            stats[key] = max(value, stats.get(key, 0))

    def alloc(dev, *args, **kwargs):
        before = dev.reuses
        address = allocate(dev, *args, **kwargs)
        stats['allocate_calls'] += 1
        stats['pool_hits'] += int(dev.reuses-before)
        observe(dev)
        return address

    def wrap(fn):
        def tracked(dev, *args, **kwargs):
            observe(dev)
            result = fn(dev, *args, **kwargs)
            observe(dev)
            return result
        return tracked

    driver.allocate, driver.tidy, driver.flush = alloc, wrap(tidy), wrap(flush)

    def capture(run, *args, **kwargs):
        stats.clear()
        stats.update(pid=os.getpid(), allocate_calls=0, pool_hits=0,
                     active_peak_bytes=previous['active'], retained_peak_bytes=previous['retained'],
                     combined_peak_bytes=sum(previous.values()))
        result = run(*args, **kwargs)
        # A disk hit can leave a warm CUDA pool resident with no allocations.
        result['pool_probe'] = dict(stats, active_end_bytes=previous['active'],
                                    retained_end_bytes=previous['retained'])
        return result
    return capture


def timed_code(worker):
    # Only the diagnostic child uses this in-memory copy. If the IPC loop
    # changes, keep the original implementation and skip these timestamps.
    source = worker.read_text(encoding='utf8')
    write = ("        write_pending(tmp, result)" if "def write_pending(" in source else
             "        tmp.write_text(json.dumps(result), encoding='utf8')")
    edits = [
        ("            job = json.loads((root/'request.json').read_text(encoding='utf8'))",
         "            _accepted = _clock()\n", "\n            _parsed = _clock()"),
        ("            result = worker_request(job, solve)", "", "\n            _solved = _clock()"),
        (write, "", "\n        _written = _clock()"),
        ("                tmp.replace(root/'done.json')", "",
         "\n                if 'error' not in result:\n"
         "                    _stages.append((_accepted,_parsed,_solved,_written,_clock()))"),
    ]
    for text, before, after in edits:
        if source.count(text)!=1:
            return None
        source = source.replace(text,before+text+after)
    return compile(source,str(worker),'exec')


def main():
    report = Path(sys.argv.pop(1))
    sys.argv.pop(0)
    worker = Path(sys.argv[0]).resolve()
    assert worker.name == 'preview_worker.py'
    spec = importlib.util.spec_from_file_location('measured_worker', worker)
    module = importlib.util.module_from_spec(spec)
    stages = []
    code = timed_code(worker)
    if code is None:
        spec.loader.exec_module(module)
    else:
        module._clock, module._stages = time.perf_counter_ns, stages
        exec(code,module.__dict__)
    request = module.worker_request
    capture = None

    def tracked(*args, **kwargs):
        nonlocal capture
        # main() has set up DLL lookup and imported the original worker package.
        if capture is None:
            from aurelia_worker.device import Driver
            capture = instrument(Driver)
        return capture(request, *args, **kwargs)

    module.worker_request = tracked
    module.main()
    # Emit once after the parent closes stdin, never between two requests.
    report.write_text(json.dumps(dict(pid=os.getpid(),stages=stages)),encoding='utf8')


if __name__ == '__main__':
    main()
