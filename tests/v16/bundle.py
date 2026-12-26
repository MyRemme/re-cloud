"""Package and reopen only the final scenes, their referenced grids and real paired PNGs."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
stem = 're-cloud-1.6.0'
studies = ('Ember','Azure','Lilac','Jade')


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1<<20),b''):
            h.update(chunk)
    return h.hexdigest()


def reopen(dest):
    import bpy
    referenced = set()
    for name in studies:
        path = dest/'Studio16'/(name+'.blend')
        bpy.ops.wm.open_mainfile(filepath=str(path),use_scripts=False,load_ui=False)
        assert not hasattr(bpy.types.Object,'ac_cloud')
        active = [o for o in bpy.context.scene.objects if o.type=='VOLUME']
        assert active
        for ob in active:
            vol = ob.data
            assert vol.filepath.startswith('//')
            p = Path(bpy.path.abspath(vol.filepath)).resolve()
            assert p.is_file() and p.is_relative_to(dest)
            referenced.add(p)
            vol.grids.load()
            assert not vol.grids.error_message
            assert {g.name for g in vol.grids}=={'density','sunlight'}
            nodes = ob.active_material.node_tree.nodes
            assert nodes['AC BakedEm'].inputs[0].links[0].from_node==nodes['AC16 Air']
        print('PORTABLE PASS',name,len(active),flush=True)
    assert referenced==set(dest.rglob('*.vdb'))
    print('VDB PASS',len(referenced),flush=True)


def build(blender):
    metrics = json.loads((here/'measurements.json').read_bytes())
    addon = root/(stem+'.zip')
    assert digest(addon)==metrics['sha256']
    release = root/'releases'/'v1.6.0'
    release.mkdir(parents=True,exist_ok=True)
    files = {root/'docs/v16/index.html',root/'docs/v16/Blender.png',root/'docs/v16/Ember_EEVEE.png'}
    for name in studies:
        stats = metrics['studies'][name]
        files.add(root/'Studio16'/(name+'.blend'))
        for entry in stats['images'].values():
            image = root/'docs/v16'/entry['image']
            assert digest(image)==entry['sha256']
            files.add(image)
        pair = json.loads((here/'renders'/'final'/(name+'_pair.json')).read_bytes())
        assert pair['archive_sha256']==metrics['sha256']
        for file,expected in pair['vdb_sha256'].items():
            path = (root/'Studio16'/'CloudBakes'/file).resolve()
            assert path.is_relative_to(root/'Studio16'/'CloudBakes') and path.suffix=='.vdb'
            assert digest(path)==expected
            files.add(path)
    archive = release/(stem+'_examples.zip')
    readme = """re-cloud · 天光云影 1.6.0

请完整解压示例包。浏览器打开 docs/v16/index.html 可离线拖动对比。
另附 docs/v16/Blender.png 中文界面截图和 Ember_EEVEE.png 预览实测图。
Studio16 下的 Ember、Azure、Lilac、Jade 依次为熔金晚霞、晴空映雪、紫暮余晖、雨后青岚。
使用 Blender 5.2 打开任一 .blend，按 F12 即可渲染。请保留同目录的 CloudBakes 文件夹。
VDB 和着色节点可独立使用。要修改配方，请另行安装 re-cloud-1.6.0.zip。
示例已选中全部云，并开启预设联动。点击「天光云影」中的预设或开关即可对照。
"""
    with tempfile.TemporaryDirectory(dir=release,prefix='异地重开_') as folder:
        temp = Path(folder)
        packed = temp/archive.name
        with zipfile.ZipFile(packed,'w') as z:
            def add(name,data):
                item = zipfile.ZipInfo(name,(2026,12,26,0,0,0))
                item.create_system = 3
                item.external_attr = 0o100644 << 16
                z.writestr(item,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=4)
            add('README.txt',readme.encode('utf-8-sig'))
            for f in sorted(files):
                add(f.relative_to(root).as_posix(),f.read_bytes())
        with zipfile.ZipFile(packed) as z:
            assert z.testzip() is None and len(z.namelist())==len(files)+1
            z.extractall(temp)
        for f in files:
            assert digest(temp/f.relative_to(root))==digest(f)
        subprocess.run([blender,'-b','--factory-startup','--disable-autoexec','--python-exit-code','1',
                        '--python',str(Path(__file__).resolve()),'--',str(temp)],check=True,timeout=180)
        os.replace(packed,archive)
    shutil.copyfile(addon,release/addon.name)
    hashes = ''.join(f'{digest(f)}  {f.name}\n' for f in (release/addon.name,archive))
    (release/'SHA256SUMS.txt').write_text(hashes,encoding='ascii',newline='\n')
    print(hashes,archive.stat().st_size,'bytes')


if __name__=='__main__':
    if 'bpy' in sys.modules:
        reopen(Path(sys.argv[-1]).resolve())
    else:
        build(sys.argv[1] if len(sys.argv)>1 else os.environ['BLENDER_EXE'])
