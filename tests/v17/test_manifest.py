"""Sequence manifest checks. No Blender, GPU, NumPy or OpenVDB bindings needed."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

# Import the Blender-independent module directly, bypassing add-on registration.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'aurelia_clouds'))
import take


class ManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='re-cloud-清单-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.manifest = self.folder/'sequence.json'
        self.spec = dict(key='b'*20, start=100, count=3, loop=True, dims=[64, 48, 32], mode='SCENE')
        self.records = []
        for i in range(1, self.spec['count']+1):
            frame = self.folder/take.frame_name(i)
            frame.write_bytes(f'test frame {i}'.encode())
            self.records.append(take.record(frame, f'{i:020x}'))
        take.publish(self.folder, self.spec, self.records)

    def test_roundtrip(self):
        self.assertEqual(take.inspect_manifest(self.folder), (self.spec, self.records))
        self.assertEqual(take.read_manifest(self.folder, self.spec), self.records)
        take.ensure_files(self.folder, self.records)
        self.assertEqual(take.frame_name(12), 'Cloud_00012.vdb')
        self.assertEqual(take.frame_name(99999), 'Cloud_99999.vdb')

    def test_standalone_bounds_and_types(self):
        base = json.loads(self.manifest.read_bytes())
        del base['checksum']
        for field, value in [('start', 99999), ('start', 0), ('start', True), ('loop', 1),
                             ('count', 3.0), ('dims', [48, 32]), ('dims', [0, 1, 2]),
                             ('key', 'bad'), ('mode', 'unknown'), ('format', 3), ('bytes', 1)]:
            meta = dict(base, **{field: value})
            meta['checksum'] = take._stamp(meta)
            self.manifest.write_text(json.dumps(meta), encoding='utf8')
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                take.inspect_manifest(self.folder)

    def test_reject_other_take(self):
        for field, value in dict(start=1, count=4, key='0'*20, loop=False, dims=[1, 2, 3], mode='DEFORM').items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                take.read_manifest(self.folder, dict(self.spec, **{field: value}))

    def test_reject_damaged_records(self):
        data = self.manifest.read_bytes()
        for field, value in [('key', 'x'*20), ('size', 0), ('blake2b', 'a'*63)]:
            meta = json.loads(data)
            del meta['checksum']
            meta['frames'][0][field] = value
            meta['checksum'] = take._stamp(meta)  # Isolate field validation from checksum validation.
            self.manifest.write_text(json.dumps(meta), encoding='utf8')
            with self.subTest(field=field), self.assertRaises(ValueError):
                take.read_manifest(self.folder, self.spec)

    def test_reject_tampered_or_missing_manifest(self):
        meta = json.loads(self.manifest.read_bytes())
        meta['frames'].reverse()
        for data in (json.dumps(meta).encode(), b'{', b'[]', b'\xff'):
            self.manifest.write_bytes(data)
            with self.assertRaises(ValueError):
                take.read_manifest(self.folder, self.spec)
        self.manifest.unlink()
        with self.assertRaises(ValueError):
            take.read_manifest(self.folder, self.spec)

    def test_legacy_format_only_for_fixed_inputs(self):
        legacy = {k: self.spec[k] for k in ('key', 'count', 'start', 'dims', 'loop')}
        self.manifest.write_text(json.dumps(legacy), encoding='utf8')
        self.assertIsNone(take.read_manifest(self.folder, dict(self.spec, mode='FIXED')))
        with self.assertRaises(ValueError):
            take.read_manifest(self.folder, self.spec)

    def test_incomplete_files(self):
        frame = self.folder/take.frame_name(2)
        frame.write_bytes(b'short')
        with self.assertRaisesRegex(ValueError, 'Cloud_00002'):
            take.ensure_files(self.folder, self.records)
        frame.unlink()
        with self.assertRaisesRegex(ValueError, 'Cloud_00002'):
            take.ensure_files(self.folder, self.records)

    def test_failed_publication_keeps_previous_manifest(self):
        before = self.manifest.read_bytes()
        with self.assertRaises(ValueError):
            take.publish(self.folder, self.spec, self.records[:-1])
        with patch.object(take.os, 'replace', side_effect=OSError('simulated disk error')):
            with self.assertRaisesRegex(OSError, 'simulated disk error'):
                take.publish(self.folder, dict(self.spec, start=200), self.records)
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertFalse(list(self.folder.glob('*.tmp')))


if __name__ == '__main__':
    unittest.main()
