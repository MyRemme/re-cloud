"""One frame in flight. Only Blender's main thread evaluates animated scene inputs."""
import atexit
import hashlib
import json
import math
import shutil
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import bpy

from . import engine, geometry, live, sampling, take, weather
from .take import frame_name


def _directory(root, ob, key):
    suffix = ob.get('ac_last_take', '')
    if (isinstance(suffix, str) and suffix.startswith(key+'_') and len(suffix)==29
            and all(c in '0123456789abcdef' for c in suffix[-8:])):
        return root / suffix
    return root / key


def describe(ctx, ob):
    """Plan the fixed-input path; keep the 1.4.0 recipe and folder namespace."""
    from . import controls, folder
    p = ob.ac_cloud
    options = sampling.settings(ctx.scene, p)
    if p.follow_sun:
        ctx.view_layer.update()
        live.preview._sync_sun(ob, ctx.scene.ac_sun)
    fields = live.Preview.fields + engine.NOISE_FIELDS + engine.MESH_FIELDS + engine.LIGHT_FIELDS
    values = {k:getattr(p, k) for k in fields}
    values.update(preview=p.seq_res, weather=weather.capture(p, ob, ctx.scene, p.begin))
    handles = controls(ob)
    plan = engine.plan(SimpleNamespace(**values), handles, True, geometry.packet(p))
    key = hashlib.sha256(f"{plan[2]}/{p.begin}/{options['count']}".encode()).hexdigest()[:20]
    dest = _directory(folder(ctx.scene)/'Sequences', ob, key)
    return dict(**options, controls=values, handles=handles, folder=str(dest), dims=plan[0]['dims'], key=key)


def attach(ctx, ob, spec):
    from . import assign_volume
    first = Path(spec['folder']) / frame_name(1)
    count = spec['count']
    assign_volume(ctx, ob, False, first, spec['dims'], spec['key'], automatic=True)
    vol = ob.data
    vol.is_sequence = True
    vol.frame_start = spec['start']
    vol.frame_duration = count
    vol.frame_offset = 0
    vol.sequence_mode = 'REPEAT' if spec['loop'] else 'EXTEND'
    ob.ac_cloud.stage = 'SEQUENCE'
    ob.ac_cloud.label = f"{count} 帧 · {max(spec['dims'])} 体素"
    ob.update_tag()


def _still_signature(ctx, ob):
    from . import folder, snapshot
    p = ob.ac_cloud
    sun = live.sun_angles(ob, ctx.scene.ac_sun) if p.follow_sun else None
    return snapshot(ob), p.quality, sun, folder(ctx.scene)


def _previous_take(root, ob, spec):
    """Only use an earlier sampled take as a read-only source of unchanged frames."""
    name = ob.get('ac_sample_take', '')
    if not isinstance(name, str) or len(name) not in (20,29) or not take._hex(name[:20],20):
        return None
    if len(name)==29 and (name[20]!='_' or not take._hex(name[21:],8)):
        return None
    previous = root/name
    if previous == Path(spec['folder']):
        return None
    try:
        meta = json.loads((previous/'sequence.json').read_bytes())
        if not isinstance(meta,dict) or meta['key'] != name[:20] or meta['mode'] != spec['mode']:
            return None
        records = take.read_manifest(previous, meta)
        return previous, meta['start'], records
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Sequence:
    def __init__(self):
        self.worker = live.Preview()
        self.worker.timeout = 600
        self.active = self.in_tick = False
        self.status = ''
        self.callback = self.tick
        self.fraction = 0
        self.samples = None
        self.loading = False

    def stop(self, msg=''):
        self.active = False
        self.worker.stop()
        if self.samples is not None:
            self.samples.close()
            self.samples = None
        self.previous = self.expected = self.records = None
        self.status = msg
        if bpy.app.timers.is_registered(self.callback) and not self.in_tick:
            bpy.app.timers.unregister(self.callback)

    def _begin(self, ctx, ob, loading=False):
        from . import folder
        if self.active:
            raise ValueError('已有任务正在运行')
        self.uid = ctx.scene.session_uid, ob.session_uid
        self.volume_uid = ob.data.session_uid
        self.object_name = ob.name
        self.cache = folder(ctx.scene)
        self.n = self.hits = self.written = self.reuses = 0
        self.fraction = 0
        self.t0 = time.monotonic()
        self.loading = loading
        self.indexing = False
        live.preview.stop()
        self.active = True

    def _schedule(self):
        if not bpy.app.background:
            bpy.app.timers.register(self.callback, first_interval=.02)

    def start(self, ctx, ob, loading=False):
        self._begin(ctx, ob, loading)
        try:
            ctx.view_layer.update()
            p = ob.ac_cloud
            self.resume = p.resume
            self.options = sampling.settings(ctx.scene, p)
            if p.seq_sample == 'FIXED':
                self.spec = describe(ctx, ob)
                self.prepare(ctx, ob)
            else:
                self.samples = sampling.Samples(ctx, ob)
                self.indexing = True
                self.status = '正在采样时间轴…'
            self._schedule()
        except Exception as exc:
            self.stop('启动失败 · '+str(exc))
            raise

    def prepare(self, ctx, ob):
        spec = self.spec
        root = self.cache/'Sequences'
        dest = _directory(root, ob, spec['key'])
        if not self.loading and not self.resume and dest.exists():
            dest = root/(spec['key']+'_'+uuid.uuid4().hex[:8])
        spec['folder'] = str(dest)
        self.dest = dest
        self.records = []
        self.expected = self.previous = None
        if self.loading:
            self.expected = take.read_manifest(dest, spec)
        else:
            dest.mkdir(parents=True, exist_ok=True)
            if dest.name != spec['key']:
                ob['ac_last_take'] = dest.name
            if self.resume:
                try:
                    self.expected = take.read_manifest(dest, spec)
                except ValueError:
                    pass  # Partial or damaged take. Inspect the grids themselves.
                if self.samples:
                    self.previous = _previous_take(root, ob, spec)
        if self.expected and self.samples and any(r['key']!=key for r,key in zip(self.expected,self.samples.keys)):
            if self.loading:
                raise ValueError('逐帧采样与清单不符，请校验续烘')
            self.expected = None
        self.status = '正在校验序列…' if self.loading else '准备序列…'
        self.worker.start()
        if not self.samples or not self.samples.deform:
            spec['mesh'] = geometry.packet(ob.ac_cloud, self.worker.root)
        self.submit(ctx, ob)

    def start_still(self, ctx, ob):
        from . import controls
        self._begin(ctx, ob)
        try:
            p = ob.ac_cloud
            ctx.view_layer.update()
            live.preview._sync_sun(ob, ctx.scene.ac_sun)
            fields = live.Preview.fields + engine.NOISE_FIELDS + engine.MESH_FIELDS + engine.LIGHT_FIELDS
            values = {k:getattr(p,k) for k in fields}
            values.update(quality=p.quality, weather=weather.capture(p, ob, ctx.scene))
            self.spec = dict(controls=values, handles=controls(ob), folder=str(self.cache),
                             still=True, refresh=ctx.scene.ac_cloud.force)
            self.signature = _still_signature(ctx, ob)
            self.status = '正在烘焙单帧…'
            self.worker.start()
            self.spec['mesh'] = geometry.packet(p, self.worker.root)
            self.dispatch(self.spec)
            self._schedule()
        except Exception as exc:
            self.stop('单帧启动失败 · '+str(exc))
            raise

    def submit(self, ctx, ob, repair=False):
        spec = self.spec
        if self.expected and not repair:
            # Bound time to cancellation and IPC size even for a very long take.
            batch = []
            size = 0
            for item in self.expected[self.n:self.n+32]:
                batch.append(item)
                size += item['size']
                if size>=32*1024**2:
                    break
            self.dispatch(dict(folder=spec['folder'], start_index=self.n, batch=batch))
            return
        name = frame_name(self.n+1)
        data = dict(folder=spec['folder'], sequence=name, verify=self.loading, mesh=spec.get('mesh'))
        if self.expected:
            data['expected'] = self.expected[self.n]
        if self.samples:
            key = self.samples.keys[self.n]
            if self.previous:
                src, start, records = self.previous
                idx = spec['start'] + self.n - start
                if 0 <= idx < len(records) and records[idx]['key']==key:
                    data['previous'] = dict(path=str(src/frame_name(idx+1)), record=records[idx])
            data.update(self.samples.request(ctx, ob, self.n, self.worker.root))
        else:
            spec['controls']['weather']['phase'] = self.n/(spec['count'] if spec['loop'] else spec['count']-1)
            data.update(controls=spec['controls'], handles=spec['handles'])
        if not self.loading and not (self.dest/name).exists():
            if shutil.disk_usage(self.dest).free < max(64*1024**2, math.prod(spec['dims'])*9):
                raise OSError('磁盘空间不足，已保留完成的帧')
        self.dispatch(data)

    def dispatch(self, data):
        w = self.worker
        (w.root/'request.json').write_text(json.dumps(data), encoding='utf8')
        w.proc.stdin.write(b'preview\n')
        w.proc.stdin.flush()
        w.job = dict(token=self.n, stale=False)
        w.last_used = time.monotonic()

    def poll(self, ctx):
        if not self.active:
            return
        try:
            self._poll(ctx)
        except Exception as exc:
            self.stop('任务中止 · '+str(exc))
            raise

    def _poll(self, ctx):
        from . import assign_volume, folder
        if ctx.scene.session_uid != self.uid[0]:
            raise ValueError('场景已切换')
        ob = ctx.scene.objects.get(self.object_name)
        if not ob or ob.session_uid!=self.uid[1]:
            ob = next((o for o in ctx.scene.objects if o.session_uid==self.uid[1]), None)
            if ob:self.object_name = ob.name
        if not ob or ob.type!='VOLUME' or not ob.ac_cloud.is_cloud:
            raise ValueError('原始云已移除')
        if ob.data.session_uid!=self.volume_uid:
            raise ValueError('云体数据已切换，保留已完成帧')
        if self.indexing:
            spec = self.samples.advance(ctx, ob)
            sampled = len(self.samples.keys)
            total = self.options['count']
            self.fraction = .2*sampled/total
            self.status = f'采样 · {sampled}/{total}'
            if spec:
                self.spec = spec
                self.indexing = False
                self.prepare(ctx, ob)
            return
        done = self.worker.receive()
        if done is None:
            return
        _, result = done
        if 'error' in result:
            prefix = '' if self.spec.get('still') else f"第 {self.spec['start']+self.n} 帧 · "
            raise RuntimeError(prefix+result['error'])
        if self.spec.get('still'):
            if self.signature != _still_signature(ctx, ob):
                self.stop('参数或目录已变更，保留烘焙文件')
                return
            assign_volume(ctx, ob, False, Path(result['path']), result['dims'], result['key'], automatic=True)
            self.stop('单帧完成 · %.2f 秒'%(time.monotonic()-self.t0))
            return
        if 'verified' in result:
            count = result['verified']
            verified = self.expected[self.n:self.n+count]
            if self.samples:
                self.samples.skip(count)
            self.records.extend(verified)
            self.written += sum(r['size'] for r in verified)
            self.hits += count
            self.n += count
            if result['damaged']:
                if self.loading:
                    raise ValueError(f"第 {self.spec['start']+self.n} 帧缺失或损坏，请校验续烘")
                self.submit(ctx, ob, repair=True)
                return
        else:
            info = result['record']
            self.records.append(info)
            self.written += info['size']
            self.hits += int(result['hit'])
            self.reuses = result['reuses']
            self.n += 1
        total = self.spec['count']
        ratio = self.n/total
        self.fraction = .2+.8*ratio if self.samples else ratio
        eta = (time.monotonic()-self.t0)*(total-self.n)/self.n
        label = '校验' if self.loading else '烘焙'
        self.status = f'{label} {self.n}/{total} · 剩余约 {eta:.0f}s · 预计 {self.written/ratio/2**20:.1f} MiB'
        if self.n < total:
            self.submit(ctx, ob)
            return
        take.ensure_files(self.dest, self.records)
        if not self.loading and self.records != self.expected:
            take.publish(self.dest, self.spec, self.records)
        changed = self.cache != folder(ctx.scene) or self.options != sampling.settings(ctx.scene, ob.ac_cloud)
        if not changed and not self.samples:
            changed = describe(ctx, ob)['key'] != self.spec['key']
        if not changed and self.samples:
            changed = self.samples.changed(ctx, ob)
        if changed:
            self.stop('序列已完成，设置或目录已变更，未替换当前云')
            return
        attach(ctx, ob, self.spec)
        if self.samples:
            ob['ac_sample_take'] = self.dest.name
        self.stop(f'已载入 {total} 帧 · 复用 {self.hits} 帧 · {self.written/2**20:.1f} MiB')

    def tick(self):
        self.in_tick = True
        try:
            if bpy.app.is_job_running('RENDER') or bpy.context.window_manager.is_interface_locked:
                return .25
            self.poll(bpy.context)
        except Exception:
            pass  # poll has already stopped the child and recorded the failing frame.
        finally:
            self.in_tick = False
            for win in bpy.context.window_manager.windows:
                for area in win.screen.areas:
                    if area.type=='VIEW_3D':
                        area.tag_redraw()
        return (.012 if self.indexing or self.loading else .025) if self.active else None


job = Sequence()


@bpy.app.handlers.persistent
def before_load(*_):
    job.stop()
    live.preview.stop()


def register():
    bpy.app.handlers.load_pre.append(before_load)
    atexit.register(job.worker.stop)


def unregister():
    job.stop()
    if before_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(before_load)
    atexit.unregister(job.worker.stop)


def action(ctx, ob, code):
    if code=='SEQ_CANCEL':
        job.stop('已取消校验' if job.loading else '已取消，完成的帧可续烘')
        return job.status
    if ob is None:
        raise ValueError('请先选择一朵云')
    if code=='SEQ_STILL':
        job.start_still(ctx, ob)
        return '已提交后台单帧'
    if code=='SEQ_START':
        job.start(ctx, ob)
        return '已提交序列'
    if code=='SEQ_LOAD':
        job.start(ctx, ob, loading=True)
        if bpy.app.background:
            while job.active:
                job.poll(ctx)
                time.sleep(.003)
        return job.status
    if code=='SEQ_ESTIMATE':
        if ob.ac_cloud.seq_sample=='FIXED':
            spec = describe(ctx, ob)
        else:
            ctx.view_layer.update()
            spec = sampling.settings(ctx.scene, ob.ac_cloud)
            spec['dims'] = sampling.current_plan(ctx, ob, spec['mode']=='DEFORM')[2][0]['dims']
        n = math.prod(spec['dims'])
        prefix = '当前帧 · ' if spec['mode']!='FIXED' else ''
        job.status = prefix+f"工作显存约 {n*(20 if ob.ac_cloud.outline else 12)/2**20:.0f} MiB · 双通道半精度 {n*spec['count']*4/2**30:.2f} GiB"
        return job.status
    raise ValueError(code)
