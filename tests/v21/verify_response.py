"""T29 response recycling. Use factory background Blender and a scripted worker.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v21/verify_response.py
Optionally append -- --report ABSOLUTE_NEW_FILE. The default is response.json beside this script.
"""
import argparse
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import bpy

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[1]))
import aurelia_clouds as addon

sc = bpy.context.scene
clock = SimpleNamespace(seconds=0., monotonic=lambda: clock.seconds)


def process(*args, **kwargs):
    child = SimpleNamespace(stdin=BytesIO(), code=None)
    child.poll = lambda: child.code
    child.wait = lambda timeout: 0
    return child


def publish(pv, result):
    # Match preview_worker.py. The same worker can only publish after dispatch.
    pending, done = pv.root/'pending', pv.root/'done.json'
    assert pv.job and pv.proc.stdin.getvalue().endswith(b'preview\n') and not done.exists()
    pending.write_text(json.dumps(result), encoding='utf8')
    pending.replace(done)
    assert not pending.exists() and json.loads(done.read_bytes()) == result


def submit(pv, token):
    assert pv.job is None
    pv.submit(token, dict(seed=13), [], 'fixture', SimpleNamespace(outline=None))
    assert pv.job['token'] == token and pv.receive() is None


def rejected(pv, message):
    try:
        pv.receive()
    except RuntimeError as exc:
        assert message in str(exc) and pv.job is None, exc
    else:
        raise AssertionError('Unexpectedly accepted response')
    assert pv.receive() is None


def cadence():
    seq = addon.sequence.Sequence()
    seq.active = True
    seq.indexing = False
    seq.spec = {}
    seq.worker.job = {'token': 1}
    seq.worker.last_used = 0.
    wm = SimpleNamespace(windows=[],is_interface_locked=False)
    host = SimpleNamespace(context=SimpleNamespace(window_manager=wm),
                           app=SimpleNamespace(is_job_running=lambda name: False))
    with patch.object(addon.sequence,'time',clock), patch.object(addon.sequence,'bpy',host), \
            patch.object(seq,'poll') as poll:
        for t, expected in [(0,.005),(.074,.005),(.075,.012),(.299,.012),(.30,.025)]:
            clock.seconds = t
            assert seq.tick()==expected and not seq.in_tick
        clock.seconds = 0.
        seq.spec = {'still':True}
        assert seq.tick()==.025
        seq.spec = {}
        for field in ('indexing','loading'):
            setattr(seq,field,True)
            assert seq.tick()==.012
            setattr(seq,field,False)
        seq.worker.job = None
        assert seq.tick()==.025
        before = poll.call_count
        wm.is_interface_locked=True
        assert seq.tick()==.25 and not seq.in_tick
        wm.is_interface_locked=False
        host.app.is_job_running=lambda name:name=='RENDER'
        assert seq.tick()==.25 and not seq.in_tick and poll.call_count==before
        host.app.is_job_running=lambda name:False
        seq.active=False
        assert seq.tick() is None


def sequence():
    seq = addon.sequence.Sequence()
    pv = seq.worker
    try:
        pv.start(sc)
        root, child = pv.root, pv.proc
        pending, done = root/'pending', root/'done.json'
        for n, msg in enumerate([dict(device_index=0, key='long-reply-'*64),
                                 dict(device_index=None, hit=True)]):
            seq.n = n
            seq.dispatch(dict(sequence=f'Cloud_{n+1:04d}.vdb'))
            assert pv.proc is child and child.stdin.getvalue()==b'preview\n'*(n+1)
            assert pv.receive() is None and pv.job['token']==n
            publish(pv, msg)
            raw = done.read_bytes()
            assert pv.receive()==(n,msg) and pv.job is None
            assert not done.exists() and pending.read_bytes()==raw and pv.receive() is None
        seq.n = 2
        seq.dispatch(dict(sequence='Cloud_0003.vdb'))
        publish(pv, dict(key='cancelled'))
        seq.stop()
        assert child.stdin.closed and not root.exists() and pv.receive() is None
    finally:
        seq.stop()


def late(pv):
    submit(pv,'old')
    addon.select(bpy.context,bpy.data.objects['Light'])
    pv.invalidate()
    assert pv.job['stale']
    publish(pv,dict(key='obsolete'))
    assert pv.receive() is None and pv.job is None and (pv.root/'pending').is_file()
    submit(pv,'current')
    msg = dict(device_index=0,key='latest')
    publish(pv,msg)
    assert pv.receive()==('current', msg)
    submit(pv,'switched')
    old = pv.root
    publish(pv,msg)
    sc.ac_device_index = 1
    sc.ac_device_index = 0
    pv.select_device(sc)
    assert not old.exists() and pv.receive() is None and pv.job is None
    submit(pv,'wrong-device')
    publish(pv,dict(device_index=1))
    rejected(pv,'设备不匹配')
    pv.stop()


def blocked(pv, method, error, timeout=False):
    submit(pv,'blocked')
    root, job = pv.root, pv.job
    msg = dict(key='held',device_index=0)
    publish(pv,msg)
    done = root/'done.json'
    original = getattr(Path,method)

    def fail(path,*args,**kwargs):
        if path == done:
            raise error('scripted Windows file race')
        return original(path,*args,**kwargs)

    with patch.object(Path,method,fail):
        assert pv.receive() is None and pv.job is job and done.exists()
        assert not (root/'pending').exists()
        if timeout:
            clock.seconds += pv.timeout+1
            rejected(pv,'占用')
            assert not root.exists() and pv.proc is None
            return
    assert pv.receive()==('blocked',msg) and pv.receive() is None
    assert not done.exists() and json.loads((root/'pending').read_bytes())==msg
    pv.stop()


def missing(pv):
    for reason in ('exit','timeout'):
        submit(pv,reason)
        root = pv.root
        if reason=='exit':
            pv.proc.code = 1
        else:
            clock.seconds += pv.timeout+1
        token, reply = pv.receive()
        assert token==reason and ('退出' if reason=='exit' else '超时') in reply['error']
        assert pv.proc is None and pv.job is None and not root.exists() and pv.receive() is None


def collision(pv):
    submit(pv,'collision')
    publish(pv,dict(key='do not overwrite pending'))
    pending = pv.root/'pending'
    pending.write_bytes(b'unpublished worker data')
    # Observe the pending bytes before teardown even if receive closes the child.
    temp, seen = pv.temp, []
    cleanup = temp.cleanup

    def inspect():
        seen.append(pending.read_bytes() if pending.exists() else None)
        cleanup()

    with patch.object(temp,'cleanup',inspect):
        rejected(pv,'冲突')
        pv.stop()
    assert seen==[b'unpublished worker data'] and not pending.parent.exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,default=here/'response.json')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    assert __debug__ and bpy.app.background and '--factory-startup' in sys.argv and not bpy.data.filepath
    assert Path(addon.__file__).resolve().parent == here.parents[1]/'aurelia_clouds'
    assert args.report.is_absolute() and not args.report.exists()
    addon.register()
    try:
        sc.ac_live = False
        sc.ac_device_index = 0
        child = SimpleNamespace(Popen=process, PIPE=-1, DEVNULL=-3)
        with patch.object(addon.live,'time',clock), patch.object(addon.live,'subprocess',child):
            pv = addon.live.Preview()
            try:
                cadence()
                sequence()
                late(pv)
                blocked(pv,'read_text',PermissionError)
                blocked(pv,'replace',PermissionError)
                blocked(pv,'replace',FileNotFoundError)
                blocked(pv,'replace',PermissionError,timeout=True)
                missing(pv)
                collision(pv)
            finally:
                pv.stop()
    finally:
        addon.unregister()
    report = dict(status='PASS',blender=bpy.app.version_string,version=addon.bl_info['version'],
                  worker='scripted',clock='controlled',checks=dict(cadence=True,recycled=True,no_replay=True,
                  next_write=True,cancel=True,late_reply=True,device_round_trip=True,wrong_device=True,
                  read_retry=True,replace_retry=True,missing_retry=True,locked_timeout=True,
                  worker_exit=True,missing_timeout=True,pending_preserved=True))
    with args.report.open('x',encoding='utf8') as stream:
        json.dump(report,stream,indent=2)
    print('RESPONSE PASS',report,flush=True)


if __name__=='__main__':
    main()
