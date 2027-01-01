from ctypes import (c_int as ci,c_float as cf,c_char_p as cp,c_uint as cu,c_void_p as ptr,c_ulonglong as device_ptr,
    c_size_t as size,byref,cast,create_string_buffer,WinDLL)
from pathlib import Path
import numpy as np,os,hashlib,time
HERE=Path(__file__).resolve().parent;CACHE=HERE.parent/'cache'
def ok(code,fn):
    if code:raise RuntimeError(f'{fn} returned CUDA status {code}')

def cuda_device(cmd, index):
    """Resolve a CUDA ordinal without retaining or pushing a context."""
    if type(index) is not int or not 0 <= index < 2**31:
        raise ValueError('CUDA 设备索引必须是非负整数')
    cmd('cuInit',cu(0))
    dev = ci()
    try:
        cmd('cuDeviceGet',byref(dev),ci(index))
    except RuntimeError as error:
        raise RuntimeError(f'CUDA 设备 {index} 不可用，请检查设备索引（{error}）') from error
    return dev

def _name(cmd, dev):
    name = create_string_buffer(256)
    cmd('cuDeviceGetName',name,ci(len(name)),dev)
    return name.value.decode('utf8','replace')


def adapters():
    # Match the runtime CUDA enumeration. Menu lookup must never retain a context.
    lib = WinDLL('nvcuda.dll')
    def cmd(name,*args):ok(getattr(lib,name)(*args),name)
    cmd('cuInit',cu(0))
    count = ci()
    cmd('cuDeviceGetCount',byref(count))
    result = []
    for index in range(count.value):
        dev = ci()
        cmd('cuDeviceGet',byref(dev),ci(index))
        result.append(_name(cmd,dev))
    return result


def cleanup_step(first, operation, *args):
    """Attempt each release once, preserving the first exception and its traceback."""
    try:
        operation(*args)
    except Exception as error:
        if first is None or first is error:
            return error
        first.add_note(f'CUDA 清理失败 · {error}')
        for note in getattr(error, '__notes__', ()):
            first.add_note(note)
    return first

class Driver:
    # Include adaptive preview grids, but never tie up a voxel buffer for
    # a small list of control balls, layers or weather parameters.
    _GRID_BYTES = 128*1024

    def __init__(self,code='cumulus.ptx',*,device_index=0,preview_pool=False):
        self.lib=WinDLL('nvcuda.dll')
        self.allocations=[]
        self.pool=[]
        self.preview_pool=preview_pool
        self.reuses=0
        self.pool_limit=384*1024**2
        self.device_index=device_index
        self.dev=dev=cuda_device(self.cmd,device_index)
        name=create_string_buffer(256);self.cmd('cuDeviceGetName',name,ci(256),dev)
        major,minor=ci(),ci()
        self.cmd('cuDeviceGetAttribute',byref(major),ci(75),dev)
        self.cmd('cuDeviceGetAttribute',byref(minor),ci(76),dev)
        self.arch=str(major.value)+str(minor.value)
        print('re-cloud CUDA active device',device_index,name.value,'sm_'+self.arch,flush=True)
        self.context=ptr()
        self.mod=None
        self._functions={}
        self._pushed=False
        self._retained=False
        self.cmd('cuDevicePrimaryCtxRetain',byref(self.context),dev)
        self._retained=True
        try:
            self.cmd('cuCtxPushCurrent_v2',self.context)
            self._pushed=True
            self.load(code)
        except BaseException as error:
            cleanup_step(error,self.close)
            raise
    def load(self,code):
        module=(HERE/code).read_bytes()
        handle=ptr()
        self.cmd('cuModuleLoadData',byref(handle),cp(module))
        self.mod=handle
        self._functions.clear()
    def cmd(self,name,*a):ok(getattr(self.lib,name)(*a),name)
    def allocate(self,nbytes):
        grid=self.preview_pool and nbytes>=self._GRID_BYTES
        best=None
        for i,(length,_) in enumerate(self.pool):
            if length==nbytes:
                best=i
                break
            if grid and length>nbytes and (best is None or length<self.pool[best][0]):
                best=i
        if best is not None:
            # Retain the actual capacity through tidy(), even when a smaller
            # transfer or launch uses only the beginning of the allocation.
            block=self.pool.pop(best)
            self.allocations.append(block)
            self.reuses+=1
            return block[1]
        if grid and self.pool:
            # No fitting idle grid exists. Retire the undersized ones before
            # growing, without touching active buffers or small arguments.
            self.flush(min_bytes=self._GRID_BYTES)
        p=device_ptr()
        if self.lib.cuMemAlloc_v2(byref(p),size(nbytes)):
            self.flush()
            self.cmd('cuMemAlloc_v2',byref(p),size(nbytes))
        self.allocations.append((nbytes,p))
        return p
    def flush(self,*,min_bytes=0):
        error=None
        for i in range(len(self.pool)-1,-1,-1):
            if self.pool[i][0]>=min_bytes:
                error=cleanup_step(error,self.cmd,'cuMemFree_v2',self.pool.pop(i)[1])
        if error is not None:raise error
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
        fn=self._functions.get(kernel)
        if fn is None:
            fn=ptr()
            self.cmd('cuModuleGetFunction',byref(fn),self.mod,cp(kernel.encode()))
            self._functions[kernel]=fn
        # Keep the scalar owners alive until the last synchronized launch.
        # Only the offset changes between chunks of a single grid.
        start=ci()
        fields=(start,ci(n),*args)
        argv=(ptr*len(fields))(*(cast(byref(v),ptr) for v in fields))
        # Split large jobs for the Windows desktop watchdog, even in background mode.
        for offset in range(0,n,1024*1024):
            count=min(n-offset,1024*1024)
            start.value=offset
            self.cmd('cuLaunchKernel',fn,cu((count+127)//128),cu(1),cu(1),cu(128),cu(1),cu(1),cu(0),None,argv,None)
            self.cmd('cuCtxSynchronize')
    def tidy(self):
        self.pool.extend(self.allocations)
        self.allocations.clear()
        if not self.pool:return
        try:
            budget=min(self.pool_limit,max(0,self.memory()[0]-768*1024**2))
            retained=sum(n for n,_ in self.pool)
            while retained>budget:
                length,p=self.pool.pop(0)
                self.cmd('cuMemFree_v2',p)
                retained-=length
        except BaseException as error:
            cleanup_step(error,self.flush)
            raise
    def close(self):
        # Final teardown needs no memory budget query. Drop ownership before
        # each call so that a failed close cannot pop another caller's context.
        self.pool.extend(self.allocations)
        self.allocations.clear()
        error=cleanup_step(None,self.flush)
        if self.mod is not None:
            handle,self.mod=self.mod,None
            self._functions.clear()
            error=cleanup_step(error,self.cmd,'cuModuleUnload',handle)
        error=cleanup_step(error,self.release)
        if error is not None:raise error
    def release(self):
        error=None
        if self._pushed:
            self._pushed=False
            error=cleanup_step(error,self.cmd,'cuCtxPopCurrent_v2',byref(ptr()))
        if self._retained:
            self._retained=False
            error=cleanup_step(error,self.cmd,'cuDevicePrimaryCtxRelease_v2',self.dev)
        if error is not None:raise error

# Telemetry is optional. Never create a CUDA context on panel redraw.
class Monitor:
    def __init__(self):
        self.lib=None
        self.index=self.handle=None
        self.checked=float('-inf')
        self.label=self.name=''
    def sample(self, device_index=0):
        now=time.monotonic()
        if self.index!=device_index:
            self.index=device_index
            self.handle=None
        elif now-self.checked<1.5:return self.label
        self.checked=now
        try:
            if self.handle is None:
                # NVML and CUDA can enumerate the same adapters in different
                # orders. A failed PCI lookup must never show a different card.
                self.name = ''
                cuda=WinDLL('nvcuda.dll')
                def cmd(name,*args):ok(getattr(cuda,name)(*args),name)
                dev=cuda_device(cmd,device_index)
                self.name=_name(cmd,dev)
                bus=create_string_buffer(32)
                cmd('cuDeviceGetPCIBusId',bus,ci(len(bus)),dev)
                if self.lib is None:
                    lib=WinDLL('nvml.dll')
                    ok(lib.nvmlInit_v2(),'nvml')
                    self.lib=lib
                handle=ptr()
                ok(self.lib.nvmlDeviceGetHandleByPciBusId_v2(bus,byref(handle)),'handle')
                self.handle=handle
            mem=(device_ptr*3)()
            ok(self.lib.nvmlDeviceGetMemoryInfo(self.handle,byref(mem)),'memory')
            self.label=f'GPU {device_index} · 显存 {mem[2]/2**30:.1f} / {mem[0]/2**30:.1f} GiB'
        except (OSError,AttributeError,RuntimeError,ValueError):
            self.handle=None
            self.label=f'GPU {device_index} · 设备不可用或无法读取显存'
        return self.label
    def close(self):
        self.index=self.handle=None
        self.checked=float('-inf')
        if self.lib:
            self.lib.nvmlShutdown()
            self.lib=None
monitor=Monitor()
