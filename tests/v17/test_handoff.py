"""Exercise the standalone receiver from outside the repository, without Blender."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[2]/'tools'/'verify_handoff.py'


def digest(path):
    return hashlib.blake2b(path.read_bytes(), digest_size=32).hexdigest()


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='re-cloud-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'交接 样本'
        self.index = self.root/'handoff.json'
        self.project = self.root/'Clouds.blend'
        self.still = self.root/'CloudBakes'/'Stills'/'0000'/'云.vdb'
        self.still.parent.mkdir(parents=True)
        self.project.write_bytes(b'project')
        self.still.write_bytes(b'still')
        self.payload = [self.still]
        self.build()

    def write(self):
        self.index.write_text(json.dumps(self.data, ensure_ascii=False), encoding='utf8')

    def build(self):
        self.checks = {p.relative_to(self.root).as_posix():digest(p) for p in [self.project, *self.payload]}
        self.data = dict(format=1, count=3, bytes=sum(p.stat().st_size for p in self.payload),
                         blake2b_256=self.checks)
        self.write()

    def take(self, legacy=False):
        folder = self.root/'CloudBakes'/'Sequences'/'0001_0123456789abcdef0123'
        folder.mkdir(parents=True)
        self.manifest = folder/'sequence.json'
        meta = dict(count=2, key='0123456789abcdef0123', start=22, loop=True, dims=[64, 48, 32])
        records = []
        for i in (1, 2):
            frame = folder/f'Cloud_{i:05d}.vdb'
            frame.write_bytes(f'frame {i}'.encode())
            records.append(dict(key=f'{i:020x}', size=frame.stat().st_size, blake2b=digest(frame)))
            self.payload.append(frame)
        if not legacy:
            meta.update(format=2, mode='SCENE', frames=records, bytes=sum(r['size'] for r in records))
            meta['checksum'] = hashlib.blake2b(json.dumps(meta, sort_keys=True, separators=(',', ':')).encode(),
                                               digest_size=32).hexdigest()
        self.manifest.write_text(json.dumps(meta), encoding='utf8')
        self.payload.append(self.manifest)
        self.build()

    def check(self, error=None):
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(TOOL), self.root.name],
                                cwd=self.root.parent, capture_output=True, encoding='utf8', timeout=30)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('交接校验通过', result.stdout)
            self.assertIn(f'{len(self.checks)} 个文件', result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('交接校验失败', result.stderr)
            self.assertIn(error, result.stderr)
            self.assertNotIn('Traceback', result.stderr)

    def test_two_shots_and_interrupted_delivery(self):
        self.index.unlink()
        self.index = self.root/'batch.json'
        self.project.rename(self.root/'Shot_001.blend')
        (self.root/'Shot_002.blend').write_bytes(b'second')
        path = self.still.relative_to(self.root).as_posix()
        shots = [dict(name=str(i), project=f'Shot_{i:03d}.blend', status='PASS',
                      files=[path], bytes=5, count=1) for i in (1,2)]
        checks = {p.relative_to(self.root).as_posix():digest(p) for p in
                  [self.still, *(self.root.glob('*.blend'))]}
        self.data = dict(format='re-cloud.shots/1', status='PASS', unique_files=1,
                         shots=shots, bytes=5, blake2b_256=checks)
        self.checks = checks
        self.write()
        self.check()
        for row, field, value, error in [(self.data, 'status','INTERRUPTED','批次'),
                                          (shots[1],'project','../outside.blend','镜头'),
                                          (shots[0],'status','WRITING','镜头'),
                                          (shots[1],'files',[],'缓存'),
                                          (shots[1],'bytes',40,'字节')]:
            with self.subTest(field=field):
                old = row[field]
                row[field] = value
                self.write()
                self.check(error)
                row[field] = old
        self.write()
        (self.root/'Shot_002.blend').write_bytes(b'damage')
        self.check('Shot_002.blend')

    def test_shared_still_and_legacy_take(self):
        self.check()  # Multiple selected volumes may share one still.
        self.take(legacy=True)
        self.check()

    def test_mixed_read_only_with_backups(self):
        self.take()
        (self.root/'Clouds.blend1').write_bytes(b'backup')
        (self.manifest.parent/'notes.txt').write_bytes(b'notes')

        def snapshot():
            return {p:(digest(p), p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}

        before = snapshot()
        self.check()
        self.assertEqual(snapshot(), before)

    def test_same_size_damage(self):
        self.take()
        for path in (self.project, *self.payload):
            with self.subTest(path=path.name):
                raw = path.read_bytes()
                path.write_bytes(bytes([raw[0] ^ 1])+raw[1:])
                self.check(path.name)
                path.write_bytes(raw)

    def test_bad_index(self):
        for raw in (b'{', b'[]', b'\xff', b'{"format":1,"format":1}'):
            with self.subTest(raw=raw):
                self.index.write_bytes(raw)
                self.check('handoff.json')
        for key, value in [('format', True), ('format', 2), ('count', 0), ('bytes', True),
                           ('bytes', self.data['bytes']+self.project.stat().st_size), ('blake2b_256', [])]:
            with self.subTest(key=key, value=value):
                self.build()
                self.data[key] = value
                self.write()
                self.check('字节' if key == 'bytes' and type(value) is int else key)
        self.build()
        self.checks['Clouds.blend'] = 'x'*64
        self.write()
        self.check('摘要格式')

    def test_relative_paths_only(self):
        for name in ('../out.vdb', '/tmp/out.vdb', 'D:/out.vdb', 'CloudBakes/../out.vdb',
                     'CloudBakes/..\\out.vdb', 'CloudBakes//out.vdb', 'CloudBakes/C:/out.vdb'):
            with self.subTest(name=name):
                self.checks[name] = '0'*64
                self.write()
                self.check('路径')
                del self.checks[name]

    def test_redirected_payload(self):
        moved = self.still.parent.rename(self.root.parent/'外部文件')
        try:
            self.still.parent.symlink_to(moved, target_is_directory=True)
        except (NotImplementedError, OSError):
            # Windows may prohibit creating links. Simulate the resolved target.
            local = runpy.run_path(str(TOOL))['local']
            with patch.object(type(self.still), 'resolve', return_value=moved):
                with self.assertRaisesRegex(ValueError, '路径'):
                    local(self.still.parent)
            return
        self.check('路径')

    def test_truncated_or_missing_only_file(self):
        self.still.write_bytes(b's')
        self.check(self.still.name)
        self.still.unlink()
        self.check(self.still.name)

    def test_omitted_or_missing(self):
        self.take()
        for name in list(self.checks):
            with self.subTest(name=name):
                checksum = self.checks.pop(name)
                self.write()
                self.check(name)
                self.checks[name] = checksum
        self.write()
        self.manifest.unlink()
        self.check('sequence.json')
        self.payload.remove(self.manifest)
        self.build()
        self.check('sequence.json')

    def test_omitted_frame_even_if_index_matches_directory(self):
        self.take()
        missing = self.payload.pop(1)
        missing.unlink()
        self.build()
        self.check(missing.name)

    def test_frame_no_longer_matches_sequence(self):
        self.take()
        self.payload[1].write_bytes(b'rebaked')
        self.build()
        self.check(self.payload[1].name)


if __name__ == '__main__':
    unittest.main()
