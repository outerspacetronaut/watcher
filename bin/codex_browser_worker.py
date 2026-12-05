"""Fixed static-fixture render in a minimal, network-isolated bwrap namespace.

The guard execs host_main, which retains inherited lock descriptors while bwrap
closes descriptors in its child. No builder command, environment, URL or JS is
executed by this controller. Only trusted parent arguments reach it.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import time

from codex_browser_image import dimensions, MAX_IMAGE


def sandbox_command(binary, source, output, operation, width, height, settle):
    here=Path(__file__).resolve().parent
    command=['/usr/bin/bwrap','--die-with-parent','--unshare-all',
             '--clearenv','--setenv','PATH','/usr/bin:/bin','--setenv','LANG','C.UTF-8',
             '--setenv','TMPDIR','/tmp','--ro-bind','/usr','/usr']
    for name in ('bin','lib','lib64','sbin'):
        path=Path('/')/name
        if path.is_symlink():command+=['--symlink',os.readlink(path),'/'+name]
        elif path.exists():command+=['--ro-bind',str(path),'/'+name]
    command+=['--dir','/etc']
    for name in ('fonts','ld.so.cache','localtime'):
        path=Path('/etc')/name
        if path.exists():command+=['--ro-bind',str(path),'/etc/'+name]
    command+=['--proc','/proc','--dev','/dev','--size','67108864','--tmpfs','/dev/shm',
              '--size','268435456','--tmpfs','/tmp','--dir','/opt',
              '--ro-bind',str(binary.parent),'/opt/browser','--dir','/opt/watcher']
    for name in ('browse.py','codex_browser_worker.py','codex_browser_image.py'):
        command+=['--ro-bind',str(here/name),'/opt/watcher/'+name]
    command+=['--dir','/input','--ro-bind',str(source),'/input/index.html',
              '--bind',str(output),'/output','--chdir','/input',
              '/usr/bin/python3','/opt/watcher/codex_browser_worker.py','--sandbox-child',
              '/opt/browser/'+binary.name,operation,str(width),str(height),str(settle)]
    return command


def child_main(binary, operation, width, height, settle):
    from browse import Browser, BrowseError
    # Bound diagnostics/temp output and CDP allocations even for hostile fixture JS.
    resource.setrlimit(resource.RLIMIT_FSIZE,(64*1024*1024,64*1024*1024))
    resource.setrlimit(resource.RLIMIT_CPU,(35,35))
    class BoundedBrowser(Browser):
        def _send(self,*args,**kwargs):
            try:return super()._send(*args,**kwargs)
            except BrowseError as exc:raise self._startup_error(str(exc)) from exc
        def _read_message(self, deadline):
            # A protocol chunk is <=64 KiB; check on every read, before accumulation.
            import select,time
            while b'\0' not in self._buf:
                if len(self._buf)>3*1024*1024:raise BrowseError('browser protocol exceeds bound')
                left=deadline-time.time()
                if left<=0:raise self._startup_error('browser protocol deadline')
                ready,_,_=select.select([self._r],[],[],min(left,.1))
                if not ready:continue
                chunk=os.read(self._r,65536)
                if not chunk:raise self._startup_error('browser exited')
                self._buf+=chunk
            raw,_,self._buf=self._buf.partition(b'\0')
            if len(raw)>3*1024*1024:raise BrowseError('browser protocol exceeds bound')
            return json.loads(raw)
        def _on_event(self,msg):
            super()._on_event(msg)
            if len(self.errors)>64 or len(self.new_tabs)>16:raise BrowseError('browser events exceed bound')
    result=dict(exit_code=2,rendered=False,stdout='',stderr='')
    try:
        with BoundedBrowser(binary=binary,width=width,height=height,timeout=12) as b:
            b.goto('file:///input/index.html');b.pump(settle)
            result['rendered']=True
            if operation=='render':
                height_value=b.eval('Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0)')
                if type(height_value) not in (int,float) or not 0<=height_value<=8192 or width*max(height_value,height)>16777216:
                    raise BrowseError('page geometry exceeds screenshot bound')
                path=Path('/output/image.png');b.screenshot(path)
                if path.stat().st_size>MAX_IMAGE:raise BrowseError('screenshot exceeds byte bound')
                image=path.read_bytes();w,h=dimensions(image)
                if w!=width or h<height:raise BrowseError('screenshot does not match viewport')
                result.update(image=base64.b64encode(image).decode(),image_sha256=hashlib.sha256(image).hexdigest(),dimensions=[w,h])
            elif operation=='text':result['stdout']=b.text()+'\n'
            else:result['stdout']='fixture: '+('page errors' if b.errors else 'loaded clean')+'\n'
            result['stderr']='\n'.join(b.errors)
            result['exit_code']=1 if operation=='check' and b.errors else 0
    except (OSError,ValueError,BrowseError) as exc:
        result.update(exit_code=2,stderr=str(exc),rendered=False);result.pop('image',None)
    if len(result['stdout'].encode())>256*1024 or len(result['stderr'].encode())>64*1024:
        result=dict(exit_code=2,rendered=False,stdout='',stderr='browser text/diagnostics exceed bound')
    print(json.dumps(result,separators=(',',':')))
    return 0


def descendant_rss(pid):
    """Bounded observation of every task's children. Never signal sampled PIDs."""
    def snapshot():
        pending=[pid];seen=set();total=0;tasks=0;page=os.sysconf('SC_PAGE_SIZE')
        while pending:
            current=pending.pop()
            if current in seen:continue
            seen.add(current)
            if len(seen)>128:raise ValueError('browser process count exceeds bound')
            total+=int(Path('/proc',str(current),'statm').read_text().split()[1])*page
            # Linux reports children per task, including forks by nonleader
            # threads. Counting only task/PID/children omits those subtrees.
            with os.scandir(Path('/proc',str(current),'task')) as entries:
                for entry in entries:
                    tasks+=1
                    if tasks>1024:raise ValueError('browser task telemetry exceeds bound')
                    pending.extend(int(x) for x in (Path(entry.path)/'children').read_text().split())
        return total
    for attempt in range(3):
        try:return snapshot()
        except FileNotFoundError:
            # Threads may exit during observation. Retry the entire snapshot
            # finitely; persistent missing telemetry fails closed. No ownership
            # is inferred or expired from this observation. Yield between
            # snapshots so a retiring task can actually finish; three immediate
            # reads can all hit the same /proc exit race. Missing telemetry is
            # never treated as zero RSS, and total extra wait is at most20ms.
            if attempt==2:raise
            time.sleep(.01)


def host_main(binary, source, output, operation, width, height, settle, *, max_rss=1024*1024*1024):
    # This foreground parent retains resource-guard's inherited descriptors.
    # The outer supervisor owns the process group and the operation deadline.
    command=sandbox_command(Path(binary),Path(source),Path(output),operation,width,height,settle)
    proc=None;failure=None;peak_rss=0;pending=[None];handlers={}
    def interrupted(signum,frame):pending[0]=signum
    with tempfile.TemporaryFile() as captured:
        try:
            for sig in (signal.SIGINT,signal.SIGTERM):handlers[sig]=signal.signal(sig,interrupted)
            proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=captured)
            while os.waitid(os.P_PID,proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is None:
                if pending[0] is not None:
                    failure='browser controller interrupted';break
                try:
                    peak_rss=max(peak_rss,descendant_rss(proc.pid))
                    if peak_rss>max_rss:raise ValueError('browser aggregate RSS exceeds observed admission bound')
                except (OSError,ValueError) as exc:
                    if os.waitid(os.P_PID,proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is not None:break
                    failure='browser memory telemetry failed: '+str(exc);break
                if captured.tell()>3*1024*1024:
                    failure='browser output exceeds bound';break
                time.sleep(.05)
        finally:
            if proc is not None:
                # The owned, unreaped bwrap leader pins PID identity. Killing its
                # private PID namespace tears down its children, not other work.
                if os.waitid(os.P_PID,proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is None:
                    proc.terminate()
                    until=time.monotonic()+2
                    while os.waitid(os.P_PID,proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is None and time.monotonic()<until:time.sleep(.02)
                    if os.waitid(os.P_PID,proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT) is None:proc.kill()
                status=proc.wait()
            for sig,handler in handlers.items():signal.signal(sig,handler)
        captured.seek(0);wire=captured.read(3*1024*1024+1)
    if pending[0] is not None:failure='browser controller interrupted'
    if failure or status!=0 or len(wire)>3*1024*1024:
        print(json.dumps(dict(exit_code=2,rendered=False,stdout='',stderr=failure or 'isolated browser worker failed',peak_rss_bytes=peak_rss)))
    else:
        result=json.loads(wire);result['peak_rss_bytes']=peak_rss
        print(json.dumps(result,separators=(',',':')))
    return 0


if __name__=='__main__':
    if sys.argv[1]=='--sandbox-child':
        _,_,binary,operation,w,h,settle=sys.argv
        sys.exit(child_main(binary,operation,int(w),int(h),float(settle)))
    _,binary,source,output,operation,w,h,settle=sys.argv
    sys.exit(host_main(binary,source,output,operation,int(w),int(h),float(settle)))

