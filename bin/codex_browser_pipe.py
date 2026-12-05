"""Fixed local-browser IPC for disposable fixtures; no socket/network listener.

Precreated FIFOs and a readonly-open kernel flock work in readonly tool mounts.
This is bounded per-parent IPC, not authentication against malicious same-UID work.
The parent owns requests, the shared deadline and actual rendering authority.
"""
import fcntl
import json
import math
import os
from pathlib import Path
import select
import stat
import struct
import time
import uuid

MAX_REQUEST = 4096
MAX_RESPONSE = 3 * 1024 * 1024
MAX_REQUESTS = 32
OPERATION_SECONDS = 45
VIEWPORTS = {(1280, 900), (390, 844)}


class BrowserPipeError(ValueError):
    pass


class BrowserDeferred(InterruptedError):
    pass


def strict(wire):
    def pairs(items):
        result={}
        for k,v in items:
            if k in result:raise BrowserPipeError('duplicate browser field')
            result[k]=v
        return result
    try:return json.loads(wire,object_pairs_hook=pairs)
    except (ValueError,RecursionError,UnicodeError) as e:raise BrowserPipeError('invalid browser JSON') from e


def identity(value):
    if type(value) is not str or len(value)!=32 or any(x not in '0123456789abcdef' for x in value):
        raise BrowserPipeError('invalid browser identity')
    return value


def directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    st=os.fstat(fd)
    if st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o700:
        os.close(fd);raise BrowserPipeError('browser channel must be owned and private')
    return fd


def endpoint(root,name,flags,kind):
    fd=os.open(name,flags|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=root)
    st=os.fstat(fd)
    if (not kind(st.st_mode) or st.st_uid!=os.geteuid() or st.st_nlink!=1 or
            stat.S_IMODE(st.st_mode)!=0o600 or (kind is stat.S_ISREG and st.st_size!=0)):
        os.close(fd);raise BrowserPipeError('invalid private browser endpoint')
    return fd


def tick(deadline,cancel=None):
    if cancel:cancel()
    if time.monotonic()>=deadline:raise BrowserPipeError('browser IPC deadline exceeded')


def write_frame(fd,value,limit,deadline,cancel=None):
    wire=json.dumps(value,separators=(',',':')).encode()
    if len(wire)>limit:raise BrowserPipeError('browser frame exceeds bound')
    wire=struct.pack('!I',len(wire))+wire;offset=0
    while offset<len(wire):
        tick(deadline,cancel)
        try:offset+=os.write(fd,wire[offset:offset+65536])
        except BlockingIOError:select.select([], [fd], [], .05)


def read_frame(fd,limit,deadline,cancel=None):
    data=bytearray();size=4
    while len(data)<size:
        tick(deadline,cancel)
        try:chunk=os.read(fd,min(65536,size-len(data)))
        except BlockingIOError:chunk=b''
        if chunk:data.extend(chunk)
        else:time.sleep(.05)
        if len(data)==4 and size==4:
            length=struct.unpack('!I',data)[0]
            if not 0<length<=limit:raise BrowserPipeError('browser frame exceeds bound')
            size=length+4
    return strict(bytes(data[4:]))


def validate_request(value,run_id,pending):
    if type(value) is not dict or type(value.get('version')) is not int or value.get('version')!=1 or value.get('run_id')!=run_id:
        raise BrowserPipeError('browser session mismatch')
    if value.get('type')=='reserve':
        if set(value)!={'version','run_id','type'} or pending is not None:
            raise BrowserPipeError('browser request ownership uncertain')
        return 'reserve'
    if set(value)!={'version','run_id','type','request_id','operation','width','height','settle'}:
        raise BrowserPipeError('unexpected browser request fields')
    if value['type']!='execute' or identity(value['request_id'])!=pending:
        raise BrowserPipeError('browser request ownership mismatch')
    if value['operation'] not in ('render','check','text'):
        raise BrowserPipeError('unsupported browser operation')
    if type(value['width']) is not int or type(value['height']) is not int or (value['width'],value['height']) not in VIEWPORTS:
        raise BrowserPipeError('unsupported fixture viewport; use 1280x900 or 390x844 with both --width and --height')
    s=value['settle']
    if isinstance(s,bool) or not isinstance(s,(int,float)) or not math.isfinite(s) or not 0<=s<=5:
        raise BrowserPipeError('invalid finite browser settle')
    return 'execute'


class BrowserParent:
    def __init__(self,path,deadline,renderer,on_result,cancel):
        self.path=Path(path);self.deadline=deadline;self.renderer=renderer
        self.on_result=on_result;self.cancel=cancel;self.run_id=uuid.uuid4().hex
        self.root=directory(self.path);self.fds=[];self.buffer=bytearray()
        self.pending=None;self.pending_deadline=None;self.count=0;self.busy=False
        try:
            for name in ['request','response']:os.mkfifo(name,0o600,dir_fd=self.root)
            lock=os.open('access.lock',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self.root);os.fchmod(lock,0o600);os.close(lock)
            self.incoming=endpoint(self.root,'request',os.O_RDWR,stat.S_ISFIFO);self.fds.append(self.incoming)
            self.outgoing=endpoint(self.root,'response',os.O_RDWR,stat.S_ISFIFO);self.fds.append(self.outgoing)
        except BaseException:self.close();raise

    def environment(self):
        return dict(WATCHER_BROWSER_CHANNEL=str(self.path),WATCHER_BROWSER_RUN_ID=self.run_id,
                    WATCHER_BROWSER_DEADLINE=str(self.deadline))

    def service(self,active_deadline=None):
        if self.busy:return
        deadline=min(self.deadline,active_deadline if active_deadline is not None else self.deadline)
        if self.pending is not None:deadline=min(deadline,self.pending_deadline)
        tick(deadline,self.cancel)
        try:chunk=os.read(self.incoming,MAX_REQUEST+5)
        except BlockingIOError:return
        if not chunk:return
        self.buffer.extend(chunk)
        if len(self.buffer)>MAX_REQUEST+4:raise BrowserPipeError('browser request accumulation exceeds bound')
        if len(self.buffer)<4:return
        n=struct.unpack('!I',self.buffer[:4])[0]
        if not 0<n<=MAX_REQUEST:raise BrowserPipeError('browser request exceeds bound')
        if len(self.buffer)<n+4:return
        if len(self.buffer)!=n+4:raise BrowserPipeError('concurrent browser frames violate ownership')
        value=strict(bytes(self.buffer[4:]));self.buffer.clear()
        kind=validate_request(value,self.run_id,self.pending)
        if kind=='reserve':
            if self.count>=MAX_REQUESTS:raise BrowserPipeError('browser request budget exhausted')
            self.count+=1;self.pending=uuid.uuid4().hex
            self.pending_deadline=min(deadline,time.monotonic()+OPERATION_SECONDS)
            write_frame(self.outgoing,dict(version=1,run_id=self.run_id,type='reserved',request_id=self.pending),MAX_RESPONSE,self.pending_deadline,self.cancel)
            return
        deadline=min(deadline,self.pending_deadline)
        self.pending=None;self.busy=True
        try:
            response=self.renderer(value,deadline,self.cancel)
            response=dict(response,version=1,run_id=self.run_id,request_id=value['request_id'],type='result')
            self.on_result(response)
            write_frame(self.outgoing,response,MAX_RESPONSE,deadline,self.cancel)
            if response.get('exit_code')==75:raise BrowserDeferred('browser stage deferred by shared resource admission')
        finally:self.busy=False

    def close(self):
        for fd in self.fds:os.close(fd)
        self.fds=[]
        if self.root is not None:os.close(self.root);self.root=None
        # Retain private IPC/evidence with the fixture. Never unlink a live lock or
        # recursively remove a pathname writable by the builder.


def request(operation,width,height,settle):
    path=os.environ['WATCHER_BROWSER_CHANNEL'];run=identity(os.environ['WATCHER_BROWSER_RUN_ID'])
    deadline=float(os.environ['WATCHER_BROWSER_DEADLINE'])
    if not math.isfinite(deadline) or not 0<deadline-time.monotonic()<=1800:raise BrowserPipeError('invalid browser deadline')
    # Validate caller-controlled arguments before taking the lock or reserving a
    # parent identity. A local rejection must not abandon a live reservation and
    # poison the next request. The placeholder is local only; the parent still
    # allocates and independently validates the actual request identity below.
    value=dict(version=1,run_id=run,type='execute',request_id='0'*32,
               operation=operation,width=width,height=height,settle=settle)
    validate_request(value,run,'0'*32)
    root=directory(path);fds=[]
    try:
        lock=endpoint(root,'access.lock',os.O_RDONLY,stat.S_ISREG);fds.append(lock)
        while True:
            tick(deadline)
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:time.sleep(.05)
        incoming=endpoint(root,'response',os.O_RDONLY,stat.S_ISFIFO);fds.append(incoming)
        outgoing=endpoint(root,'request',os.O_WRONLY,stat.S_ISFIFO);fds.append(outgoing)
        write_frame(outgoing,dict(version=1,run_id=run,type='reserve'),MAX_REQUEST,deadline)
        reserved=read_frame(incoming,MAX_RESPONSE,deadline)
        if type(reserved) is not dict or reserved.get('run_id')!=run or reserved.get('type')!='reserved':raise BrowserPipeError('invalid browser reservation')
        ident=identity(reserved.get('request_id'))
        value['request_id']=ident
        validate_request(value,run,ident)
        write_frame(outgoing,value,MAX_REQUEST,deadline)
        result=read_frame(incoming,MAX_RESPONSE,deadline)
        if (type(result) is not dict or result.get('run_id')!=run or result.get('request_id')!=ident or result.get('type')!='result' or
                type(result.get('exit_code')) is not int or result['exit_code'] not in (0,1,2,75)):
            raise BrowserPipeError('browser result identity/status mismatch')
        return result
    finally:
        for fd in reversed(fds):os.close(fd)
        os.close(root)
