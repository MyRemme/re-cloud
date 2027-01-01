"""Audit four locked studies rendered with --mode restore --also-fast in both engines."""
import argparse
import json
from pathlib import Path
import sys

from measure import difference, image, settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import package


def check(folder, target, study, engine):
    prefix = study + ('_EEVEE' if engine == 'BLENDER_EEVEE' else '')
    log = json.loads((folder / (prefix + '_restore.json')).read_bytes())
    assert log['scene'] == study and log['engine'] == log['shot']['engine'] == engine
    assert log['mode'] == 'restore' and log['status'] == 'PASS' and log['vdb_unchanged']
    assert log['archive_sha256'] == target.sha256
    package.require_version(log['addon_version'], prefix)
    assert len(log['vdb_sha256']) == log['volumes'] > 0
    if engine == 'BLENDER_EEVEE':
        assert 'volumetric_tile_size' in log['shot']
    rows = log['renders']
    assert [row['label'] for row in rows] == ['before','repeat','after','fast','restored']
    width, height = log['shot']['resolution']
    baseline = image(folder, rows[0])
    assert baseline.shape == (height, width, 3) and baseline.std() > 10
    changes = {}
    for row in rows:
        label = row['label']
        assert row['image'] == f'{prefix}_{label}.png'
        pixels = image(folder, row)
        assert pixels.shape == baseline.shape
        changes[label] = dict(image=row['image'], sha256=row['sha256'], **difference(baseline, pixels))
    # Keep the original 1.6.0 restoration thresholds and compare against the
    # repeated reference. A no-op preset must not be counted as a success.
    assert changes['restored']['max_8bit'] <= changes['repeat']['max_8bit'] + 1, prefix
    assert changes['restored']['mean_8bit'] < .01, prefix
    assert min(changes[key]['mean_8bit'] for key in ('after','fast')) > 1, prefix
    return log, dict(settings=settings(log), devices=log['devices'], images=changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    package.add_arguments(parser)
    args = parser.parse_args()
    target = package.candidate(args)
    result = dict(**target.report(), studies={})
    for name in ('Ember','Azure','Lilac','Jade'):
        logs = []
        outputs = {}
        for engine in ('CYCLES','BLENDER_EEVEE'):
            log, output = check(args.folder, target, name, engine)
            logs.append(log)
            outputs[engine] = output
        for key in ('vdb_sha256','blender','objects','materials','volumes'):
            assert logs[0][key] == logs[1][key], (name, key)
        for key in ('camera','lens','sun','energy','world','volumes','resolution','frame','look','transform','exposure'):
            assert logs[0]['shot'][key] == logs[1]['shot'][key], (name, key)
        result['studies'][name] = dict(blender=log['blender'], objects=log['objects'],
                                      vdb_sha256=log['vdb_sha256'], engines=outputs)
    result['status'] = 'PASS'
    path = args.folder / 'restore_report.json'
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print('RESTORE PASS', target.sha256, path)


if __name__ == '__main__':
    main()
