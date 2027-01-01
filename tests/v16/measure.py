"""Read-only audit of plain Blender PNGs, scene locks, VDB hashes and paired timings."""
from pathlib import Path
import hashlib
import json
import statistics

import numpy as np
from PIL import Image

here = Path(__file__).resolve().parent
root = here.parents[1]
renders = here/'renders'
docs = root/'docs'/'v16'
archive = root/'re-cloud-1.6.0.zip'


def historical_sha():
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def load(folder,name):
    data = json.loads((renders/folder/(name+'.json')).read_bytes())
    assert data['status']=='PASS' and data['vdb_unchanged']
    if data.get('mode')!='native':
        assert data['archive_sha256']==historical_sha()
    return data


def image(where,entry):
    file = where/entry['image']
    assert hashlib.sha256(file.read_bytes()).hexdigest()==entry['sha256']
    with Image.open(file) as im:
        assert im.format=='PNG' and im.mode=='RGB'
        return np.asarray(im,dtype=np.int16)


def difference(a,b):
    diff = np.abs(a-b)
    return dict(pixels_changed=int(np.count_nonzero(diff.max(axis=2))),
                max_8bit=int(diff.max()),mean_8bit=round(float(diff.mean()),7))


def settings(data):
    shot = data['shot']
    keys = ('engine','resolution','samples','transform','look','exposure','lens')
    if shot['engine'] == 'BLENDER_EEVEE':
        # Archived 1.6.0 measurements predate recording this setting.
        return {k:shot[k] for k in (*keys,'volumetric_tile_size') if k in shot}
    return {k:shot[k] for k in (*keys,'seed','step')}


def summary():
    sha = historical_sha()
    report = {'archive':archive.name,'sha256':sha,'studies':{}}
    for key in ['Ember','Azure','Lilac','Jade']:
        shot = load('final',key+'_pair')
        assert shot['scene']==key
        fields = {k:shot[k] for k in ('objects','volumes','total_bytes','materials','vdb_unchanged')}
        fields['vdb_set_sha256'] = hashlib.sha256(''.join(sorted(shot['vdb_sha256'].values())).encode()).hexdigest()
        assert len(shot['vdb_sha256'])==fields['volumes']
        report['studies'][key] = fields
        if key=='Ember':
            report.update(settings=settings(shot),blender=shot['blender'],devices=shot['devices'])
        assert settings(shot)==report['settings']
        assert shot['shot']['resolution']==[1920,1080]
        assert shot['shot']['samples']==24
        assert shot['shot']['engine']=='CYCLES'
        fields['images'] = {}
        ref = image(docs,shot['renders'][0])
        assert ref.shape==(1080,1920,3)
        for entry in shot['renders']:
            pixels = image(docs,entry)
            stats = difference(ref,pixels)
            if entry['label']!='before':
                assert stats['pixels_changed']>ref.shape[0]*ref.shape[1]*.1
            white = float((pixels==255).all(axis=2).mean())
            assert white<.05
            fields['images'][entry['label']] = dict(image=entry['image'],sha256=entry['sha256'],
                seconds=round(entry['seconds'],4),white_percent=round(white*100,4),**stats)
        native = load('native',key+'_native')
        assert native['vdb_sha256']==shot['vdb_sha256']
        assert native['shot']['camera']==shot['shot']['camera']
        assert native['shot']['world']==shot['shot']['world']
        proof = image(renders/'native',native['renders'][0])
        assert proof.std()>10
        fields['native_reopen'] = True
    for name,key in [('Ember','benchmark'),('Jade','benchmark_jade')]:
        bench = load('bench',name+'_benchmark')
        base = load('final',name+'_pair')
        assert bench['vdb_sha256']==base['vdb_sha256']
        assert bench['shot']['camera']==base['shot']['camera']
        assert bench['shot']['world']==base['shot']['world']
        assert all(len(v)>=6 for v in bench['durations_s'].values())
        report[key] = dict(settings=settings(bench),labels=bench['labels'],
            durations_s={k:[round(t,5) for t in v] for k,v in bench['durations_s'].items()},
            medians_s={k:round(t,5) for k,t in bench['medians_s'].items()},
            change_percent={k:round(t,3) for k,t in bench['change_percent'].items()},
            median_operator_ms=round(statistics.median(bench['changes_ms']),3),
            ranges_s={k:[round(min(v),4),round(max(v),4)] for k,v in bench['durations_s'].items()})
    baseline = load('final','Jade_pair')
    repeat = load('jade1080','Jade_pair')
    assert repeat['shot']==baseline['shot'] and repeat['vdb_sha256']==baseline['vdb_sha256']
    assert repeat['scene']==baseline['scene']=='Jade'
    assert repeat['blender']==baseline['blender'] and repeat['devices']==baseline['devices']
    originals = {r['label']:r for r in baseline['renders']}
    assert {'before','after'} <= originals.keys()
    assert {r['label'] for r in repeat['renders']}=={'before','after','fast'}
    comparisons = {}
    for entry in repeat['renders']:
        label = entry['label']
        pixels = image(renders/'jade1080',entry)
        assert pixels.shape==(1080,1920,3)
        stats = dict(image=entry['image'],sha256=entry['sha256'],seconds=round(entry['seconds'],4))
        if label in originals:
            stats['delta_from_delivery'] = difference(image(docs,originals[label]),pixels)
        comparisons[label] = stats
    report['jade_1080_repeat'] = dict(settings=settings(repeat),images=comparisons)
    report['restore'] = {}
    for scene in ('Ember','Ember_EEVEE'):
        data = load('checks',scene+'_restore')
        images = {r['label']:image(renders/'checks',r) for r in data['renders']}
        diffs = {k:difference(images['before'],v) for k,v in images.items() if k!='before'}
        assert diffs['restored']['max_8bit']<=max(1,diffs['repeat']['max_8bit']+1)
        assert diffs['restored']['mean_8bit']<.01
        assert diffs['after']['mean_8bit']>1
        report['restore'][data['engine']] = dict(settings=settings(data),**diffs)
    (here/'measurements.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8',newline='\n')
    print('IMAGE AUDIT PASS',sha)


if __name__=='__main__':
    summary()
