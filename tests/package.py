"""Build the installable add-on only. Never bundle demo caches or the development compiler."""
import ast,hashlib,zipfile
from pathlib import Path

root=Path(__file__).resolve().parents[1]
addon=root/'aurelia_clouds'
version=ast.literal_eval(ast.parse((addon/'__init__.py').read_text(encoding='utf8')).body[0].value)['version']
archive=root/('re-cloud-'+'.'.join(map(str,version))+'.zip')
files=sorted(p for p in addon.rglob('*') if p.is_file() and p.suffix in ('.py','.ptx','.cu','.json','.png'))
assert sum(p.suffix=='.png' for p in files)==42
assert all(addon.joinpath(name).is_file() for name in ('cumulus.ptx','weather.py','flow.py','sequence.py','distribution.py'))
with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
    for path in files:
        if path.suffix=='.py':compile(path.read_bytes(),str(path),'exec')
        z.write(path,path.relative_to(root))
with zipfile.ZipFile(archive) as z:
    assert z.testzip() is None
    assert len(z.namelist())==len(files)==60
    assert all(z.read(p.relative_to(root).as_posix())==p.read_bytes() for p in files)
    print(archive,len(files),hashlib.sha256(archive.read_bytes()).hexdigest())
