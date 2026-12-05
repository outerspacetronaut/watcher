"""Generation-bound user-systemd evidence for disposable managed-tick trials.

This proves ordinary descendants stopped in one manager-owned cgroup. It is not
a security boundary against a same-user process starting sibling units or escaping.
No service is created, stopped, reset, or restarted by this module.
"""
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile

PROPERTIES = (
    'Id', 'LoadState', 'ActiveState', 'SubState', 'MainPID', 'ExecMainPID',
    'InvocationID', 'ControlGroup', 'KillMode', 'Delegate', 'Restart',
    'NRestarts', 'Transient', 'Type', 'RemainAfterExit', 'Result',
    'ExecMainCode', 'ExecMainStatus',
)


class SupervisorError(RuntimeError):
    pass


def fixture_state(state):
    state = Path(state).resolve()
    temporary = Path(tempfile.gettempdir()).resolve()
    if state == temporary or temporary not in state.parents:
        raise SupervisorError('systemd recovery is restricted to disposable temporary state')


def boot_id():
    value = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if not re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', value):
        raise SupervisorError('invalid boot identity')
    return value


def unit_name(unit):
    if not isinstance(unit, str) or not re.fullmatch(r'watcher-managed-[a-z0-9][a-z0-9-]{1,96}\.service', unit):
        raise SupervisorError('invalid qualification unit name')


def snapshot(unit):
    unit_name(unit)
    uid = os.getuid()
    environment = dict(PATH='/usr/bin:/bin', LC_ALL='C',
                       XDG_RUNTIME_DIR='/run/user/' + str(uid),
                       DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/' + str(uid) + '/bus')
    try:
        completed = subprocess.run(
            ['/usr/bin/systemctl', '--user', '--no-pager', '--no-ask-password', 'show',
             unit, '--property=' + ','.join(PROPERTIES)],
            env=environment, capture_output=True, text=True, timeout=5, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        raise SupervisorError('user manager evidence unavailable') from exc
    if len(completed.stdout) > 16384:
        raise SupervisorError('oversized manager evidence')
    values = {}
    for line in completed.stdout.splitlines():
        key, sep, value = line.partition('=')
        if not sep or key not in PROPERTIES or key in values:
            raise SupervisorError('malformed manager evidence')
        values[key] = value
    if set(values) != set(PROPERTIES):
        raise SupervisorError('incomplete manager evidence')
    return values


def policy(values, unit):
    unit_name(unit)
    fixed = dict(Id=unit, LoadState='loaded', KillMode='control-group',
                 Delegate='no', Restart='no', NRestarts='0', Transient='yes',
                 RemainAfterExit='no')
    if any(values.get(key) != value for key, value in fixed.items()):
        raise SupervisorError('unit identity or containment policy differs')
    if values.get('Type') not in ('exec', 'simple'):
        raise SupervisorError('unsupported service type')
    if not re.fullmatch('[0-9a-f]{32}', values.get('InvocationID', '')):
        raise SupervisorError('missing invocation identity')


def cgroup_name(value, unit):
    if not isinstance(value, str) or not isinstance(unit, str):
        raise SupervisorError('invalid control group identity')
    pure = PurePosixPath(value)
    if (not value.startswith('/') or value == '/' or str(pure) != value or
            '..' in pure.parts or pure.name != unit):
        raise SupervisorError('invalid exact control group')
    return value


def membership():
    lines = Path('/proc/self/cgroup').read_text().splitlines()
    if len(lines) != 1 or not lines[0].startswith('0::'):
        raise SupervisorError('unified process cgroup evidence unavailable')
    return lines[0][3:]


def pin_owner(state, unit):
    fixture_state(state)
    values = snapshot(unit)
    policy(values, unit)
    if (values['ActiveState'] != 'active' or values['SubState'] != 'running' or
            values['MainPID'] != str(os.getpid()) or values['ExecMainPID'] != str(os.getpid())):
        raise SupervisorError('managed parent is not the active unit main process')
    group = cgroup_name(values['ControlGroup'], unit)
    if membership() != group:
        raise SupervisorError('parent does not belong to the exact unit cgroup')
    return dict(schema=1, manager='user', uid=os.getuid(), boot_id=boot_id(),
                unit=unit, invocation_id=values['InvocationID'], control_group=group,
                main_pid=os.getpid())


def empty_cgroup(group):
    root = Path('/sys/fs/cgroup')
    # Require the actual unified hierarchy, not an arbitrary directory with no tasks.
    mounts = Path('/proc/self/mountinfo').read_text().splitlines()
    if not any(' - cgroup2 ' in line and line.split()[4] == str(root) for line in mounts):
        raise SupervisorError('unified cgroup mount unavailable')
    if not (root / 'cgroup.controllers').is_file():
        raise SupervisorError('unified cgroup controller evidence unavailable')
    inspect_empty_tree(root / group.lstrip('/'))


def inspect_empty_tree(target):
    if target.is_symlink():
        raise SupervisorError('unsafe cgroup path')
    if not target.exists():
        return
    def failed(error):
        raise SupervisorError('cgroup subtree could not be inspected') from error
    for directory, children, _ in os.walk(target, followlinks=False, onerror=failed):
        current = Path(directory)
        if current.is_symlink() or any((current / child).is_symlink() for child in children):
            raise SupervisorError('unsafe nested cgroup path')
        try:
            tasks = (current / 'cgroup.procs').read_text().strip()
        except OSError as exc:
            raise SupervisorError('cgroup task evidence unavailable') from exc
        if tasks:
            raise SupervisorError('execution cgroup still contains processes')


def terminal_evidence(state, owner):
    fixture_state(state)
    if (not isinstance(owner, dict) or owner.get('schema') != 1 or
            owner.get('manager') != 'user' or owner.get('uid') != os.getuid() or
            owner.get('boot_id') != boot_id()):
        raise SupervisorError('supervisor identity unavailable or boot changed')
    unit = owner.get('unit', '')
    group = cgroup_name(owner.get('control_group', ''), unit)
    before = snapshot(unit)
    policy(before, unit)
    if (before['InvocationID'] != owner.get('invocation_id') or
            before['ExecMainPID'] != str(owner.get('main_pid')) or
            before['MainPID'] != '0' or before['ActiveState'] != 'failed' or
            before['SubState'] != 'failed' or before['Result'] != 'signal' or
            before['ExecMainCode'] != '2' or before['ExecMainStatus'] != '9' or
            before['ControlGroup'] not in ('', group)):
        raise SupervisorError('the pinned owner has no qualified SIGKILL terminal state')
    empty_cgroup(group)
    after = snapshot(unit)
    if after != before:
        raise SupervisorError('manager evidence changed during containment inspection')
    return dict(manager='user', boot_id=owner['boot_id'], uid=owner['uid'],
                unit=unit, invocation_id=owner['invocation_id'], control_group=group,
                main_pid=owner['main_pid'], manager_properties=after,
                claim='ordinary-descendant containment; model and remote outcome unknown')
