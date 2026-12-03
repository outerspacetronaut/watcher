"""Bounded config-free Git metadata views for fixed parent identity checks.

Never run parent Git against builder-selected repository configuration, hooks,
filters, alternates or submodule configuration. This is for disposable clones,
not arbitrary worktree/partial-clone/submodule execution.
"""
from contextlib import contextmanager
import os
import re
from pathlib import Path
import stat
import tempfile
import time


def private_root():
    root = Path.home().resolve() / '.local/state/watcher-review-private'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = root.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ValueError('parent review root must be an owned private directory')
    return root


def bounded_file(path, root, limit):
    path = Path(os.path.abspath(path))
    if not path.is_relative_to(root):
        raise ValueError('review input must stay inside disposable fixture')
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = path.relative_to(root).parts
        if not parts:
            raise ValueError('review input must name a file')
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_uid != os.geteuid() or before.st_size > limit):
            raise ValueError('invalid bounded review input')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        after = os.fstat(fd)
        if (len(data) > limit or len(data) != before.st_size or
                (before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError('review input changed or exceeded bound')
        return data
    finally:
        os.close(fd)


@contextmanager
def git_view(checkout, deadline=None, cancel=None):
    checkout = Path(checkout).resolve()
    worktree = os.open(checkout,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        source = os.open('.git', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=worktree)
    except BaseException:
        os.close(worktree)
        raise
    count, size = [0], [0]
    def check():
        if cancel is not None:cancel()
        if deadline is not None and time.monotonic()>=deadline:raise ValueError('parent Git snapshot deadline exceeded')
    def copy_file(fd, name, target):
        check()
        child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            before = os.fstat(child)
            if not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid() or before.st_size > 16*1024*1024:
                raise ValueError('unsupported parent Git metadata file')
            count[0] += 1;size[0] += before.st_size
            if count[0] > 4096 or size[0] > 128*1024*1024:
                raise ValueError('parent Git metadata view exceeds bounds')
            chunks=[];received=0
            while True:
                check();chunk=os.read(child,min(65536,before.st_size+1-received))
                if not chunk:break
                chunks.append(chunk);received+=len(chunk)
                if received>before.st_size:raise ValueError('Git metadata grew during snapshot')
            data=b''.join(chunks)
            after = os.fstat(child)
            if len(data) != before.st_size or (before.st_size,before.st_mtime_ns,before.st_ctime_ns) != (after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                raise ValueError('Git metadata changed during snapshot')
            target.write_bytes(data);target.chmod(0o600)
        finally:os.close(child)
    def copy_tree(fd, target, depth=0):
        if depth > 16:raise ValueError('parent Git metadata nesting exceeds bound')
        with os.scandir(fd) as entries:
            for entry in entries:
                check()
                count[0] += 1
                if count[0] > 4096:raise ValueError('parent Git metadata entries exceed bound')
                st = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode):
                    child = os.open(entry.name, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    try:
                        dest=target/entry.name;dest.mkdir(mode=0o700)
                        copy_tree(child,dest,depth+1)
                    finally:os.close(child)
                elif stat.S_ISREG(st.st_mode):copy_file(fd,entry.name,target/entry.name)
                else:raise ValueError('linked/nonregular Git metadata is unsupported')
    try:
        # This root is outside the builder's writable fixture. Its source config,
        # logs, info attributes/excludes, hooks and external object stores are not
        # copied. Only bounded opaque metadata needed by read-only plumbing is.
        with tempfile.TemporaryDirectory(prefix='git-',dir=private_root()) as directory:
            target=Path(directory)
            for name in ['HEAD','index','packed-refs','shallow']:
                try:copy_file(source,name,target/name)
                except FileNotFoundError:
                    if name=='HEAD':raise
            for name in ['refs','objects']:
                child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=source)
                try:
                    dest=target/name;dest.mkdir(mode=0o700)
                    if name=='objects':
                        # Deliberately omit objects/info (alternates, commit graph).
                        with os.scandir(child) as entries:
                            for entry in entries:
                                check();count[0]+=1
                                if count[0]>4096:raise ValueError('parent Git objects exceed entry bound')
                                # Only actual object buckets/packs are used by Git.
                                # Ignore bookkeeping (e.g. maintenance.lock) as opaque
                                # nonsemantic state; never parse config/alternates.
                                if not re.fullmatch(r'(?:[0-9a-f]{2}|pack)',entry.name):continue
                                nested=os.open(entry.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=child)
                                try:
                                    sub=dest/entry.name;sub.mkdir(mode=0o700);copy_tree(nested,sub)
                                finally:os.close(nested)
                    else:copy_tree(child,dest)
                finally:os.close(child)
            # No repository-selected config is parsed, including include paths.
            (target/'config').write_text('[core]\nrepositoryformatversion = 0\nbare = false\n')
            (target/'config').chmod(0o600)
            env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
            env.update(GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_ATTR_NOSYSTEM='1',GIT_TERMINAL_PROMPT='0',GIT_NO_REPLACE_OBJECTS='1')
            fdroot=Path('/proc/self/fd') if Path('/proc/self/fd').is_dir() else Path('/dev/fd')
            command=['git','--no-pager','--no-optional-locks','--git-dir='+str(target),
                '--work-tree='+str(fdroot/str(worktree)),'-c','core.fsmonitor=false',
                '-c','core.hooksPath='+os.devnull,'-c','core.attributesFile='+os.devnull,
                '-c','core.excludesFile='+os.devnull]
            yield command,env,(worktree,)
    finally:
        os.close(source);os.close(worktree)
