"""Trusted parent rendering authority; the FIFO protocol carries data only."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from codex_browser_pipe import MAX_RESPONSE, BrowserPipeError, strict
from codex_browser_image import dimensions
from codex_review_git import bounded_file, private_root
from codex_review_supervisor import _capture, ReviewError

HERE=Path(__file__).resolve().parent


class Renderer:
    def __init__(self,checkout,env,*,oracle=False):
        self.checkout=checkout
        self.source=checkout/('main-index.html' if oracle else 'site/index.html')
        # Selection is trusted parent configuration, never BROWSE_BROWSER or a
        # builder request. Explicit pinning avoids executing the fixture spy.
        self.binary=Path(env.get('WATCHER_BROWSER_BINARY','')).resolve(strict=True)
        expected=env.get('WATCHER_BROWSER_SHA256','')
        if not re.fullmatch('[0-9a-f]{64}',expected):raise ValueError('browser needs a qualified SHA256 pin')
        st=self.binary.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_mode&0o022 or not os.access(self.binary,os.X_OK):
            raise ValueError('browser must be a qualified non-writable executable')
        self.browser_sha=hashlib.sha256(self.binary.read_bytes()).hexdigest()
        if self.browser_sha!=expected:raise ValueError('qualified browser bytes changed')
        self.guard=Path(env.get('WATCHER_BROWSER_GUARD','')).resolve(strict=True)
        if self.guard==Path.cwd() or not self.guard.is_file():raise ValueError('browser needs the installed shared guard')
        # A custom resource root must be shared by all cooperating entry points.
        self.env={k:v for k,v in env.items() if k in ('PATH','LANG','WATCHER_RESOURCE_ROOT')}

    def __call__(self,value,deadline,cancel):
        cancel()
        html=bounded_file(self.source,self.checkout,1024*1024)
        source_sha=hashlib.sha256(html).hexdigest()
        with tempfile.TemporaryDirectory(prefix='browser-',dir=private_root()) as directory:
            root=Path(directory);source=root/'index.html';source.write_bytes(html);source.chmod(0o600)
            output=root/'output';output.mkdir(mode=0o700)
            command=[sys.executable,str(self.guard),'run','--heavy','--resource','watcher-browser',
                     '--run-id','watcher-browser-'+hashlib.sha256(str(self.checkout).encode()).hexdigest()[:12]+'-'+source_sha[:12]+'-'+value['operation']+'-'+str(value['width'])+'x'+str(value['height']),'--wait','20','--',
                     sys.executable,str(HERE/'codex_browser_worker.py'),str(self.binary),str(source),str(output),
                     value['operation'],str(value['width']),str(value['height']),str(value['settle'])]
            wire,status=_capture(command,root,self.env,deadline,cancel=cancel,
                    max_stdout=MAX_RESPONSE,accepted_statuses=(0,75),return_status=True)
        receipt=dict(source_sha256=source_sha,browser_sha256=self.browser_sha,
                     viewport=[value['width'],value['height']],operation=value['operation'])
        if status==75:
            return dict(exit_code=75,rendered=False,stdout='',stderr='shared browser admission deferred',receipt=receipt)
        result=strict(wire)
        if (type(result) is not dict or type(result.get('exit_code')) is not int or result['exit_code'] not in (0,1,2)
                or type(result.get('rendered')) is not bool or
                any(type(result.get(k)) is not str for k in ('stdout','stderr'))):
            raise BrowserPipeError('invalid trusted browser result')
        if value['operation']=='render' and result['exit_code']==0:
            try:image=base64.b64decode(result.get('image',''),validate=True)
            except ValueError as exc:raise BrowserPipeError('invalid rendered image') from exc
            w,h=dimensions(image)
            digest=hashlib.sha256(image).hexdigest()
            if w!=value['width'] or h<value['height'] or digest!=result.get('image_sha256') or [w,h]!=result.get('dimensions'):
                raise BrowserPipeError('rendered image/viewport binding mismatch')
            receipt.update(image_sha256=digest,dimensions=[w,h])
        receipt['exit_code']=result['exit_code'];receipt['rendered']=result['rendered']
        if type(result.get('peak_rss_bytes')) is int:receipt['peak_rss_bytes']=result['peak_rss_bytes']
        result['receipt']=receipt
        return result


def oracle_text(root,env):
    """Trusted harness-only main snapshot check, not a builder IPC operation."""
    import time
    root=Path(root).resolve(strict=True)
    bases={Path('/tmp').resolve(),Path(tempfile.gettempdir()).resolve()}
    if not any(root!=base and root.is_relative_to(base) for base in bases):
        raise ValueError('oracle requires a disposable fixture under temporary storage')
    renderer=Renderer(root,env,oracle=True)
    value=dict(request_id='0'*32,operation='text',width=1280,height=900,settle=.5)
    return renderer(value,time.monotonic()+45,lambda:None)


if __name__=='__main__':
    if len(sys.argv)!=3 or sys.argv[1]!='--oracle-text':
        print('expected --oracle-text FIXTURE_ROOT',file=sys.stderr);sys.exit(78)
    try:
        result=oracle_text(sys.argv[2],os.environ)
        print(result.get('stdout',''),end='')
        print(result.get('stderr',''),end='',file=sys.stderr)
        sys.exit(result['exit_code'])
    except (OSError,ValueError,ReviewError) as exc:
        print('browser oracle: '+str(exc),file=sys.stderr);sys.exit(2)
