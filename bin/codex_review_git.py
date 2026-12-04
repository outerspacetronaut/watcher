"""Bounded config-free Git metadata views for fixed parent identity checks.

Never run parent Git against builder-selected repository configuration, hooks,
filters, alternates or submodule configuration. Linked metadata is an explicit
single-owner disposable-fixture opt-in, not general shared-repository authority.
"""
from contextlib import contextmanager, ExitStack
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


def _check(deadline, cancel):
    if cancel is not None:
        cancel()
    if deadline is not None and time.monotonic() >= deadline:
        raise ValueError('parent Git metadata deadline exceeded')


def _directory(parent, name, deadline=None, cancel=None):
    _check(deadline, cancel)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    if os.fstat(fd).st_uid != os.geteuid():
        os.close(fd)
        raise ValueError('Git metadata directory has another owner')
    return fd


def _file_at(directory, name, limit, deadline=None, cancel=None):
    """Read an owned bounded regular file through already anchored directories."""
    _check(deadline, cancel)
    parts = Path(name).parts
    if not parts or Path(name).is_absolute() or any(p in ('.', '..') for p in parts):
        raise ValueError('invalid relative Git metadata name')
    with ExitStack() as stack:
        for part in parts[:-1]:
            directory = _directory(directory, part, deadline, cancel)
            stack.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, fd)
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                or before.st_nlink != 1 or before.st_size > limit):
            raise ValueError('invalid bounded Git metadata file')
        _check(deadline, cancel)
        data = os.read(fd, limit + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or len(data) > limit or
                (before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError('Git metadata changed during read')
        return data


@contextmanager
def git_metadata(checkout, deadline=None, cancel=None):
    """Pin clone metadata, or the exact default linked layout inside one fixture.

    Pointer contents never choose authority. The sole accepted common directory
    is the fixed sibling <repo>/.git of <repo>-worktrees/<card>, below a private
    temporary fixture. Every component from the temporary anchor is no-follow.
    """
    checkout = Path(os.path.abspath(checkout))
    with ExitStack() as stack:
        _check(deadline, cancel)
        worktree = os.open(checkout, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, worktree)
        try:
            common = _directory(worktree, '.git', deadline, cancel)
        except NotADirectoryError:
            if os.environ.get('WATCHER_CODEX_LINKED_WORKTREES', '0') != '1':
                raise ValueError('linked Git metadata requires explicit fixture opt-in')
            parent = checkout.parent
            if (not parent.name.endswith('-worktrees') or
                    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', checkout.name)):
                raise ValueError('unsupported linked worktree layout')
            repo = parent.name[:-len('-worktrees')]
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', repo):
                raise ValueError('unsupported linked repository name')
            root = parent.parent
            bases = {Path('/tmp').resolve(), Path(tempfile.gettempdir()).resolve()}
            bases = [base for base in bases if root != base and root.is_relative_to(base)]
            if not bases:
                raise ValueError('linked Git metadata must stay inside a temporary fixture')
            base = max(bases, key=lambda p: len(p.parts))
            fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            for part in root.relative_to(base).parts:
                fd = _directory(fd, part, deadline, cancel)
                stack.callback(os.close, fd)
            root_fd = fd
            linked_parent = _directory(root_fd, parent.name, deadline, cancel)
            stack.callback(os.close, linked_parent)
            anchored_worktree = _directory(linked_parent, checkout.name, deadline, cancel)
            stack.callback(os.close, anchored_worktree)
            if ((os.fstat(anchored_worktree).st_dev, os.fstat(anchored_worktree).st_ino) !=
                    (os.fstat(worktree).st_dev, os.fstat(worktree).st_ino)):
                raise ValueError('linked checkout changed while pinning metadata')
            worktree = anchored_worktree
            main = _directory(root_fd, repo, deadline, cancel)
            stack.callback(os.close, main)
            common = _directory(main, '.git', deadline, cancel)
            stack.callback(os.close, common)
            records = _directory(common, 'worktrees', deadline, cancel)
            stack.callback(os.close, records)
            source = _directory(records, checkout.name, deadline, cancel)
            stack.callback(os.close, source)
            common_path = root / repo / '.git'
            expected = common_path / 'worktrees' / checkout.name
            if _file_at(worktree, '.git', 4096, deadline, cancel) != ('gitdir: ' + str(expected) + '\n').encode():
                raise ValueError('linked Git pointer differs from fixed fixture layout')
            if _file_at(source, 'commondir', 4096, deadline, cancel) != b'../..\n':
                raise ValueError('linked common directory differs from fixed fixture layout')
            if _file_at(source, 'gitdir', 4096, deadline, cancel) != (str(checkout / '.git') + '\n').encode():
                raise ValueError('linked Git backlink differs from owning checkout')
        else:
            stack.callback(os.close, common)
            source = common
            common_path = checkout / '.git'
        yield common, source, worktree, common_path


def git_head(checkout, deadline=None, cancel=None):
    """Helper identity uses the same pinned layout as parent verification."""
    with git_metadata(checkout, deadline, cancel) as (common, source, _, _path):
        head = _file_at(source, 'HEAD', 4096, deadline, cancel).decode('ascii').strip()
        if head.startswith('ref: '):
            ref = head[5:]
            if not re.fullmatch(r'refs/[A-Za-z0-9_./-]+', ref) or '..' in ref.split('/'):
                raise ValueError('invalid fixture HEAD reference')
            try:
                head = _file_at(common, ref, 4096, deadline, cancel).decode('ascii').strip()
            except FileNotFoundError:
                packed = _file_at(common, 'packed-refs', 1024 * 1024, deadline, cancel).decode('ascii')
                matches = [line.split()[0] for line in packed.splitlines()
                           if len(line.split()) == 2 and line.split()[1] == ref]
                if len(matches) != 1:
                    raise ValueError('missing exact fixture HEAD')
                head = matches[0]
        if not re.fullmatch('[0-9a-f]{40}', head):
            raise ValueError('invalid exact fixture HEAD')
        return head


def git_write_roots(checkout):
    with git_metadata(checkout) as (_common, _source, _worktree, path):
        roots = [str(Path(checkout).parent), str(path)]
        if _source != _common:
            # Native Codex protects the exact linked admin directory read-only.
            # Granting its common-.git ancestor does not override that mount.
            # git_metadata already pinned this fixed layout and both backlinks;
            # never use the builder's pointer contents to choose another root.
            roots.append(str(path / 'worktrees' / Path(checkout).name))
        return roots


@contextmanager
def git_view(checkout, deadline=None, cancel=None):
    stack = ExitStack()
    try:
        common, source, worktree, _path = stack.enter_context(git_metadata(checkout, deadline, cancel))
    except BaseException:
        stack.close()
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
                fd = source if name in ('HEAD', 'index') else common
                try:copy_file(fd,name,target/name)
                except FileNotFoundError:
                    if name=='HEAD':raise
            for name in ['refs','objects']:
                child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=common)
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
        stack.close()
