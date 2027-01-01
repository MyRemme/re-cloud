"""Read-only recheck of a retained FIXED run after a worker shutdown error.

Run in Blender -b --factory-startup --disable-autoexec. Pass a shutdown JSON
after --. No operator runs and no files are modified. Never turn a failed
sample into a timing or assert a cause from the child return code.
"""
import hashlib
import json
from pathlib import Path
import sys

import bpy
import numpy as np
import openvdb


def verify(folder, expected):
    manifest = json.loads((folder/'sequence.json').read_bytes())
    assert manifest['key'] == expected['key'] and manifest['dims'] == expected['dims']
    assert manifest['count'] == len(manifest['frames']) == len(expected['frames']) == 48
    assert len(list(folder.glob('*.vdb'))) == 48
    values = []
    for i, (record, frame) in enumerate(zip(manifest['frames'],expected['frames'],strict=True),1):
        path = folder/f'Cloud_{i:05d}.vdb'
        payload = path.read_bytes()
        assert len(payload) == record['size'] and record['key'] == frame['recipe']
        assert hashlib.blake2b(payload,digest_size=32).hexdigest() == record['blake2b']
        grids,_ = openvdb.readAll(str(path))
        assert sorted(g.name for g in grids) == ['density','sunlight']
        for grid in grids:
            assert grid['recipe'] == frame['recipe'] and grid.gridClass == openvdb.GridClass.FOG_VOLUME
            assert grid.saveFloatAsHalf and isinstance(grid,openvdb.FloatGrid)
            a = np.zeros(expected['dims'],np.float32)
            grid.copyToArray(a)
            assert np.isfinite(a).all() and a.max()>0
            basis = [list(grid.transform.indexToWorld(v)) for v in ((0,0,0),(1,0,0),(0,1,0),(0,0,1))]
            meta = dict(sha256=hashlib.sha256(a.tobytes()).hexdigest(),
                        basis=basis,active=grid.activeVoxelCount())
            assert meta == frame[grid.name], (path,grid.name)
        values.append((record['blake2b'],path.stat().st_mtime_ns))
    return values


if __name__=='__main__':
    assert __debug__ and bpy.app.background and not bpy.data.filepath and '--factory-startup' in sys.argv
    path = Path(sys.argv[sys.argv.index('--')+1]).resolve()
    case,index,suffix = path.name.split('-')
    assert case=='resume' and index.isdecimal() and suffix=='shutdown.json'
    data = json.loads(path.read_bytes())
    assert data['returncode'] != 0
    trace = data['trace']
    assert trace['ticks'][-1][2]==48
    expected = json.loads((path.parent/'grids.json').read_bytes())
    full,part = [verify(path.parent/'work'/(kind+'-'+index)/'Sequences'/expected['key'],expected)
                 for kind in ('full','part')]
    assert full[:16]==part[:16]
    print('RECOVERY CHECK',json.dumps(dict(sample=path.name,worker_exit=data['returncode'],
          decoded=96,fields=192,retained_prefix=16,compared_to='grids.json',
          stop_ms=[(b-a)/1e6 for name,a,b in trace['spans'] if name=='stop'],
          performance_sample=False)))
