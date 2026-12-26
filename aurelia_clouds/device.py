from ctypes import (c_int as ci,c_float as cf,c_char_p as cp,c_uint as cu,c_void_p as ptr,c_ulonglong as device_ptr,
    c_size_t as size,byref,cast,create_string_buffer,WinDLL)
from pathlib import Path
import numpy as np,os,hashlib,time
HERE=Path(__file__).resolve().parent;CACHE=HERE.parent/'cache'
def ok(code,fn):
    if code:raise RuntimeError(f'{fn} returned CUDA status {code}')
class Driver:
    def __init__(self,code='cumulus.ptx'):
        self.lib=WinDLL('nvcuda.dll')
        self.allocations=[]
        self.pool=[]
        self.reuses=0
        self.pool_limit=384*1024**2
        self.cmd('cuInit',cu(0))
        dev=ci();self.cmd('cuDeviceGet',byref(dev),ci(0));self.dev=dev
        name=create_string_buffer(256);self.cmd('cuDeviceGetName',name,ci(256),dev)
        major,minor=ci(),ci()
        self.cmd('cuDeviceGetAttribute',byref(major),ci(75),dev)
        self.cmd('cuDeviceGetAttribute',byref(minor),ci(76),dev)
        self.arch=str(major.value)+str(minor.value)
        print('re_cloud CUDA active device',name.value,'sm_'+self.arch,flush=True)
        self.context=ptr()
        self.cmd('cuDevicePrimaryCtxRetain',byref(self.context),dev)
        self.cmd('cuCtxPushCurrent_v2',self.context)
        try:self.load(code)
        except Exception:
            self.release();raise
    def load(self,code):
        module=(HERE/code).read_bytes()
        self.mod=ptr();self.cmd('cuModuleLoadData',byref(self.mod),cp(module))
    def cmd(self,name,*a):ok(getattr(self.lib,name)(*a),name)
    def allocate(self,nbytes):
        for i,(length,addr) in enumerate(self.pool):
            if length==nbytes:
                self.reuses+=1
                self.allocations.append(self.pool.pop(i))
                return addr
        p=device_ptr()
        if self.lib.cuMemAlloc_v2(byref(p),size(nbytes)):
            self.flush()
            self.cmd('cuMemAlloc_v2',byref(p),size(nbytes))
        self.allocations.append((nbytes,p))
        return p
    def flush(self):
        while self.pool:self.cmd('cuMemFree_v2',self.pool.pop()[1])
    def memory(self):
        free,total=size(),size()
        self.cmd('cuMemGetInfo_v2',byref(free),byref(total))
        return free.value,total.value
    def upload(self,arr):
        assert arr.flags.c_contiguous
        p=self.allocate(arr.nbytes)
        self.cmd('cuMemcpyHtoD_v2',p,ptr(arr.ctypes.data),size(arr.nbytes))
        return p
    def read(self,p,shape):
        a=np.empty(shape,dtype=np.float32)
        self.cmd('cuMemcpyDtoH_v2',ptr(a.ctypes.data),p,size(a.nbytes))
        return a
    def run(self,kernel,n,*args):
        fn=ptr();self.cmd('cuModuleGetFunction',byref(fn),self.mod,cp(kernel.encode()))
        # Split large jobs for the Windows desktop watchdog, even in background mode.
        for offset in range(0,n,1024*1024):
            count=min(n-offset,1024*1024)
            fields=(ci(offset),ci(n),*args)
            argv=(ptr*len(fields))(*(cast(byref(v),ptr) for v in fields))
            self.cmd('cuLaunchKernel',fn,cu((count+127)//128),cu(1),cu(1),cu(128),cu(1),cu(1),cu(0),None,argv,None)
            self.cmd('cuCtxSynchronize')
    def tidy(self):
        self.pool.extend(self.allocations)
        self.allocations.clear()
        budget=min(self.pool_limit,max(0,self.memory()[0]-768*1024**2))
        retained=sum(n for n,_ in self.pool)
        while retained>budget:
            length,p=self.pool.pop(0)
            self.cmd('cuMemFree_v2',p)
            retained-=length
    def close(self):
        self.tidy();self.flush();self.cmd('cuModuleUnload',self.mod)
        self.release()
    def release(self):
        p=ptr();self.cmd('cuCtxPopCurrent_v2',byref(p))
        self.cmd('cuDevicePrimaryCtxRelease_v2',self.dev)

# Telemetry is optional. Never create a CUDA context on panel redraw.
class Monitor:
    def __init__(self):
        self.lib=None
        self.checked=-1.
        self.label=''
    def sample(self):
        now=time.monotonic()
        if now-self.checked<1.5:return self.label
        self.checked=now
        try:
            if self.lib is None:
                lib=WinDLL('nvml.dll')
                ok(lib.nvmlInit_v2(),'nvml')
                self.lib=lib
                self.handle=ptr()
                ok(lib.nvmlDeviceGetHandleByIndex_v2(cu(0),byref(self.handle)),'handle')
            mem=(device_ptr*3)()
            ok(self.lib.nvmlDeviceGetMemoryInfo(self.handle,byref(mem)),'memory')
            self.label=f'GPU 0 · 显存 {mem[2]/2**30:.1f} / {mem[0]/2**30:.1f} GiB'
        except (OSError,AttributeError,RuntimeError):
            self.label='无法读取显存'
        return self.label
    def close(self):
        if self.lib:
            self.lib.nvmlShutdown()
            self.lib=None
monitor=Monitor()
