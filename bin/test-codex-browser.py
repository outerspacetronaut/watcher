#!/usr/bin/env python3
"""Offline transport, fixed authority and false-green regressions; no model/browser."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from codex_browser_pipe import (BrowserParent,BrowserPipeError,BrowserDeferred,validate_request,strict,MAX_REQUESTS,request)
from codex_browser_image import dimensions
from codex_browser_evidence import verify
from codex_browser_parent import Renderer,oracle_text
from codex_browser_worker import sandbox_command,host_main,descendant_rss
import codex_browser_client as client

HERE=Path(__file__).resolve().parent
HAS_CHILDREN=sys.platform.startswith('linux') and Path('/proc/self/task',str(os.getpid()),'children').exists()

def png(w=390,h=844):
    def chunk(k,v):return struct.pack('!I',len(v))+k+v+struct.pack('!I',zlib.crc32(k+v)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',w,h,8,2,0,0,0))+chunk(b'IDAT',zlib.compress((b'\0'+b'\xff\xff\xff'*w)*h))+chunk(b'IEND',b'')


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.channel=self.root/'channel';self.channel.mkdir(mode=0o700)
        self.events=[];self.calls=[];self.parent=None;self.children=[]
    def tearDown(self):
        for p in self.children:
            if p.poll() is None:p.kill()
            p.communicate(timeout=3)
        if self.parent:self.parent.close()
        self.temp.cleanup()
    def start_parent(self,code=0):
        def render(value,deadline,cancel):
            self.calls.append(value);cancel()
            return dict(exit_code=code,rendered=code!=75,stdout='real page',stderr='',receipt={'viewport':[1280,900]})
        self.parent=BrowserParent(self.channel,time.monotonic()+3,render,self.events.append,lambda:None)
        return self.parent
    def child(self):
        env=dict(os.environ,**self.parent.environment(),PYTHONPATH=str(HERE))
        p=subprocess.Popen([sys.executable,'-c',"import json;from codex_browser_pipe import request;print(json.dumps(request('check',1280,900,0)))"],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.children.append(p);return p
    def service(self,p):
        until=time.monotonic()+4
        while p.poll() is None and time.monotonic()<until:
            self.parent.service();time.sleep(.005)
        out,err=p.communicate(timeout=1)
        self.assertEqual(p.returncode,0,err.decode());return json.loads(out)
    def test_real_fifo_handshake_and_readonly_lock_open(self):
        self.start_parent();result=self.service(self.child())
        self.assertEqual(result['stdout'],'real page');self.assertEqual(len(self.calls),1)
        self.assertEqual(self.events[0]['request_id'],self.calls[0]['request_id'])
        self.assertEqual((self.channel/'access.lock').stat().st_size,0)
    def test_invalid_arguments_do_not_reserve_or_poison_the_next_request(self):
        self.start_parent()
        # Native failure: --width390 with the default height900 reserved first,
        # then rejected locally and abandoned that identity. No reservation may
        # be taken for arguments which are already known to be invalid.
        with patch.dict(os.environ,self.parent.environment()):
            for args in [('render',390,900,0),('eval',390,844,0),
                         ('check',True,844,0),('text',390,844,float('nan')),
                         ('text',390,844,6)]:
                with self.subTest(args=args),patch('codex_browser_pipe.directory',side_effect=AssertionError('channel touched')):
                    with self.assertRaises(BrowserPipeError):request(*args)
        self.assertIsNone(self.parent.pending)
        self.assertEqual(self.parent.count,0)
        result=self.service(self.child())
        self.assertEqual(result['exit_code'],0)
        self.assertEqual(self.parent.count,1)
        self.assertEqual(len(self.calls),1)
    def test_concurrent_callers_serialize_without_stealing_responses(self):
        self.start_parent();a=self.child();b=self.child()
        ra=self.service(a);rb=self.service(b)
        self.assertNotEqual(ra['request_id'],rb['request_id']);self.assertEqual(len(self.calls),2)
    def test_deferral_is_75_and_parent_stops_the_session(self):
        self.start_parent(75);p=self.child()
        with self.assertRaises(BrowserDeferred):self.service(p)
        out,err=p.communicate(timeout=2);self.assertEqual(json.loads(out)['exit_code'],75)
    def test_abandoned_large_reply_cannot_hold_session_or_review_deadline(self):
        self.start_parent()
        self.parent.renderer=lambda value,deadline,cancel:dict(exit_code=0,rendered=True,stdout='x'*1000000,stderr='',receipt={})
        self.parent.pending='b'*32;self.parent.pending_deadline=time.monotonic()+2
        value=dict(version=1,run_id=self.parent.run_id,type='execute',request_id='b'*32,operation='text',width=1280,height=900,settle=0)
        wire=json.dumps(value).encode();os.write(self.parent.incoming,struct.pack('!I',len(wire))+wire)
        start=time.monotonic()
        with self.assertRaisesRegex(BrowserPipeError,'deadline'):
            self.parent.service(active_deadline=start+.15)
        self.assertLess(time.monotonic()-start,.6)
        self.assertTrue((self.channel/'access.lock').exists())

    def test_abandoned_reservation_expires_operation_without_reassigning_owner(self):
        self.start_parent();self.parent.pending='b'*32
        self.parent.pending_deadline=time.monotonic()-.01
        with self.assertRaisesRegex(BrowserPipeError,'deadline'):self.parent.service()
        self.assertEqual(self.parent.pending,'b'*32)
        self.assertTrue((self.channel/'access.lock').exists())

    def test_retiring_thread_telemetry_yields_before_fresh_snapshot(self):
        # A real browser check hit ENOENT repeatedly while a child thread exited.
        # Immediate retries observe the same retiring task; only a fresh scheduled
        # snapshot may succeed. No missing telemetry is counted as zero RSS.
        retired=[False]
        def read(path, *args, **kwargs):
            if path.name=='statm':return '100 2'
            if not retired[0]:raise FileNotFoundError('retiring task/children')
            return ''
        def yield_to_exit(seconds):retired[0]=True
        with patch('codex_browser_worker.Path.read_text',read), \
             patch('codex_browser_worker.os.scandir') as scan, \
             patch('codex_browser_worker.time.sleep',side_effect=yield_to_exit) as nap:
            scan.return_value.__enter__.side_effect=lambda:iter([SimpleNamespace(path='/proc/123/task/123')])
            self.assertEqual(descendant_rss(123),2*os.sysconf('SC_PAGE_SIZE'))
            nap.assert_called_once_with(.01)
            self.assertEqual(scan.call_count,2)

    def test_persistent_missing_thread_telemetry_still_fails_closed(self):
        def read(path,*args,**kwargs):
            if path.name=='statm':return '100 2'
            raise FileNotFoundError('persistent missing task/children')
        with patch('codex_browser_worker.Path.read_text',read), \
             patch('codex_browser_worker.os.scandir') as scan, \
             patch('codex_browser_worker.time.sleep') as nap:
            scan.return_value.__enter__.side_effect=lambda:iter([SimpleNamespace(path='/proc/123/task/123')])
            with self.assertRaises(FileNotFoundError):descendant_rss(123)
            self.assertEqual(scan.call_count,3)
            self.assertEqual(nap.call_count,2)
            self.assertTrue(all(c.args==(.01,) for c in nap.call_args_list))

    def test_unreadable_memory_telemetry_is_not_retried_or_ignored(self):
        with patch('codex_browser_worker.Path.read_text',side_effect=PermissionError('denied')), \
             patch('codex_browser_worker.time.sleep') as nap:
            with self.assertRaises(PermissionError):descendant_rss(123)
            nap.assert_not_called()

    @unittest.skipUnless(HAS_CHILDREN,'Linux per-thread child telemetry required; native/CI qualification runs this')
    def test_memory_observation_includes_children_forked_by_nonleader_thread(self):
        ready=self.root/'child.pid';finish=self.root/'finish'
        script="""import threading,subprocess,sys,time,pathlib,os
ready=pathlib.Path(sys.argv[1]);finish=pathlib.Path(sys.argv[2])
def work():
 p=subprocess.Popen([sys.executable,'-c','import time;memory=bytearray(32*1024*1024);time.sleep(20)'])
 ready.write_text(str(p.pid))
 try:
  while not finish.exists():time.sleep(.01)
 finally:p.terminate();p.wait()
t=threading.Thread(target=work);t.start();t.join()
"""
        proc=subprocess.Popen([sys.executable,'-c',script,str(ready),str(finish)],start_new_session=True)
        try:
            until=time.monotonic()+3
            while not ready.exists() and time.monotonic()<until:time.sleep(.01)
            self.assertTrue(ready.exists());pid=int(ready.read_text());page=os.sysconf('SC_PAGE_SIZE')
            until=time.monotonic()+2
            while int(Path('/proc',str(pid),'statm').read_text().split()[1])*page<24*1024*1024 and time.monotonic()<until:time.sleep(.01)
            root_rss=int(Path('/proc',str(proc.pid),'statm').read_text().split()[1])*page
            self.assertGreater(descendant_rss(proc.pid),root_rss+24*1024*1024)
        finally:
            finish.touch();proc.wait(timeout=3)

    def test_pending_reservation_cannot_be_expired_or_replaced(self):
        self.start_parent();self.parent.pending='b'*32
        with self.assertRaises(BrowserPipeError):validate_request(dict(version=1,run_id=self.parent.run_id,type='reserve'),self.parent.run_id,self.parent.pending)
    def test_schema_rejects_paths_js_bad_types_and_viewports(self):
        value=dict(version=1,run_id='a'*32,type='execute',request_id='b'*32,operation='render',width=390,height=844,settle=0)
        self.assertEqual(validate_request(value,'a'*32,'b'*32),'execute')
        for changes in [dict(url='file:///etc/passwd'),dict(operation='eval'),dict(width=True),dict(settle=float('nan')),dict(version=True),dict(width=400),dict(request_id='c'*32)]:
            with self.subTest(changes=changes),self.assertRaises(BrowserPipeError):validate_request(dict(value,**changes),'a'*32,'b'*32)
        with self.assertRaises(BrowserPipeError):strict(b'{"type":1,"type":2}')
    def test_request_budget_and_frame_bound(self):
        self.start_parent();self.parent.count=MAX_REQUESTS
        os.write(self.parent.incoming,struct.pack('!I',5000))
        with self.assertRaises(BrowserPipeError):self.parent.service()
    def test_deadline_cancellation_preserves_channel_evidence(self):
        self.start_parent();self.parent.deadline=time.monotonic()-1
        with self.assertRaises(BrowserPipeError):self.parent.service()
        self.parent.close();self.assertTrue((self.channel/'access.lock').exists())
    def test_decodes_pixels_and_rejects_crc_truncation_geometry(self):
        image=png();self.assertEqual(dimensions(image),(390,844))
        for bad in (image[:-1],image[:-12],image[:45]+b'x'+image[46:],image+b'junk'):
            with self.assertRaises(ValueError):dimensions(bad)
    def test_zero_png_stuck_false_green_is_rejected(self):
        (self.root/'log.txt').write_text('browser started\nbrowser started\n')
        with self.assertRaisesRegex(ValueError,'missing decoded'):verify(self.root)
        (self.root/'phone.png').write_bytes(png());(self.root/'desktop.png').write_bytes(png(1280,900))
        self.assertTrue(verify(self.root))
    def test_codex_requires_matching_actual_image_source_receipts(self):
        pictures=[(390,844),(1280,900)];events=[]
        for w,h in pictures:
            image=png(w,h);(self.root/f'{w}.png').write_bytes(image)
            events.append(dict(type='watcher_browser_completed',receipt=dict(exit_code=0,rendered=True,operation='render',viewport=[w,h],dimensions=[w,h],image_sha256=hashlib.sha256(image).hexdigest(),source_sha256='a'*64)))
        with self.assertRaisesRegex(ValueError,'receipt'):verify(self.root,'codex')
        logs=self.root/'claude-config';logs.mkdir();(logs/'session.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events))
        self.assertTrue(verify(self.root,'codex','a'*64))
        with self.assertRaisesRegex(ValueError,'receipt'):verify(self.root,'codex','b'*64)
        with self.assertRaisesRegex(ValueError,'usability'):verify(self.root,'codex',require_usability=True)
        review=dict(type='watcher_review_completed',role='usability',commit='a'*40,session_id='genuine-review',codex_thread_id='separate-thread',transcript_path='retained-review',source_sha256='a'*64,image_sha256=[e['receipt']['image_sha256'] for e in events],image_roles=['after','after'])
        with (logs/'session.jsonl').open('a') as stream:stream.write(json.dumps(review)+'\n')
        self.assertTrue(verify(self.root,'codex','a'*64,require_usability=True))
        review['image_roles']=['before','before']
        (logs/'session.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events+[review]))
        with self.assertRaisesRegex(ValueError,'usability'):verify(self.root,'codex',require_usability=True)
        review['image_roles']=['after','after']
        (logs/'session.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events+[review]))
        with self.assertRaisesRegex(ValueError,'receipt|usability'):verify(self.root,'codex','b'*64,require_usability=True)
        review['image_sha256']=review['image_sha256'][:1]
        (logs/'session.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events+[review]))
        with self.assertRaisesRegex(ValueError,'usability'):verify(self.root,'codex',require_usability=True)
    @unittest.skipUnless(sys.platform.startswith('linux'),'Linux foreground browser supervision')
    def test_signal_at_launch_keeps_controller_until_owned_child_joined(self):
        import contextlib,io,signal
        command=[sys.executable,'-c','import time;time.sleep(30)'];children=[]
        popen=subprocess.Popen
        def launch(*args,**kwargs):
            child=popen(*args,**kwargs);children.append(child)
            os.kill(os.getpid(),signal.SIGTERM)
            return child
        output=io.StringIO()
        with patch('codex_browser_worker.sandbox_command',return_value=command),patch('codex_browser_worker.subprocess.Popen',side_effect=launch),contextlib.redirect_stdout(output):
            self.assertEqual(host_main('/qualified/browser',self.root,self.root,'check',390,844,0),0)
        self.assertEqual(json.loads(output.getvalue())['exit_code'],2)
        self.assertIsNotNone(children[0].returncode)
        with self.assertRaises(ProcessLookupError):os.kill(children[0].pid,0)

    @unittest.skipUnless(HAS_CHILDREN,'Linux private browser telemetry required; native/CI qualification runs this')
    def test_memory_pressure_stops_only_owned_unreaped_worker(self):
        import contextlib,io
        pidfile=self.root/'worker.pid'
        command=[sys.executable,'-c',"import os,time,pathlib;pathlib.Path("+repr(str(pidfile))+").write_text(str(os.getpid()));memory=bytearray(128*1024*1024);time.sleep(30)"]
        output=io.StringIO();start=time.monotonic()
        with patch('codex_browser_worker.sandbox_command',return_value=command),contextlib.redirect_stdout(output):
            rc=host_main('/qualified/browser',self.root,self.root,'check',390,844,0,max_rss=64*1024*1024)
        self.assertEqual(rc,0);self.assertLess(time.monotonic()-start,3)
        result=json.loads(output.getvalue());self.assertEqual(result['exit_code'],2)
        self.assertIn('RSS',result['stderr'])
        pid=int(pidfile.read_text())
        with self.assertRaises(ProcessLookupError):os.kill(pid,0)

    def test_sandbox_does_not_mount_home_checkout_or_network_socket(self):
        command=sandbox_command(Path('/qualified/chrome'),Path('/private/snapshot'),Path('/private/out'),'check',390,844,0)
        self.assertIn('--unshare-all',command);self.assertIn('--clearenv',command)
        mounts=[tuple(command[i+1:i+3]) for i,x in enumerate(command) if x in ('--bind','--ro-bind')]
        self.assertFalse(any(target=='/home' or target.startswith('/home/') for source,target in mounts))
        self.assertNotIn(('/','/'),mounts);self.assertNotIn('--share-net',command)
        # Exact trusted release files may originate under the user's home;
        # their individual /opt/watcher mounts do not expose that directory.
        allowed={str(HERE/name) for name in ('browse.py','codex_browser_worker.py','codex_browser_image.py')}
        self.assertTrue(all(source in allowed for source,target in mounts if source.startswith('/home/')))
        self.assertNotIn('--new-session',command)
    def test_client_rejects_parent_authority_and_keeps_check_error(self):
        from argparse import Namespace
        args=Namespace(url='file:///tmp/fixed/site/index.html',command='check',width=390,height=844,settle=0,wait=None,out=None)
        with patch.dict(os.environ,{'WATCHER_BROWSER_CHECKOUT':'/tmp/fixed'},clear=True):
            for url in ('http://127.0.0.1/','file:///etc/passwd','file:///tmp/fixed/site/index.html?q=1'):
                args.url=url
                with self.assertRaises(BrowserPipeError):client.run(args)
            args.url='file:///tmp/fixed/site/index.html'
            with patch.object(client,'request',return_value=dict(exit_code=1,rendered=True,stdout='',stderr='real JS failure')):
                self.assertEqual(client.run(args),1)
    def test_harness_oracle_has_fixed_source_and_same_heavy_admission(self):
        binary=self.root/'chrome';binary.write_bytes(b'fixed fake browser');binary.chmod(0o700)
        guard=self.root/'guard';guard.write_text('trusted controlled guard')
        (self.root/'main-index.html').write_text('<p>actual main snapshot</p>')
        env=dict(PATH='/usr/bin:/bin',WATCHER_BROWSER_BINARY=str(binary),WATCHER_BROWSER_SHA256=hashlib.sha256(binary.read_bytes()).hexdigest(),WATCHER_BROWSER_GUARD=str(guard))
        def capture(command,cwd,env,deadline,**kwargs):
            self.assertIn('--heavy',command);self.assertIn('watcher-browser',command)
            self.assertEqual((Path(cwd)/'index.html').read_text(),'<p>actual main snapshot</p>')
            self.assertIn('text',command);self.assertNotIn('BROWSE_BROWSER',env)
            return json.dumps(dict(exit_code=0,rendered=True,stdout='3 jobs waiting',stderr='')).encode(),0
        with patch('codex_browser_parent._capture',capture):
            self.assertEqual(oracle_text(self.root,env)['stdout'],'3 jobs waiting')
        with patch('codex_browser_parent._capture',return_value=(b'',75)):
            self.assertEqual(oracle_text(self.root,env)['exit_code'],75)
        (self.root/'main-index.html').unlink();(self.root/'main-index.html').symlink_to(binary)
        with self.assertRaises(OSError):oracle_text(self.root,env)
        with self.assertRaises(ValueError):oracle_text(Path('/'),env)

    def test_renderer_uses_shared_heavy_gate_and_immutable_source(self):
        binary=self.root/'chrome';binary.write_bytes(b'not executed');binary.chmod(0o700)
        guard=self.root/'guard';guard.write_text('not executed')
        checkout=self.root/'checkout';(checkout/'site').mkdir(parents=True);(checkout/'site/index.html').write_text('<p>snapshot</p>')
        env=dict(PATH='/usr/bin:/bin',WATCHER_BROWSER_BINARY=str(binary),WATCHER_BROWSER_SHA256=hashlib.sha256(binary.read_bytes()).hexdigest(),WATCHER_BROWSER_GUARD=str(guard))
        renderer=Renderer(checkout,env);value=dict(request_id='b'*32,operation='check',width=390,height=844,settle=0)
        def capture(command,cwd,env,deadline,**kw):
            self.assertIn('--heavy',command);self.assertIn('watcher-browser',command)
            self.assertEqual((Path(cwd)/'index.html').read_text(),'<p>snapshot</p>')
            self.assertNotIn('BROWSE_BROWSER',env)
            return b'',75
        with patch('codex_browser_parent._capture',capture):
            self.assertEqual(renderer(value,time.monotonic()+2,lambda:None)['exit_code'],75)
        (checkout/'site/index.html').unlink();(checkout/'site/index.html').symlink_to(binary)
        with self.assertRaises(OSError):renderer(value,time.monotonic()+2,lambda:None)

if __name__=='__main__':unittest.main()

