"""Main thread polling for Blender data, a single separate CUDA process for previews."""
import atexit, json, math, os, subprocess, sys, tempfile, time, traceback
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
import bpy
from mathutils import Vector

# While a shared sun is updating, each timer callback advances just one
# follower. Limit the pause between turns without shortening debounce itself.
_SUN_TURN = .016

_device_changes = {}


def device_changed(scene, _context):
    # Property updates can occur outside the timer. Only mark the transition
    # here, including 0 -> 1 -> 0 between polls. The main thread owns teardown.
    device_key(scene)


def device_key(scene):
    uid, index = scene.session_uid, scene.ac_device_index
    previous, generation = _device_changes.get(uid, (index, 0))
    if previous != index:
        generation += 1
    _device_changes[uid] = index, generation
    return uid, index, generation


def sun_angles(ob, sun):
    """Read the direction without writing to keyframed Blender properties."""
    if not sun or sun.type!='LIGHT' or not sun.data or sun.data.type!='SUN':
        return None
    direction=ob.matrix_world.to_3x3().inverted_safe()@(sun.matrix_world.to_quaternion()@Vector((0,0,1)))
    if direction.length<=1e-6:return None
    direction.normalize()
    return math.atan2(direction.y,direction.x),math.asin(max(-1.,min(1.,direction.z)))

@dataclass
class _SunTarget:
    # Each follower needs its own debounce and refinement clock. Never retain RNA objects.
    synced: float | None = None
    binding: tuple | None = None
    revision: int = 0
    tracking: tuple | None = None
    changed: float = 0.
    failure: tuple | None = None
    src_pending: tuple | None = None


@dataclass(frozen=True)
class _SunPreview:
    # A single confirmed file, offered only to the very next timer turn.
    scope: tuple
    source: tuple
    settings: tuple
    level: int
    path: Path
    dims: tuple
    key: str


def _binding(ob):
    path = bpy.path.abspath(ob.data.filepath, library=ob.data.library)
    return ob.data.session_uid, os.path.normcase(os.path.normpath(path))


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
        self.sun_queue=OrderedDict()
        self.sun_preview=None
        self.relight_until=0.0
        self.src_sigs={}
        self.src_pending=None
        self.message=''
        self.owner=None
        self.selection=None
        # A request can outlive selection changes and a worker restart. Keep
        # only identifiers, never a reference to a Blender data block.
        self.waiting={}
        self.paused={}
    def select_device(self, scene):
        selection=device_key(scene)
        if self.selection!=selection:
            if self.selection is not None:
                self._close_worker()
                self.tracking=None
                self.cost=0.
            self.selection=selection
    def start(self, scene=None):
        self.select_device(scene if scene is not None else bpy.context.scene)
        if self.proc is not None and self.proc.poll() is None:return
        # Starting a fresh process must not erase the lamp-change times
        # already collected for the remaining followers on this turn.
        if self.proc is not None or self.temp is not None:
            self._close_worker()
        self.temp=tempfile.TemporaryDirectory(prefix='re-cloud-')
        self.root=Path(self.temp.name)
        self.proc=subprocess.Popen(
            [sys.executable,'-I',str(Path(__file__).with_name('preview_worker.py')),str(self.root),
             str(self.selection[1])],
            stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    def stop(self):
        self.waiting.clear()
        self.paused.clear()
        self._close_worker()
    def release(self, scene, ob=None):
        # Another object's bake releases CUDA without authorizing a new
        # preview over a user-selected Volume on a different object.
        if ob is not None:
            uid=(scene.session_uid,ob.session_uid)
            self.waiting.pop(uid,None)
            self.paused.pop(uid,None)
        self._close_worker()
    def isolate(self, ob, local):
        """Follow only a copy created by our own material isolation."""
        old = _binding(ob)
        ob.data = local
        for uid, binding in self.waiting.items():
            if uid[1] == ob.session_uid and binding == old:
                self.waiting[uid] = _binding(ob)
        for uid, state in self.sun_queue.items():
            if uid[1] == ob.session_uid and state.binding == old:
                state.binding = _binding(ob)
    def _close_worker(self):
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
        self.sun_queue.clear()
        self.sun_preview=None
        self.last_density=None
        self.relight_until=0.0
        self.src_pending=None
        self.message=''
    def invalidate(self):
        # Explicit manual previews can take ownership of the active cloud
        # again, without releasing a hold on an unrelated selected cloud.
        from . import cloud
        ob=cloud(bpy.context)
        if ob:
            uid=(bpy.context.scene.session_uid,ob.session_uid)
            self.waiting.pop(uid,None)
            self.paused.pop(uid,None)
        self.pending=self.failure=None
        self.sun_queue.clear()
        self.sun_preview=None
        if self.job:self.job['stale']=True
        self.relight_until=0.0
        self.src_sigs.clear()
        self.src_pending=None
        self.message=''
    def submit(self,token,values,handles,dest,p):
        from .geometry import packet
        grouped=bool(self.sun_queue)
        self.start()
        data=dict(controls=values,handles=handles,folder=str(dest),mesh=packet(p,self.root))
        (self.root/'request.json').write_text(json.dumps(data),encoding='utf8')
        self.proc.stdin.write(b'preview\n')
        self.proc.stdin.flush()
        self.job=dict(token=token,stale=False,grouped=grouped)
        self.last_used=time.monotonic()
    def receive(self):
        if not self.job:return None
        response=self.root/'done.json'
        if response.exists():
            # On Windows, rename visibility can precede release of the writer's handle.
            try:
                result=json.loads(response.read_text(encoding='utf8'))
                # A single request is in flight. The worker published by
                # moving pending here and cannot write again until we send
                # another request. Return the file to that now-empty slot.
                # No per-frame delete, and nothing stale at the ready path.
                pending=self.root/'pending'
                if pending.exists():
                    self._close_worker()
                    raise RuntimeError('后台回复状态冲突，请重新尝试')
                response.replace(pending)
            except (PermissionError,FileNotFoundError):
                if time.monotonic()-self.last_used<self.timeout:return None
                self._close_worker()
                raise RuntimeError('后台结果文件被占用，请重新尝试')
            job=self.job;self.job=None
            if result.get('device_index') is not None and result['device_index']!=self.selection[1]:
                raise RuntimeError('后台 CUDA 设备不匹配，已忽略结果')
            return None if job['stale'] else (job['token'],result)
        elif self.proc is None or self.proc.poll() is not None:
            job=self.job
            self._close_worker()
            result={'error':'后台预览进程退出，请尝试手动预览'}
            return None if job['stale'] else (job['token'],result)
        elif time.monotonic()-self.last_used>self.timeout:
            job=self.job
            self._close_worker()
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
            self._close_worker()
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
    def _sun_target(self,sc,sun,clouds,in_flight):
        targets={(sc.session_uid,o.session_uid):o for o in clouds
                 if not o.data.is_sequence and o.ac_cloud.follow_sun
                 and (getattr(o.ac_cloud,'sun',None) or sc.ac_sun)==sun}
        changed = [uid for uid, ob in targets.items() if self._sync_sun(ob, sun)]
        if len(targets)<2:
            self.sun_queue.clear()
            return next(iter(targets.values()),None)

        # The queue stores each UID once. Read the latest controls on the
        # object's turn, keeping the single worker assigned until its reply.
        for uid in self.sun_queue.keys()-targets.keys():
            del self.sun_queue[uid]
        for uid in targets:
            if uid not in self.sun_queue:
                self.sun_queue[uid]=_SunTarget()
        if changed and sc.ac_adaptive and int(sc.ac_refine) >= 384:
            # Refinement uses the common edit time. Each follower still needs
            # a confirmed draft, even if its first turn comes much later.
            synced = time.monotonic()
            for uid in changed:
                state = self.sun_queue[uid]
                state.synced = synced
                state.revision += 1
                if state.binding is None and uid not in self.waiting:
                    state.binding = _binding(targets[uid])
        uid=in_flight if in_flight in targets else next(iter(self.sun_queue))
        self.sun_queue.move_to_end(uid)
        return targets[uid]
    def _target_cloud(self,ctx,sc,cloud_fn,in_flight=None):
        active=ctx.active_object
        sunlight=active and active.type=='LIGHT' and active.data and active.data.type=='SUN'
        if not sunlight:self.sun_queue.clear()
        ob=cloud_fn(ctx) if ctx.mode=='OBJECT' else None
        if ob and not ob.library and ob.data and not ob.data.library:
            self.last_cloud=(sc.session_uid,ob.session_uid)
            return ob,True
        if not active:return None,False
        selected={active}
        if ctx.mode=='OBJECT':
            selected.update(ctx.selected_objects)
        clouds=[o for o in sc.objects
                if o.type=='VOLUME' and getattr(o,'ac_cloud',None) and o.ac_cloud.is_cloud
                and not o.library and o.data and not o.data.library]
        last_uid=self.last_cloud
        clouds.sort(key=lambda o:0 if last_uid==(sc.session_uid,o.session_uid) else 1)
        if sunlight:
            target=self._sun_target(sc,active,clouds,in_flight)
            if target:return target,False
        for co in clouds:
            cp=co.ac_cloud
            if cp.weather_on and (cp.wind_object==active or any(it.target==active for it in cp.regions)):
                return co,False
        # Selected Source Model or enabled Boolean operand of an auto_follow cloud.
        for co in clouds:
            cp=co.ac_cloud
            if not cp.outline or not getattr(cp,'auto_follow',False):continue
            if cp.source in selected or any(it.enabled and it.obj in selected for it in cp.booleans):
                return co,False
        return None,False
    def poll(self):
        shared = self.sun_preview if self.sun_queue else None
        self.sun_preview = None
        from . import (cloud, controls, folder, assign_volume, repaint, snapshot,
                       paint_signature, bool_signature, recapture_silent, engine, geometry)
        from . import sequence
        if sequence.job.active:return .2
        ctx=bpy.context;sc=ctx.scene
        now=time.monotonic()
        if not sc or not sc.ac_live:
            # A disabled scene does not opt any other scene back in.
            if self.proc or self.message or self.pending:self._close_worker()
            if sc:
                for holds in (self.waiting, self.paused):
                    for uid in tuple(holds):
                        if uid[0] == sc.session_uid:
                            del holds[uid]
            self.sun_queue.clear()
            self.tracking=None
            self.last_cloud=None
            self.src_sigs.clear()
            return .2
        # Discard the old IPC directory before inspecting any finished result.
        self.select_device(sc)
        if bpy.app.is_job_running('RENDER') or ctx.window_manager.is_interface_locked:return .2
        playing=bool(ctx.screen and ctx.screen.is_animation_playing)
        moving=ctx.window and any(getattr(op,'bl_idname','').startswith('TRANSFORM_OT') for op in ctx.window.modal_operators)
        if moving and not sc.ac_adaptive:return .09
        request=self.job
        in_flight=request['token'][0][0] if request and not request['stale'] else None
        done=self.receive()
        if not self.job and not self.pending and self.proc and now-self.last_used>45:self._close_worker()
        ob,is_active=self._target_cloud(ctx,sc,cloud,in_flight)
        if self.job and (not ob or ob.data.is_sequence or in_flight!=(sc.session_uid,ob.session_uid)):
            self.job['stale']=True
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
        state=self.sun_queue.get(uid,self)
        grouped=bool(self.sun_queue)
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
                    state.src_pending=None
                elif sig!=prev_sig:
                    if state.src_pending is None or state.src_pending[0]!=uid or state.src_pending[1]!=sig:
                        state.src_pending=(uid,sig,now)
                        self.notify('检测到源模型变动…',uid)
                        return .08
                    elif now-state.src_pending[2]>=.25 and not moving:
                        try:
                            recapture_silent(ctx,ob)
                            new_sig=geometry.source_signature(ctx,p) or sig
                            self.src_sigs[uid]=new_sig
                            state.src_pending=None
                            self.pending=self.failure=None
                            if self.job:self.job['stale']=True
                        except Exception as exc:
                            self.src_sigs[uid]=sig
                            state.src_pending=None
                            self.notify('自动重读失败 · '+str(exc)[:45],uid)
                    else:
                        return .08
                else:
                    self.src_sigs[uid]=sig
                    state.src_pending=None
            else:
                state.src_pending=None
        else:
            self.src_sigs.pop(uid,None)
            if state.src_pending and state.src_pending[0]==uid:state.src_pending=None
        all_fields=self.fields+engine.NOISE_FIELDS+engine.MESH_FIELDS+engine.LIGHT_FIELDS
        values={name:getattr(p,name) for name in all_fields}
        if p.weather_on:
            from . import weather
            try:
                values['weather']=weather.capture(p,ob,sc)
            except (ValueError,ReferenceError,RuntimeError) as exc:
                if not self.sun_queue:raise
                # Keep the other followers queued. Retry this input on its next
                # turn so repairing the curve graph needs no selection change.
                self.notify('预览失败 · '+str(exc)[:50],uid)
                return .08
        light_set=set(self.light_base+engine.LIGHT_FIELDS)
        density_values={k:v for k,v in values.items() if k not in light_set}
        balls=controls(ob)
        outline_hash=p.outline.get('ac_hash') if p.outline else None
        bool_sig=bool_signature(p) if p.outline else ()
        density_token=(uid,repr(density_values),repr(balls),outline_hash,bool_sig)
        token=(uid,repr(values),repr(balls),sc.ac_cloud.folder,bpy.data.filepath,
               outline_hash,bool_sig,sc.ac_adaptive,sc.ac_refine)
        binding = self.waiting.get(uid)
        if grouped:
            binding = binding or state.binding
            state.binding = None
        if binding is not None and binding!=_binding(ob):
            # Both normal and provisional replies belong to the previous
            # volume. Do not immediately resubmit just because the old
            # snapshot is still dirty. Wait until the artist edits a control.
            self.waiting.pop(uid,None)
            self.paused[uid]=((sc.frame_current,sc.frame_subframe), (token[1],token[2],outline_hash,bool_sig))
            if self.job and in_flight==uid:self.job['stale']=True
            self.pending=self.last_density=None
        if uid in self.paused:
            shared = None
            saved_time, saved_values = self.paused[uid]
            playhead = sc.frame_current, sc.frame_subframe
            controls_now = token[1], token[2], outline_hash, bool_sig
            if playhead != saved_time or controls_now == saved_values:
                # Timeline evaluation may change every animated input, even
                # weather phase alone. Only resume on a deliberate edit.
                self.paused[uid] = playhead, controls_now
                if is_active:self.notify('体积已切换，调整造型或光照后继续预览',uid)
                return _SUN_TURN if grouped else .18
            del self.paused[uid]
        painted=paint_signature(p)
        if state.failure==(token,painted):return .18
        state.failure=None
        try:
            if p.painted!=painted:
                repaint(ob)
                # Repainting a shared material may isolate its volume.
                if uid in self.waiting:self.waiting[uid]=_binding(ob)
                if now>=self.relight_until:self.notify('',uid)
            current=snapshot(ob,weather_state=values.get('weather'))
            clean=p.snapshot==current
            if p.stage=='BAKED' and (clean or any(p.snapshot==snapshot(ob,q,values.get('weather')) for q in ('SOURCE','256','384','512','768','1024'))):
                self.waiting.pop(uid,None)
                self.pending=self.failure=state.tracking=None
                self.relight_until=0.0
                if self.message:self.notify('',uid)
                return .08
            final=int(sc.ac_refine) if sc.ac_adaptive else int(p.preview)
            high = sc.ac_adaptive and final >= 384 and not playing and not moving
            if state.tracking!=token:
                state.tracking=token
                state.changed=now
                if grouped and high and state.synced is not None:
                    state.changed=min(now, state.synced)
            if grouped and (clean or not sc.ac_adaptive or final < 384):
                state.synced = None
            elapsed=now-state.changed
            # At high precision only, let a still image advance sooner. During
            # transforms and playback use the existing interactive policy.
            refine_after = .45 if high else 1.05
            if clean and (not p.preview_level or p.preview_level>=final):
                self.waiting.pop(uid,None)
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
            draft_first = grouped and high and state.synced is not None
            if draft_first:
                relight_edit = False
            target=final
            if playing:
                target=final=64 if self.cost>.045 else 80
            elif sc.ac_adaptive:
                low=64 if self.cost>.24 else 80
                if relight_edit:
                    if moving or elapsed<refine_after:target=min(final,self.last_density[1])
                else:
                    if draft_first or moving or elapsed<.26:target=low
                    elif elapsed<refine_after:target=int(p.preview)
            scope = (self.selection,ctx.active_object.session_uid) if grouped else None
            if done and request and 'sun_scope' in request:
                # Returning a lamp to the same angle does not confirm an
                # earlier request that was superseded during the drag.
                if scope != request['sun_scope'] or state.revision != request['sun_revision']:
                    return .012
            shareable = grouped and high and not p.outline and worker_alive
            confirmed = shareable and request is not None and request.get('sun_scope') == scope
            if (shareable and shared and not request and not self.job and not self.pending and not done
                    and (not clean or p.preview_level < target)
                    and shared.scope == scope and shared.source != uid and shared.source in self.sun_queue
                    and shared.settings == token[1:] and shared.level == target
                    and shared.path.parent.resolve() == folder(sc).resolve()
                    and engine.cached_grids(shared.path, shared.key)):
                # Keep normal assignment and material isolation. A changed file,
                # different level or different controls take the worker path.
                done = ((token,density_token,target),dict(path=shared.path,dims=shared.dims,
                                                         key=shared.key,hit=True))
                confirmed = True
            if done:
                (sent,sent_density,level),result=done
                is_relight=bool(result.get('relight',False))
                # Never stamp a stale setting as final; allow provisional fast drafts or fast relights during drags.
                if sent==token:
                    if draft_first and level>96:
                        return .012
                    if 'error' in result:raise ValueError(result['error'])
                    path=Path(result['path'])
                    if path.parent.resolve()!=folder(sc).resolve():raise ValueError('缓存目录已变化')
                    if level<=96 and not result.get('hit') and not is_relight:
                        self.cost=float(result.get('elapsed',now-self.last_used))
                    assign_volume(ctx,ob,True,path,result['dims'],result['key'],automatic=True)
                    if grouped and level<=96:
                        state.synced = None
                    self.waiting.pop(uid,None)
                    self.last_density=(sent_density,p.preview_level)
                    self.pending=self.failure=None
                    if sc.ac_adaptive and p.preview_level<final:
                        self.waiting[uid]=_binding(ob)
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
                    if high and (grouped or p.preview_level < final):
                        if confirmed and p.preview_level == level:
                            self.sun_preview = _SunPreview(scope,uid,token[1:],level,path,
                                                           tuple(result['dims']),result['key'])
                        return .006 if grouped else .012
                    return .012 if playing else (_SUN_TURN if grouped else .045)
                elif self.sun_queue or (request and request.get('grouped')):
                    # Yield to the next follower. The obsolete light direction
                    # must not replace this volume, even as a temporary draft.
                    return .012
                elif (playing or sc.ac_adaptive) and sent[0]==uid and (level<=96 or is_relight) and not clean and 'error' not in result:
                    path=Path(result['path'])
                    if path.is_file() and path.parent.resolve()==folder(sc).resolve():
                        if level<=96 and not result.get('hit') and not is_relight:
                            self.cost=float(result.get('elapsed',now-self.last_used))
                        assign_volume(ctx,ob,True,path,result['dims'],result['key'],automatic=True,provisional=True)
                        self.waiting[uid]=_binding(ob)
                        self.last_density=(sent_density,p.preview_level)
            if clean and p.preview_level>=target:
                self.pending=None
                if sc.ac_adaptive and p.preview_level<final:
                    nxt=int(p.preview) if p.preview_level<int(p.preview)<final else final
                    self.notify('等待细化 · %d → %d 体素'%(p.preview_level,nxt),uid)
                return .055
            if self.job:
                if high:
                    return .009 if now-self.last_used < .2 else .016
                return .012 if playing else .035
            if not playing and not sc.ac_adaptive and not relight_edit and elapsed<.16:
                self.waiting[uid]=_binding(ob)
                self.pending=token
                self.notify('等待参数稳定…',uid)
                return _SUN_TURN if grouped else .055
            values['preview']=str(target)
            self.submit((token,density_token,target),values,balls,folder(sc),p)
            if grouped and high:
                self.job['sun_scope'] = scope
                self.job['sun_revision'] = state.revision
            self.waiting[uid]=_binding(ob)
            self.pending=None
            self.relight_until=0.0
            self.notify(('快速重算光照 · %d 体素' if relight_edit else '正在更新 · %d 体素')%target,uid)
            if high:
                return .006 if grouped else .012
            return .012 if playing else (_SUN_TURN if grouped else .035)
        except Exception as exc:
            self.failure=state.failure=(token,painted)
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
    _device_changes.clear()
