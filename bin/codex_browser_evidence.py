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
import re
from codex_browser_image import dimensions
from codex_review_git import bounded_file


def verify(root,provider='claude',source_sha=None,require_usability=False):
    root=Path(root).resolve();pictures={};receipts=[];reviews=[];entries=0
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
                    if event.get('type')=='watcher_review_completed':reviews.append(event)
    for viewport in ((1280,900),(390,844)):
        candidates={digest for digest,(w,h) in pictures.items() if w==viewport[0] and h>=viewport[1]}
        if not candidates:raise ValueError('missing decoded screenshot for viewport '+str(viewport))
        if provider=='codex' and not any(r.get('exit_code')==0 and r.get('rendered') is True and
                r.get('operation')=='render' and r.get('viewport')==list(viewport) and
                r.get('image_sha256') in candidates and r.get('dimensions')==list(pictures[r['image_sha256']]) and
                (source_sha is None or r.get('source_sha256')==source_sha) for r in receipts):
            raise ValueError('missing source/image-bound parent render receipt for '+str(viewport))
    if require_usability:
        qualified=False
        for review in reviews:
            if (review.get('role')!='usability' or not re.fullmatch('[0-9a-f]{40}',str(review.get('commit',''))) or
                    any(type(review.get(k)) is not str or not review[k] for k in ('session_id','codex_thread_id','transcript_path')) or
                    not re.fullmatch('[0-9a-f]{64}',str(review.get('source_sha256',''))) or
                    (source_sha is not None and review['source_sha256']!=source_sha)):
                continue
            images=review.get('image_sha256');roles=review.get('image_roles')
            if (type(images) is not list or type(roles) is not list or len(images)!=len(roles) or
                    any(type(x) is not str for x in images) or
                    any(type(x) is not str or x not in ('after','before') for x in roles)):continue
            images=[digest for digest,role in zip(images,roles) if role=='after']
            if all(any(r.get('operation')=='render' and r.get('exit_code')==0 and r.get('rendered') is True and
                    r.get('viewport')==list(viewport) and r.get('source_sha256')==review['source_sha256'] and
                    r.get('image_sha256') in images and r.get('image_sha256') in pictures and
                    r.get('dimensions')==list(pictures[r['image_sha256']]) and
                    pictures[r['image_sha256']][0]==viewport[0] and pictures[r['image_sha256']][1]>=viewport[1]
                    for r in receipts) for viewport in ((1280,900),(390,844))):
                qualified=True;break
        if not qualified:raise ValueError('missing completed independent usability review bound to actual source and both images')
    return True


if __name__=='__main__':
    try:
        args=sys.argv[1:];require='--usability' in args;args=[x for x in args if x!='--usability']
        verify(args[0],args[1],args[2] if len(args)>2 else None,require_usability=require)
    except (OSError,ValueError) as exc:print(str(exc),file=sys.stderr);sys.exit(1)
