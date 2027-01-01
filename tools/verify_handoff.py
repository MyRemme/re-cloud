"""只读校验 re-cloud 交接目录。仅需 Python 3.11+，无需 Blender。"""
import hashlib
import json
from pathlib import Path
import re
import stat
import sys


def unique_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f'重复字段 {name!r}')
        result[name] = value
    return result


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding='utf8'), object_pairs_hook=unique_keys)
        if not isinstance(data, dict):
            raise ValueError('应为 JSON 对象')
        return data
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'{path} 清单格式错误 · {exc}') from exc


def local(path):
    # A directory link can lead outside the delivery or back to an ancestor.
    if path.is_symlink() or path.resolve(strict=True) != path:
        raise ValueError(f'交接目录中存在路径重定向 · {path}')
    return path


def batch_projects(data):
    rows = data.get('shots')
    if data.get('status') != 'PASS' or not isinstance(rows,list) or not rows:
        raise ValueError('批次未完成或镜头列表为空')
    projects, cache, names = set(), set(), set()
    for i, row in enumerate(rows, 1):
        project = f'Shot_{i:03d}.blend'
        if (not isinstance(row,dict) or row.get('project') != project or row.get('status') != 'PASS'
                or type(row.get('count')) is not int or row['count'] < 1
                or not isinstance(row.get('name'),str) or not row['name'] or row['name'] in names):
            raise ValueError(f'镜头 {i} 记录异常')
        files = row.get('files')
        if (not isinstance(files,list) or not files
                or not all(isinstance(f,str) and f.startswith('CloudBakes/') for f in files)
                or not any(f.lower().endswith('.vdb') for f in files) or len(set(files)) != len(files)):
            raise ValueError(f'{project} 的缓存记录异常')
        names.add(row['name'])
        cache.update(files)
        projects.add(project)
    if (not isinstance(data.get('blake2b_256'),dict) or set(data['blake2b_256']) != projects | cache
            or data.get('unique_files') != len(cache)):
        raise ValueError('批次与镜头文件列表不一致')
    return projects


def index(root):
    if (root/'batch.json').exists():
        data = read_json(local(root/'batch.json'))
        if data.get('format') != 're-cloud.shots/1' or (root/'handoff.json').exists():
            raise ValueError('批次格式不明或清单冲突')
        projects = batch_projects(data)
        fields = ('bytes',)
    else:
        data = read_json(local(root/'handoff.json'))
        if type(data.get('format')) is not int or data['format'] != 1:
            raise ValueError('handoff.json 的 format 应为 1')
        projects = {'Clouds.blend'}
        fields = ('count','bytes')
    for key in fields:
        if type(data.get(key)) is not int or data[key] <= 0:
            raise ValueError(f'handoff.json 的 {key} 应为正整数')
    checks = data.get('blake2b_256')
    if not isinstance(checks, dict) or not projects.issubset(checks):
        raise ValueError('handoff.json 的 blake2b_256 缺少 Clouds.blend')
    for name, digest in checks.items():
        if name not in projects and (
                not name.startswith('CloudBakes/') or '\\' in name or ':' in name
                or any(part in ('', '.', '..') for part in name.split('/'))
                or not (name.lower().endswith('.vdb') or name.endswith('/sequence.json'))):
            raise ValueError(f'handoff.json 路径不合法 · {name!r}')
        if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError(f'handoff.json 摘要格式错误 · {name!r}')
    return data, projects


def inventory(root, projects):
    # Only fixed project names and discovered paths, never paths from the index.
    files = {p:local(root/p) for p in projects}
    pending = [local(root/'CloudBakes')]
    while pending:
        for path in pending.pop().iterdir():
            local(path)
            if path.is_dir():
                pending.append(path)
            elif path.suffix.lower() == '.vdb' or path.name == 'sequence.json':
                files[path.relative_to(root).as_posix()] = path
    return files


def sequence(path, names, sizes, checks):
    """An omitted file may be missing from both the delivery and its index."""
    meta = read_json(path)
    count = meta.get('count')
    if type(count) is not int or not 2 <= count <= 99999:
        raise ValueError(f'{path} 序列帧数无效')
    records = meta.get('frames')
    if 'format' in meta or 'frames' in meta:
        if meta.get('format') != 2 or not isinstance(records, list) or len(records) != count:
            raise ValueError(f'{path} 逐帧清单不完整')
    total = 0
    for i in range(count):
        frame = f'Cloud_{i+1:05d}.vdb'
        if frame not in names:
            raise ValueError(f'{path.parent} 缺少序列帧 {frame}')
        name = names[frame]
        total += sizes[name]
        if records is not None:  # Legacy takes have a count but no per-frame records.
            item = records[i]
            if (not isinstance(item, dict) or item.get('size') != sizes[name]
                    or item.get('blake2b') != checks[name]):
                raise ValueError(f'{name} 与 sequence.json 的记录不符')
    if len(names) != count or (records is not None and meta.get('bytes') != total):
        raise ValueError(f'{path} 序列文件数或字节数不符')


def verify(directory):
    root = Path(directory).resolve(strict=True)
    data, projects = index(root)
    checks = data['blake2b_256']
    files = inventory(root, projects)
    if data['format'] == 're-cloud.shots/1':
        extra_shots = {p.name for p in root.glob('Shot_*.blend')} - projects
        if extra_shots:
            raise ValueError('批次漏列工程 · '+min(extra_shots))
    missing = checks.keys() - files.keys()
    extra = files.keys() - checks.keys()
    if missing:
        raise ValueError(f'缺少文件 · {min(missing)}')
    if extra:
        raise ValueError(f'handoff.json 漏列文件 · {min(extra)}')
    if not any(name.lower().endswith('.vdb') for name in files):
        raise ValueError('CloudBakes 缺少 VDB 文件')
    sizes = {}
    takes = {}
    for name, path in files.items():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise ValueError(f'文件为空或类型不符 · {name}')
        if name not in projects:
            sizes[name] = info.st_size
        if name.startswith('CloudBakes/Sequences/'):
            takes.setdefault(path.parent, {})[path.name] = name
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, lambda: hashlib.blake2b(digest_size=32))
        if digest.hexdigest() != checks[name]:
            raise ValueError(f'BLAKE2b-256 摘要不符 · {name}')
    if 'shots' in data and data['format'] == 're-cloud.shots/1':
        for row in data['shots']:
            if sum(sizes[f] for f in row['files']) != row.get('bytes'):
                raise ValueError(f"{row['name']} 的镜头字节数不符")
    # Both formats count only copied VDBs and their sequence manifests.
    total = sum(sizes.values())
    if total != data['bytes']:
        raise ValueError(f"CloudBakes 字节数不符 · 清单 {data['bytes']}，实际 {total}")
    for parent, names in takes.items():
        if names.pop('sequence.json', None) is None:
            raise ValueError(f'{parent} 缺少 sequence.json')
        sequence(parent/'sequence.json', names, sizes, checks)
    return len(files), total


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('用法 python tools/verify_handoff.py <交接目录>')
    try:
        count, size = verify(sys.argv[1])
    except FileNotFoundError as exc:
        sys.exit(f'交接校验失败 · 未找到 {exc.filename}')
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(f'交接校验失败 · {exc}')
    print(f'交接校验通过 · {count} 个文件 · CloudBakes 共 {size} 字节')
