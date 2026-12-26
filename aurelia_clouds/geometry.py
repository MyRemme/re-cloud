"""Capture evaluated geometry without applying modifiers or changing the original mesh."""
import hashlib
import json
import numpy as np
import bpy, bmesh
from mathutils import Matrix, Vector
from pathlib import Path

SUPPORTED = {'MESH', 'CURVE', 'FONT', 'SURFACE', 'META'}
BOOL_OPS = ('UNION', 'SUBTRACT', 'INTERSECT', 'SMOOTH_UNION', 'MASK')

_SIG_MAX_MESH_VERTS = 50_000
_SIG_MAX_CURVE_PTS = 5_000

_MOD_ATTRS = (
    'levels', 'render_levels', 'width', 'segments', 'thickness', 'offset',
    'count', 'strength', 'mid_level', 'voxel_size', 'ratio', 'angle',
    'factor', 'operation',
)


def title(p):
    if p.outline:
        if p.source:
            return p.source.name
        return p.outline.name.removeprefix('AC 轮廓 · ')
    return p.profile


def buffers(mesh):
    verts = np.empty((len(mesh.vertices), 3), np.float32)
    mesh.vertices.foreach_get('co', verts.ravel())
    if len(mesh.polygons) and not len(mesh.loop_triangles):
        mesh.calc_loop_triangles()
    faces = np.empty((len(mesh.loop_triangles), 3), np.uint32)
    if len(faces):
        mesh.loop_triangles.foreach_get('vertices', faces.ravel())
    elif len(mesh.edges):
        edges = np.empty((len(mesh.edges), 2), np.uint32)
        mesh.edges.foreach_get('vertices', edges.ravel())
        faces = np.ascontiguousarray(edges[:, [0, 1, 1]])
    else:
        raise ValueError('没有可转换的面或线段，请检查模型或先实现实例')
    return verts, faces


def _is_closed(mesh):
    if not len(mesh.polygons):
        return False
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=2e-3)
        if not bm.faces:
            return False
        face_edges = [e for e in bm.edges if e.link_faces]
        if not face_edges:
            return False
        if any(len(e.link_faces) < 2 or len(e.link_faces) % 2 != 0 for e in face_edges):
            return False
        total_area = sum(f.calc_area() for f in bm.faces)
        if total_area <= 1e-6:
            return False
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        vol = abs(bm.calc_volume(signed=True))
        # On the 512-unit normalized frame, require non-zero enclosed volume and thickness.
        return bool(vol > 1.0 and (2.0 * vol / total_area) > 0.5)
    finally:
        bm.free()


def capture(ctx, src):
    if not src or src.type not in SUPPORTED:
        raise ValueError('请选中网格、文字、曲线、曲面或融球')
    dg = ctx.evaluated_depsgraph_get()
    ev = src.evaluated_get(dg)
    mesh = bpy.data.meshes.new_from_object(ev, depsgraph=dg)
    try:
        if mesh is None or not mesh.vertices:
            raise ValueError('源模型为空，请检查可见性或先实现实例')
        mesh.name = 'AC 轮廓 · ' + src.name
        mesh.materials.clear()
        w = ev.matrix_world.copy()
        linear = w.to_3x3()
        mesh.transform(linear.to_4x4())
        if linear.determinant() < 0:
            mesh.flip_normals()
        mesh.update()
        if len(mesh.polygons):
            mesh.calc_loop_triangles()
        coords, tri = buffers(mesh)
        lo, hi = coords.min(0), coords.max(0)
        mid = (lo + hi) * .5
        size = float(max(hi - lo))
        if size < 1e-6 or not np.isfinite(size):
            raise ValueError('模型尺寸无效')
        mesh.transform(Matrix.Scale(512 / size, 4) @ Matrix.Translation(-Vector(mid)))
        mesh.update()
        if len(mesh.polygons):
            mesh.calc_loop_triangles()
        coords, tri = buffers(mesh)
        h = hashlib.sha256(coords)
        h.update(tri)
        mesh['ac_hash'] = h.hexdigest()
        mesh['ac_span'] = size
        # A boundary, wire, or zero-thickness shell defaults to the two-sided shell.
        mesh['ac_closed'] = _is_closed(mesh)
        return mesh, Matrix.Translation(w.translation + Vector(mid))
    except Exception:
        if mesh is not None and not mesh.users:
            bpy.data.meshes.remove(mesh)
        raise


def capture_operand(ctx, src, cloud_obj, base_span):
    if not src or src.type not in SUPPORTED:
        raise ValueError('请选中网格、文字、曲线、曲面或融球')
    span = float(base_span)
    if not np.isfinite(span) or span < 1e-6:
        raise ValueError('模型尺寸无效')
    dg = ctx.evaluated_depsgraph_get()
    ev = src.evaluated_get(dg)
    mesh = bpy.data.meshes.new_from_object(ev, depsgraph=dg)
    try:
        if mesh is None or not mesh.vertices:
            raise ValueError('布尔模型为空，请检查可见性或先实现实例')
        mesh.name = 'AC 布尔 · ' + src.name
        mesh.materials.clear()
        cloud_mw = cloud_obj.matrix_world if cloud_obj is not None else Matrix.Identity(4)
        rel = cloud_mw.inverted_safe() @ ev.matrix_world
        xform = Matrix.Scale(512.0 / span, 4) @ rel
        mesh.transform(xform)
        if xform.to_3x3().determinant() < 0:
            mesh.flip_normals()
        mesh.update()
        if len(mesh.polygons):
            mesh.calc_loop_triangles()
        coords, tri = buffers(mesh)
        if not np.all(np.isfinite(coords)):
            raise ValueError('布尔模型坐标无效')
        h = hashlib.sha256(coords)
        h.update(tri)
        digest = h.hexdigest()
        closed = _is_closed(mesh)
        mesh['ac_hash'] = digest
        mesh['ac_closed'] = closed
        return mesh, bool(mesh['ac_closed']), str(mesh['ac_hash'])
    except Exception:
        if mesh is not None and not mesh.users:
            bpy.data.meshes.remove(mesh)
        raise


def _round_num(value, digits=4):
    fv = float(value)
    if not np.isfinite(fv):
        return str(fv)
    v = round(fv, digits)
    return 0.0 if v == 0.0 else v


def _matrix_sig(mat):
    if mat is None:
        return ()
    return tuple(_round_num(val) for row in mat for val in row)


def _bbox_sig(bbox):
    if bbox is None:
        return ()
    return tuple(_round_num(c) for corner in bbox for c in corner)


def _vec_sig(vec):
    if vec is None:
        return ()
    return tuple(_round_num(v) for v in vec)


def _quantize_coords(buf):
    arr = np.nan_to_num(buf, nan=0.0, posinf=1e9, neginf=-1e9)
    np.clip(arr, -1e9, 1e9, out=arr)
    return np.rint(arr.astype(np.float64) * 1e4).astype(np.int64)


def _mesh_coord_hash(data):
    if data is None or getattr(data, 'is_editmode', False):
        return None
    verts = getattr(data, 'vertices', None)
    if verts is None or not hasattr(verts, 'foreach_get'):
        return None
    n = len(verts)
    if n <= 0 or n > _SIG_MAX_MESH_VERTS:
        return None
    try:
        buf = np.empty(n * 3, dtype=np.float32)
        verts.foreach_get('co', buf)
        q = _quantize_coords(buf)
        return hashlib.blake2b(q.tobytes(), digest_size=8).hexdigest()
    except Exception:
        return None


def _curve_coord_hash(data):
    if data is None:
        return None
    splines = getattr(data, 'splines', None)
    if not splines:
        return None
    try:
        total_pts = 0
        for s in splines:
            total_pts += len(getattr(s, 'bezier_points', ())) + len(getattr(s, 'points', ()))
            if total_pts > _SIG_MAX_CURVE_PTS:
                return None
        if total_pts <= 0:
            return None
        h = hashlib.blake2b(digest_size=8)
        for s in splines:
            hdr = (
                f"{getattr(s, 'type', '')}:"
                f"{int(bool(getattr(s, 'use_cyclic_u', False)))}:"
                f"{int(bool(getattr(s, 'use_cyclic_v', False)))}"
            ).encode('ascii', 'ignore')
            h.update(hdr)
            bp = getattr(s, 'bezier_points', ())
            nb = len(bp)
            if nb:
                if hasattr(bp, 'foreach_get'):
                    buf3 = np.empty(nb * 3, dtype=np.float32)
                    for attr in ('co', 'handle_left', 'handle_right'):
                        bp.foreach_get(attr, buf3)
                        h.update(_quantize_coords(buf3).tobytes())
                    buf1 = np.empty(nb, dtype=np.float32)
                    for attr in ('radius', 'tilt'):
                        bp.foreach_get(attr, buf1)
                        h.update(_quantize_coords(buf1).tobytes())
                else:
                    vals = []
                    for pt in bp:
                        vals.extend(getattr(pt, 'co', (0.0, 0.0, 0.0)))
                        vals.extend(getattr(pt, 'handle_left', (0.0, 0.0, 0.0)))
                        vals.extend(getattr(pt, 'handle_right', (0.0, 0.0, 0.0)))
                        vals.append(getattr(pt, 'radius', 1.0))
                        vals.append(getattr(pt, 'tilt', 0.0))
                    h.update(_quantize_coords(np.asarray(vals, dtype=np.float32)).tobytes())
            pts = getattr(s, 'points', ())
            np_ = len(pts)
            if np_:
                if hasattr(pts, 'foreach_get'):
                    buf4 = np.empty(np_ * 4, dtype=np.float32)
                    pts.foreach_get('co', buf4)
                    h.update(_quantize_coords(buf4).tobytes())
                    buf1 = np.empty(np_, dtype=np.float32)
                    for attr in ('radius', 'tilt'):
                        pts.foreach_get(attr, buf1)
                        h.update(_quantize_coords(buf1).tobytes())
                else:
                    vals = []
                    for pt in pts:
                        vals.extend(getattr(pt, 'co', (0.0, 0.0, 0.0, 1.0)))
                        vals.append(getattr(pt, 'radius', 1.0))
                        vals.append(getattr(pt, 'tilt', 0.0))
                    h.update(_quantize_coords(np.asarray(vals, dtype=np.float32)).tobytes())
        return h.hexdigest()
    except Exception:
        return None


def _data_sig(otype, data):
    if data is None:
        return None
    dname = str(getattr(data, 'name', ''))
    if otype == 'MESH':
        return (
            dname,
            len(getattr(data, 'vertices', ())),
            len(getattr(data, 'edges', ())),
            len(getattr(data, 'polygons', ())),
            _mesh_coord_hash(data),
        )
    if otype == 'FONT':
        font = getattr(data, 'font', None)
        return (
            dname,
            str(getattr(data, 'body', '')),
            _round_num(getattr(data, 'size', 0.0)),
            _round_num(getattr(data, 'extrude', 0.0)),
            _round_num(getattr(data, 'bevel_depth', 0.0)),
            int(getattr(data, 'bevel_resolution', 0)),
            _round_num(getattr(data, 'space_character', 1.0)),
            _round_num(getattr(data, 'space_word', 1.0)),
            _round_num(getattr(data, 'space_line', 1.0)),
            str(getattr(data, 'align_x', '')),
            str(getattr(data, 'align_y', '')),
            str(getattr(font, 'name', '')) if font is not None else '',
        )
    if otype == 'CURVE':
        splines = getattr(data, 'splines', ())
        spline_stats = tuple(
            (
                len(getattr(s, 'bezier_points', ())),
                len(getattr(s, 'points', ())),
                bool(getattr(s, 'use_cyclic_u', False)),
            )
            for s in list(splines)[:64]
        )
        return (
            dname,
            len(splines),
            _round_num(getattr(data, 'bevel_depth', 0.0)),
            _round_num(getattr(data, 'extrude', 0.0)),
            int(getattr(data, 'resolution_u', 0)),
            str(getattr(data, 'dimensions', '')),
            str(getattr(data, 'fill_mode', '')),
            spline_stats,
            _curve_coord_hash(data),
        )
    if otype == 'SURFACE':
        return (
            dname,
            len(getattr(data, 'splines', ())),
            int(getattr(data, 'resolution_u', 0)),
            int(getattr(data, 'resolution_v', 0)),
            _curve_coord_hash(data),
        )
    if otype == 'META':
        elems = getattr(data, 'elements', ())
        elem_stats = tuple(
            (
                str(getattr(e, 'type', '')),
                _round_num(getattr(e, 'radius', 0.0)),
                _round_num(getattr(e, 'stiffness', 0.0)),
                _vec_sig(getattr(e, 'co', None)),
                bool(getattr(e, 'use_negative', False)),
            )
            for e in list(elems)[:64]
        )
        return (
            dname,
            len(elems),
            _round_num(getattr(data, 'resolution', 0.0)),
            _round_num(getattr(data, 'threshold', 0.0)),
            elem_stats,
        )
    return (dname,)


def _obj_sig(obj, dg=None):
    if obj is None:
        return None
    try:
        name = str(obj.name)
        otype = str(obj.type)
    except ReferenceError:
        return None
    mw = _matrix_sig(getattr(obj, 'matrix_world', None))
    bbox = _bbox_sig(getattr(obj, 'bound_box', None))
    dims = _vec_sig(getattr(obj, 'dimensions', None))
    mods = getattr(obj, 'modifiers', ())
    mod_items = []
    for m in mods:
        extras = []
        for attr in _MOD_ATTRS:
            try:
                if hasattr(m, attr):
                    val = getattr(m, attr)
                    if isinstance(val, bool):
                        extras.append((attr, val))
                    elif isinstance(val, int):
                        extras.append((attr, val))
                    elif isinstance(val, float):
                        extras.append((attr, _round_num(val)))
                    elif isinstance(val, str):
                        extras.append((attr, val))
            except Exception:
                continue
        mod_items.append((
            str(getattr(m, 'name', '')),
            str(getattr(m, 'type', '')),
            bool(getattr(m, 'show_viewport', True)),
            bool(getattr(m, 'show_render', True)),
            tuple(extras),
        ))
    data_stats = _data_sig(otype, getattr(obj, 'data', None))
    ev_stats = None
    if dg is not None:
        try:
            ev = obj.evaluated_get(dg)
            if ev is not None and ev is not obj:
                ev_data = getattr(ev, 'data', None)
                ev_counts = None
                if ev_data is not None and hasattr(ev_data, 'vertices') and hasattr(ev_data, 'polygons'):
                    ev_counts = (len(ev_data.vertices), len(ev_data.polygons), _mesh_coord_hash(ev_data))
                ev_stats = (
                    _matrix_sig(getattr(ev, 'matrix_world', None)),
                    _bbox_sig(getattr(ev, 'bound_box', None)),
                    _vec_sig(getattr(ev, 'dimensions', None)),
                    ev_counts,
                )
        except Exception:
            ev_stats = None
    return (name, otype, mw, bbox, dims, len(mod_items), tuple(mod_items), data_stats, ev_stats)


def source_signature(ctx, p):
    if p is None:
        return ''
    dg = None
    if ctx is not None and hasattr(ctx, 'evaluated_depsgraph_get'):
        try:
            dg = ctx.evaluated_depsgraph_get()
        except Exception:
            dg = None
    entries = []
    src = getattr(p, 'source', None)
    if src is not None:
        sig = _obj_sig(src, dg)
        if sig is not None:
            entries.append(('source', sig))
    booleans = getattr(p, 'booleans', None) or ()
    for idx, it in enumerate(booleans):
        if not getattr(it, 'enabled', True):
            continue
        bobj = getattr(it, 'obj', None)
        if bobj is None:
            continue
        sig = _obj_sig(bobj, dg)
        if sig is not None:
            entries.append(('bool', idx, sig))
    if not entries:
        return ''
    payload = json.dumps(entries, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:20]


def _is_valid_mesh(mesh):
    if mesh is None:
        return False
    try:
        mesh_type = getattr(getattr(bpy, 'types', None), 'Mesh', None)
        if mesh_type is not None and isinstance(mesh, mesh_type):
            return bool(len(mesh.vertices) and (len(mesh.polygons) or len(mesh.edges)))
        return (
            hasattr(mesh, 'vertices')
            and hasattr(mesh, 'polygons')
            and hasattr(mesh, 'loop_triangles')
            and bool(len(mesh.vertices) and (len(mesh.polygons) or len(getattr(mesh, 'edges', ()))))
        )
    except ReferenceError:
        return False


def _mesh_hash(mesh):
    digest = mesh.get('ac_hash') if hasattr(mesh, 'get') else None
    if digest:
        return str(digest), None
    data = buffers(mesh)
    h = hashlib.sha256(data[0])
    h.update(data[1])
    digest = h.hexdigest()
    try:
        mesh['ac_hash'] = digest
    except Exception:
        pass
    return digest, data


def packet(p, root=None):
    if not p.outline:
        return None
    op_entries = []
    for it in getattr(p, 'booleans', None) or ():
        if not getattr(it, 'enabled', True):
            continue
        it_mesh = getattr(it, 'outline', None)
        if not _is_valid_mesh(it_mesh):
            continue
        op_hash, op_data = _mesh_hash(it_mesh)
        meta = {
            'op': str(getattr(it, 'op', 'UNION') or 'UNION'),
            'closed': bool(it_mesh.get('ac_closed', True)) if hasattr(it_mesh, 'get') else True,
            'surface': str(getattr(it, 'surface', 'AUTO') or 'AUTO'),
            'shell': float(getattr(it, 'shell', 4.0)),
            'smooth': float(getattr(it, 'smooth', 8.0)),
            'weight': float(getattr(it, 'weight', 1.0)),
            'hash': str(op_hash),
        }
        op_entries.append((it_mesh, meta, op_data))

    if not op_entries:
        if root is None:
            return buffers(p.outline)
        root_path = Path(root)
        file = root_path / 'outline.npz'
        ops_file = root_path / 'outline_ops.json'
        if ops_file.exists():
            try:
                ops_file.unlink()
            except OSError:
                pass
        digest, data = _mesh_hash(p.outline)
        marker = file.with_suffix('.tag')
        if not file.exists() or not marker.exists() or marker.read_text(encoding='utf8') != digest:
            verts, tri = data if data is not None else buffers(p.outline)
            np.savez(file, verts=verts, tri=tri)
            marker.write_text(digest, encoding='utf8')
        return digest

    base_digest, base_data = _mesh_hash(p.outline)
    if root is None:
        base = base_data if base_data is not None else buffers(p.outline)
        ops = []
        for it_mesh, meta, op_data in op_entries:
            v, t = op_data if op_data is not None else buffers(it_mesh)
            ops.append(dict(verts=v, tri=t, **meta))
        return dict(base=base, ops=ops)

    ops_meta = [meta for _, meta, _ in op_entries]
    payload = json.dumps(
        {'base': base_digest, 'ops': ops_meta},
        sort_keys=True,
        separators=(',', ':'),
    ).encode('utf-8')
    digest = hashlib.sha256(payload).hexdigest()
    root_path = Path(root)
    file = root_path / 'outline.npz'
    ops_file = root_path / 'outline_ops.json'
    marker = file.with_suffix('.tag')
    if (
        not file.exists()
        or not ops_file.exists()
        or not marker.exists()
        or marker.read_text(encoding='utf8') != digest
    ):
        verts, tri = base_data if base_data is not None else buffers(p.outline)
        arrays = {
            'verts': verts,
            'tri': tri,
            'op_count': np.array([len(op_entries)], dtype=np.int32),
        }
        for i, (it_mesh, _, op_data) in enumerate(op_entries):
            ov, ot = op_data if op_data is not None else buffers(it_mesh)
            arrays[f'op_{i}_verts'] = ov
            arrays[f'op_{i}_tri'] = ot
        np.savez(file, **arrays)
        ops_file.write_text(json.dumps(ops_meta, ensure_ascii=False), encoding='utf8')
        marker.write_text(digest, encoding='utf8')
    return digest


def sampled_packet(ctx, ob):
    """Evaluate deformed geometry in the volume's local space without changing its saved outline."""
    p = ob.ac_cloud
    if not p.outline or not p.source:
        raise ValueError('逐帧模型需要有效的源模型')
    dg = ctx.evaluated_depsgraph_get()
    cloud = ob.evaluated_get(dg).matrix_world
    if abs(cloud.to_3x3().determinant()) < 1e-12:
        raise ValueError('云对象缩放为零')
    inverse = cloud.inverted()
    span = p.mesh_span

    def evaluate(src, center=None, check_closed=False):
        if not src or src.type not in SUPPORTED:
            raise ValueError('逐帧布尔对象缺失，请重新指定或禁用此项')
        ev = src.evaluated_get(dg)
        mesh = ev.to_mesh()
        try:
            if mesh is None or not mesh.vertices:
                raise ValueError(src.name + ' 的评估网格为空，请实现实例并检查可见性')
            rel = inverse @ ev.matrix_world
            mesh.transform(rel)
            if rel.to_3x3().determinant() < 0:
                mesh.flip_normals()
            mesh.update()
            verts, faces = buffers(mesh)
            if not np.all(np.isfinite(verts)):
                raise ValueError(src.name + ' 的顶点坐标无效')
            if center is None:
                lo, hi = verts.min(0), verts.max(0)
                if float(max(hi-lo)) < 1e-6:
                    raise ValueError('源模型尺寸无效')
                center = (lo+hi)*.5
            verts -= center
            verts *= 512.0/span
            closed = True
            if check_closed:
                mesh.transform(Matrix.Scale(512.0/span, 4) @ Matrix.Translation(-Vector(center)))
                closed = _is_closed(mesh)
            return verts, faces, center, closed
        finally:
            ev.to_mesh_clear()

    verts, faces, center, _ = evaluate(p.source)
    ops = []
    for it in p.booleans:
        if not it.enabled:
            continue
        ov, ot, _, closed = evaluate(it.obj, center, it.surface == 'AUTO')
        ops.append(dict(verts=ov, tri=ot, op=it.op, surface=it.surface, closed=closed,
                        shell=it.shell, smooth=it.smooth, weight=it.weight))
    return dict(base=(verts, faces), ops=ops), center.tolist()


def send_sample(packet, root, mesh_id):
    """Only the one in-flight mesh is on disk. An unchanged shape stays in the worker."""
    marker = root/'outline.tag'
    if marker.is_file() and marker.read_text(encoding='utf8') == mesh_id:
        return mesh_id
    verts, tri = packet['base']
    ops = packet['ops']
    arrays = dict(verts=verts, tri=tri, op_count=np.array([len(ops)], dtype=np.int32))
    meta = []
    for i, op in enumerate(ops):
        arrays[f'op_{i}_verts'] = op['verts']
        arrays[f'op_{i}_tri'] = op['tri']
        meta.append({k:v for k,v in op.items() if k not in ('verts', 'tri')})
    np.savez(root/'outline.npz', **arrays)
    (root/'outline_ops.json').write_text(json.dumps(meta), encoding='utf8')
    marker.write_text(mesh_id, encoding='utf8')
    return mesh_id


def is_hidden(source, view_layer=None):
    if not source:
        return False
    vl = view_layer or bpy.context.view_layer
    vp = source.hide_get(view_layer=vl) if source.name in vl.objects else False
    return bool(vp or source.hide_render)


def visibility(source, hidden):
    if source and not source.library:
        if source.name in bpy.context.view_layer.objects:
            source.hide_set(hidden)
        source.hide_render = hidden
