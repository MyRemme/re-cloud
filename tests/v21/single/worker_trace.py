"""Host spans for one isolated process. Install after the untimed MODEL operation.

No change to the worker request, result or file format. Never retain arrays.
The final JSON write happens only after the last measured request.
"""
import atexit
import json
import os
from pathlib import Path
import sys
import time
import weakref

clock = time.perf_counter_ns
requests = []
current = None
arrays = {}


def begin():
    global current
    assert current is None
    current = dict(start=clock(), spans=[])
    requests.append(current)


def mark(label):
    current[label] = clock()


def finish():
    global current
    mark('end')
    current = None


def span(label, start, size=0):
    current['spans'].append([label,start,clock(),size])


def save():
    with Path(os.environ['RC_T29_SINGLE']).open('x', encoding='utf8') as stream:
        json.dump(dict(pid=os.getpid(), requests=requests), stream, separators=(',',':'))


def wrap(obj, method, label):
    original = getattr(obj, method)

    def timed(*args, **kwargs):
        if current is None:
            return original(*args, **kwargs)
        start = clock()
        result = original(*args, **kwargs)
        span(label or 'cuda_'+args[1], start)
        return result
    setattr(obj, method, timed)


def install(engine, driver, vdb, *, worker=False):
    if worker:
        atexit.register(save)
    engine._single_probe = sys.modules[__name__]
    wrap(engine, 'plan', 'plan')
    wrap(driver, '__init__', 'cuda_init')
    wrap(driver, 'run', None)
    # In-process BAKE closes its driver. Persistent previews only call tidy.
    wrap(driver, 'tidy' if worker else 'close', 'cuda_cleanup')
    wrap(vdb, 'write', 'vdb_write')
    wrap(vdb, 'readAllGridMetadata', 'vdb_metadata')
    cmd = driver.cmd
    directions = {'cuMemcpyHtoD_v2':'htod', 'cuMemcpyDtoH_v2':'dtoh'}

    def transfer(dev, name, *args):
        if current is None or name not in directions:
            return cmd(dev, name, *args)
        start = clock()
        result = cmd(dev, name, *args)
        span(directions[name], start, int(args[-1].value))
        return result
    driver.cmd = transfer
    distance = engine.distance_and_mask

    def sdf(model, mesh):
        if current is None:
            return distance(model, mesh)
        start = clock()
        data = distance(model, mesh)
        span('sdf',start)
        entry = data[0]
        key = (model['mesh'], tuple(model['dims']), model['pitch'], model['band'],
               bool(model.get('baked_shell')), model['shell'])
        previous = arrays.get(key)
        current.update(sdf_hit=bool(engine.LAST_STATS['sdf_hit']), sdf_key=key,
                       same_array=previous is not None and previous() is entry,
                       sdf_bytes=int(entry.nbytes))
        arrays[key] = weakref.ref(entry)
        return data
    engine.distance_and_mask = sdf
