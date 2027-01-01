"""Bounded, main-thread Blender sampling for animated OpenVDB takes."""
from array import array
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


def _animation_signature(ctx, ob, deform):
    """Fingerprint ordinary keys. Complex evaluation uses a time-sliced recipe check."""
    # A modifier, Geometry Nodes or another object can change a mesh on just
    # one sampled frame without changing any direct key or the current mesh.
    # Only the evaluated per-frame recipes can authorize a DEFORM attachment.
    if deform:
        return None
    from . import atmosphere, handles
    p = ob.ac_cloud
    display_only = {'ac_cloud.' + field for field in
                    (*atmosphere.FIELDS, 'palette', 'gain', 'light_mode', 'anisotropy', 'hybrid_mix')}
    inputs = [ob, p.wind_object, *(region.target for region in p.regions)]
    if p.follow_sun:
        inputs.append(ctx.scene.ac_sun)
    if p.edited:
        inputs.extend(handles(ob))
    owners = {p.curve_tree} if p.curve_tree else set()
    for obj in inputs:
        while obj and obj not in owners:
            owners.add(obj)
            obj = obj.parent

    digest = hashlib.blake2b(digest_size=16)
    def add(*values):
        digest.update(repr(values).encode('utf8'))

    # Changing which object drives wind can preserve the same unordered set
    # of owners when both objects already participate in other roles.
    add(tuple(obj.session_uid if obj else None for obj in inputs))
    add(tuple((obj.session_uid, obj.parent.session_uid if obj.parent else None)
              for obj in inputs if obj))

    def curves(anim):
        for layer in anim.action.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    if bag.slot_handle == anim.action_slot_handle:
                        yield from bag.fcurves

    for owner in sorted(owners, key=lambda item: item.session_uid):
        add(owner.session_uid)
        anim = owner.animation_data
        if getattr(owner, 'constraints', None):
            return None
        if not anim:
            continue
        if anim.drivers or (anim.use_nla and anim.nla_tracks):
            return None
        if not anim.action:
            continue
        for curve in curves(anim):
            path = curve.data_path
            if path in display_only:
                continue
            if (curve.modifiers or curve.sampled_points or path == 'ac_cloud.follow_sun'
                    or path.startswith('ac_cloud.booleans[') or path == 'ac_cloud.edited'):
                return None
            points = curve.keyframe_points
            add(path, curve.array_index, curve.mute, curve.extrapolation, len(points))
            if not points:
                continue
            # Read bulk arrays instead of constructing Python objects for every key.
            for field in ('co', 'handle_left', 'handle_right', 'interpolation',
                          'easing', 'amplitude', 'back', 'period'):
                width = 2 if field in ('co', 'handle_left', 'handle_right') else 1
                kind = 'i' if field in ('interpolation', 'easing') else 'f'
                values = array(kind, [0]) * (len(points) * width)
                points.foreach_get(field, values)
                digest.update(values)
    return digest.digest()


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
        self.animation = _animation_signature(ctx, ob, self.deform)
        self.rechecked = 0
        self.restarts = 0
        self._scene = ctx.scene.session_uid
        self._watching = False
        self._dirty = False
        self.stream = tempfile.SpooledTemporaryFile(max_size=8*1024**2)
        self.keys = []
        self.dims = None
        self.hasher = hashlib.sha256(b're_cloud/timeline/1')
        self.hasher.update(json.dumps(self.options, sort_keys=True).encode())

    def _invalidate(self, scene, graph=None):
        # Only subscribed between slices, never during our own frame_set.
        if scene.session_uid == self._scene and (graph is None or any(True for _ in graph.updates)):
            self._dirty = True

    def _frame_changed(self, scene, graph=None):
        if scene.session_uid == self._scene:
            self._dirty = True

    def _watch(self, enable):
        if self._watching == enable:
            return
        import bpy
        handlers = bpy.app.handlers
        for callbacks, fn in ((handlers.depsgraph_update_post, self._invalidate),
                              (handlers.frame_change_post, self._frame_changed)):
            if enable:
                callbacks.append(fn)
            elif fn in callbacks:
                callbacks.remove(fn)
        self._watching = enable

    def close(self):
        self._watch(False)
        self.stream.close()
        self.fixed = None

    def changed(self, ctx, ob):
        """Return None while complex animation is being checked over several ticks."""
        if self._watching:
            # Flush edits that have not reached the depsgraph callback yet.
            ctx.view_layer.update()
            self._watch(False)
            if self._dirty:
                self.restarts += 1
                self.rechecked = 0
                self._dirty = False
        changed = self._check_slice(ctx, ob)
        if changed is None:
            self._watch(True)
        return changed

    def _check_slice(self, ctx, ob):
        sc = ctx.scene
        with preserve_time(ctx):
            frame, subframe = self.original_time
            if (sc.frame_current, sc.frame_subframe) != self.original_time:
                sc.frame_set(frame, subframe=subframe)
            else:
                ctx.view_layer.update()
            _, original_mesh, recipe = current_plan(ctx, ob, False)
            if self.original_key != recipe[2]:
                return True
            if (self.animation is not None and not self.rechecked
                    and _animation_signature(ctx, ob, self.deform) == self.animation):
                return False
            # Changed keys can be irrelevant (e.g. a disabled region). Compare
            # actual recipes just as for drivers and NLA. SCENE always uses the
            # outline and boolean snapshot from the original playhead.
            if not self.deform:
                self.fixed = original_mesh
            deadline = time.monotonic() + .012
            for _ in range(min(16, len(self.keys)-self.rechecked)):
                i = self.rechecked
                if self.evaluate(ctx, ob, i)[2][2] != self.keys[i]:
                    return True
                self.rechecked += 1
                if time.monotonic() >= deadline:
                    break
            return False if self.rechecked == len(self.keys) else None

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
