"""Verify T29 host grid checks, kernel arguments and device buffer lifetimes with no GPU."""
import ctypes as ct
import importlib
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np

root=Path(__file__).resolve().parents[2]
pkg=types.ModuleType('buffer_fixture')
pkg.__path__=[str(root/'aurelia_clouds')]
sys.modules[pkg.__name__]=pkg
engine=importlib.import_module(pkg.__name__+'.engine')
worker=importlib.import_module(pkg.__name__+'.preview_worker')
with patch.object(ct,'WinDLL',create=True,side_effect=AssertionError('no GPU')):
    device=importlib.import_module(pkg.__name__+'.device')


class RecycledReply(unittest.TestCase):
    def test_busy_slot(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(worker.time,'sleep') as sleep:
            slot=Path(temp)/'pending'
            slot.write_bytes(b'x'*1024)
            original=Path.write_text
            def busy(path,*args,**kwargs):
                if sleep.call_count<2:
                    raise PermissionError()
                return original(path,*args,**kwargs)
            with patch.object(Path,'write_text',busy):
                worker.write_pending(slot,{'hit':True})
            self.assertEqual(slot.read_bytes(),b'{"hit": true}')
            self.assertEqual(sleep.call_count,2)

    def test_write_failure_is_bounded(self):
        with patch.object(worker.time,'sleep'), patch.object(Path,'write_text') as write:
            for error,count in ((PermissionError,5),(OSError,1)):
                write.reset_mock()
                write.side_effect=error
                with self.assertRaises(error):
                    worker.write_pending(Path('pending'),{})
                self.assertEqual(write.call_count,count)


class Grids(unittest.TestCase):
    def test_quantize_exact(self):
        rng=np.random.default_rng(10)
        values=rng.uniform(-.8,1.3,size=(67,83,149)).astype(np.float32)
        for f in (737/512,520.,.00737,13.715):
            # Include exact halfway values and negative zero at slice boundaries.
            values.flat[262142:262148]=[-0.,0.,.5/f,1.5/f,2.5/f,-.5/f]
            for source in (values,values.T):
                a=source.copy(order='K')
                b=source.copy(order='K')
                a*=f
                np.rint(a,out=a)
                a/=f
                self.assertTrue(engine._grid_values(b,True,f))
                self.assertEqual(a.tobytes(),b.tobytes())

    def test_check_first_and_last_slices(self):
        a=np.zeros((2,512,513),np.float32)
        self.assertFalse(engine._grid_values(a,True))
        self.assertTrue(engine._grid_values(a,False,520.))
        a.flat[-1]=1.
        self.assertTrue(engine._grid_values(a,True))
        a.flat[0]=1.
        for invalid in (np.nan,np.inf,-np.inf):
            a.flat[-1]=invalid
            self.assertFalse(engine._grid_values(a,True))
            self.assertFalse(engine._grid_values(a,False,520.))
        a.fill(.00001)
        self.assertFalse(engine._grid_values(a,True,520.))


class Launch(unittest.TestCase):
    def test_offsets_lifetime_and_lookup(self):
        chunk=1024*1024
        calls=[]
        driver=object.__new__(device.Driver)
        driver._functions={}
        driver.mod=device.ptr(42)
        def record(operation,*args):
            if operation=='cuModuleGetFunction':
                args[0]._obj.value=123
            if operation=='cuLaunchKernel':
                self.assertEqual(args[0].value,123)
                p=args[-2]
                values=[ct.c_int.from_address(p[i]).value for i in range(3)]
                calls.append([operation,*values,args[1].value])
            else:
                calls.append([operation])
        driver.cmd=record
        n=2*chunk+257
        driver.run('puffs',n,device.ci(36))
        driver.run('puffs',1,device.ci(64))
        driver.run('illuminate',chunk,device.ci(72))
        launch='cuLaunchKernel'
        expected=[[launch,0,n,36,8192],[launch,chunk,n,36,8192],[launch,2*chunk,n,36,3],
                  [launch,0,1,64,1],[launch,0,chunk,72,8192]]
        self.assertEqual([c for c in calls if c[0]==launch],expected)
        self.assertEqual(calls.count(['cuModuleGetFunction']),2)
        self.assertTrue(all(calls[i+1]==['cuCtxSynchronize'] for i,c in enumerate(calls) if c[0]==launch))

    def test_lookup_error_not_cached(self):
        driver=object.__new__(device.Driver)
        driver._functions={}
        driver.mod=None
        def fail(*args):
            raise RuntimeError('missing')
        driver.cmd=fail
        with self.assertRaisesRegex(RuntimeError,'missing'):
            driver.run('puffs',20)
        self.assertEqual(driver._functions,{})


class StopAfterLight(Exception):
    pass


class DevicePath(unittest.TestCase):
    def test_sdf_reuse_with_and_without_mask(self):
        dims=(8,8,8)
        host=np.ones(dims,np.float32)
        class Fake:
            def __init__(self):
                self.ptrs=[]
                self.kernels=[]
                self.closed=0
            def allocate(self,size):
                self.ptrs.append(size)
                return len(self.ptrs)
            def upload(self,data):
                return self.allocate(data.nbytes)
            def tidy(self):
                self.closed+=1
            def run(self,name,n,*args):
                self.kernels.append(name)
                if name=='apply_mask':
                    self.mask_inputs=args
                if name=='illuminate':
                    self.output=args[:3]
                    raise StopAfterLight
        for mesh,mask in [(False,None),(True,None),(True,host.copy())]:
            dev=Fake()
            model=dict(dims=dims, lower=(0.,)*3, pitch=1.,seed=13,unit=.01,layers=[1.],
                       boil=.5,opacity=1.,erosion=1.,octaves=2,rough=.75,tint=.1,boost=.5,sun=(0.,0.,1.))
            if mesh:
                model['mesh']='frozen'
            with tempfile.TemporaryDirectory() as temp, patch.dict(sys.modules,openvdb=types.ModuleType('openvdb')), \
                    patch.object(engine,'distance_and_mask',return_value=(host,mask)):
                with self.assertRaises(StopAfterLight):
                    engine.bake((model,np.ones((5,4),np.float32),'test'),Path(temp),False,
                                device_factory=lambda:dev)
            self.assertEqual(dev.closed,1)
            self.assertEqual(len(set(dev.output)),3)
            self.assertEqual(dev.output[2]==1,mesh)
            if mask is not None:
                self.assertEqual(dev.mask_inputs,dev.output[:2])
                self.assertTrue((mask==1).all())
            self.assertEqual(dev.ptrs.count(host.nbytes),3)
            self.assertEqual(dev.kernels,['puffs']+(['apply_mask'] if mask is not None else [])+['illuminate'])
            self.assertTrue(all(dev.ptrs[j-1]==host.nbytes for j in dev.output))
            self.assertTrue((host==1).all())


if __name__=='__main__':
    unittest.main(verbosity=2)
