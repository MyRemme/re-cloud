"""Bounded, main-thread Blender sampling for animated OpenVDB takes."""
from contextlib import contextmanager
from types import SimpleNamespace
import hashlib
import json
import tempfile
import time

from . import engine, geometry, live, weather


def settings(sc, p):
    if not p.weather_on or not p.animate:
        raise ValueError('请启用风场和时间轴演化')
    if p.end <= p.begin:
        raise ValueError('结束帧须大于起始帧')
    return dict(start=p.begin, count=p.end-p.begin+1, loop=p.loop, mode=p.seq_sample,
                resolution=p.seq_res, fps=sc.render.fps, fps_base=sc.render.fps_base)


def inputs(ctx, ob):
    from . import controls
    p = ob.ac_cloud
    fields = live.Preview.fields + engine.NOISE_FIELDS + engine.MESH_FIELDS + engine.LIGHT_FIELDS
    values = {k:getattr(p, k) for k in fields}
    values.update(preview=p.seq_res, weather=weather.capture(p, ob, ctx.scene))
    if p.follow_sun:
        angles = live.sun_angles(ob, ctx.scene.ac_sun)
        if angles is None:
            raise ValueError('已开启跟随太阳灯，请指定有效的太阳灯')
        values['azimuth'], values['elevation'] = angles
    return dict(controls=values, handles=controls(ob))


def current_plan(ctx, ob, deform, fixed=None):
    data = inputs(ctx, ob)
    if deform:
        mesh, offset = geometry.sampled_packet(ctx, ob)
        data['controls']['weather']['source_offset'] = offset
    else:
        mesh = fixed if fixed is not None else geometry.packet(ob.ac_cloud)
    recipe = engine.plan(SimpleNamespace(**data['controls']), data['handles'], True, mesh)
    return data, mesh, recipe


@contextmanager
def preserve_time(ctx):
    """Never leave the user's playhead at a sampled position, including on errors."""
    if ctx.screen and ctx.screen.is_animation_playing:
        raise ValueError('请暂停时间轴播放后再逐帧采样')
    sc = ctx.scene
    frame, subframe = sc.frame_current, sc.frame_subframe
    try:
        yield
    finally:
        if (sc.frame_current, sc.frame_subframe) != (frame, subframe):
            sc.frame_set(frame, subframe=subframe)


class Samples:
    """Index recipes before writing, so changing a late keyframe selects a new take.

    Scalar inputs spill to disk after 8 MiB. Deforming meshes are evaluated
    again just in time rather than storing a full mesh per animation frame.
    The worker checks the second evaluation against the indexed recipe.
    """
    def __init__(self, ctx, ob):
        self.options = settings(ctx.scene, ob.ac_cloud)
        self.deform = self.options['mode'] == 'DEFORM'
        if self.deform and not (ob.ac_cloud.outline and ob.ac_cloud.source):
            raise ValueError('逐帧模型需要模型云和有效的源模型')
        self.fixed = None if self.deform else geometry.packet(ob.ac_cloud)
        self.original_time = ctx.scene.frame_current, ctx.scene.frame_subframe
        # A source can be intentionally empty outside the bake range. Use
        # the captured outline for the edit guard and evaluate live geometry
        # only on requested frames.
        self.original_key = current_plan(ctx, ob, False, self.fixed)[2][2]
        self.stream = tempfile.SpooledTemporaryFile(max_size=8*1024**2)
        self.keys = []
        self.dims = None
        self.hasher = hashlib.sha256(b're_cloud/timeline/1')
        self.hasher.update(json.dumps(self.options, sort_keys=True).encode())

    def close(self):
        self.stream.close()
        self.fixed = None

    def changed(self, ctx, ob):
        # Guard against edits made during the bake, without replaying the entire
        # animation a third time. Timeline scrubbing alone is not an edit.
        sc = ctx.scene
        with preserve_time(ctx):
            frame, subframe = self.original_time
            if (sc.frame_current, sc.frame_subframe) != self.original_time:
                sc.frame_set(frame, subframe=subframe)
            else:
                ctx.view_layer.update()
            return self.original_key != current_plan(ctx, ob, False)[2][2]

    def evaluate(self, ctx, ob, i):
        sc = ctx.scene
        frame = self.options['start'] + i
        sc.frame_set(frame)
        if settings(sc, ob.ac_cloud) != self.options:
            raise ValueError('起止帧、精度、帧率、采样方式和循环开关需保持不变')
        return current_plan(ctx, ob, self.deform, self.fixed)

    def advance(self, ctx, ob):
        end = time.monotonic() + .012
        count = self.options['count']
        with preserve_time(ctx):
            for _ in range(min(16, count-len(self.keys))):
                i = len(self.keys)
                try:
                    data, _, recipe = self.evaluate(ctx, ob, i)
                except Exception as exc:
                    raise ValueError(f"第 {self.options['start']+i} 帧采样失败 · {exc}") from exc
                self.dims = self.dims or recipe[0]['dims']
                self.keys.append(recipe[2])
                self.hasher.update(recipe[2].encode())
                if not self.deform:
                    self.stream.write(json.dumps(data, separators=(',', ':')).encode() + b'\n')
                if time.monotonic() >= end:
                    break
        if len(self.keys) < count:
            return None
        self.stream.seek(0)
        self.fixed = None
        return dict(**self.options, key=self.hasher.hexdigest()[:20], dims=self.dims)

    def request(self, ctx, ob, index, root):
        if not self.deform:
            data = json.loads(self.stream.readline())
        else:
            with preserve_time(ctx):
                data, mesh, recipe = self.evaluate(ctx, ob, index)
            if recipe[2] != self.keys[index]:
                raise ValueError('逐帧模型或参数已变动，请重新采样')
            data['mesh'] = geometry.send_sample(mesh, root, recipe[0]['mesh'])
        data['expected_key'] = self.keys[index]
        return data

    def skip(self, count):
        if not self.deform:
            for _ in range(count):
                self.stream.readline()
