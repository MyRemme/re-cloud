"""Blender half of run.py. One independent cold/hit pair in this process."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace

import bpy

sys.dont_write_bytecode = True
here = Path(__file__).resolve().parent
out = Path(sys.argv[sys.argv.index('--')+1]).resolve()
config = json.loads((out/'job.json').read_bytes())
lane = out.parent
addon = lane.parent/'addon'
sys.path[:0] = [str(addon), config['legacy']]
import aurelia_clouds as a
import bench

assert Path(a.__file__).resolve().is_relative_to(addon)
assert Path(bench.__file__).resolve() == Path(config['legacy'])/'bench.py'
assert list(a.bl_info['version']) == config['version']
assert '--factory-startup' in sys.argv and '--disable-autoexec' in sys.argv
assert not bpy.data.filepath and Path(bpy.utils.user_resource('CONFIG')).resolve().is_relative_to(out)
gui = config['phase'] == 'window'
probe = config['phase'] == 'pool'
assert gui != bpy.app.background
clock, ms, ctx = time.perf_counter_ns, bench.ms, bpy.context
bench.level = 224
final = config['level']
levels = (64, 80, 224, 384) if final == 384 else (224,)
pv = a.live.preview


class ProbedSubprocess:
    """Redirect only this add-on's preview invocation in the diagnostic pair."""
    def __getattr__(self, attr):
        return getattr(subprocess, attr)

    def Popen(self, args, *other, **kwargs):
        assert args[1] == '-I' and Path(args[2]).resolve() == addon/'aurelia_clouds'/'preview_worker.py'
        log = Path(os.environ['TEMP'])/'worker-phases.json'
        return subprocess.Popen([*args[:2], str(here/'probe.py'), str(log), *args[2:]], *other, **kwargs)


def recipe(ob, level):
    p = ob.ac_cloud
    assert not p.outline and not p.weather_on and p.preview == '224'
    names = pv.fields+a.engine.NOISE_FIELDS+a.engine.MESH_FIELDS+a.engine.LIGHT_FIELDS
    values = {field:getattr(p, field) for field in names}
    values['preview'] = str(level)
    plan = a.engine.plan(SimpleNamespace(**values), a.controls(ob), True)
    assert max(plan[0]['dims']) == level
    return plan


def stamp(folder):
    return {f.name:[f.stat().st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest()]
            for f in folder.glob('*.vdb')}


def fields(clouds, folder, expected):
    # Initial and hot fixtures are read-only across trials in this one
    # arm/scene/level. Reuse a decoded hash only for byte-identical VDBs.
    # Every new cold result is decoded, independent of its recipe key.
    cache = folder.parent/(folder.name+'-fields.json')
    persistent = folder.name in ('initial', 'hits')
    if persistent:
        if config['phase']=='warmup':
            assert not cache.exists()
            decoded = {}
        else:
            decoded = json.loads(cache.read_bytes())
    result, hashes = [], {}
    for i, ob in enumerate(clouds):
        p = ob.ac_cloud
        assert ob.active_material and p.snapshot == a.snapshot(ob)
        az, el = a.live.sun_angles(ob, ctx.scene.ac_sun)
        assert abs(az-p.azimuth) < .001 and abs(el-p.elevation) < .001
        assert p.preview_level == final and p.key == expected[i][final] == recipe(ob, final)[2]
        path = Path(bpy.path.abspath(ob.data.filepath)).resolve()
        assert path == folder/('Preview_'+p.key+'.vdb')
        if p.key not in hashes:
            if persistent:
                mark = [path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest()]
                if config['phase'] == 'warmup':
                    decoded[p.key] = [mark, bench.field_hashes(path, p.key)]
                assert mark == decoded[p.key][0]
                hashes[p.key] = decoded[p.key][1]
            else:
                hashes[p.key] = bench.field_hashes(path, p.key)
        result.append(dict(key=p.key, seed=p.seed, profile=p.profile, **hashes[p.key]))
    if persistent and config['phase']=='warmup':
        cache.write_text(json.dumps(decoded),encoding='utf8')
    return result


def prepare():
    # Reuse a driver only for untimed fixture construction. In particular,
    # preparing 30 clouds at four levels must not create 120 CUDA contexts.
    from functools import wraps
    original = a.engine.bake
    driver = None
    def acquire():
        nonlocal driver
        if driver is None:
            driver = a.device.Driver(device_index=config['device'])
        return driver
    @wraps(original)
    def bake(*args, **kwargs):
        if len(args) < 5 and kwargs.get('device_factory') is None:
            kwargs['device_factory'] = acquire
        return original(*args, **kwargs)
    a.engine.bake = bake
    try:
        return build_scene()
    finally:
        a.engine.bake = original
        if driver is not None:
            driver.close()


def build_scene():
    sc = ctx.scene
    sc.ac_device_index = config['device']
    assert sc.ac_device_index == config['device']
    sun, clouds = bench.scene(a, config['case'], lane)
    sc.ac_live = False
    pv.stop()
    sc.ac_adaptive = final == 384
    sc.ac_refine = '384'
    initial, target = lane/'initial', lane/'hits'
    # Start at the selected final quality, not the 224 transitional preview.
    old, prototypes = [], {}
    props = ('azimuth','elevation','key','stage','label','preview_level','snapshot','painted')
    for ob in clouds:
        plan = recipe(ob, final)
        if final == 384:
            if plan[2] in prototypes:
                master = prototypes[plan[2]]
                ob.data = master.data
                for prop in props:
                    setattr(ob.ac_cloud, prop, getattr(master.ac_cloud, prop))
            else:
                path, _ = a.engine.bake(plan, initial, True, device_index=config['device'])
                a.assign_volume(ctx, ob, True, path, plan[0]['dims'], plan[2], automatic=True)
                prototypes[plan[2]] = ob
        old.append({final:plan[2]})
    ctx.view_layer.update()
    if config['case'] == 'instances16':
        assert len({ob.data.session_uid for ob in clouds}) == 1
    before = fields(clouds, initial, old)
    original = [(o, o.data, {k:getattr(o.ac_cloud, k) for k in props}) for o in clouds]
    for _, data, _ in original:
        data.use_fake_user = True
    bench.spin(sun, bench.angles[1])
    plans, expected = {}, []
    for i, ob in enumerate(clouds):
        pv._sync_sun(ob, sun)
        keys = {}
        for level in levels:
            plan = recipe(ob, level)
            keys[level] = plan[2]
            plans.setdefault(plan[2], plan)
        assert keys[final] != old[i][final]
        expected.append(keys)
    # Cold scheduling may skip a draft level used by warm scheduling. Seed
    # every valid request at the new pose before either measured interval.
    if config['phase'] == 'warmup':
        assert not target.exists()
        for plan in plans.values():
            a.engine.bake(plan, target, True, device_index=config['device'])
    assert {f.stem for f in target.glob('*.vdb')} == {'Preview_'+k for k in plans}
    base = stamp(target)
    bench.reset(sun, original)
    sc.ac_live = True
    return sc, sun, clouds, before, original, expected, base


class PipeTiming:
    """Only installed around one diagnostic dispatch. Keep the actual pipe."""
    def __init__(self, pipe, trial):
        self.pipe, self.trial = pipe, trial

    def write(self, data):
        return self.trial.record_io('pipe_write', self.pipe.write, data)

    def flush(self):
        return self.trial.record_io('pipe_flush', self.pipe.flush)


class Trial:
    def __init__(self, mode, folder, clouds, expected):
        self.mode, self.folder = mode, folder
        self.clouds, self.expected = clouds, expected
        self.starts, self.responses, self.events = [], [], []
        self.first = self.first_final = self.end = None
        self.initial = [ob.ac_cloud.key for ob in clouds]
        self.seen = list(self.initial)
        self.uid = [ob.session_uid for ob in clouds]
        self.polls = self.poll_ns = self.wait_ns = self.max_poll = self.assign_ns = self.observe_ns = 0
        self.slots = {uid:i for i,uid in enumerate(self.uid)}
        self.spans = {k:[] for k in ('trigger','poll','submit','receive','assign','view_update','observe','sleep')}
        self.errors = []

    def install(self):
        self.submit, self.receive, self.assign = pv.submit, pv.receive, a.assign_volume
        pv.submit, pv.receive, a.assign_volume = self.send, self.reply, self.attach
        if probe:
            from contextlib import ExitStack
            from unittest.mock import patch
            self.spans['ipc'] = []
            self.original_start = pv.start
            self.io = ExitStack()
            self.io.enter_context(patch.object(pv,'start',self.start_worker))
            for filename,method,stage in (
                ('request.json','write_text','request_write'),
                ('done.json','exists','response_exists'),
                ('done.json','read_text','response_read'),
                ('done.json','replace','response_replace'),
                ('done.json','unlink','response_unlink')):
                self.io.enter_context(patch.object(Path,method,self.file_op(filename,method,stage)))
        if probe and hasattr(a.engine,'cached_grids'):
            self.spans['cached_grids'] = []
            self.read_header = a.engine.cached_grids
            a.engine.cached_grids = self.cached_grids
        if gui:
            # The registered tick still calls poll itself and uses its exact return value.
            self.poll = pv.poll
            pv.poll = self.gui_poll

    def restore(self):
        pv.submit, pv.receive, a.assign_volume = self.submit, self.receive, self.assign
        if probe:
            self.io.close()
        if 'cached_grids' in self.spans:
            a.engine.cached_grids = self.read_header
        if gui:
            pv.poll = self.poll

    def cached_grids(self, path, key):
        # _sun_target moves the current recipient to the tail before testing
        # shared headers. A failed check need not be followed by an assignment.
        scene_uid, uid = next(reversed(pv.sun_queue), (None,None))
        slot = self.slots.get(uid)
        result = None
        start = clock()
        try:
            result = self.read_header(path,key)
            return result
        finally:
            end = clock()
            name = self.clouds[slot].name if slot is not None else None
            self.spans['cached_grids'].append((start,end,slot,name,scene_uid,uid,key,result))

    def gui_poll(self):
        start = clock()
        delay = self.poll()
        self.spans['poll'].append((start,clock(),delay))
        return delay

    def record_io(self, stage, fn, *args, **kwargs):
        request = len(self.responses)
        start = clock()
        try:
            return fn(*args,**kwargs)
        finally:
            self.spans['ipc'].append((start,clock(),request,stage))

    def start_worker(self, *args, **kwargs):
        fresh = pv.proc is None
        result = self.record_io('worker_start' if fresh else 'worker_check',
                                self.original_start,*args,**kwargs)
        self.input_pipe = pv.proc.stdin
        pv.proc.stdin = PipeTiming(self.input_pipe,self)
        return result

    def file_op(self, filename, method, stage):
        fn = getattr(Path,method)
        def call(path,*args,**kwargs):
            if path.name == filename and path.parent == getattr(pv,'root',None):
                return self.record_io(stage,fn,path,*args,**kwargs)
            return fn(path,*args,**kwargs)
        return call

    def send(self, *args, **kwargs):
        t = clock()
        if probe:
            self.input_pipe = None
            try:
                result = self.submit(*args, **kwargs)
            finally:
                if self.input_pipe is not None and pv.proc is not None:
                    pv.proc.stdin = self.input_pipe
        else:
            result = self.submit(*args, **kwargs)
        self.spans['submit'].append((t,clock(),len(self.starts)))
        self.starts.append((t, pv.proc.pid))
        return result

    def reply(self):
        start = clock()
        done = self.receive()
        end = clock()
        self.spans['receive'].append((start,end,len(self.responses) if done else None))
        if done:
            reply = done[1]
            assert 'error' not in reply, reply
            self.responses.append((clock(), reply))
        return done

    def attach(self, *args, **kwargs):
        t = clock()
        result = self.assign(*args, **kwargs)
        end = clock()
        self.assign_ns += end-t
        ob = args[1] if len(args)>1 else kwargs.get('ob')
        key = args[5] if len(args)>5 else kwargs.get('key')
        self.spans['assign'].append((t,end,self.slots.get(ob.session_uid) if ob else None,key))
        return result

    def observe(self, draw=False):
        # Use one slot per object. A draft, a 224 and a 384 for one cloud
        # must not count as three objects. Only label POST_PIXEL visible in GUI.
        if self.end is not None or not hasattr(self, 'start'):
            return
        now = clock()
        try:
            self._observe(now, draw)
        finally:
            self.spans['observe'].append((now,clock(),draw))

    def _observe(self, now, draw):
        current = [ob.ac_cloud.key for ob in self.clouds]
        changed = [i for i, key in enumerate(current) if key != self.seen[i]]
        if not changed and self.first is None:
            return
        done = all(key == self.expected[i][final] for i, key in enumerate(current))
        done = done and not pv.job and not pv.pending and not getattr(pv, 'waiting', {})
        if not changed and not done:
            return
        # Evaluate only at the three recorded milestones, not once per
        # individual submission (which would penalize the unbatched arm).
        verify = draw or done or self.first is None or (self.first_final is None and any(
            current[i] == self.expected[i][final] for i in changed))
        if verify and not draw:
            start = clock()
            ctx.view_layer.update()
            updated = clock()
            self.graph = ctx.evaluated_depsgraph_get()
            self.spans['view_update'].append((start,updated,clock()))
        seen_any = seen_final = False
        for i in (range(len(current)) if done else changed):
            ob, key = self.clouds[i], current[i]
            p = ob.ac_cloud
            assert ob.session_uid == self.uid[i] and key != self.initial[i]
            assert self.expected[i][p.preview_level] == key
            assert ob.data.filepath and Path(bpy.path.abspath(ob.data.filepath)).resolve() == self.folder/('Preview_'+key+'.vdb')
            if verify and ob.evaluated_get(self.graph).data.filepath != ob.data.filepath:
                if draw:
                    done = False
                    continue
                raise AssertionError('Evaluated volume is stale')
            assert not ob.data.grids.error_message and {g.name for g in ob.data.grids} == {'density','sunlight'}
            settled = p.preview_level == final and bool(p.snapshot)
            if done:
                assert settled
            if self.seen[i] != key:
                self.events.append(dict(slot=i, key=key, level=p.preview_level, provisional=not p.snapshot,
                                        observed_ms=ms(now-self.start)))
                self.seen[i] = key
            seen_any = True
            seen_final |= settled
        t = now if draw else clock()
        if seen_any and self.first is None:
            self.first = t
        if seen_final and self.first_final is None:
            self.first_final = t
        if done:
            self.end = t

    def finish(self):
        assert self.start < self.first <= self.first_final <= self.end
        assert self.starts and len(self.starts) == len(self.responses)
        assert {pid for _,pid in self.starts} == {pv.proc.pid}
        requests = []
        for (start, pid), (finish, r) in zip(self.starts, self.responses):
            assert start <= finish and (r['hit'] or r['device_index'] == config['device'])
            assert (r.get('pool_probe') is not None) == probe
            if probe:
                assert r['pool_probe']['pid'] == pid and not r['pool_probe']['active_end_bytes']
            requests.append(dict(submit_ms=ms(start-self.start), received_ms=ms(finish-self.start),
                                 **{k:v for k,v in r.items() if k != 'path'}))
        hits = sum(int(r['hit']) for r in requests)
        assert (hits == len(requests)) == (self.mode == 'hit')
        row = dict(mode=self.mode, blender_pid=os.getpid(), worker_pid=pv.proc.pid,
                   start_ns=self.start, end_ns=self.end, first_ms=ms(self.first-self.start),
                   first_final_ms=ms(self.first_final-self.start), stable_ms=ms(self.end-self.start),
                   first_submit_ms=requests[0]['submit_ms'], polls=None if gui else self.polls,
                   poll_ms=None if gui else ms(self.poll_ns), max_poll_ms=None if gui else ms(self.max_poll),
                   wait_ms=None if gui else ms(self.wait_ns), assign_ms=ms(self.assign_ns),
                   observer_ms=None if gui else ms(self.observe_ns),
                   worker_calc_ms=round(sum(r['elapsed'] for r in requests)*1000, 4),
                   hits=hits, count=len(requests), relights=sum(int(r['relight']) for r in requests),
                   events=self.events, requests=requests)
        if probe:
            data = [r['pool_probe'] for r in requests]
            row['pool'] = {k:max(d[k] for d in data) for k in data[0] if k.endswith('_peak_bytes')}
            row['pool'].update(retained_end_bytes=data[-1]['retained_end_bytes'],
                               allocate_calls=sum(d['allocate_calls'] for d in data),
                               pool_hits=sum(d['pool_hits'] for d in data))
            if self.mode == 'cold':
                assert row['pool']['allocate_calls'] and row['pool']['combined_peak_bytes']
        return row


def timing(row, spans):
    """Format after both measurements. Main thread intervals are nested, not additive."""
    columns = dict(trigger=(), poll=('delay_s',), submit=('request',), receive=('request',),
                   assign=('slot','key'), view_update=('graph_ready_ns',), observe=('draw',), sleep=('delay_s',))
    if 'cached_grids' in spans:
        columns['cached_grids'] = ('slot','object','scene_uid','object_uid','key','result')
    if 'ipc' in spans:
        columns['ipc'] = ('request','stage')
    # The last GUI draw starts exactly at the recorded stable timestamp.
    events = {name:[dict(start_ns=t,end_ns=u,**dict(zip(columns[name],extra,strict=True)))
                    for t,u,*extra in points if t <= row['end_ns']] for name,points in spans.items()}
    polls = events['poll']
    def longest(pairs):
        a,b = max(pairs,key=lambda pair:pair[1]-pair[0],default=(None,None))
        return None if a is None else dict(start_ns=a,end_ns=b,ms=ms(b-a))
    peak = longest((p['start_ns'],p['end_ns']) for p in polls)
    if peak:
        for name in ('submit','receive','assign','cached_grids'):
            if name not in events:
                continue
            peak[name+'_ms'] = ms(sum(e['end_ns']-e['start_ns'] for e in events[name]
                                     if peak['start_ns'] <= e['start_ns'] <= e['end_ns'] <= peak['end_ns']))
    return dict(mode=row['mode'],blender_pid=row['blender_pid'],worker_pid=row['worker_pid'],
                start_ns=row['start_ns'],end_ns=row['end_ns'],longest_poll=peak,
                longest_poll_gap=longest((p['end_ns'],q['start_ns']) for p,q in zip(polls,polls[1:])),
                longest_poll_period=longest((p['start_ns'],q['start_ns']) for p,q in zip(polls,polls[1:])),
                longest_observe=longest((e['start_ns'],e['end_ns']) for e in events['observe']),
                intervals=events)


def pair():
    if gui:
        window = ctx.window_manager.windows[0]
        area = next(x for x in window.screen.areas if x.type == 'VIEW_3D')
        region = next(r for r in area.regions if r.type == 'WINDOW')
        for value in ('PRESS','RELEASE'):
            window.event_simulate(type='ESC', value=value)
        yield .5
    if gui:
        from bpy_extras.view3d_utils import location_3d_to_region_2d
        space = area.spaces.active
        with ctx.temp_override(window=window, area=area, region=region):
            sc, sun, clouds, before, original, expected, base = prepare()
            ctx.scene.objects['Cube'].hide_set(True)
            ctx.preferences.view.smooth_view = 0
            space.shading.type = 'SOLID'
            assert bpy.ops.view3d.view_axis(type='TOP') == {'FINISHED'}
            assert bpy.ops.view3d.view_all() == {'FINISHED'}
    else:
        sc, sun, clouds, before, original, expected, base = prepare()
    if probe:
        a.live.subprocess = ProbedSubprocess()
    rows, traces = [], []
    for mode in ('cold', 'hit'):
        cold = mode == 'cold'
        folder = out/'cold' if cold else lane/'hits'
        if cold:
            folder.mkdir()
            assert pv.proc is None and not any(folder.iterdir())
        else:
            assert pv.proc and pv.proc.pid == rows[0]['worker_pid']
        sc.ac_cloud.folder = str(folder)
        bench.reset(sun, original)
        assert ctx.active_object == sun and all(ob.ac_cloud.snapshot == a.snapshot(ob) for ob in clouds)
        assert not pv.job and not pv.pending and not pv.waiting and not pv.paused
        # Keep the warm subprocess and pool, clear only scheduler history.
        pv.tracking = pv.last_cloud = pv.last_density = None
        pv.cost = pv.changed = 0.
        pv.sun_queue.clear()
        trial = Trial(mode, folder, clouds, expected)
        if gui:
            assert bpy.app.timers.is_registered(pv.callback)
            area.tag_redraw()
            yield 2.6
            trial.graph = ctx.evaluated_depsgraph_get()
            def after_draw():
                if ctx.window == window and ctx.area == area and ctx.region == region:
                    try:
                        trial.observe(draw=True)
                    except Exception:
                        trial.errors.append(traceback.format_exc())
            handle = bpy.types.SpaceView3D.draw_handler_add(after_draw, (), 'WINDOW', 'POST_PIXEL')
        else:
            for _ in clouds:
                pv.poll()
                assert not pv.job and not pv.pending and not pv.failure
            time.sleep(.55)
        assert (pv.proc is None) == cold and not pv.job and not pv.pending
        trial.install()
        try:
            trial.start = clock()
            bench.spin(sun, bench.angles[1])
            trial.spans['trigger'].append((trial.start,clock()))
            while trial.end is None:
                if gui:
                    yield .02
                else:
                    t = clock()
                    delay = pv.poll()
                    end = clock()
                    elapsed = end-t
                    trial.spans['poll'].append((t,end,delay))
                    trial.polls += 1
                    trial.poll_ns += elapsed
                    trial.max_poll = max(trial.max_poll, elapsed)
                    t = clock()
                    trial.observe()
                    trial.observe_ns += clock()-t
                    if trial.end is None:
                        t = clock()
                        time.sleep(delay)
                        end = clock()
                        trial.wait_ns += end-t
                        trial.spans['sleep'].append((t,end,delay))
                assert not trial.errors, trial.errors
                assert not pv.failure and not pv.message.startswith('预览失败'), pv.message
                assert clock()-trial.start < 240e9, (pv.message, trial.seen)
        finally:
            trial.restore()
            if gui:
                bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
        row = trial.finish()
        if gui:
            def visible(ob):
                xy = location_3d_to_region_2d(region, space.region_3d, ob.matrix_world.translation)
                return (xy is not None and 0 <= xy.x < region.width and 0 <= xy.y < region.height
                        and ob.visible_get(view_layer=ctx.view_layer, viewport=space))
            row.update(visible_centers=sum(visible(ob) for ob in clouds), viewport=[region.width, region.height])
            assert row['visible_centers'] == len(clouds)
        row['grids'] = fields(clouds, folder, expected)
        assert all(x['sunlight'] != y['sunlight'] for x,y in zip(row['grids'], before))
        if cold:
            assert row['hits'] < row['count']
        else:
            assert row['grids'] == rows[0]['grids'] and stamp(folder) == base
        rows.append(row)
        traces.append(trial.spans)
    result = dict(status='PASS', blender=bpy.app.version_string, seed=bench.seed,
                  rotation=bench.angles, initial=before, rows=rows)
    (out/'result.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    trace = dict(clock='perf_counter_ns',phase=config['phase'],arm=config['arm'],index=config['index'],
                 case=config['case'],level=final,worker=None,
                 notes=['Trigger includes rotation and initial view update. Poll includes submit, receive and assign.',
                        'Poll gap is return to next entry, including observation, sleep or GUI scheduling.',
                        'Observe contains explicit view updates. GUI redraws are sampled at POST_PIXEL only.',
                        'The final observation can end after the stable timestamp. Request IDs are zero-based.',
                        'An empty receive has a null request. A shared result can serve several assignments.'],
                 rows=[timing(row,spans) for row,spans in zip(rows,traces,strict=True)])
    (out/'timing.json').write_text(json.dumps(trace),encoding='utf8')


def cleanup():
    pv.stop()
    a.sequence.job.stop()
    a.unregister()


a.register()
steps = pair()
if gui:
    def step():
        try:
            return next(steps)
        except StopIteration:
            pass
        except BaseException:
            traceback.print_exc()
        cleanup()
        bpy.app.timers.register(lambda: bpy.ops.wm.quit_blender() and None, first_interval=.2)
    ctx.preferences.view.show_splash = False
    bpy.app.timers.register(step, first_interval=.6)
else:
    try:
        assert next(steps, None) is None and (out/'result.json').is_file()
    finally:
        cleanup()
