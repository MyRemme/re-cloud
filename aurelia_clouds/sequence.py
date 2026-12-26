"""One frame in flight. The worker owns the CUDA context. Only the timer updates Blender."""
import atexit, hashlib, json, math, shutil, time, uuid
from types import SimpleNamespace
from pathlib import Path
import bpy
from . import engine, live, weather, geometry

def describe(ctx,ob):
    from . import controls,folder
    p=ob.ac_cloud
    if not p.weather_on or not p.animate:raise ValueError('请启用风场和时间轴演化')
    if p.end<=p.begin:raise ValueError('结束帧须大于起始帧')
    fields=live.Preview.fields+engine.NOISE_FIELDS+engine.MESH_FIELDS+engine.LIGHT_FIELDS
    values={k:getattr(p,k) for k in fields}
    values.update(preview=p.seq_res,weather=weather.capture(p,ob,ctx.scene,p.begin))
    handles=controls(ob)
    plan=engine.plan(SimpleNamespace(**values),handles,True,geometry.packet(p))
    count=p.end-p.begin+1
    key=hashlib.sha256(f'{plan[2]}/{p.begin}/{count}'.encode()).hexdigest()[:20]
    suffix=ob.get('ac_last_take','')
    if not (isinstance(suffix,str) and suffix.startswith(key+'_') and len(suffix)==29
            and all(c in '0123456789abcdef' for c in suffix[-8:])):
        suffix=key
    dest=folder(ctx.scene)/'Sequences'/suffix
    return dict(controls=values,handles=handles,folder=str(dest),count=count,
                start=p.begin,dims=plan[0]['dims'],key=key,loop=p.loop)

def frame_name(i):
    return f'Cloud_{i:05d}.vdb'

def attach(ctx,ob,spec):
    from . import assign_volume
    folder=Path(spec['folder'])
    count=spec['count']
    first=folder/frame_name(1)
    if any(not (folder/frame_name(i)).is_file() for i in range(1,count+1)):
        raise ValueError('序列不完整，请继续烘焙')
    assign_volume(ctx,ob,False,first,spec['dims'],spec['key'],automatic=True)
    vol=ob.data
    vol.is_sequence=True
    vol.frame_start=spec['start']
    vol.frame_duration=count
    vol.frame_offset=0
    vol.sequence_mode='REPEAT' if spec['loop'] else 'EXTEND'
    ob.ac_cloud.stage='SEQUENCE'
    ob.ac_cloud.label=f"{count} 帧 · {max(spec['dims'])} 体素"
    ob.update_tag()

class Sequence:
    def __init__(self):
        self.worker=live.Preview()
        self.worker.timeout=600
        self.active=False
        self.status=''
        self.callback=self.tick
        self.fraction=0
    def stop(self,msg=''):
        self.active=False
        self.worker.stop()
        self.status=msg
        if bpy.app.timers.is_registered(self.callback) and not self.in_tick:
            bpy.app.timers.unregister(self.callback)
    in_tick=False
    def start(self,ctx,ob):
        if self.active:raise ValueError('已有序列任务正在运行')
        spec=describe(ctx,ob)
        self.spec=spec
        dest=Path(spec['folder'])
        if not ob.ac_cloud.resume and dest.exists():
            dest=dest.with_name(spec['key']+'_'+uuid.uuid4().hex[:8])
            spec['folder']=str(dest)
        dest.mkdir(parents=True,exist_ok=True)
        if dest.name!=spec['key']:ob['ac_last_take']=dest.name
        self.dest=dest
        self.uid=(ctx.scene.session_uid,ob.session_uid)
        self.n=self.hits=self.written=self.reuses=0
        self.fraction=0
        self.status='准备序列…'
        self.t0=time.monotonic()
        live.preview.stop()
        try:
            self.worker.start()
            spec['mesh']=geometry.packet(ob.ac_cloud,self.worker.root)
            self.active=True
            self.submit()
            if not bpy.app.background:bpy.app.timers.register(self.callback,first_interval=.05)
        except Exception:
            self.stop('启动失败')
            raise
    def start_still(self,ctx,ob):
        from . import controls,folder,snapshot
        p=ob.ac_cloud
        values={k:getattr(p,k) for k in live.Preview.fields+engine.NOISE_FIELDS+engine.MESH_FIELDS+engine.LIGHT_FIELDS}
        values.update(quality=p.quality,weather=weather.capture(p,ob,ctx.scene))
        self.spec=dict(controls=values,handles=controls(ob),folder=str(folder(ctx.scene)),
                       still=True,refresh=ctx.scene.ac_cloud.force)
        self.signature=snapshot(ob),p.quality
        self.uid=(ctx.scene.session_uid,ob.session_uid)
        self.status='正在烘焙单帧…'
        self.fraction=0.
        self.t0=time.monotonic()
        live.preview.stop()
        try:
            self.worker.start()
            self.spec['mesh']=geometry.packet(p,self.worker.root)
            self.n=0
            self.active=True
            self.dispatch()
            if not bpy.app.background:bpy.app.timers.register(self.callback,first_interval=.05)
        except Exception:
            self.stop('单帧启动失败')
            raise

    def submit(self):
        w=self.worker
        spec=self.spec
        spec['controls']['weather']['phase']=self.n/(spec['count'] if spec['loop'] else spec['count']-1)
        spec['sequence']=frame_name(self.n+1)
        if shutil.disk_usage(self.dest).free<max(64*1024**2,math.prod(spec['dims'])*9):
            raise OSError('磁盘空间不足，已保留完成的帧')
        self.dispatch()
    def dispatch(self):
        w=self.worker
        spec=self.spec
        (w.root/'request.json').write_text(json.dumps(spec),encoding='utf8')
        w.proc.stdin.write(b'preview\n')
        w.proc.stdin.flush()
        w.job=dict(token=self.n,stale=False)
        w.last_used=time.monotonic()
    def poll(self,ctx):
        if not self.active:return
        if ctx.scene.session_uid!=self.uid[0]:raise ValueError('场景已切换')
        ob=next((o for o in ctx.scene.objects if o.session_uid==self.uid[1]),None)
        if not ob or ob.type!='VOLUME':raise ValueError('原始云已移除')
        done=self.worker.receive()
        if done is None:return
        _,result=done
        if 'error' in result:raise RuntimeError(result['error'])
        if self.spec.get('still'):
            from . import snapshot,assign_volume
            if self.signature!=(snapshot(ob),ob.ac_cloud.quality):
                self.stop('参数已变更，保留烘焙文件')
                return
            assign_volume(ctx,ob,False,Path(result['path']),result['dims'],result['key'],automatic=True)
            self.stop('单帧完成 · %.2f 秒'%(time.monotonic()-self.t0))
            return
        self.written+=Path(result['path']).stat().st_size
        self.hits+=int(result['hit'])
        self.reuses=result['reuses']
        self.n+=1
        total=self.spec['count']
        self.fraction=self.n/total
        eta=(time.monotonic()-self.t0)*(total-self.n)/self.n
        self.status=f'{self.n}/{total} · 剩余约 {eta:.0f}s · 预计 {self.written/self.fraction/2**20:.1f} MiB'
        if self.n<total:
            self.submit()
            return
        meta={k:self.spec[k] for k in ('count','start','loop','dims','key')}
        meta['bytes']=self.written
        (self.dest/'sequence.json').write_text(json.dumps(meta,indent=2),encoding='utf8')
        if describe(ctx,ob)['key']!=meta['key']:
            self.stop('序列已完成，设置已变更，未替换当前云')
            return
        attach(ctx,ob,self.spec)
        self.stop(f"已载入 {total} 帧 · 复用 {self.hits} 帧 · {self.written/2**20:.1f} MiB")
    def tick(self):
        self.in_tick=True
        try:
            if bpy.app.is_job_running('RENDER') or bpy.context.window_manager.is_interface_locked:return .25
            self.poll(bpy.context)
        except Exception as exc:self.stop('序列中止 · '+str(exc))
        finally:
            self.in_tick=False
            for win in bpy.context.window_manager.windows:
                for area in win.screen.areas:
                    if area.type=='VIEW_3D':area.tag_redraw()
        return .035 if self.active else None

job=Sequence()

@bpy.app.handlers.persistent
def before_load(*_):
    job.stop()
def register():
    bpy.app.handlers.load_pre.append(before_load)
    atexit.register(job.worker.stop)
def unregister():
    job.stop()
    if before_load in bpy.app.handlers.load_pre:bpy.app.handlers.load_pre.remove(before_load)
    atexit.unregister(job.worker.stop)

def action(ctx,ob,code):
    if code=='SEQ_CANCEL':
        job.stop('已取消，完成的帧可续烘')
        return job.status
    if ob is None:raise ValueError('请先选择一朵云')
    if code=='SEQ_STILL':
        job.start_still(ctx,ob)
        return '已提交后台单帧'
    if code=='SEQ_START':
        job.start(ctx,ob)
        return '已提交序列'
    if code=='SEQ_LOAD':
        spec=describe(ctx,ob)
        path=Path(spec['folder'])/'sequence.json'
        if not path.exists():raise ValueError('未找到这组参数的完整序列')
        attach(ctx,ob,spec)
        return '已加载序列'
    if code=='SEQ_ESTIMATE':
        spec=describe(ctx,ob)
        n=math.prod(spec['dims'])
        job.status=f"工作显存约 {n*(20 if ob.ac_cloud.outline else 12)/2**20:.0f} MiB · 双通道未压缩 {n*spec['count']*4/2**30:.2f} GiB"
        return job.status
    raise ValueError(code)
