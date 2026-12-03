"""browse.py's explicit disposable-fixture route, including readonly check/text."""
import base64
import hashlib
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit,unquote

from codex_browser_image import dimensions
from codex_browser_pipe import request, BrowserPipeError


def run(args):
    url=urlsplit(args.url)
    checkout=Path(os.environ['WATCHER_BROWSER_CHECKOUT'])
    target=checkout/'site/index.html'
    # Deliberately only this retained static fixture. No arbitrary URL, script,
    # executable or parent-side output destination crosses the channel.
    if (url.scheme!='file' or url.netloc or url.query or url.fragment or
            Path(os.path.abspath(unquote(url.path)))!=target or args.wait):
        raise BrowserPipeError('parent browser only supports the fixed static fixture without --wait JS')
    result=request('render' if args.command=='shot' else args.command,args.width,args.height,args.settle)
    if result['exit_code']==0 and args.command=='shot':
        try:image=base64.b64decode(result.get('image',''),validate=True)
        except ValueError as exc:raise BrowserPipeError('invalid parent PNG') from exc
        w,h=dimensions(image);receipt=result.get('receipt') or {}
        if (w!=args.width or h<args.height or receipt.get('image_sha256')!=hashlib.sha256(image).hexdigest()
                or receipt.get('viewport')!=[args.width,args.height]):
            raise BrowserPipeError('parent PNG receipt mismatch')
        # This output is written by the caller inside its existing sandbox. A
        # readonly reviewer receives no new regular-file write permission.
        Path(args.out).write_bytes(image)
        print(args.out)
    else:print(result.get('stdout',''),end='')
    print(result.get('stderr',''),end='',file=sys.stderr)
    trace=os.environ.get('WATCHER_BROWSER_TRACE_LOG')
    if trace and result.get('rendered') is True:
        with open(trace,'a') as stream:stream.write('browser started\n')
    return result['exit_code']
