"""Offline Chromium audit of the comparison page at desktop and phone widths."""
import json
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright

here=Path(__file__).resolve().parent
root=here.parents[1]
docs=root/'docs'/'v16'
shots=here/'renders'/'browser'
shots.mkdir(parents=True,exist_ok=True)
metrics=json.loads((here/'measurements.json').read_bytes())
counts={name:(data['objects'],data['volumes']) for name,data in metrics['studies'].items()}
exe=Path(sys.argv[1]) if len(sys.argv)>1 else Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=exe,headless=True,args=['--disable-gpu'])
    try:
        for width,height in [(1366,900),(390,844),(320,720)]:
            page=browser.new_page(viewport={'width':width,'height':height},offline=True)
            errors=[]
            page.on('pageerror',lambda err:errors.append(str(err)))
            page.on('requestfailed',lambda req:errors.append(req.url))
            page.goto((docs/'index.html').as_uri())
            def loaded():
                page.evaluate('Promise.all([...document.images].map(i=>i.decode()))')
                assert page.evaluate('[...document.images].every(i=>i.naturalWidth===1920 && i.naturalHeight===1080)')
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            for name,(count,vols) in counts.items():
                page.locator('[data-study="'+name+'"]').click()
                loaded()
                facts=page.locator('#facts').inner_text()
                assert f'{count} 朵云 · {vols} 份 VDB' in facts,facts
                assert page.locator('#right').get_attribute('src').endswith(name+'_after.png')
                assert page.locator('#left').get_attribute('src').endswith(name+'_before.png')
                assert page.locator('#fast').is_visible()==(name=='Ember')
                if name=='Ember':
                    page.screenshot(path=str(shots/f'Compare_{width}.png'),full_page=True)
                    page.locator('#fast').click()
                    loaded()
                    assert page.locator('#right').get_attribute('src').endswith('_fast.png')
                    page.locator('#fast').click()
                for pos in (100,0,50):
                    page.locator(f'[data-position="{pos}"]').click()
                    assert int(page.locator('input').input_value())==pos
                    assert page.locator('#divider').is_visible()==(pos==50)
                page.locator('input').press('ArrowRight')
                assert int(page.locator('input').input_value())==51
                box=page.locator('figure').bounding_box()
                x,y=box['x'],box['y']+box['height']/2
                page.mouse.move(x+box['width']/2,y)
                page.mouse.down()
                page.mouse.move(x+box['width']*.26,y,steps=5)
                page.mouse.up()
                assert abs(int(page.locator('input').input_value())-26)<=1
            assert not errors,errors
            page.close()
            print('OFFLINE PASS',width,flush=True)
    finally:
        browser.close()
