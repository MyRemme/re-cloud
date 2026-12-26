"""Reproducible, verified Blender add-on ZIP. Only distribute plugin files."""
import ast
import hashlib
import os
import tempfile
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
addon = root/'aurelia_clouds'


def build():
    info = ast.literal_eval(ast.parse((addon/'__init__.py').read_text(encoding='utf8')).body[0].value)
    archive = root/('re-cloud-'+'.'.join(map(str,info['version']))+'.zip')
    modules = ('__init__', 'atmosphere', 'cache_mgr', 'cloudsea', 'device', 'distribution', 'engine',
               'flow', 'geometry', 'live', 'material', 'presets', 'preview_worker',
               'sampling', 'sequence', 'shape', 'take', 'weather')
    files = [addon/(name+'.py') for name in modules]
    files += [addon/name for name in ('profiles.json','cumulus.cu','cumulus.ptx')]
    import json
    profiles = json.loads((addon/'profiles.json').read_text(encoding='utf8'))
    assert len(profiles) == 42
    files += [addon/'thumbs'/(name+'.png') for name in profiles]
    assert set(addon.glob('*.py')) == set(files[:len(modules)]), 'Review the release module list'
    # Build next to the output file. A failed build leaves the previous release intact.
    with tempfile.NamedTemporaryFile(dir=root, suffix='.tmp', delete=False) as fp:
        tmp = Path(fp.name)
    try:
        with zipfile.ZipFile(tmp, 'w') as z:
            for path in sorted(files):
                data = path.read_bytes()
                if path.suffix == '.py':
                    compile(data, str(path), 'exec')
                entry = zipfile.ZipInfo(path.relative_to(root).as_posix(), (2026,12,26,0,0,0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        with zipfile.ZipFile(tmp) as z:
            assert z.testzip() is None and len(z.namelist()) == len(files)
            assert all(z.read(p.relative_to(root).as_posix()) == p.read_bytes() for p in files)
        os.replace(tmp, archive)
    finally:
        tmp.unlink(missing_ok=True)
    print(archive, len(files), hashlib.sha256(archive.read_bytes()).hexdigest())
    return archive


if __name__ == '__main__':
    build()
