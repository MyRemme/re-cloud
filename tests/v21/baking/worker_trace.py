"""Instrumentation imported only by preview_worker.py in the temporary trace copy.

Keep the pipe, JSON messages and VDBs intact. Do no extra I/O until shutdown.
All times are host perf_counter_ns. Driver.run includes lookup, launches and
cuCtxSynchronize. These are not CUDA event timings or device occupancy data.
"""
import atexit
import json
import os
from pathlib import Path
import sys
import time

clock = time.perf_counter_ns
requests = []
report = dict(pid=os.getpid(), requests=requests)


def begin():
    requests.append(dict(accepted=clock(), spans=[]))


def mark(name):
    requests[-1][name] = clock()


def span(name, start, count=0):
    requests[-1]['spans'].append([name, start, clock(), count])


def wrap(obj, method, name):
    original = getattr(obj, method)

    def record(*args, **kwargs):
        start = clock()
        result = original(*args, **kwargs)
        if requests and 'published' not in requests[-1]:
            span(name or 'cuda_'+args[1], start)
        return result
    setattr(obj, method, record)


def install(engine, take, Driver, vdb):
    if 'RC_T29' not in os.environ:
        return
    output = Path(os.environ['RC_T29'])

    @atexit.register
    def flush():
        report['shutdown'] = clock()
        with output.open('x', encoding='utf8') as stream:
            json.dump(report, stream, separators=(',', ':'))

    engine._t29 = sys.modules[__name__]
    wrap(engine, 'plan', 'plan')
    wrap(take, 'digest', 'digest')
    wrap(vdb, 'write', 'vdb_write')
    wrap(vdb, 'readAllGridMetadata', 'vdb_header')
    wrap(vdb, 'readAll', 'vdb_read')
    wrap(Driver, '__init__', 'cuda_init')
    wrap(Driver, 'run', None)
    wrap(Driver, 'tidy', 'cuda_tidy')
    cmd = Driver.cmd
    directions = {'cuMemcpyHtoD_v2': 'htod', 'cuMemcpyDtoH_v2': 'dtoh'}

    def copy(self, name, *args):
        if name not in directions:
            return cmd(self, name, *args)
        start = clock()
        result = cmd(self, name, *args)
        span(directions[name], start, int(args[-1].value))
        return result
    Driver.cmd = copy
    report['installed'] = clock()
