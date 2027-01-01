"""Regression checks for ownership, reference changes and cache confirmation."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy
import openvdb

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon


def write(path, recipe, names=('density', 'sunlight')):
    grids = []
    for name in names:
        grid = openvdb.FloatGrid()
        grid.name = name
        if recipe is not None:
            grid['recipe'] = recipe
        grid.getAccessor().setValueOn((0, 0, 0), 1.)
        grids.append(grid)
    openvdb.write(str(path), grids=grids)
    return path


def check(root):
    sc = bpy.context.scene
    sc.ac_live = False
    sc.ac_cloud.folder = str(root)
    act = lambda name: addon.run(bpy.context, name)
    key = 'abcdef0123456789abcd'
    keep = [
        write(root / 'Preview_smoke_00001.vdb', None, ('smoke',)),
        write(root / 'Preview_smoke_00002.vdb', None, ('smoke',)),
        write(root / 'Preview_client.vdb', key),
        write(root / f'Preview_{key}_00000001.vdb', key, ('smoke',)),
        write(root / f'Preview_{key}_00000002.vdb', None),
        write(root / f'Preview_{key}_00000003.vdb', 'f' * 20),
        write(root / f'Preview_{key}_00000004.vdb', key, ('density', 'sunlight', 'extra')),
        write(root / f'Cloud_{key}.vdb', key),
    ]
    corrupt = root / f'Preview_{key}_00000005.vdb'
    corrupt.write_bytes(b'unreadable')
    keep.append(corrupt)
    assets = root / 'Assets'
    assets.mkdir()
    keep.append(write(assets / f'Preview_{key}.vdb', key))
    stale = [write(root / f'Preview_{key}.vdb', key),
             write(root / f'Preview_{key}_abcdef01.vdb', key)]
    total = sum(p.stat().st_size for p in stale)
    stats = addon.cache_mgr.scan_cache(root, bpy.data)
    assert stats['unreferenced_preview_count'] == 2, stats
    assert stats['unreferenced_preview_bytes'] == total
    before = {p: p.read_bytes() for p in keep}
    assert '已清理 2 个' in act('CACHE_CLEAN')
    assert all(p.read_bytes() == data for p, data in before.items())
    assert not any(p.exists() for p in stale)
    assert '已清理 0 个' in act('CACHE_CLEAN')

    # Invoke the same confirmation code as the sidebar. It must not grant
    # permission to delete files that appear or are replaced during the dialog.
    approved = write(stale[0], key)
    replace = write(stale[1], key)
    protected = write(root / f'Preview_{key}_ee111111.vdb', key)
    dialog = SimpleNamespace(action='CACHE_CLEAN')
    manager = SimpleNamespace(invoke_props_dialog=lambda *args, **kw: {'RUNNING_MODAL'})
    context = SimpleNamespace(scene=sc, window_manager=manager)
    assert addon.AC_OT_action.invoke(dialog, context, None) == {'RUNNING_MODAL'}
    labels = []
    dialog.layout = SimpleNamespace(label=lambda **kw: labels.append(kw['text']))
    addon.AC_OT_action.draw(dialog, context)
    caption = ''.join(labels)
    size = sum(p.stat().st_size for p in (approved, replace, protected))
    assert str(root) in caption and '3 个' in caption and addon.cache_mgr.format_bytes(size) in caption
    late = write(root / f'Preview_{key}_eeeeeeee.vdb', key)
    write(root / 'replacement.vdb', key).replace(replace)
    volume = bpy.data.volumes.new('late reference')
    volume.filepath = str(protected)
    try:
        msg = addon.run(bpy.context, 'CACHE_CLEAN', confirmed=dialog.confirmed)
        assert '已清理 1 个' in msg and not approved.exists(), msg
        assert late.exists() and replace.exists() and protected.exists()
    finally:
        bpy.data.volumes.remove(volume)
    return dict(status='PASS', preserved=len(keep), removed=len(stale), after_confirmation=1)


addon.register()
try:
    with tempfile.TemporaryDirectory(prefix='re-cloud_缓存_') as tmp:
        report = check(Path(tmp))
finally:
    addon.unregister()
(here / 'cache_report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
print('CACHE PASS', report)
