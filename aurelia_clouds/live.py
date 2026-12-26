"""Main thread polling for Blender data, a single separate CUDA process for previews."""
import atexit, json, math, subprocess, sys, tempfile, time, traceback
from pathlib import Path
import bpy
from mathutils import Vector

def sun_angles(ob, sun):
    """Read the direction without writing to keyframed Blender properties."""
    if not sun or sun.type!='LIGHT' or not sun.data or sun.data.type!='SUN':
        return None
    direction=ob.matrix_world.to_3x3().inverted_safe()@(sun.matrix_world.to_quaternion()@Vector((0,0,1)))
    if direction.length<=1e-6:return None
    direction.normalize()
    return math.atan2(direction.y,direction.x),math.asin(max(-1.,min(1.,direction.z)))

class Preview:
    fields=('profile','width','depth','height','seed','density','turbulence','erosion',
            'azimuth','elevation','light','bias','preview')
    light_base=('azimuth','elevation','light','bias')
    def __init__(self):
        self.proc=self.temp=self.job=self.pending=self.failure=None
        self.callback=self.tick
        self.tracking=None;self.cost=0.;self.changed=0.
        self.last_used=0.0
        self.timeout=45
        self.last_density=None
        self.last_cloud=None
        self.relight_until=0.0
        self.src_sigs={}
        self.src_pending=None
        self.message=''
        self.owner=None
    def start(self):
        if self.proc is not None and self.proc.poll() is None:return
        self.stop()
        self.temp=tempfile.TemporaryDirectory(prefix='re-cloud-')
        self.root=Path(self.temp.name)
        self.proc=subprocess.Popen(
            [sys.executable,'-I',str(Path(__file__).with_name('preview_worker.py')),str(self.root)],
            stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    def stop(self):
        proc=self.proc
        self.proc=None
        if proc is not None:
            try:
                if proc.stdin:proc.stdin.close()
            except OSError:pass
            try:
                proc.wait(timeout=.35)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except OSError:pass
                except OSError:pass
            except OSError:pass
        if self.temp:
            try:self.temp.cleanup()
            except OSError:pass
            self.temp=None
        self.job=self.pending=self.failure=self.owner=None
        self.last_density=None
        self.relight_until=0.0
        self.src_pending=None
        self.message=''
    def invalidate(self):
        self.pending=self.failure=None
        if self.job:self.job['stale']=True
        self.relight_until=0.0
        self.src_sigs.clear()
        self.src_pending=None
        self.message=''
    def submit(self,token,values,handles,dest,p):
        from .geometry import packet
        self.start()
        data=dict(controls=values,handles=handles,folder=str(dest),mesh=packet(p,self.root))
        (self.root/'request.json').write_text(json.dumps(data),encoding='utf8')
        self.proc.stdin.write(b'preview\n')
        self.proc.stdin.flush()
        self.job=dict(token=token,stale=False)
        self.last_used=time.monotonic()
    def receive(self):
        if not self.job:return None
        response=self.root/'done.json'
        if response.exists():
            # On Windows, rename visibility can precede release of the writer's handle.
            try:
                result=json.loads(response.read_text(encoding='utf8'))
                response.unlink()
            except (PermissionError,FileNotFoundError):
                if time.monotonic()-self.last_used<self.timeout:return None
                self.stop()
                raise RuntimeError('后台结果文件被占用，请重新尝试')
            job=self.job;self.job=None
            return None if job['stale'] else (job['token'],result)
        elif self.proc is None or self.proc.poll() is not None:
            job=self.job
            self.stop()
            result={'error':'后台预览进程退出，请尝试手动预览'}
            return None if job['stale'] else (job['token'],result)
        elif time.monotonic()-self.last_used>self.timeout:
            job=self.job
            self.stop()
            result={'error':'计算超时，请降低精度'}
            return None if job['stale'] else (job['token'],result)
        else:return None
    def notify(self,text,owner=None):
        if text==self.message and self.owner==owner:return
        self.message=text;self.owner=owner
        for w in bpy.context.window_manager.windows:
            for area in w.screen.areas:
                if area.type=='VIEW_3D':area.tag_redraw()
    def tick(self):
        try:return self.poll()
        except Exception as exc:
            traceback.print_exc()
            self.stop()
            self.notify('预览失败 · '+str(exc)[:50])
            return 2.
    def _sync_sun(self,ob,sun):
        p=ob.ac_cloud
        angles=sun_angles(ob,sun) if p.follow_sun else None
        if angles is None:return False
        az,el=angles
        daz=abs(math.atan2(math.sin(az-p.azimuth),math.cos(az-p.azimuth)))
        if daz>1e-3 or abs(el-p.elevation)>1e-3:
            p.azimuth=az;p.elevation=el
            return True
        return False
    def _target_cloud(self,ctx,sc,cloud_fn):
        ob=cloud_fn(ctx) if ctx.mode=='OBJECT' else None
        if ob and not ob.library and ob.data and not ob.data.library:
            self.last_cloud=(sc.session_uid,ob.session_uid)
            return ob,True
        active=ctx.active_object
        if not active:return None,False
        selected={active}
        if ctx.mode=='OBJECT':
            selected.update(ctx.selected_objects)
        clouds=[o for o in sc.objects
                if o.type=='VOLUME' and getattr(o,'ac_cloud',None) and o.ac_cloud.is_cloud
                and not o.library and o.data and not o.data.library]
        if not clouds:return None,False
        last_uid=self.last_cloud
        clouds.sort(key=lambda o:0 if last_uid==(sc.session_uid,o.session_uid) else 1)
        for co in clouds:
            cp=co.ac_cloud
            if cp.weather_on and (cp.wind_object==active or any(it.target==active for it in cp.regions)):
                return co,False
        # 1. Selected Sun Lamp driving one or more follow_sun clouds.
        if active.type=='LIGHT' and active.data and active.data.type=='SUN':
            sun_clouds=[o for o in clouds
                        if getattr(o.ac_cloud,'follow_sun',False)
                        and (getattr(o.ac_cloud,'sun',None) or getattr(sc,'ac_sun',None))==active]
            if sun_clouds:
                for co in sun_clouds:
                    self._sync_sun(co,active)
                return sun_clouds[0],False
        # 2. Selected Source Model or enabled Boolean operand of an auto_follow cloud.
        for co in clouds:
            cp=co.ac_cloud
            if not cp.outline or not getattr(cp,'auto_follow',False):continue
            if cp.source in selected or any(it.enabled and it.obj in selected for it in cp.booleans):
                return co,False
        return None,False
    def poll(self):
        from . import (cloud, controls, folder, assign_volume, repaint, snapshot,
                       paint_signature, bool_signature, recapture_silent, engine, geometry)
        from . import sequence
        if sequence.job.active:return .2
        ctx=bpy.context;sc=ctx.scene
        now=time.monotonic()
        if not sc or not sc.ac_live:
            if self.proc or self.message or self.pending:self.stop()
            self.tracking=None
            self.last_cloud=None
            self.src_sigs.clear()
            return .2
        if bpy.app.is_job_running('RENDER') or ctx.window_manager.is_interface_locked:return .2
        playing=bool(ctx.screen and ctx.screen.is_animation_playing)
        moving=ctx.window and any(getattr(op,'bl_idname','').startswith('TRANSFORM_OT') for op in ctx.window.modal_operators)
        if moving and not sc.ac_adaptive:return .09
        done=self.receive()
        if not self.job and not self.pending and self.proc and now-self.last_used>45:self.stop()
        ob,is_active=self._target_cloud(ctx,sc,cloud)
        if not ob or ob.library or ob.data.library:
            self.pending=self.tracking=self.src_pending=None
            return .14
        p=ob.ac_cloud
        if ob.data.is_sequence:
            # Native playback owns the grids. Material edits still apply.
            if is_active and p.painted!=paint_signature(p):
                repaint(ob)
            return .2
        animated=p.weather_on and p.animate
        if playing and not animated:return .25
        uid=(sc.session_uid,ob.session_uid)
        # Real-time sun lamp synchronization when follow_sun is active.
        if is_active:
            sun=getattr(p,'sun',None) or getattr(sc,'ac_sun',None)
            self._sync_sun(ob,sun)
        # Debounced auto-follow recapture for model clouds & enabled booleans.
        if p.outline and getattr(p,'auto_follow',False):
            sig=geometry.source_signature(ctx,p)
            if sig:
                prev_sig=self.src_sigs.get(uid) or p.outline.get('ac_src_sig')
                if prev_sig is None:
                    self.src_sigs[uid]=sig
                    self.src_pending=None
                elif sig!=prev_sig:
                    if self.src_pending is None or self.src_pending[0]!=uid or self.src_pending[1]!=sig:
                        self.src_pending=(uid,sig,now)
                        self.notify('检测到源模型变动…',uid)
                        return .08
                    elif now-self.src_pending[2]>=.25 and not moving:
                        try:
                            recapture_silent(ctx,ob)
                            new_sig=geometry.source_signature(ctx,p) or sig
                            self.src_sigs[uid]=new_sig
                            self.src_pending=None
                            self.pending=self.failure=None
                            if self.job:self.job['stale']=True
                        except Exception as exc:
                            self.src_sigs[uid]=sig
                            self.src_pending=None
                            self.notify('自动重读失败 · '+str(exc)[:45],uid)
                    else:
                        return .08
                else:
                    self.src_sigs[uid]=sig
                    self.src_pending=None
            else:
                self.src_pending=None
        else:
            self.src_sigs.pop(uid,None)
            if self.src_pending and self.src_pending[0]==uid:self.src_pending=None
        all_fields=self.fields+engine.NOISE_FIELDS+engine.MESH_FIELDS+engine.LIGHT_FIELDS
        values={name:getattr(p,name) for name in all_fields}
        if p.weather_on:
            from . import weather
            values['weather']=weather.capture(p,ob,sc)
        light_set=set(self.light_base+engine.LIGHT_FIELDS)
        density_values={k:v for k,v in values.items() if k not in light_set}
        balls=controls(ob)
        outline_hash=p.outline.get('ac_hash') if p.outline else None
        bool_sig=bool_signature(p) if p.outline else ()
        density_token=(uid,repr(density_values),repr(balls),outline_hash,bool_sig)
        token=(uid,repr(values),repr(balls),sc.ac_cloud.folder,bpy.data.filepath,
               outline_hash,bool_sig,sc.ac_adaptive,sc.ac_refine)
        painted=paint_signature(p)
        if self.failure==(token,painted):return .18
        try:
            if p.painted!=painted:
                repaint(ob)
                if now>=self.relight_until:self.notify('',uid)
            current=snapshot(ob,weather_state=values.get('weather'))
            clean=p.snapshot==current
            if p.stage=='BAKED' and (clean or any(p.snapshot==snapshot(ob,q,values.get('weather')) for q in ('SOURCE','256','384','512','768','1024'))):
                self.pending=self.failure=self.tracking=None
                self.relight_until=0.0
                if self.message:self.notify('',uid)
                return .08
            if self.tracking!=token:
                self.tracking=token
                self.changed=now
            elapsed=now-self.changed
            final=int(sc.ac_refine) if sc.ac_adaptive else int(p.preview)
            if clean and (not p.preview_level or p.preview_level>=final):
                self.pending=self.failure=None
                if self.message and now>=self.relight_until:
                    self.relight_until=0.0
                    self.notify('',uid)
                return .075
            # Fast relight path: when only lighting changed on a hot density in the active worker,
            # preserve the current preview level instead of dropping back to 80.
            worker_alive=self.proc is not None and self.proc.poll() is None
            relight_edit=bool(worker_alive and self.last_density is not None
                              and self.last_density[0]==density_token and self.last_density[1]>=160)
            target=final
            if playing:
                target=final=64 if self.cost>.045 else 80
            elif sc.ac_adaptive:
                low=64 if self.cost>.24 else 80
                if relight_edit:
                    if moving or elapsed<1.05:target=min(final,self.last_density[1])
                else:
                    if moving or elapsed<.26:target=low
                    elif elapsed<1.05:target=int(p.preview)
            if done:
                (sent,sent_density,level),result=done
                is_relight=bool(result.get('relight',False))
                # Never stamp a stale setting as final; allow provisional fast drafts or fast relights during drags.
                if sent==token:
                    if 'error' in result:raise ValueError(result['error'])
                    path=Path(result['path'])
                    if path.parent.resolve()!=folder(sc).resolve():raise ValueError('缓存目录已变化')
                    if level<=96 and not result.get('hit') and not is_relight:
                        self.cost=float(result.get('elapsed',now-self.last_used))
                    assign_volume(ctx,ob,True,path,result['dims'],result['key'],automatic=True)
                    self.last_density=(sent_density,p.preview_level)
                    self.pending=self.failure=None
                    if sc.ac_adaptive and p.preview_level<final:
                        self.relight_until=0.0
                        nxt=int(p.preview) if p.preview_level<int(p.preview)<final else final
                        prefix='快速重算光照' if is_relight else '等待细化'
                        self.notify('%s · %d → %d 体素'%(prefix,p.preview_level,nxt),uid)
                    elif is_relight:
                        self.relight_until=now+1.5
                        self.notify('快速重算光照 · %d 体素'%p.preview_level,uid)
                    else:
                        self.relight_until=0.0
                        self.notify('',uid)
                    return .012 if playing else .045
                elif (playing or sc.ac_adaptive) and sent[0]==uid and (level<=96 or is_relight) and not clean and 'error' not in result:
                    path=Path(result['path'])
                    if path.is_file() and path.parent.resolve()==folder(sc).resolve():
                        if level<=96 and not result.get('hit') and not is_relight:
                            self.cost=float(result.get('elapsed',now-self.last_used))
                        assign_volume(ctx,ob,True,path,result['dims'],result['key'],automatic=True,provisional=True)
                        self.last_density=(sent_density,p.preview_level)
            if clean and p.preview_level>=target:
                self.pending=None
                if sc.ac_adaptive and p.preview_level<final:
                    nxt=int(p.preview) if p.preview_level<int(p.preview)<final else final
                    self.notify('等待细化 · %d → %d 体素'%(p.preview_level,nxt),uid)
                return .055
            if self.job:return .012 if playing else .035
            if not playing and not sc.ac_adaptive and not relight_edit and elapsed<.16:
                self.pending=token
                self.notify('等待参数稳定…',uid)
                return .055
            values['preview']=str(target)
            self.submit((token,density_token,target),values,balls,folder(sc),p)
            self.pending=None
            self.relight_until=0.0
            self.notify(('快速重算光照 · %d 体素' if relight_edit else '正在更新 · %d 体素')%target,uid)
            return .012 if playing else .035
        except Exception as exc:
            self.failure=(token,painted)
            self.relight_until=0.0
            self.notify('预览失败 · '+str(exc)[:50],uid)
            return .25
preview=Preview()
def register():
    if not bpy.app.background:
        bpy.app.timers.register(preview.callback,first_interval=.35,persistent=True)
        atexit.register(preview.stop)
def unregister():
    if bpy.app.timers.is_registered(preview.callback):bpy.app.timers.unregister(preview.callback)
    atexit.unregister(preview.stop)
    preview.stop()
