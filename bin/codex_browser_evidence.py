"""Positive screenshot evidence for the sliver replay, including its Stuck path.

A launch attempt is not an image. This checks decoded bounded files; Codex's
explicit parent route must also have source/image-bound actual render receipts.
This is qualification evidence, not authenticity against malicious same-UID work.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
from codex_browser_image import dimensions
from codex_review_git import bounded_file


def verify(root,provider='claude',source_sha=None):
    root=Path(root).resolve();pictures={};receipts=[];entries=0
    for directory,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=[x for x in dirs if x not in ('.git','origin.git') and not (Path(directory)/x).is_symlink()]
        entries+=len(dirs)+len(files)
        if entries>8192:raise ValueError('fixture evidence exceeds entry bound')
        for name in files:
            path=Path(directory)/name
            if path.suffix=='.png':
                data=bounded_file(path,root,2*1024*1024);size=dimensions(data)
                pictures[hashlib.sha256(data).hexdigest()]=size
            elif path.suffix=='.jsonl' and 'claude-config' in path.parts:
                data=bounded_file(path,root,32*1024*1024)
                for line in data.splitlines():
                    event=json.loads(line)
                    if event.get('type')=='watcher_browser_completed':receipts.append(event.get('receipt') or {})
    for viewport in ((1280,900),(390,844)):
        candidates={digest for digest,(w,h) in pictures.items() if w==viewport[0] and h>=viewport[1]}
        if not candidates:raise ValueError('missing decoded screenshot for viewport '+str(viewport))
        if provider=='codex' and not any(r.get('exit_code')==0 and r.get('rendered') is True and
                r.get('operation')=='render' and r.get('viewport')==list(viewport) and
                r.get('image_sha256') in candidates and r.get('dimensions')==list(pictures[r['image_sha256']]) and
                (source_sha is None or r.get('source_sha256')==source_sha) for r in receipts):
            raise ValueError('missing source/image-bound parent render receipt for '+str(viewport))
    return True


if __name__=='__main__':
    try:verify(sys.argv[1],sys.argv[2],sys.argv[3] if len(sys.argv)>3 else None)
    except (OSError,ValueError) as exc:print(str(exc),file=sys.stderr);sys.exit(1)
