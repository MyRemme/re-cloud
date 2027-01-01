"""Display-referred RGB8 diagnostics for the four locked T27 studies. No image writes."""
import hashlib
from pathlib import Path

import numpy as np
from PIL import Image


# Half-open (x0, y0, x1, y1) from the top-left of 1280 x 720. The first box
# matches the historical 1.6.3 high-frequency inspection area for each study.
BOXES = {
    'Ember': dict(grid=(520,375,720,520), rim=(805,97,1130,231), detail=(850,224,1060,384),
                  shadow=(918,489,1110,580), middle=(357,531,430,552), far=(305,459,382,483),
                  sky=(490,40,735,160)),
    'Azure': dict(grid=(20,480,220,660), rim=(200,78,521,201), detail=(212,237,405,437),
                  shadow=(36,526,145,606), middle=(1000,440,1180,516), far=(746,512,860,564),
                  sky=(625,40,868,190)),
    'Lilac': dict(grid=(640,550,880,650), rim=(633,520,912,660), detail=(357,256,491,377),
                  shadow=(157,489,375,612), middle=(662,368,762,414), far=(610,294,683,319),
                  sky=(342,30,575,131)),
    'Jade': dict(grid=(770,535,1010,675), rim=(807,64,1083,181), detail=(724,228,919,334),
                 shadow=(975,357,1195,447), middle=(421,466,570,510), far=(541,416,632,437),
                 sky=(345,55,566,166)),
}


def image(folder, item):
    assert Path(item['image']).name == item['image']
    path = folder/item['image']
    assert hashlib.sha256(path.read_bytes()).hexdigest() == item['sha256'], path
    with Image.open(path) as im:
        assert im.format == 'PNG' and im.mode == 'RGB' and im.size == (1280, 720), path
        pixels = np.asarray(im, dtype=np.int16)
    assert pixels.std() > 10, path
    return pixels


def diff(a, b):
    d = np.abs(a - b)
    return dict(pixels_changed=int(np.any(d, axis=2).sum()), max_8bit=int(d.max()),
                mean_8bit=round(float(d.mean()), 7))


def region(arr, box):
    x0, y0, x1, y1 = box
    return arr[y0:y1, x0:x1]


def mean_filter(y, width):
    pad = np.pad(y, width//2, mode='reflect')
    acc = np.pad(pad, ((1,0),(1,0))).cumsum(0).cumsum(1)
    return (acc[width:,width:] - acc[:-width,width:] - acc[width:,:-width] + acc[:-width,:-width])/width**2


def diagonal(y):
    # Same window and frequency band as 1.6.3. Both real curls and regular
    # crosshatching contribute. Repeated narrow peaks call for visual review.
    h, w = y.shape
    window = np.outer(np.hanning(h), np.hanning(w))
    fft = np.fft.fft2((y-y.mean())*window)/(h*w)
    fx, fy = np.meshgrid(np.fft.fftfreq(w), np.fft.fftfreq(h))
    mask = (np.abs(fx)>.06) & (np.abs(fy)>.06)
    mask &= (np.hypot(fx,fy)>.125) & (np.hypot(fx,fy)<.37)
    power = np.abs(fft[mask])**2
    return dict(diagonal_rms_8bit=round(float(np.sqrt(power.sum() / np.mean(window**2))), 5),
                peak_power_share=round(float(power.max()/max(power.sum(), 1e-12)), 6))


def stats(rgb):
    # Y' is a weighted sum of PNG channels. It is not radiance or optical transmission.
    y = rgb @ np.array([.2126, .7152, .0722])
    p = np.percentile(y, [1,5,50,95,99])
    smooth = mean_filter(y, 3)
    def rms(d):
        return round(float(np.mean(d*d)**.5), 5)
    return dict(pixels=int(y.size), mean_rgb=np.round(rgb.mean(axis=(0,1)),4).tolist(),
                mean_y=round(float(y.mean()),4), p01_p05_p50_p95_p99=np.round(p,4).tolist(),
                contrast_p95_p05=round(float(p[3]-p[1]),4),
                clipped_channels=(rgb==255).sum((0,1)).tolist(),
                all_white=int(np.all(rgb==255,axis=2).sum()), near_white=int((y>=250).sum()),
                all_black=int(np.all(rgb==0,axis=2).sum()), near_black=int((y<=8).sum()),
                detail_rms_3_15=rms(smooth-mean_filter(y, 15)), fine_rms_1_3=rms(y-smooth))


def metrics(pixels, boxes):
    result = {k:stats(region(pixels,b)) for k,b in boxes.items()}
    result['grid'].update(diagonal(region(pixels, boxes['grid']) @ np.array([.2126,.7152,.0722])))
    result['frame'] = stats(pixels)
    mid, far = result['middle'], result['far']
    result['middle_minus_far_y'] = round(mid['mean_y']-far['mean_y'], 4)
    result['middle_far_rgb_distance'] = round(float(np.linalg.norm(
        np.subtract(mid['mean_rgb'], far['mean_rgb']))), 4)
    return result


def compare(study, folder, rows, reference, old):
    """Technical parity is independent from the human appearance review."""
    boxes = BOXES[study]
    frames = {item['label']:image(folder, item) for item in rows}
    assert len(frames) == len(rows)
    historical = {r['label']:image(reference, r) for r in old['renders'] if r['label'] in ('before','after')}
    comparisons = {a+'_vs_'+b:diff(frames[a], frames[b]) for a,b in (
        ('default','baseline'), ('restored','default'), ('off','original'), ('native','enhanced'),
        ('enhanced','default'))}
    if 'legacy' in frames:
        comparisons['legacy_vs_baseline'] = diff(frames['legacy'], frames['baseline'])
    comparisons['original_vs_163'] = diff(frames['original'], historical['before'])
    comparisons['baseline_vs_163'] = diff(frames['baseline'], historical['after'])
    comparisons['sky_enhanced_vs_default'] = diff(*(region(frames[k], boxes['sky']) for k in ('enhanced','default')))
    failures = [k for k,d in comparisons.items() if k != 'enhanced_vs_default'
                and not k.endswith('_vs_163') and d['pixels_changed']]
    if comparisons['enhanced_vs_default']['pixels_changed'] == 0:
        failures.append('enhancement_has_no_effect')
    data = {k:metrics(frames[k], boxes) for k in ('default','enhanced')}
    a,b = data['default'],data['enhanced']
    deltas = {k:{metric:round(b[k][metric]-a[k][metric], 5)
                 for metric in ('mean_y','contrast_p95_p05','detail_rms_3_15','fine_rms_1_3',
                                'near_white','near_black')}
              for k in [*boxes, 'frame']}
    # Evaluate the same lit pixels in both renders instead of selecting a
    # brighter mask in the enhanced version. Exclude the very brightest tail.
    rim_a,rim_b = (region(frames[k],boxes['rim']) @ np.array([.2126,.7152,.0722])
                   for k in ('default','enhanced'))
    lo,hi = np.percentile(rim_a, [60,90])
    mask = (rim_a>=lo) & (rim_a<=hi)
    deltas['rim']['lit_shoulder_y'] = round(float((rim_b-rim_a)[mask].mean()), 4)
    deltas['grid']['diagonal_rms_8bit'] = round(b['grid']['diagonal_rms_8bit']-a['grid']['diagonal_rms_8bit'], 5)
    deltas['middle_far_rgb_distance'] = round(b['middle_far_rgb_distance']-a['middle_far_rgb_distance'],4)
    return dict(technical_status='FAIL' if failures else 'PASS', failures=failures, visual_review='REQUIRED',
                rgb_sha256={k:hashlib.sha256(v.astype('uint8').tobytes()).hexdigest() for k,v in frames.items()},
                comparisons=comparisons, boxes_xyxy={k:list(v) for k,v in boxes.items()},
                stats=data, enhanced_minus_default=deltas)
