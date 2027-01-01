"""Launch the real Blender UI test using isolated preferences and recovery paths."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

here=Path(__file__).resolve().parent
root=here.parents[1]
sys.path.insert(0,str(here.parent))
import package

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('blender',nargs='?',default=os.environ.get('BLENDER_EXE','blender'))
package.add_arguments(parser)
args=parser.parse_args()
target=package.candidate(args)
report=root/'releases'/'qa16'
report.mkdir(parents=True,exist_ok=True)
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
subprocess.run([args.blender,'--factory-startup','--disable-autoexec','--enable-event-simulate',
                '--window-geometry','0','20','1540','970',str(root/'Studio16/Ember.blend'),
                '--python-exit-code','1','--python',str(here/'gui.py'),'--',*target.args()],env=env,cwd=root,
               check=True,timeout=135,**options)
res=json.loads((test/'report.json').read_bytes())
assert target.report().items() <= res.items(), res
assert res['status']=='PASS' and res['panel']=='re-cloud' and res['icons']==42
assert res['draw_calls']>0 and res['real_layout']
assert res['cache_cancel_preserved'] and res['colored_fraction']>.25
assert res['screenshot_sha256']==hashlib.sha256((test/'screen.png').read_bytes()).hexdigest()
print('Review the viewport and panel in',test/'screen.png')
