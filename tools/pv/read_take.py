"""Read the measured 48-frame take for the PV voxel shot, without touching its files.
Run with Blender's bundled python.exe, using the actual T29-bake203 plain take.
"""
import hashlib
import json
import os
from pathlib import Path
import sys

if sys.platform=='win32':
    dlls=os.add_dll_directory(str(Path(sys.prefix).parents[1]))

import numpy as np
import openvdb


def read(root,out):
    assert not out.exists()
    meta=json.loads((root/'sequence.json').read_bytes())
    assert meta['dims']==[64,24,32] and meta['count']==len(meta['frames'])==48
    buffers=[]
    for i,expected in enumerate(meta['frames'],1):
        path=root/f'Cloud_{i:05d}.vdb'
        assert hashlib.blake2b(path.read_bytes(),digest_size=32).hexdigest()==expected['blake2b']
        grids={g.name:g for g in openvdb.readAll(str(path))[0]}
        assert set(grids)=={'density','sunlight'}
        frame=[]
        for k in ('density','sunlight'):
            g=grids[k]
            assert g['recipe']==expected['key']
            values=np.zeros(meta['dims'],dtype=np.float32)
            g.copyToArray(values)
            frame.append(values)
        buffers.append(frame)
    raw=np.asarray(buffers)
    np.save(out,raw)
    print(out, raw.shape,np.quantile(raw[:,0][raw[:,0]>0],[0,.1,.5,.9,1]),
          np.quantile(raw[:,1][raw[:,0]>0],[0,.1,.5,.9,1]))


if __name__=='__main__':
    read(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
