"""Launch the real Blender UI test using isolated preferences and recovery paths."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

here=Path(__file__).resolve().parent
root=here.parents[1]
report=root/'releases'/'qa16'
report.mkdir(parents=True,exist_ok=True)
blender=sys.argv[1] if len(sys.argv)>1 else os.environ['BLENDER_EXE']
test=Path(tempfile.mkdtemp(prefix='ui-',dir=report))
env=dict(os.environ,RE_CLOUD_GUI_ROOT=str(test),PYTHONUTF8='1')
for key,name in [('RESOURCES','.'),('SCRIPTS','scripts'),('CONFIG','config'),
                 ('EXTENSIONS','extensions'),('DATAFILES','datafiles')]:
    path=test/name
    path.mkdir(exist_ok=True)
    env['BLENDER_USER_'+key]=str(path)
(test/'temp').mkdir()
env['TMP']=env['TEMP']=str(test/'temp')
options={}
if os.name=='nt':
    startup=subprocess.STARTUPINFO()
    startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow=subprocess.SW_HIDE
    options['startupinfo']=startup
subprocess.run([blender,'--factory-startup','--disable-autoexec','--enable-event-simulate',
                '--window-geometry','0','20','1540','970',str(root/'Studio16/Ember.blend'),
                '--python-exit-code','1','--python',str(here/'gui.py')],env=env,cwd=root,
               check=True,timeout=100,**options)
res=json.loads((test/'report.json').read_bytes())
assert res['status']=='PASS' and res['panel']=='re-cloud' and res['icons']==42
assert res['draw_calls']>0 and res['real_layout']
print('Review the viewport and panel in',test/'screen.png')
