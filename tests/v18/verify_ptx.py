"""Rebuild the packaged PTX in memory with the original Windows NVRTC.

    python -B tests/v18/verify_ptx.py --download --archive re-cloud-1.8.1.zip

The first run can fetch one pinned wheel from PyPI. Offline reruns omit
--download. Without a local CUDA Toolkit, use --historical-only. No installation,
GPU, Blender, or changes to CUDA source, PTX or machine settings are needed.
"""
import argparse
import hashlib
import io
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
import zipfile


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT/'releases'/'qa18'/'toolchain'
BUILDER = ROOT/'tools'/'compile_ptx.py'
VERSION = '12.6.85'
METADATA = f'https://pypi.org/pypi/nvidia-cuda-nvrtc-cu12/{VERSION}/json'
WHEEL = f'nvidia_cuda_nvrtc_cu12-{VERSION}-py3-none-win_amd64.whl'
SHA256 = 'a419e2c95e75b88b602f8bb66f82a6c5651e8475a509841c958486b1b71510bf'
DLLS = ('nvrtc64_120_0.dll', 'nvrtc-builtins64_126.dll')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def wheel(download):
    path = OUTPUT/WHEEL
    if path.is_file():
        data = path.read_bytes()
    elif download:
        with urlopen(METADATA, timeout=30) as response:
            release = json.load(response)
        item, = [entry for entry in release['urls'] if entry['filename'] == WHEEL]
        if (item['digests']['sha256'] != SHA256 or item['yanked']
                or not item['url'].startswith('https://files.pythonhosted.org/packages/')):
            raise ValueError('Unexpected PyPI release metadata')
        with urlopen(item['url'], timeout=180) as response:
            data = response.read()
    else:
        raise FileNotFoundError(f'{WHEEL} is missing. Run with --download to fetch it from PyPI.')
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError(f'Wheel does not match the published SHA-256 for {WHEEL}')
    if not path.exists():
        with path.open('xb') as stream:
            stream.write(data)
    return data


def extract(data, folder):
    # Extract only the two required libraries, from the exact bytes just verified.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for dll in DLLS:
            with archive.open('nvidia/cuda_nvrtc/bin/'+dll) as source, (folder/dll).open('xb') as target:
                shutil.copyfileobj(source, target)


def header(ptx):
    text = ptx.decode('utf8')
    def field(pattern):
        return re.search(pattern, text, re.MULTILINE)[1]
    return dict(compiler=field(r'^// Cuda compilation tools, release [\d.]+, V([\d.]+)'),
                build_id=field(r'^// Compiler Build ID: (\S+)'), nvvm=field(r'^// Based on NVVM (\S+)'),
                ptx_version=field(r'^\.version (\S+)'), target=field(r'^\.target (\S+)'),
                address_size=int(field(r'^\.address_size (\d+)')),
                entries=re.findall(r'^\.visible \.entry (\w+)\(', text, re.MULTILINE),
                bytes=len(ptx), sha256=hashlib.sha256(ptx).hexdigest())


def check(env, folder, reference):
    # Separate processes avoid mixing DLLs with the same name across versions.
    result = subprocess.run([sys.executable, '-B', str(BUILDER), '--check'], cwd=ROOT, env=env,
                            capture_output=True, timeout=180)
    text = result.stdout.decode('utf8', 'replace')
    line = re.search(r'^PTX_CHECK bytes=(\d+) sha256=([0-9a-f]{64}) matches_disk=(True|False)', text, re.M)
    if not line:
        raise RuntimeError((text+result.stderr.decode('utf8', 'replace'))[-2000:])
    matches = line[3] == 'True'
    if result.returncode != int(not matches) or matches != (line[2] == reference['sha256']):
        raise RuntimeError('Unexpected compiler check result')
    main = next(p for p in sorted(folder.glob('nvrtc64_*.dll')) if '.alt.' not in p.name.lower())
    builtins = next(iter(sorted(folder.glob('nvrtc-builtins64_*.dll'))), None)
    libraries = {p.name:sha(p) for p in (main, builtins) if p}
    print(line[0], flush=True)
    return dict(matches_package=matches, check_exit_code=result.returncode,
                bytes=int(line[1]), sha256=line[2], libraries=libraries)


def verify(archive, download, historical_only):
    if os.name != 'nt' or sys.maxsize <= 2**32:
        raise OSError('This test requires Windows x64 Python')
    sys.path[:0] = [str(ROOT/'tests'), str(ROOT/'tools')]
    import package
    import compile_ptx

    archive = archive or package.ARCHIVE
    paths = (archive, BUILDER, compile_ptx.CU_PATH, compile_ptx.PTX_PATH)
    before = [(sha(p), p.stat().st_mtime_ns) for p in paths]
    with zipfile.ZipFile(archive) as bundle:
        version = package.read_version(bundle.read('aurelia_clouds/__init__.py'))
        for path in (compile_ptx.CU_PATH, compile_ptx.PTX_PATH):
            if bundle.read('aurelia_clouds/'+path.name) != path.read_bytes():
                raise ValueError(f'Local {path.name} differs from {archive.name}')
    ptx = compile_ptx.PTX_PATH.read_bytes()
    ref = header(ptx)
    if ref['compiler'] != VERSION or not set(compile_ptx.REQUIRED_KERNELS) <= set(ref['entries']):
        raise ValueError('Unexpected packaged PTX compiler or missing kernel')
    info = dict(archive=archive.name, version='.'.join(map(str,version)), sha256=before[0][0],
                builder_sha256=before[1][0], source_sha256=before[2][0], ptx=ref,
                options=['--gpu-architecture=compute_75', '--use_fast_math', '--std=c++14'])
    with tempfile.TemporaryDirectory(prefix='nvrtc-', dir=OUTPUT) as tmp:
        extract(wheel(download), Path(tmp))
        historical = check(dict(os.environ, CUDA_NVRTC_DIR=tmp), Path(tmp), ref)
        info['historical'] = dict(version=VERSION, wheel=WHEEL, metadata=METADATA,
                                  wheel_sha256=SHA256, **historical)

    if not historical_only:
        default = check(os.environ.copy(), compile_ptx.find_nvrtc_dir(), ref)
        # The original --check prints the digest only. On a mismatch, reproduce
        # its output once more in memory to identify the differing instructions.
        other = ptx
        if not default['matches_package']:
            other = compile_ptx.compile_ptx(compile_ptx.CU_PATH.read_text(encoding='utf8'))
            if hashlib.sha256(other).hexdigest() != default['sha256']:
                raise ValueError('Local NVRTC rebuild did not repeat its own digest')
        changes = [i for i, pair in enumerate(zip_longest(ptx.splitlines(), other.splitlines()), 1)
                   if pair[0] != pair[1]]
        info['default'] = dict(**default, output=header(other), differing_lines=len(changes),
                               first_changed_lines=changes[:10])

    if before != [(sha(p), p.stat().st_mtime_ns) for p in paths]:
        raise RuntimeError('Input changed during verification')
    info.update(inputs_unchanged=True, status='PASS' if historical['matches_package'] else 'FAIL')
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Candidate ZIP, defaults to the current package')
    parser.add_argument('--report', type=Path, default=OUTPUT/'report.json', help='Report path, wheel cache unchanged')
    parser.add_argument('--download', action='store_true', help='Fetch the pinned wheel if absent')
    parser.add_argument('--historical-only', action='store_true', help='Skip the local compiler comparison')
    args = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True, parents=True)
    result = verify(args.archive, args.download, args.historical_only)
    args.report.parent.mkdir(exist_ok=True, parents=True)
    args.report.write_text(json.dumps(result, indent=2)+'\n', encoding='utf8')
    print('HISTORICAL PTX', result['status'], result['archive'])
    return int(result['status'] != 'PASS')


if __name__ == '__main__':
    raise SystemExit(main())
