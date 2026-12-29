"""Fixtures for `resync.py --self-test`.

Loaded only by the engine's --self-test dispatch, which passes the entry module to run(). This file
never imports resync by name: under `python -I` the script directory is not on sys.path, and a
second import would create a second copy of every engine class.
"""
import contextlib
import functools
import hashlib
import io
import json
import os
import py_compile
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
from typing import Dict, Mapping, Optional, Tuple

ENGINE_VARS = ('SKILLS_DIR', 'INVENTORY', 'PATCHES', 'PLUGINS_JSON', 'PLUGIN_CACHE',
               'MARKETPLACES', 'MIRRORS', 'CLAUDE_CONFIG_DIR', 'ORPHAN_MIN_AGE',
               'GIT_DIR', 'GIT_WORK_TREE', 'SKILLS_RESYNC_CACHE', 'USERPROFILE')

# The variable the engine reads the home directory from (home_dir).
HOME_VAR = 'USERPROFILE' if os.name == 'nt' else 'HOME'


class SelfTestFail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise SelfTestFail(msg)


# Seconds for a child: far above a healthy one on a loaded machine, so only a hung child meets it.
CHILD_DEADLINE = 300
# Seconds for a killed child to be gone.
KILL_WAIT = 10

# run() puts bounded_run in the place of subprocess.run, for the git calls of the engine too.
plain_run = subprocess.run


def deadline_message(p: subprocess.Popen) -> str:
    return 'a child did not end in %d s: %s' % (CHILD_DEADLINE, ' '.join(p.args).replace('\n', ' '))


def kill_tree(p: subprocess.Popen, root: str) -> None:
    """Kill p, its descendants and the process groups they lead, and each process whose command line
    names the temporary directory of this run. The last rule finds the copy of a self-update whose
    parent is dead: nothing else links that copy to p. root is Ctx.root."""
    mark = os.path.basename(os.path.dirname(root))

    def output(cmd) -> bytes:
        try:
            return plain_run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            return b''    # the caller reports the hang, and the other kills go on

    if os.name == 'nt':
        taskkill = ['taskkill', '/T', '/F', '/PID']
        output(taskkill + [str(p.pid)])
        query = "(Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%" + mark + "%'\").ProcessId"
        for pid in output(['powershell', '-NoProfile', '-Command', query]).split():
            output(taskkill + [pid.decode('ascii')])
    else:
        table = output(['ps', '-A', '-ww', '-o', 'pid=', '-o', 'ppid=', '-o', 'pgid=', '-o', 'command='])
        rows = [line.split(None, 3) for line in table.splitlines()]
        tree = [p.pid] + [int(r[0]) for r in rows if mark.encode() in r[-1]]
        for pid in tree:    # the list grows while it is read
            tree += [int(r[0]) for r in rows if pid in (int(r[1]), int(r[2])) and int(r[0]) not in tree]
        for pid in tree:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    p.kill()
    try:
        p.wait(timeout=KILL_WAIT)
    except subprocess.TimeoutExpired:
        pass


def bounded_run(root: str, late: list, cmd, input: Optional[bytes] = None, **kw) -> subprocess.CompletedProcess:
    """subprocess.run with CHILD_DEADLINE. The timeout of subprocess.run kills the direct child only,
    and on Windows it then waits without a bound for a pipe that a grandchild holds. A child that is
    late is added to late, because the engine or a fixture can catch the exception."""
    if input is not None:
        # A file and not a pipe: on Windows a write to a child that does not read has no bound.
        with tempfile.TemporaryFile() as fh:
            fh.write(input)
            fh.seek(0)
            return bounded_run(root, late, cmd, stdin=fh, **kw)
    p = subprocess.Popen(cmd, **kw)
    try:
        out, err = p.communicate(timeout=CHILD_DEADLINE)
    except subprocess.TimeoutExpired:
        late.append(deadline_message(p))
        kill_tree(p, root)
        raise SelfTestFail(late[-1])
    except BaseException:
        kill_tree(p, root)
        raise
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def within_deadline(root: str, p: subprocess.Popen, work):
    """The result of work(), which reads the output of p, or a failure and no p after CHILD_DEADLINE
    seconds. work runs in a thread of its own: a read of a pipe has no timeout."""
    done = []

    def body():
        try:
            done.append((work(), None))
        except BaseException as e:
            done.append((None, e))
    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    thread.join(CHILD_DEADLINE)
    result, error = done[0] if done else (None, SelfTestFail(deadline_message(p)))
    if error is not None:
        kill_tree(p, root)
        raise error
    return result


class EngineView:
    """The entry module and the modules of its ENGINE list as one: a read gives the name from the
    module that has it, a write sets it in every module that holds it, because an import copies the
    name into the module that uses it. A write of a name that no module holds is an error."""

    def __init__(self, entry: types.ModuleType):
        self.__dict__['__file__'] = entry.__file__
        self.__dict__['_modules'] = [entry] + entry.ENGINE

    def _holders(self, name: str) -> list:
        holders = [m for m in self._modules if name in vars(m)]
        if not holders:
            raise AttributeError('no module of the engine has the name %s' % name)
        return holders

    def __getattr__(self, name: str):
        return getattr(self._holders(name)[0], name)

    def __setattr__(self, name: str, value) -> None:
        for module in self._holders(name):
            setattr(module, name, value)


class Ctx:
    def __init__(self, root: str, eng: EngineView):
        self.root = root
        self.eng = eng
        self.script_dir = eng.slash(os.path.dirname(os.path.abspath(eng.__file__)))
        # A script_dir outside every target: rule 3 of spec section 4 never selects a target for it.
        self.no_engine = root + '/no-engine/scripts'

    def env(self, **over: Optional[str]) -> Dict[str, str]:
        """The environment of a new-engine call: os.environ without the engine's variables, every
        GIT_* variable and XDG_CONFIG_HOME; then this fixture's own home, user target, cache and
        temp root; then over, where None removes a variable. SKILLS_DIR, INVENTORY and PATCHES
        are never in it unless over names one."""
        e = {k: v for k, v in os.environ.items()
             if k.upper() not in ENGINE_VARS and not k.upper().startswith('GIT_')
             and k.upper() != 'XDG_CONFIG_HOME'}
        r = self.root
        e.update({'HOME': r + '/home', 'USERPROFILE': r + '/home', 'CLAUDE_CONFIG_DIR': r + '/user',
                  'SKILLS_RESYNC_CACHE': r + '/cache', 'TMPDIR': r + '/tmp'})
        for k, v in over.items():
            if v is None:
                e.pop(k, None)
            else:
                e[k] = v
        return e

    def child(self, *argv: str, env: Optional[Mapping[str, str]] = None,
              script: Optional[str] = None, merge_stderr: bool = False,
              cwd: Optional[str] = None) -> subprocess.CompletedProcess:
        e = self.env(**(env or {}))
        cmd = [sys.executable, '-I', '-B', '-X', 'utf8', script or self.script_dir + '/resync.py'] + list(argv)
        return subprocess.run(cmd, env=e, cwd=cwd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE)

    def run(self, *argv: str, env: Optional[Mapping[str, str]] = None) -> Tuple[int, str, str]:
        """cli() in-process on a clean environment: (exit code, stdout, stderr), each stream its
        own, both in the form main() gives them (UTF-8, LF)."""
        streams = [io.TextIOWrapper(io.BytesIO(), encoding='utf-8', errors='surrogateescape',
                                    newline='\n', write_through=True) for _ in range(2)]
        saved = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = streams
        try:
            rc = self.eng.cli(list(argv), self.env(**(env or {})), self.no_engine)
        finally:
            sys.stdout, sys.stderr = saved
        return rc, streams[0].buffer.getvalue().decode('utf-8', 'surrogateescape'), \
            streams[1].buffer.getvalue().decode('utf-8', 'surrogateescape')

    def target(self, rel: str, manifest: str, marketplaces: Optional[str] = None,
               lock: Optional[str] = None) -> str:
        """A target at <root>/<rel> with the fleet files given as LF text; the manifest and the lock
        start with the format line. Returns the root as the fixture spells it, not canonical."""
        self.write(rel + '/fleet/manifest.tsv', (self.eng.FORMAT_LINE + '\n' + manifest).encode('utf-8'))
        if marketplaces is not None:
            self.write(rel + '/fleet/marketplaces.tsv', marketplaces.encode('utf-8'))
        if lock is not None:
            self.write(rel + '/fleet/lock.tsv', (self.eng.FORMAT_LINE + '\n' + lock).encode('utf-8'))
        return self.path(rel)

    def path(self, rel: str) -> str:
        return self.root + '/' + rel

    def mkdir(self, rel: str) -> str:
        p = self.path(rel)
        os.makedirs(self.eng.fs(p), exist_ok=True)
        return p

    def write(self, rel: str, data: bytes) -> str:
        p = self.path(rel)
        os.makedirs(self.eng.fs(self.eng.posix_dirname(p)), exist_ok=True)
        with open(self.eng.fs(p), 'wb') as fh:
            fh.write(data)
        return p


def engine_files(ctx) -> Dict[str, bytes]:
    """The files of the engine by their path under scripts/: the entry point, this file and the package."""
    package = sorted(n for n in os.listdir(ctx.eng.fs(ctx.script_dir + '/resync_engine')) if n.endswith('.py'))
    return {name: file_bytes(ctx.eng, ctx.script_dir + '/' + name)
            for name in ['resync.py', 'resync_selftest.py'] + ['resync_engine/' + n for n in package]}


# --- the inventory hash, which --migrate compares against the old baselines -------------------
def t_tree_hash(ctx):
    eng = ctx.eng
    up = eng.posix_dirname(ctx.write('up/demo/SKILL.md', b'---\nname: demo\n---\nnew\n'))
    live = eng.posix_dirname(ctx.write('skills/demo/SKILL.md', b'---\nname: demo\n---\nnew\n'))
    check(eng.inventory_hash(up) == eng.inventory_hash(up), 'tree hash not stable')
    ctx.write('up/demo/extra.md', b'x\n')
    check(eng.inventory_hash(up) != eng.inventory_hash(live), 'tree hash blind to an added file')
    os.remove(eng.fs(up + '/extra.md'))
    ctx.write('hlf/SKILL.md', b'a\nb\n')
    ctx.write('hcrlf/SKILL.md', b'a\r\nb\r\n')
    check(eng.inventory_hash(ctx.path('hlf')) == eng.inventory_hash(ctx.path('hcrlf')),
          'tree hash differs between LF and CRLF text')
    ctx.write('hlf/bin', b'x\0\n')
    ctx.write('hcrlf/bin', b'x\0\r\n')
    check(eng.inventory_hash(ctx.path('hlf')) != eng.inventory_hash(ctx.path('hcrlf')),
          'tree hash folded CRLF inside a binary file')


def t_path_helpers(ctx):
    eng = ctx.eng
    for arg, want in (('a/skills/', 'a'), ('skills', '.'), ('/x', '/'), ('C:/skills', 'C:')):
        got = eng.posix_dirname(arg)
        check(got == want, 'posix_dirname(%r) gave %r, not %r' % (arg, got, want))
    if os.name == 'nt':
        cases = ((eng.slash, 'C:\\a\\b', 'C:/a/b'),
                 (eng.fs, 'C:/a/b', '\\\\?\\C:\\a\\b'),
                 (eng.fs, '//srv/sh/x', '\\\\?\\UNC\\srv\\sh\\x'))
    else:
        cases = ((eng.slash, 'a\\b', 'a\\b'), (eng.fs, 'a/b', 'a/b'))
    for fn, arg, want in cases:
        got = fn(arg)
        check(got == want, '%s(%r) gave %r, not %r' % (fn.__name__, arg, got, want))


def t_rename_refuses_existing(ctx):
    eng = ctx.eng
    a = eng.posix_dirname(ctx.write('ren/a/file', b'x\n'))
    b = ctx.mkdir('ren/b')
    msg = eng.rename_dir(a, b)
    check(msg is not None and msg.endswith('File exists'),
          'rename onto an empty directory not refused (%r)' % (msg,))
    check(os.path.isdir(eng.fs(a)), 'refused rename moved the source')
    c = ctx.path('ren/c')
    msg = eng.rename_dir(a, c)
    check(msg is None and os.path.isfile(eng.fs(c + '/file')) and not os.path.lexists(eng.fs(a)),
          'rename to an absent destination failed (%r)' % (msg,))


# --- fixture repositories -----------------------------------------------------------------------------
def make_repo(ctx, rel: str, files: Mapping[str, bytes], message: str = 'v1') -> str:
    """git init -q -b main and one commit: the local repo a git+ row tracks. <rel> is under the
    fixture root; the files are under the repo. Returns the repo path."""
    repo = ctx.mkdir(rel)
    ctx.eng.git(['init', '-q', '-b', 'main', repo], capture=True, merge_stderr=True)
    commit_files(ctx, rel, files, message)
    return repo


def commit_files(ctx, rel: str, files: Mapping[str, bytes], message: str) -> None:
    """git add -A && git commit, the identity on the command line: no global setting is needed."""
    eng = ctx.eng
    for name, data in files.items():
        ctx.write(rel + '/' + name, data)
    repo = ctx.path(rel)
    # The user's global configuration still applies to the commit: a commit.gpgsign=true or a
    # core.hooksPath with a pre-commit hook would fail every fixture that commits. Both are pinned
    # off here, as the engine pins its own git configuration.
    for args in (['add', '-A'],
                 ['-c', 'user.email=t@t', '-c', 'user.name=t', '-c', 'commit.gpgsign=false',
                  '-c', 'core.hooksPath=' + ctx.path('no-hooks'), 'commit', '-qm', message]):
        p = eng.git(['-C', repo] + args, capture=True, merge_stderr=True)
        check(p.returncode == 0, 'fixture: git %s failed in %s:\n%s'
              % (args[0], repo, p.stdout.decode('utf-8', 'replace')))


# The launcher is a cmd script: only Windows runs it. A copy under a path with a space and a
# non-ASCII segment, started from another working directory, proves that %~dp0 and the quoting hold.
def t_cmd_launcher(ctx):
    if os.name != 'nt':
        return
    eng = ctx.eng
    src = ctx.script_dir
    if not os.path.isfile(eng.fs(src + '/resync.cmd')):
        raise SelfTestFail('resync.cmd lost the engine exit code (file missing)')
    tree = ctx.write('cmdl/tree/SKILL.md', b'---\nname: demo\n---\nbody\n')
    tree = eng.posix_dirname(tree)
    want = eng.tree_hash(tree)
    copy = ctx.mkdir('cmdl/lau ncher Nicolò')
    for name, data in engine_files(ctx).items():
        put(eng, copy + '/' + name, data)
    # The engine installs the launcher with the LF of the git object, where a checkout gives CRLF.
    lf = ctx.mkdir('cmdl/lf')
    for name, data in engine_files(ctx).items():
        put(eng, lf + '/' + name, data)
    text = file_bytes(eng, src + '/resync.cmd').replace(b'\r\n', b'\n')
    put(eng, copy + '/resync.cmd', text.replace(b'\n', b'\r\n'))
    put(eng, lf + '/resync.cmd', text)
    cwd = ctx.mkdir('cmdl/elsewhere')
    # Windows looks for a program in the current directory before PATH, and that can be a clone
    # nobody checked. A program with the name of a Python or of git there must not run: a script
    # that leaves a mark, and a program of the system that is not git. cmd carries the call :probe of
    # the launcher over to the script, which therefore needs that label.
    marker = cwd + '/marker'
    for name in ('python3.bat', 'python.bat', 'py.bat'):
        put(eng, cwd + '/' + name, b':probe\r\n@echo ran>marker\r\n@exit /b 0\r\n')
    shutil.copy(os.path.join(os.environ['SystemRoot'], 'System32', 'whoami.exe'), eng.fs(cwd + '/git.exe'))
    # The session that runs the self-test can have the variable already.
    env = ctx.env(NODEFAULTCURRENTDIRECTORYINEXEPATH=None)
    direct = ctx.child('--hash', tree, cwd=cwd, env={'NODEFAULTCURRENTDIRECTORYINEXEPATH': None})
    check(direct.returncode == 0 and direct.stdout.decode('utf-8').strip() == want,
          'resync.py ran the git.exe of the current directory: exit %d, stderr %r' % (direct.returncode, direct.stderr))
    for launcher in (src + '/resync.cmd', copy + '/resync.cmd', lf + '/resync.cmd'):
        exe = launcher.replace('/', '\\')
        bogus = subprocess.run(['cmd', '/c', exe, '--bogus'], cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
        check(not os.path.lexists(eng.fs(marker)), 'resync.cmd ran a program of the current directory')
        check(bogus.returncode == 2, 'resync.cmd lost the engine exit code')
        got = subprocess.run(['cmd', '/c', exe, '--hash', tree.replace('/', '\\')], cwd=cwd, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        check(got.returncode == 0 and got.stdout.decode('utf-8').strip() == want,
              'resync.cmd output differs')


# The launcher is a POSIX sh script that only finds a Python 3.8+ and exec's the engine (ADR-012),
# so any sh runs it: dash, bash in POSIX mode. A copy under a path with a space and a non-ASCII
# segment, started from another working directory, proves that $(dirname "$0") and the quoting
# hold. Where no sh is on PATH, there is nothing to run.
def t_sh_launcher(ctx):
    sh = shutil.which('sh')
    if sh is None:
        return
    eng = ctx.eng
    src = ctx.script_dir
    if not os.path.isfile(eng.fs(src + '/resync.sh')):
        raise SelfTestFail('resync.sh lost the engine exit code (file missing)')
    tree = ctx.write('shl/tree/SKILL.md', b'---\nname: demo\n---\nbody\n')
    tree = eng.posix_dirname(tree)
    want = eng.tree_hash(tree)
    copy = ctx.mkdir('shl/lau ncher Nicolò')
    shutil.copy(eng.fs(src + '/resync.sh'), eng.fs(copy + '/resync.sh'))
    for name, data in engine_files(ctx).items():
        put(eng, copy + '/' + name, data)
    cwd = ctx.mkdir('shl/elsewhere')
    env = ctx.env()
    for launcher in (src + '/resync.sh', copy + '/resync.sh'):
        bogus = subprocess.run([sh, launcher, '--bogus'], cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
        check(bogus.returncode == 2, 'resync.sh lost the engine exit code')
        got = subprocess.run([sh, launcher, '--hash', tree], cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        check(got.returncode == 0 and got.stdout.decode('utf-8').strip() == want,
              'resync.sh output differs')


# --- S3: fleet files, the fleet tree hash and the regime line --------------------------------------
def fleet_error(eng, path: str, need_format: bool = True) -> str:
    """read_fleet_file's refusal, or '' when the file is accepted."""
    try:
        eng.read_fleet_file(path, need_format)
    except eng.FleetError as e:
        return str(e)
    return ''


def t_fleet_file_rules(ctx):
    # §3.2: CRLF and LF both read, comments and empty lines skipped, the format line first, the
    # write LF only.
    eng = ctx.eng
    p = ctx.write('ff/manifest.tsv',
                  b'# format 1\r\n# a comment\r\n\r\nname\tplugin@m\tskills/x\tskills/x\r\n'
                  b'other\tplugin@m\tp2\treferences\n')
    rows = eng.read_fleet_file(p, True)
    check(rows == [(4, ['name', 'plugin@m', 'skills/x', 'skills/x']),
                   (5, ['other', 'plugin@m', 'p2', 'references'])],
          'read_fleet_file misread a CRLF file: %r' % (rows,))
    fmt2 = ctx.write('ff/fmt2.tsv', b'# format 2\na\tb\n')
    got = fleet_error(eng, fmt2)
    check(got == '%s: format 2 is not known (this engine reads format 1)' % fmt2,
          'format 2 refusal wrong: %r' % got)
    nofmt = ctx.write('ff/nofmt.tsv', b'a\tb\tc\td\n')
    got = fleet_error(eng, nofmt)
    check(got == '%s: line 1 must be "# format 1"' % nofmt,
          'missing format line refusal wrong: %r' % got)
    bad = ctx.write('ff/bad.tsv', b'# format 1\na\tb\tc\td\n\xff\xfe\n')
    got = fleet_error(eng, bad)
    check(got == '%s: line 3: not UTF-8' % bad, 'non-UTF-8 refusal wrong: %r' % got)
    out = ctx.path('ff/out.tsv')
    eng.write_fleet_file(out, ['# format 1', 'a\tb'])
    with open(eng.fs(out), 'rb') as fh:
        raw = fh.read()
    check(raw == b'# format 1\na\tb\n', 'write_fleet_file did not write LF lines: %r' % raw)


def t_manifest_refusals(ctx):
    # §3.3 without the link rules: every refused case names its line. The accepted shapes parse,
    # with '-' expanded, the regime defaulted, and an scp-like git source split on its last @.
    eng = ctx.eng

    def row(name, source, path, dest, regime=None):
        f = [name, source, path, dest] + ([regime] if regime is not None else [])
        return ('\t'.join(f) + '\n').encode('utf-8')

    def manifest(*rows):
        return b'# format 1\n' + b''.join(rows)

    def refused(data, line, label):
        p = ctx.write('mf/case.tsv', data)
        try:
            eng.parse_manifest(p)
            got = ''
        except eng.FleetError as e:
            got = str(e)
        check(got.startswith('%s: line %d: ' % (p, line)),
              '%s: no refusal at line %d: %r' % (label, line, got))

    refused(manifest(row('a/b', 'p@m', 'skills/x', 'skills/x')), 2, 'name with /')
    refused(manifest(row('a.', 'p@m', 'skills/x', 'skills/x')), 2, 'name ending in .')
    refused(manifest(row('CON', 'p@m', 'skills/x', 'skills/x')), 2, 'reserved CON')
    refused(manifest(row('com1.md', 'p@m', 'skills/x', 'skills/x')), 2, 'reserved com1.md')
    refused(manifest(row('Foo', 'p@m', 'skills/x', 'skills/x'),
                     row('foo', 'p@m', 'skills/y', 'skills/y')), 3, 'case-duplicate name')
    refused(manifest(row('a', 'p@m', 'a/../b', 'skills/x')), 2, 'path with ..')
    refused(manifest(row('a', 'p@m', '/x', 'skills/x')), 2, 'absolute path')
    refused(manifest(row('a', 'p@m', 'skills/x', 'fleet')), 2, 'dest fleet')
    refused(manifest(row('a', 'p@m', 'skills/x', 'FLEET/x')), 2, 'dest FLEET/x')
    refused(manifest(row('a', 'p@m', 'skills/x', 'skills')), 2, 'dest skills')
    refused(manifest(row('a', 'p@m', 'skills/x', 'agents')), 2, 'dest agents')
    refused(manifest(row('a', 'p@m', 'skills/x', 'hooks')), 2, 'dest hooks')
    refused(manifest(row('a', 'p@m', 'skills/x', 'settings.json')), 2, 'dest settings.json')
    refused(manifest(row('a', 'p@m', 'skills/x', 'skills/a/b')), 2, 'dest skills/a/b')
    refused(manifest(row('a', 'p@m', 'skills/x', 'agents/x.txt')), 2, 'dest agents/x.txt')
    refused(manifest(row('a', 'p@m', 'skills/x', 'references/a:b')), 2, 'dest references/a:b')
    refused(manifest(row('a', 'p@m', 'skills/x', 'skills/x.')), 2, 'dest skills/x.')
    refused(manifest(row('a', 'p@m', 'r', 'references'),
                     row('b', 'p@m', 'r/sub', 'references/sub')), 3, 'dest containment')
    refused(manifest(row('a', 'p@m', 'skills/x', 'skills/X'),
                     row('b', 'p@m', 'skills/y', 'skills/x')), 3, 'case-equal dest')
    refused(manifest(row('a', 'p@m', 'skills/x', 'skills/x', 'manual')), 2, 'regime manual')
    refused(manifest(row('a', 'npm:x', 'skills/x', 'skills/x')), 2, 'source npm:x')
    refused(manifest(row('a', 'git+http://h/x@main', 'skills/x', 'skills/x')), 2, 'git+ over http')
    refused(manifest(row('a\\b', 'p@m', 'skills/x', 'skills/x')), 2, 'name with backslash (D8)')

    p = ctx.write('mf/ok.tsv', manifest(
        row('alpha', 'p@m', 'skills/x', 'skills/x'),
        row('beta', 'p@m', 'upstream/path', '-'),
        row('gamma', 'git+git@host:a/b@main', 'agents/a.md', 'agents/a.md'),
        row('delta', 'p@m', 'rules/r.md', 'rules/r.md'),
        row('eps', 'p@m', 'refs', 'references')))
    rows = eng.parse_manifest(p)
    by = {r.name: r for r in rows}
    check([r.name for r in rows] == ['alpha', 'beta', 'gamma', 'delta', 'eps'],
          'parse_manifest lost or reordered rows: %r' % ([r.name for r in rows],))
    check(by['beta'].dest == 'skills/beta', "dest '-' not expanded to skills/<name>")
    check(by['alpha'].regime == 'upstream' and by['alpha'].expect_kind == 'dir',
          'a skills row did not parse to dir/upstream')
    check(by['gamma'].expect_kind == 'file' and by['delta'].expect_kind == 'file',
          'an agents or rules row is not a file row')
    check(by['eps'].expect_kind == 'any' and by['eps'].line == 6,
          'a references row is not an any row, or its line is wrong')
    empty = eng.parse_manifest(ctx.write('mf/ok3.tsv',
                                         manifest(row('eta', 'p@m', 'skills/e', 'skills/e', ''))))
    check(empty[0].regime == 'upstream', 'an empty regime column did not default to upstream')
    deep = eng.parse_manifest(ctx.write('mf/ok2.tsv',
                                        manifest(row('zeta', 'p@m', 'refs/deep', 'references/a/b'))))
    check(deep[0].expect_kind == 'any' and deep[0].dest == 'references/a/b',
          'a references/a/b row was refused')


def t_lock_roundtrip(ctx):
    # write_lock then read_lock round-trips, sorted by name; the shape refusals name their line.
    eng = ctx.eng
    ctx.mkdir('lr')    # the engine rewrites a fleet file, it does not create its directory
    p = ctx.path('lr/lock.tsv')
    eng.write_lock(p, [
        eng.LockLine(name='b-row', dest='skills/b', url='https://example/b', commit='cafe1234',
                     path='skills/b', tree='2222222222222222'),
        eng.LockLine(name='a', dest='references', url='-', commit='-', path='references/x',
                     tree='1111111111111111')])
    got = eng.read_lock(p)
    check(list(got.keys()) == ['a', 'b-row'], 'read_lock keys not sorted by name: %r' % list(got))
    check(got['a'] == eng.LockLine(name='a', dest='references', url='-', commit='-',
                                   path='references/x', tree='1111111111111111')
          and got['b-row'].commit == 'cafe1234', 'a lock line did not round-trip')
    with open(eng.fs(p), 'rb') as fh:
        raw = fh.read()
    check(raw.startswith(b'# format 1\n') and raw.endswith(b'\n') and b'\r' not in raw,
          'write_lock output is not LF format-1: %r' % raw)
    check(eng.read_lock(ctx.path('lr/absent.tsv')) == {}, 'a missing lock did not read as empty')
    short = ctx.write('lr/short.tsv', b'# format 1\na\td\tu\tc\tp\n')
    try:
        eng.read_lock(short)
        got = ''
    except eng.FleetError as e:
        got = str(e)
    check(got.startswith('%s: line 2: ' % short),
          'a 5-column lock line was not refused at its line: %r' % got)
    twice = ctx.write('lr/twice.tsv',
                      b'# format 1\na\tskills/a\tu\t-\tp\tt\nb\tskills/b\tu\t-\tp\tt\na\tskills/a2\tu\t-\tp\tt2\n')
    try:
        eng.read_lock(twice)
        got = ''
    except eng.FleetError as e:
        got = str(e)
    check(got.startswith('%s: line 4: ' % twice),
          'a repeated lock name was not refused at its line: %r' % got)


def t_lock_refusals(ctx):
    # ADR-014: a committed lock is not trusted. Its name is a file name of fleet/patches/, its dest
    # is a path that --apply can move, and its commit reaches git: each one follows the rules of the
    # manifest, and a commit is - or a hex id. What the engine writes stays readable: the commit -,
    # the URL -, a path that starts with ./ (a migrated row).
    eng = ctx.eng
    good = ('demo', 'skills/demo', 'u', 'a' * 40, 'skills/demo', 't')

    def refusal(data):
        p = ctx.write('lx/lock.tsv', ('# format 1\n' + data).encode('utf-8'))
        try:
            eng.read_lock(p)
            return ''
        except eng.FleetError as e:
            check(str(e).startswith(p + ': line 3: '), 'a refused lock line is not named: %r' % str(e))
            return str(e)[len(p) + 10:]

    def line(**over):
        f = dict(zip(('name', 'dest', 'url', 'commit', 'path', 'tree'), good), **over)
        return '# a comment\n' + '\t'.join(f.values()) + '\n'

    for over in ({}, {'commit': '-'}, {'url': '-'}, {'path': './plugins/x/skills/demo'}, {'dest': 'references'},
                 {'dest': 'agents/a.md'}, {'dest': 'references/a/b.md'}, {'name': 'A.b_c-1'}):
        check(refusal(line(**over)) == '', 'a lock line of the engine is refused: %r' % (over,))
    for over, text in (({'dest': '../x'}, 'dest is not skills/<x>'), ({'dest': '../..'}, 'dest is not skills/<x>'),
                       ({'dest': '-'}, 'dest is not skills/<x>'), ({'dest': 'fleet'}, 'dest is the state directory'),
                       ({'dest': 'Fleet/patches'}, 'dest is the state directory'), ({'dest': 'settings.json'}, 'dest is a settings file'),
                       ({'dest': 'skills'}, 'dest is a container directory'), ({'dest': 'skills/..'}, 'dest is not skills/<one segment>'),
                       ({'dest': 'references/../../x'}, 'a dest under references'), ({'dest': '/etc'}, 'dest is not skills/<x>'),
                       ({'name': '../../../outside'}, 'name holds characters'), ({'name': 'a/b'}, 'name holds characters'),
                       ({'name': 'a.'}, 'name ends with'), ({'name': 'nul'}, 'name is a Windows reserved name'),
                       ({'commit': 'HEAD'}, 'commit is not'), ({'commit': '--output=x'}, 'commit is not'),
                       ({'commit': 'main'}, 'commit is not'), ({'commit': ''}, 'commit is not')):
        got = refusal(line(**over))
        check(got.startswith(text), 'a lock line with %r: %r, not %r' % (over, got, text))
    # The whole command: a directory beside the target stays where it is.
    root, repo = fleet_world(ctx, 'lx2', git_row(ctx, 'lx2', 'demo'))
    put(eng, ctx.path('lx2/precious/doc.txt'), b'mine')
    c1 = head(ctx, repo, 'main')
    write_lock(ctx, root, lock_text(ctx, 'lx2', [('demo', '../precious', 'skills/demo', c1)]))
    for argv in (('--plan',), ('--apply', '--plan-id', '0' * 16), ('--check',)):
        rc, out, err = ctx.run(*argv, '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('lx2/cache')})
        check(rc == 1 and err.startswith('resync: %s/fleet/lock.tsv: line 2: dest is not skills/<x>' % root),
              '%s with a lock line outside the target: exit %d, stderr %r' % (argv[0], rc, err))
    check(file_bytes(eng, ctx.path('lx2/precious/doc.txt')) == b'mine', 'the directory beside the target moved')


def t_move_from_a_link(ctx):
    # §3.3 Links, for the old dest of a move: a link there, or a parent that leaves the root, sends
    # the rename out of the target, so the row is a conflict. When the copy is at the new dest
    # already, the old one is not touched, and the move goes on.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'ml', git_row(ctx, 'ml', 'demo'))
    c1 = head(ctx, repo, 'main')
    outside = eng.posix_dirname(ctx.write('ml/outside/a/doc.txt', b'mine'))
    ctx.mkdir('ml/t/skills')
    if not directory_link(eng, outside, root + '/skills/old') or \
            not directory_link(eng, eng.posix_dirname(outside), root + '/references'):
        return
    for dest, text in (('skills/old', 'dest skills/old is a symbolic link or a junction'),
                       ('references/a', 'dest references/a leaves the target root through a link')):
        write_lock(ctx, root, lock_text(ctx, 'ml', [('demo', dest, 'skills/demo', c1)]))
        s = states(state_checker(ctx, 'ml', root))['demo']
        check((s.state, s.detail) == ('conflict', 'the lock line cannot move: ' + text),
              'a move from %s: %s - %s' % (dest, s.state, s.detail))
    # An orphaned line whose dest is a link: the plan does not read behind the link.
    write_lock(ctx, root, lock_text(ctx, 'ml', [('zz', 'skills/old', 'skills/demo', c1)]))
    item = item_of(plan_json(ctx, 'ml', root), 'zz')
    check(item['action'] == 'unlock' and item['live'] is None, 'the plan read behind a link: %r' % (item,))
    install(ctx, 'ml', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'ml', [('demo', 'skills/old', 'skills/demo', c1)]))
    plan = plan_json(ctx, 'ml', root)
    check('| demo | move | %s | %s skills/old → %s skills/demo |' % (eng.canonical_url(repo), c1[:7], c1[:7]) in plan['table'],
          'the table does not show where the move comes from:\n%s' % plan['table'])
    rc, out, err = apply_run(ctx, 'ml', root, plan['plan_id'])
    check(rc == 0 and '  demo: move done\n' in out and os.path.lexists(eng.fs(root + '/skills/old'))
          and file_bytes(eng, outside + '/doc.txt') == b'mine', 'a lock-only move: exit %d, %r %r' % (rc, out[:200], err))


def t_tree_hash_rules(ctx):
    # §3.5: the walk order, the hand-built sum, the ignored files, the CRLF fold, file rows, a
    # non-UTF-8 name on POSIX, and the agreement with the inventory hash on a clean tree (§18).
    eng = ctx.eng
    ctx.write('th1/z.md', b'z\n')
    ctx.write('th1/a/x.md', b'a\n')
    entries = eng.read_disk(ctx.path('th1'))
    check(eng.tree_hash(ctx.path('th1')) == eng.hash_entries(list(reversed(entries))),
          '(a) the tree hash depends on the entry order')
    h = hashlib.sha256()
    h.update(b'z.md\0z\n\0')
    h.update(b'a/x.md\0a\n\0')
    check(eng.tree_hash(ctx.path('th1')) == h.hexdigest()[:16],
          '(b) the tree hash is not the files-then-directories walk sum')
    check(eng.tree_hash(ctx.path('th1')) == eng.inventory_hash(ctx.path('th1')),
          '(g) tree_hash and inventory_hash disagree on a tree with no ignored file')
    base = eng.tree_hash(ctx.path('th1'))
    inv = eng.inventory_hash(ctx.path('th1'))
    ctx.write('th1/__pycache__/m.pyc', b'\0pyc')
    check(eng.tree_hash(ctx.path('th1')) == base and eng.inventory_hash(ctx.path('th1')) != inv,
          '(c) __pycache__ not ignored by tree_hash, or missed by inventory_hash')
    ctx.write('th1/sub/.DS_Store', b'ds')
    check(eng.tree_hash(ctx.path('th1')) == base and eng.inventory_hash(ctx.path('th1')) != inv,
          '(c) .DS_Store not ignored by tree_hash, or missed by inventory_hash')
    ctx.write('th1/Thumbs.db', b'th')
    check(eng.tree_hash(ctx.path('th1')) == base and eng.inventory_hash(ctx.path('th1')) != inv,
          '(c) Thumbs.db not ignored by tree_hash, or missed by inventory_hash')
    ctx.write('th4/lf/f.md', b'a\nb\n')
    ctx.write('th4/crlf/f.md', b'a\r\nb\r\n')
    check(eng.tree_hash(ctx.path('th4/lf')) == eng.tree_hash(ctx.path('th4/crlf')),
          '(d) LF and CRLF text hash differently')
    ctx.write('th4/lf/bin', b'x\0\n')
    ctx.write('th4/crlf/bin', b'x\0\r\n')
    check(eng.tree_hash(ctx.path('th4/lf')) != eng.tree_hash(ctx.path('th4/crlf')),
          '(d) the tree hash folded CRLF inside a binary file')
    ctx.write('th5/copy/SKILL.md', b'body\n')
    ctx.write('th5/one.md', b'body\n')
    check(eng.tree_hash(ctx.path('th5/one.md'), name='SKILL.md') == eng.tree_hash(ctx.path('th5/copy')),
          '(e) a file row does not hash as a tree of one SKILL.md')
    if os.name != 'nt':
        # APFS refuses a file name that is not UTF-8 at the creation (EILSEQ); the legs whose
        # filesystem takes the byte keep the pin, macOS skips the case.
        try:
            ctx.write('th6/bad\udcff.md', b'x\n')
        except OSError:
            return
        check(eng.tree_hash(ctx.path('th6')) != '', '(f) a non-UTF-8 file name raised')


def t_regime_line(ctx):
    # §3.7 and P4: the flag test is frontmatter-scoped, any case, quoted, with a comment; the
    # write takes the closing fence's line end; off drops every regime line.
    eng = ctx.eng
    for line in (b'disable-model-invocation: TRUE', b'disable-model-invocation: "true"',
                 b"disable-model-invocation: 'True'", b'disable-model-invocation: true  # slash only'):
        check(eng.regime_flag(b'---\nname: x\n' + line + b'\n---\nbody\n'),
              'regime_flag is false for %r' % line)
    check(not eng.regime_flag(b'---\nname: x\ndisable-model-invocation: false\n---\nbody\n'),
          'regime_flag is true for false')
    check(not eng.regime_flag(b'---\nname: x\n---\nbody\ndisable-model-invocation: true\n'),
          'regime_flag took a body line')
    check(not eng.regime_flag(b'no frontmatter\n'), 'regime_flag is true without frontmatter')
    got = eng.set_flag(b'---\r\nname: x\r\n---\r\nbody\r\n', True)
    check(got == b'---\r\nname: x\r\ndisable-model-invocation: true\r\n---\r\nbody\r\n',
          'set_flag wrote %r' % (got,))
    two = b'---\ndisable-model-invocation: TRUE\ndisable-model-invocation: true\nname: x\n---\nbody\n'
    got = eng.set_flag(two, False)
    check(got == b'---\nname: x\n---\nbody\n', 'set_flag(off) left %r' % (got,))
    check(eng.set_flag(b'plain\n', True) is None, 'set_flag invented a frontmatter')


def t_d3_one_fence_rule(ctx):
    # D3: one fence rule - frontmatter starts on line 1. A flag under a fence in the body is not
    # the regime.
    eng = ctx.eng
    data = b'intro\n---\ndisable-model-invocation: true\n---\n'
    check(eng.frontmatter(data) is None, 'frontmatter taken from a fence in the body (D3)')
    check(not eng.regime_flag(data), 'a flag under a body fence read as the regime (D3)')


# --- S3: targets, the fleet loader and the command line -------------------------------------------
# A root the engine gives back is a canonical real path. The scratch root is an 8.3 path on
# Windows and realpath expands it, so an expected root goes through eng.canonical_path too.
def t_usage_exit_codes(ctx):
    # §7: wrong usage prints USAGE on stdout and exits 2 with nothing on stderr; no argument, ''
    # and the two help forms print it and exit 0. The command is the first argument and the only
    # one; an option the command does not take, a value-less option and a command whose task has
    # not landed are wrong usage.
    want = ctx.eng.USAGE + '\n'
    for argv, rc in ([[], 0], [[''], 0], [['--help'], 0], [['-h'], 0],
                     [['--bogus'], 2], [['--hash'], 2], [['--hash', 'a', 'b'], 2],
                     [['--self-test', '--hash'], 2], [['--all', '--hash', 'x'], 2],
                     [['--target'], 2]):
        got_rc, out, err = ctx.run(*argv)
        check(got_rc == rc and out == want and err == '',
              'usage for %r: exit %d, stdout %r, stderr %r (want exit %d and USAGE on stdout)'
              % (argv, got_rc, out, err, rc))
    # The parser's own rules, in-process: no landed command reaches them through cli() yet.
    parse = ctx.eng.parse_args
    for argv in (['--hash', 'x', '--all'], ['--check', '--all', '--target', 'x'],
                 ['--check', '--all', '--format', 'json'], ['--status', '--self-copy-of', 'd'],
                 ['--apply'], ['--plan', '--format', 'yaml']):
        check(parse(argv) is None, 'parse_args accepted %r' % (argv,))
    a = parse(['--check', '--all'])
    check(a is not None and a.all and a.command == '--check', 'parse_args refused --check --all')
    a = parse(['--hash', 'x', '--target', 't'])
    check(a is not None and a.names == ['x'] and a.target == 't', 'parse_args misread --hash x --target t')
    a = parse(['--apply', '--plan-id', 'id', '--install', 'a', 'b'])
    check(a is not None and a.plan_id == 'id' and a.install and a.names == ['a', 'b'],
          'parse_args misread an --apply command line')
    check('--target <path>|user' in ctx.eng.USAGE, 'USAGE does not name --target <path>|user')


def t_select_target(ctx):
    # §4 rules 1 to 4, the three kinds, the refusals, and the commands that need no target (P7).
    eng = ctx.eng
    manifest = 'a\tp@m\tskills/a\t-\n'

    def select(argv, script_dir=None, **over):
        """select_target on a parsed argv: (target, ''), or (None, the refusal)."""
        args = eng.parse_args(list(argv))
        check(args is not None, 'parse_args refused %r' % (argv,))
        try:
            return eng.select_target(args, ctx.env(**over), script_dir or ctx.no_engine), ''
        except eng.FleetError as e:
            return None, str(e)

    # 1: a relative --target is made absolute against the working directory (the plain path: a
    # working directory in fs() form would put the extended-length prefix into the result).
    proj = eng.canonical_path(ctx.target('sel/proj/.claude', manifest))
    old = os.getcwd()
    os.chdir(ctx.path('sel'))
    try:
        t, err = select(['--status', '--target', 'proj/.claude'])
    finally:
        os.chdir(old)
    check(err == '' and t is not None and (t.root, t.kind) == (proj, 'project'),
          'a relative --target did not give the project target: %r %r' % (t, err))
    # 2: --target user is CLAUDE_CONFIG_DIR, else <home>/.claude, else refused.
    user = eng.canonical_path(ctx.target('sel/user', manifest))
    t, err = select(['--status', '--target', 'user'], CLAUDE_CONFIG_DIR=user)
    check(err == '' and t is not None and (t.root, t.kind) == (user, 'user'),
          '--target user did not follow CLAUDE_CONFIG_DIR: %r %r' % (t, err))
    ctx.target('sel/home/.claude', manifest)
    t, err = select(['--status', '--target', 'user'], CLAUDE_CONFIG_DIR=None,
                    **{HOME_VAR: ctx.path('sel/home')})
    check(err == '' and t is not None and t.root == eng.canonical_path(ctx.path('sel/home/.claude'))
          and t.kind == 'user', '--target user did not follow %s: %r %r' % (HOME_VAR, t, err))
    t, err = select(['--status', '--target', 'user'], CLAUDE_CONFIG_DIR=None, USERPROFILE=None, HOME=None)
    check(t is None and err == 'no user target: set CLAUDE_CONFIG_DIR or ' + HOME_VAR,
          '--target user with no variable was not refused: %r %r' % (t, err))
    # The user target named by path is still kind user.
    t, err = select(['--status', '--target', user], CLAUDE_CONFIG_DIR=user)
    check(err == '' and t is not None and t.kind == 'user', 'the user target named by path is not kind user: %r' % (t,))
    # 3: no --target, the engine at <root>/skills/skills-resync/scripts and <root> a target.
    inst = eng.canonical_path(ctx.target('sel/inst', manifest))
    t, err = select(['--status'], script_dir=inst + '/skills/skills-resync/scripts')
    check(err == '' and t is not None and (t.root, t.kind) == (inst, 'folder'),
          'an installed engine did not select its own root: %r %r' % (t, err))
    empty = eng.canonical_path(ctx.mkdir('sel/empty'))
    t, err = select(['--status'], script_dir=empty + '/skills/skills-resync/scripts')
    check(t is None and err == 'no target: pass --target <path> or --target user',
          'a root with no manifest was selected: %r %r' % (t, err))
    # 4: no --target and the engine outside every target, which is what Ctx.run hands cli().
    t, err = select(['--status'])
    check(t is None and err == 'no target: pass --target <path> or --target user',
          'an engine outside a target selected one: %r %r' % (t, err))
    kit = eng.canonical_path(ctx.target('sel/kit', manifest))
    t, err = select(['--status', '--target', kit])
    check(err == '' and t is not None and (t.root, t.kind) == (kit, 'folder'),
          'a kit folder is not kind folder: %r %r' % (t, err))
    # Refusals: a missing root (--init alone creates it, P10), and a directory that is not a target.
    nowhere = eng.canonical_path(ctx.path('sel/nowhere'))
    plain = eng.canonical_path(ctx.mkdir('sel/plain'))

    def refuse(cmd, root):
        """select_target for one --target given straight to Args: --migrate has no parser row
        yet, and --init needs --from there."""
        try:
            return eng.select_target(eng.Args(command=cmd, target=root), ctx.env(), ctx.no_engine), ''
        except eng.FleetError as e:
            return None, str(e)

    for cmd in ('--status', '--migrate'):
        t, err = refuse(cmd, nowhere)
        check(t is None and err == nowhere + ' does not exist', '%s accepted a missing root: %r %r' % (cmd, t, err))
    t, err = select(['--status', '--target', plain])
    check(t is None and err == 'not a target: %s has no fleet/manifest.tsv' % plain,
          'a directory that is not a target was accepted: %r %r' % (t, err))
    for cmd in ('--init', '--migrate', '--clean', '--hash', '--self-test'):
        t, err = refuse(cmd, plain)
        check(err == '' and t is not None and t.root == plain,
              '%s refused a directory that is not a target: %r' % (cmd, err))
    t, err = refuse('--init', nowhere)
    check(err == '' and t is not None and t.root == nowhere, '--init refused a missing root (P10): %r' % (err,))
    # P7: the commands that need no target choose none without --target.
    for argv in (['--hash', 'x'], ['--self-test'], ['--targets'], ['--forget', 'x']):
        t, err = select(argv)
        check(err == '' and t is None, '%r chose a target with no --target: %r %r' % (argv, t, err))


def t_target_canonical_case(ctx):
    # Review Focus 1: a target named in another case on a case-insensitive filesystem. The target
    # line shows the case the filesystem stores, so two spellings compare equal.
    eng = ctx.eng
    root = eng.canonical_path(ctx.target('case/Mixed-Case', 'a\tp@m\tskills/a\t-\n'))
    if not eng.case_insensitive(root):
        return
    swapped = eng.posix_dirname(root) + '/' + root.rpartition('/')[2].swapcase()
    check(swapped != root and os.path.isdir(eng.fs(swapped)), 'the swapped-case spelling is not the same directory')
    check(eng.canonical_path(swapped) == root, 'canonical_path kept the typed case: %r' % eng.canonical_path(swapped))
    t = eng.select_target(eng.parse_args(['--status', '--target', swapped]), ctx.env(), ctx.no_engine)
    check(t.root == root, 'select_target did not give the stored case: %r' % t.root)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        eng.Engine(ctx.env(), ctx.no_engine).target_line(t, json_mode=False)
    check(out.getvalue() == 'target: %s (folder)\n' % root,
          'the target line does not show the stored case: %r' % out.getvalue())


def t_target_line_choice(ctx):
    # P7 and P16: the target line is printed only when a target is chosen, as line 1 of stdout,
    # and on stderr under --format json, so stdout is exactly the plan.
    eng = ctx.eng
    tree = eng.posix_dirname(ctx.write('tl/tree/SKILL.md', b'---\nname: demo\n---\nbody\n'))
    t = eng.Target(root=eng.canonical_path(ctx.target('tl/t', 'a\tp@m\tskills/a\t-\n')), kind='folder')
    rc, out, err = ctx.run('--hash', tree)
    check(rc == 0 and out == eng.tree_hash(tree) + '\n' and err == '',
          '--hash with no --target printed a target line: %r %r' % (out, err))
    rc, out, err = ctx.run('--hash', tree, '--target', t.root)
    check(rc == 0 and out == 'target: %s (folder)\n%s\n' % (t.root, eng.tree_hash(tree)) and err == '',
          '--hash with --target did not print the target line first: %r %r' % (out, err))
    rc, out, err = ctx.run('--hash', ctx.path('tl/none'))
    check((rc, out, err) == (1, '', 'hash: %s does not exist\n' % ctx.path('tl/none')),
          '--hash of an absent path: exit %d, %r %r' % (rc, out, err))
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        eng.Engine(ctx.env(), ctx.no_engine).target_line(eng.Target(root=t.root, kind='user'), json_mode=True)
    check(out.getvalue() == '' and err.getvalue() == 'target: %s (user)\n' % t.root,
          'the target line under --format json is not on stderr alone: %r %r' % (out.getvalue(), err.getvalue()))


MOVED_TEXTS = (
    ('SKILLS_DIR', 'SKILLS_DIR is set - the engine no longer reads it; name the target with --target <path>, '
                   'then unset SKILLS_DIR'),
    ('INVENTORY', 'INVENTORY is set - the manifest is fleet/manifest.tsv in the target, and only --migrate '
                  'reads INVENTORY; unset it'),
    ('PATCHES', 'PATCHES is set - patches are in fleet/patches/ in the target, and only --migrate reads '
                'PATCHES; unset it'),
)


def t_moved_variables(ctx):
    # V1 and P8: the three moved variables stop every command but --migrate; the first of them in
    # the order SKILLS_DIR, INVENTORY, PATCHES speaks; an empty value is not set.
    eng = ctx.eng
    tree = eng.posix_dirname(ctx.write('mv/tree/SKILL.md', b'x\n'))
    for var, text in MOVED_TEXTS:
        rc, out, err = ctx.run('--hash', tree, env={var: 'x'})
        check(rc == 1 and out == '' and err == 'resync: %s\n' % text,
              '%s did not stop --hash with its text: exit %d, stdout %r, stderr %r' % (var, rc, out, err))
    rc, _, err = ctx.run('--hash', tree, env={'INVENTORY': 'x', 'PATCHES': 'y'})
    check(rc == 1 and err == 'resync: %s\n' % MOVED_TEXTS[1][1],
          'the first of INVENTORY and PATCHES did not speak: %r' % err)
    rc, out, err = ctx.run('--hash', tree, env={'SKILLS_DIR': ''})
    check(rc == 0 and out == eng.tree_hash(tree) + '\n' and err == '', 'an empty SKILLS_DIR stopped --hash: %r %r' % (out, err))
    check(eng.moved_variable({'SKILLS_DIR': 'x', 'INVENTORY': 'y'}, '--migrate') is None, '--migrate is stopped by a moved variable')
    check(not [v for v, _ in MOVED_TEXTS if v in ctx.env()], 'Ctx.env carries a moved variable')


def t_manifest_unknown_marketplace(ctx):
    # P18: a plugin@marketplace row whose marketplace the table does not name is refused at its
    # line, with the table absent as with another name in it. A git+ row needs no marketplace.
    eng = ctx.eng
    root = eng.canonical_path(ctx.target('um/t', 'a\tp@m\tskills/a\t-\nb\tgit+https://x/y@main\tskills/b\t-\n'))
    target = eng.Target(root=root, kind='folder')
    manifest = root + '/fleet/manifest.tsv'

    def refusal():
        try:
            eng.load_fleet(target)
            return ''
        except eng.FleetError as e:
            return str(e)

    got = refusal()
    check(got == '%s: line 2: marketplace m is not in marketplaces.tsv' % manifest,
          'an absent marketplaces.tsv did not refuse the plugin row at its line: %r' % got)
    ctx.write('um/t/fleet/marketplaces.tsv', b'other\thttps://x/o\tmain\n')
    got = refusal()
    check(got == '%s: line 2: marketplace m is not in marketplaces.tsv' % manifest,
          'a marketplace the table does not name was not refused at its line: %r' % got)
    ctx.write('um/t/fleet/marketplaces.tsv', b'm\thttps://x/m\tmain\n')
    fleet = eng.load_fleet(target)
    check([r.name for r in fleet.rows] == ['a', 'b'] and fleet.marketplaces == {'m': ('https://x/m', 'main')},
          'a named marketplace did not load: %r' % (fleet,))
    # Two lines for one name: the reader sees the first URL, and a table keeps one of them.
    ctx.write('um/t/fleet/marketplaces.tsv', b'm\thttps://x/m\tmain\n\nm\thttps://other/m\n')
    got = refusal()
    check(got == '%s/fleet/marketplaces.tsv: line 3: marketplace m is already in the table' % root,
          'a marketplace that is twice in the table was not refused at its line: %r' % got)


def directory_link(eng, target: str, path: str) -> bool:
    """A directory link at path to target: a symlink on POSIX, a junction (mklink /J) on Windows.
    False when the platform refuses to make it."""
    if os.name == 'nt':
        p = subprocess.run(['cmd', '/c', 'mklink', '/J', path.replace('/', '\\'), target.replace('/', '\\')],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return p.returncode == 0 and os.path.lexists(eng.fs(path))
    try:
        os.symlink(eng.fs(target), eng.fs(path), target_is_directory=True)
    except OSError:
        return False
    return True


def t_links_refused(ctx):
    # §3.3 Links: a dest is never a link; a container directory that is a link is refused in every
    # target but the user target, where it must sit on the device of fleet/; a parent under a
    # container directory that is a link leaves the root. A case the platform does not let the
    # fixture build is skipped.
    eng = ctx.eng

    def refusal(target):
        try:
            eng.load_fleet(target)
            return ''
        except eng.FleetError as e:
            return str(e)

    def target(rel, kind, manifest):
        # A marketplaces.tsv for the plugin rows, so that P18 does not refuse before the Links.
        return eng.Target(root=eng.canonical_path(ctx.target(rel, manifest, 'm\thttps://x/m\tmain\n')),
                          kind=kind)

    elsewhere = ctx.mkdir('lk/elsewhere/skills')
    container = 'a\tp@m\tskills/a\t-\n'
    project = target('lk/proj/.claude', 'project', container)
    if directory_link(eng, elsewhere, project.root + '/skills'):
        got = refusal(project)
        check(got == '%s: line 2: skills is a link: a container directory may be a link only in the user '
              'target, on the device of fleet/' % project.manifest_path,
              'a project target with a linked skills directory was not refused: %r' % got)
    user = target('lk/home/.claude', 'user', container)
    if directory_link(eng, elsewhere, user.root + '/skills'):
        check([r.name for r in eng.load_fleet(user).rows] == ['a'],
              'the user target refused a container directory link on the device of fleet/')
    dest = target('lk/dest/.claude', 'project', container)
    ctx.mkdir('lk/dest/.claude/skills')
    if directory_link(eng, ctx.mkdir('lk/other/a'), dest.root + '/skills/a'):
        got = refusal(dest)
        check(got == '%s: line 2: dest skills/a is a symbolic link or a junction' % dest.manifest_path,
              'a dest that is a link was not refused: %r' % got)
    deep = target('lk/deep/.claude', 'project', 'r\tp@m\trefs/sub\treferences/sub/x\n')
    if directory_link(eng, ctx.mkdir('lk/other/sub'), deep.root + '/references/sub'):
        got = refusal(deep)
        check(got == '%s: line 2: dest references/sub/x leaves the target root through a link' % deep.manifest_path,
              'a dest under a linked parent was not refused: %r' % got)


def t_d4_crlf_fleet_files(ctx):
    # D4: CRLF and LF copies of the three fleet files load the same fleet; only inputs differ,
    # being the SHA-256 of the raw bytes, None for an absent file.
    eng = ctx.eng
    files = (('manifest.tsv', eng.FORMAT_LINE + '\n' + 'a\tp@m\tskills/a\t-\nb\tp@m\trefs\treferences\tslash\n'),
             ('marketplaces.tsv', 'm\thttps://x/m\tmain\n'),
             ('lock.tsv', eng.FORMAT_LINE + '\n' + 'a\tskills/a\thttps://x/m\tcafe1234\tskills/a\t1111111111111111\n'))
    for name, text in files:
        ctx.write('d4/lf/fleet/' + name, text.encode('utf-8'))
        ctx.write('d4/crlf/fleet/' + name, text.replace('\n', '\r\n').encode('utf-8'))
    lf = eng.load_fleet(eng.Target(root=eng.canonical_path(ctx.path('d4/lf')), kind='folder'))
    # fleet_dir names the directory: the CRLF files load through a target of another root.
    cr = eng.load_fleet(eng.Target(root=ctx.path('d4/crlf'), kind='folder'), fleet_dir=ctx.path('d4/crlf/fleet'))
    check(lf.rows == cr.rows and lf.marketplaces == cr.marketplaces and lf.lock == cr.lock,
          'CRLF and LF fleet files load differently:\n%r\n%r' % (lf, cr))
    check([r.name for r in lf.rows] == ['a', 'b'] and lf.rows[0].line == 2 and lf.rows[1].regime == 'slash'
          and lf.lock['a'].commit == 'cafe1234' and lf.marketplaces == {'m': ('https://x/m', 'main')},
          'the fixture fleet did not load as written: %r' % (lf,))
    check(lf.inputs != cr.inputs and list(lf.inputs) == ['manifest', 'marketplaces', 'lock'],
          'inputs do not tell CRLF from LF, or do not name the three files: %r' % (lf.inputs,))
    for (name, text), key in zip(files, ('manifest', 'marketplaces', 'lock')):
        check(lf.inputs[key] == hashlib.sha256(text.encode('utf-8')).hexdigest()
              and cr.inputs[key] == hashlib.sha256(text.replace('\n', '\r\n').encode('utf-8')).hexdigest(),
              'inputs[%r] is not the SHA-256 of the raw bytes' % key)
    rows = 'a\tgit+https://x/y@main\tskills/a\t-\n'
    bare = eng.load_fleet(eng.Target(root=eng.canonical_path(ctx.target('d4/bare', rows)), kind='folder'))
    check(bare.inputs['marketplaces'] is None and bare.inputs['lock'] is None
          and bare.inputs['manifest'] == hashlib.sha256((eng.FORMAT_LINE + '\n' + rows).encode('utf-8')).hexdigest(),
          'an absent fleet file is not None in inputs: %r' % (bare.inputs,))


# --- S3: the apply lock, kept copies, --clean and --init -------------------------------------------
def file_bytes(eng, path: str) -> Optional[bytes]:
    """The bytes of a file, None when it does not exist."""
    if not os.path.isfile(eng.fs(path)):
        return None
    with open(eng.fs(path), 'rb') as fh:
        return fh.read()


def t_lock_holder(ctx):
    # Section 12: the lock tells a running owner from a stopped run by the process start time,
    # and a holder on another host, machine or PID namespace it cannot test; an identity it
    # cannot read, in owner.json or on this process, is `cannot tell` too, as is a malformed
    # owner.json. The lock is never broken: a second acquire only reports.
    eng = ctx.eng
    root = eng.canonical_path(ctx.mkdir('al'))
    lock = eng.ApplyLock(root, 'enginehash')
    check(lock.acquire() is None, 'acquire refused a free target root')
    owner_path = root + '/.fleet-lock/owner.json'
    with open(eng.fs(owner_path), 'rb') as fh:
        owner = json.loads(fh.read().decode('utf-8'))
    check(owner == {'host': socket.gethostname(), 'machine': eng.machine_id(),
                    'pidns': eng.pid_namespace(), 'pid': os.getpid(),
                    'start': eng.process_start(os.getpid()), 'started': owner['started'],
                    'engine': 'enginehash'}
          and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', owner['started']),
          'owner.json does not record the identity of section 12: %r' % (owner,))
    check(os.listdir(eng.fs(root + '/.fleet-lock')) == ['owner.json'], 'a temporary file stayed in the lock')
    # The process is tested only when host and machine are readable on both sides: a host
    # without a machine id (a Linux container) reads even its own lock as cannot tell. pidns is
    # None where no /proc/<pid>/ns exists (Windows, macOS), its value there, so the None cases of
    # pidns run only where it exists.
    readable = None not in (owner['host'], owner['machine'])
    own = ('running (pid %d)' % os.getpid()) if readable \
        else 'cannot tell: held by %s since %s' % (owner['host'], owner['started'])
    held = ('apply lock is held - %s\n'
            '  check %s/fleet/.work-* and %s/fleet/.kept-*, then remove %s/.fleet-lock when no run holds it'
            % (own, root, root, root))
    second = eng.ApplyLock(root, 'other')
    got = second.acquire()
    check(got == held, 'a second acquire did not report the holder:\n%r\nwant\n%r' % (got, held))
    second.release()
    check(os.path.isfile(eng.fs(owner_path)), 'release removed a lock the instance did not make')

    def owner_with(**over):
        data = dict(owner)
        data.update(over)
        ctx.write('al/.fleet-lock/owner.json', json.dumps(data).encode('utf-8'))

    other = 'cannot tell: held by %s since %s' % (owner['host'], owner['started'])
    if readable:
        owner_with(start='another-start-time')
        check(lock.describe_holder() == 'left by a stopped run',
              'a live pid with another start time is not a stopped run (a reused pid): %r'
              % (lock.describe_holder(),))
    owner_with(host='other-host')
    check(lock.describe_holder() == 'cannot tell: held by other-host since %s' % owner['started'],
          'a holder on another host is not cannot tell: %r' % (lock.describe_holder(),))
    owner_with(machine='other-machine')
    check(lock.describe_holder() == other,
          'a holder on another machine is not cannot tell: %r' % (lock.describe_holder(),))
    if owner['pidns'] is not None:
        owner_with(pidns=owner['pidns'] + 1)
        check(lock.describe_holder() == other,
              'a holder in another PID namespace is not cannot tell: %r' % (lock.describe_holder(),))
    # An identity the engine cannot read, on the owner's side: None in host, machine, or in pidns
    # where pidns exists.
    unreadable = [('host', 'cannot tell: held by an unknown host since %s' % owner['started']),
                  ('machine', other)] + ([('pidns', other)] if owner['pidns'] is not None else [])
    for field, want in unreadable:
        owner_with(**{field: None})
        check(lock.describe_holder() == want,
              'a None %s in owner.json is not cannot tell: %r' % (field, lock.describe_holder(),))
    # The same on this process's side: machine_id (and pid_namespace where it exists) patched to
    # read nothing, the real functions restored in finally.
    owner_with()
    readers = ['machine_id'] + (['pid_namespace'] if owner['pidns'] is not None else [])
    for name in readers:
        real = getattr(eng, name)
        setattr(eng, name, lambda: None)
        try:
            got = lock.describe_holder()
        finally:
            setattr(eng, name, real)
        check(got == other, 'an unreadable %s on this process is not cannot tell: %r' % (name, got))
    owner_with(start=None)
    check(lock.describe_holder().startswith('cannot tell'),
          'an unreadable start time is not cannot tell: %r' % (lock.describe_holder(),))
    ctx.write('al/.fleet-lock/owner.json', b'{not json')
    check(lock.describe_holder().startswith('cannot tell'),
          'a malformed owner.json is not cannot tell: %r' % (lock.describe_holder(),))
    lock.release()
    check(not os.path.lexists(eng.fs(root + '/.fleet-lock')), 'release kept the lock it made')
    lock.release()


def t_d2_lock_holder_eperm(ctx):
    if os.name == 'nt':
        return
    # D2: `kill -0` answers EPERM for a live process of another user, which is not a killed run.
    # The real os.kill is restored before any assertion can fire.
    eng = ctx.eng
    real_kill = os.kill

    def refusing_kill(pid, sig):
        raise PermissionError(1, 'Operation not permitted')

    os.kill = refusing_kill
    try:
        alive = eng.pid_exists(1)
    finally:
        os.kill = real_kill
    check(alive, 'pid_exists read EPERM as a dead process (D2)')
    check(not eng.pid_exists(999999999), 'pid_exists read a dead pid as alive')


def t_d12_missing_root_not_held(ctx):
    # D12: the inventory engine's mkdir of a missing work root failed, and the failure read as a
    # held lock nobody could see. The apply lock names the missing root and creates nothing.
    eng = ctx.eng
    absent = ctx.path('d12/absent')
    got = eng.ApplyLock(absent, '').acquire()
    check(got == absent + ' does not exist', 'a missing root did not read as missing (D12): %r' % (got,))
    check(not os.path.lexists(eng.fs(absent)), 'acquire created the missing root')


def t_rename_retry_windows(ctx):
    if os.name != 'nt':
        return
    # Section 9: Windows refuses to rename a directory while a handle on a file inside it is open
    # (an editor, the indexer). Five retries 0.4 seconds apart give it about two seconds to close.
    eng = ctx.eng
    src = eng.posix_dirname(ctx.write('rr/src/file', b'x\n'))
    dst = ctx.path('rr/dst')
    with open(eng.fs(src + '/file'), 'rb'):
        t0 = time.monotonic()
        got = eng.rename_retry(src, dst)
        elapsed = time.monotonic() - t0
    check(got is not None and got.startswith('rename %s -> %s: ' % (src, dst)) and os.path.isdir(eng.fs(src)),
          'a refused rename moved its source or gave no message: %r' % (got,))
    check(elapsed >= 1.6,
          'rename_retry gave up after %.1f seconds, not five retries 0.4 seconds apart' % elapsed)
    check(eng.rename_retry(src, dst) is None and os.path.isdir(eng.fs(dst)) and not os.path.lexists(eng.fs(src)),
          'rename_retry did not rename once the handle closed')
    dst2 = ctx.path('rr/dst2')
    ctx.write('rr/dst2', b'')
    check(eng.rename_retry(dst, dst2) == 'rename %s -> %s: File exists' % (dst, dst2) and os.path.isdir(eng.fs(dst)),
          'rename_retry did not refuse an occupied destination at once')


def t_clean_entries(ctx):
    # Sections 7 and 12: --clean lists every kept copy and the legacy directory, removes a work
    # directory with an empty or absent backup/ (P20), a fleet.new-* without legacy/ and the
    # scratch directory of a dead pid; --dry-run removes nothing; a directory that is not a target
    # is accepted; a held lock refuses the command before it lists or removes anything.
    eng = ctx.eng
    root = eng.canonical_path(ctx.target('ce/t', 'a\tp@m\tskills/a\t-\n', 'm\thttps://x/m\tmain\n'))
    # The temp root goes in as the fixture spells it (an 8.3 short name on Windows) and comes out
    # of the engine in canonical form (Global Constraints: a printed path is a canonical_path()
    # result); where the platform has no short-name form the two spellings are the same.
    raw_tmp = ctx.mkdir('ce/tmp')
    tmp = eng.canonical_path(raw_tmp)
    ctx.write('ce/t/fleet/.work-a/discard/x', b'x\n')
    ctx.write('ce/t/fleet/.work-b/backup/x/SKILL.md', b'x\n')
    ctx.write('ce/t/fleet/.kept-c/x', b'x\n')
    ctx.write('ce/t/fleet.new-d/manifest.tsv', b'# format 1\n')
    ctx.write('ce/t/fleet.new-e/legacy/inventory.tsv', b'x\n')
    ctx.write('ce/t/fleet/legacy/inventory.tsv', b'x\n')
    ctx.write('ce/t/.skills-resync-kept-f/x', b'x\n')
    ctx.write('ce/t/.skills-resync-work-g/x', b'x\n')
    dead = tmp + '/skills-resync-scratch-999999999-dead'
    ctx.write('ce/tmp/skills-resync-scratch-999999999-dead/x', b'x\n')
    live = eng.make_scratch(tmp, 'live')
    check(live.startswith(tmp + '/skills-resync-scratch-%d-live' % os.getpid()) and os.path.isdir(eng.fs(live)),
          'make_scratch is not <temp root>/skills-resync-scratch-<pid>-<label><random> (P9): %r' % (live,))
    env = {'TMPDIR': raw_tmp, 'SKILLS_RESYNC_CACHE': ctx.path('ce/cache')}
    # Code point order: '.' (0x2E) sorts before '/' (0x2F), so fleet.new-e comes before fleet/.
    kept = ['clean: KEPT %s - a kept copy, never removed' % (root + '/' + rel) for rel in
            ('.skills-resync-kept-f', '.skills-resync-work-g', 'fleet.new-e', 'fleet/.kept-c', 'fleet/.work-b')]
    kept.append('clean: legacy %s - delete it after you copy its rulings into fleet/RULINGS.md'
                % (root + '/fleet/legacy'))
    gone = [root + '/fleet/.work-a', root + '/fleet.new-d', dead]
    stays = [root + '/' + rel for rel in ('.skills-resync-kept-f', '.skills-resync-work-g', 'fleet.new-e',
                                          'fleet/.kept-c', 'fleet/.work-b', 'fleet/legacy')] + [live]
    head = 'target: %s (folder)\n' % root + ''.join(line + '\n' for line in kept)
    rc, out, err = ctx.run('--clean', '--dry-run', '--target', root, env=env)
    check(rc == 0 and out == head + ''.join('would remove %s\n' % p for p in gone) + 'clean: 3 to remove\nclean: 0 cache repositories would remove\n'
          and err == '', '--clean --dry-run output wrong:\n%s%s' % (out, err))
    for p in gone + stays:
        check(os.path.lexists(eng.fs(p)), 'dry run removed %s' % p)
    check(not os.path.lexists(eng.fs(root + '/.fleet-lock')), '--clean --dry-run kept its lock')
    rc, out, err = ctx.run('--clean', '--target', root, env=env)
    check(rc == 0 and out == head + ''.join(p + '\n' for p in gone) + 'clean: 3 removed\nclean: 0 cache repositories removed\n' and err == '',
          '--clean output wrong:\n%s%s' % (out, err))
    for p in gone:
        check(not os.path.lexists(eng.fs(p)), '--clean did not remove %s' % p)
    for p in stays:
        check(os.path.lexists(eng.fs(p)), '--clean removed a kept entry: %s' % p)
    check(not os.path.lexists(eng.fs(root + '/.fleet-lock')), '--clean kept its lock')
    check(eng.kept_copies(root) == ['.skills-resync-kept-f', '.skills-resync-work-g', 'fleet.new-e',
                                    'fleet/.kept-c', 'fleet/.work-b'],
          'kept_copies is not the sorted relative list of kept copies: %r' % (eng.kept_copies(root),))
    plain = eng.canonical_path(ctx.mkdir('ce/plain'))
    rc, out, err = ctx.run('--clean', '--target', plain, env=env)
    check(rc == 0 and out == 'target: %s (folder)\nclean: nothing to remove\nclean: 0 cache repositories removed\n' % plain and err == '',
          '--clean on a directory that is not a target: exit %d, stdout %r, stderr %r' % (rc, out, err))
    ctx.write('ce/t/.fleet-lock/owner.json', b'{"host": "other-host", "started": "2026-12-21T00:00:00Z"}')
    rc, out, err = ctx.run('--clean', '--target', root, env=env)
    check(rc == 1 and out == 'target: %s (folder)\n' % root and err == (
        'resync: apply lock is held - cannot tell: held by other-host since 2026-12-21T00:00:00Z\n'
        '  check %s/fleet/.work-* and %s/fleet/.kept-*, then remove %s/.fleet-lock when no run holds it\n'
        % (root, root, root)), 'a held lock did not refuse --clean:\n%s%s' % (out, err))
    eng.rmtree(root + '/.fleet-lock')


def t_d7_clean_ignores_plugin_cache(ctx):
    # D7: the inventory engine swept temp_git_* under the plugin cache with find -mmin, and a
    # non-integer ORPHAN_MIN_AGE silently disabled the sweep. --clean never reads the variable
    # and never touches the cache.
    eng = ctx.eng
    root = eng.canonical_path(ctx.target('d7/t', 'a\tp@m\tskills/a\t-\n'))
    old = ctx.mkdir('user/plugins/cache/temp_git_1')
    t = time.time() - 7200
    os.utime(eng.fs(old), (t, t))
    rc, out, err = ctx.run('--clean', '--target', root,
                           env={'ORPHAN_MIN_AGE': 'abc', 'TMPDIR': ctx.mkdir('d7/tmp'),
                                'SKILLS_RESYNC_CACHE': ctx.path('d7/cache')})
    check(rc == 0 and out == 'target: %s (folder)\nclean: nothing to remove\nclean: 0 cache repositories removed\n' % root and err == '',
          '--clean failed or printed a line about the plugin cache (D7):\n%s%s' % (out, err))
    check(os.path.isdir(eng.fs(old)), '--clean touched the plugin cache (D7)')


def t_init_from_starter(ctx):
    # Section 4 and P10: --init makes a missing root, writes fleet/ from the starter (each file
    # the starter has) and the two git files, loads the fleet from fleet.new-* before the rename,
    # and a refusal leaves nothing behind. A second --init is refused. A user target whose skills
    # directory is a link on the device of fleet/ is accepted (section 3.3); a case the platform
    # does not let the fixture build is skipped.
    eng = ctx.eng
    starter = eng.canonical_path(ctx.mkdir('ini/starter'))
    files = {'manifest.tsv': b'# format 1\na\tp@m\tskills/a\t-\n',
             'marketplaces.tsv': b'm\thttps://x/m\tmain\n',
             'lock.tsv': b'# format 1\n',
             'RULINGS.md': b'# rulings\n',
             'patches/a.patch': b'patch\n'}
    for name, data in files.items():
        ctx.write('ini/starter/' + name, data)
    root = eng.canonical_path(ctx.mkdir('ini/missing')) + '/.claude'
    rc, out, err = ctx.run('--init', '--target', root, '--from', starter)
    check(rc == 0 and out == 'target: %s (project)\ninit: %s/fleet created from %s\n' % (root, root, starter)
          and err == '', '--init did not create the target:\n%s%s' % (out, err))
    for name, data in files.items():
        check(file_bytes(eng, root + '/fleet/' + name) == data, 'fleet/%s differs from the starter' % name)
    check(file_bytes(eng, root + '/fleet/.gitignore') == b'.work-*\n.kept-*\nlegacy/\n'
          and file_bytes(eng, root + '/fleet/.gitattributes') == b'* -text\n',
          'the git files of fleet/ are wrong')
    check(sorted(os.listdir(eng.fs(root))) == ['fleet'], 'fleet.new-* or the lock stayed behind: %r'
          % (os.listdir(eng.fs(root)),))
    check(sorted(os.listdir(eng.fs(root + '/fleet'))) == ['.gitattributes', '.gitignore', 'RULINGS.md',
                                                           'lock.tsv', 'manifest.tsv', 'marketplaces.tsv',
                                                           'patches'], 'fleet/ holds an unexpected entry')
    fleet = eng.load_fleet(eng.Target(root=root, kind='project'))
    check([r.name for r in fleet.rows] == ['a'] and fleet.marketplaces == {'m': ('https://x/m', 'main')}
          and fleet.lock == {}, 'the created fleet does not load as written: %r' % (fleet,))
    # The git files are rewritten only when their content differs.
    calls = []
    real_write = eng.write_fleet_file

    def counting_write(path, lines):
        calls.append(path)
        real_write(path, lines)

    eng.write_fleet_file = counting_write
    try:
        eng.write_fleet_git_files(root + '/fleet')
        check(calls == [], 'write_fleet_git_files rewrote an unchanged file: %r' % (calls,))
        ctx.write('ini/missing/.claude/fleet/.gitattributes', b'* text=auto\n')
        eng.write_fleet_git_files(root + '/fleet')
        check(calls == [root + '/fleet/.gitattributes']
              and file_bytes(eng, root + '/fleet/.gitattributes') == b'* -text\n',
              'write_fleet_git_files did not rewrite a changed file: %r' % (calls,))
    finally:
        eng.write_fleet_file = real_write
    rc, out, err = ctx.run('--init', '--target', root, '--from', starter)
    check(rc == 1 and out == 'target: %s (project)\n' % root and err == 'init: %s/fleet exists\n' % root,
          'a second --init was not refused: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(sorted(os.listdir(eng.fs(root))) == ['fleet'], 'a refused --init left an entry behind')
    # A starter without a manifest, and one parse_manifest refuses: nothing is made.
    empty = eng.canonical_path(ctx.mkdir('ini/empty'))
    root2 = eng.canonical_path(ctx.mkdir('ini/missing2')) + '/.claude'
    rc, out, err = ctx.run('--init', '--target', root2, '--from', empty)
    check(rc == 1 and err == 'init: %s has no manifest.tsv\n' % empty and not os.path.lexists(eng.fs(root2)),
          'a starter without a manifest was not refused: exit %d, stderr %r' % (rc, err))
    bad = eng.canonical_path(ctx.mkdir('ini/bad'))
    ctx.write('ini/bad/manifest.tsv', b'# format 1\na/b\tp@m\tskills/a\t-\n')
    rc, out, err = ctx.run('--init', '--target', root2, '--from', bad)
    check(rc == 1 and err == 'resync: %s/manifest.tsv: line 2: name holds characters other than '
          '[A-Za-z0-9._-]\n' % bad and not os.path.lexists(eng.fs(root2)),
          'a refused manifest was not refused by --init: exit %d, stderr %r' % (rc, err))
    # P18: a marketplace the table does not name is refused by load_fleet on fleet.new-*, which
    # goes, and no fleet/ is made.
    p18 = eng.canonical_path(ctx.mkdir('ini/p18'))
    ctx.write('ini/p18/manifest.tsv', b'# format 1\na\tp@m\tskills/a\t-\n')
    ctx.write('ini/p18/marketplaces.tsv', b'other\thttps://x/o\tmain\n')
    rc, out, err = ctx.run('--init', '--target', root2, '--from', p18)
    check(rc == 1 and re.fullmatch(r'resync: %s/fleet\.new-[0-9a-f]{8}/manifest\.tsv: line 2: '
                                   r'marketplace m is not in marketplaces\.tsv\n' % re.escape(root2), err),
          'a manifest that names an unknown marketplace was not refused (P18): exit %d, stderr %r' % (rc, err))
    check(not os.path.lexists(eng.fs(root2 + '/fleet')) and os.listdir(eng.fs(root2)) == [],
          'a refused --init left fleet/ or fleet.new-* behind: %r' % (os.listdir(eng.fs(root2)),))
    # A patch a --no-patch apply set aside in the kit stays in the kit: a target made from the
    # starter opens without a .patch.rejected, which --check would list and --no-patch refuse.
    rj = eng.canonical_path(ctx.mkdir('ini/rejected'))
    ctx.write('ini/rejected/manifest.tsv', b'# format 1\na\tp@m\tskills/a\t-\n')
    ctx.write('ini/rejected/marketplaces.tsv', b'm\thttps://x/m\tmain\n')
    ctx.write('ini/rejected/patches/a.patch', b'patch\n')
    ctx.write('ini/rejected/patches/a.patch.rejected', b'patch\n')
    root4 = eng.canonical_path(ctx.mkdir('ini/missing4')) + '/.claude'
    rc, out, err = ctx.run('--init', '--target', root4, '--from', rj)
    check(rc == 0 and err == '', '--init of a starter with a .patch.rejected: exit %d, stdout %r, stderr %r' % (rc, out, err))
    got = sorted(os.listdir(eng.fs(root4 + '/fleet/patches')))
    check(got == ['a.patch'], 'a .patch.rejected of the starter traveled into the target: %r' % (got,))
    # An I/O failure is a refusal, never a traceback (D1): a target path that is an existing
    # file (refused by name, so the text does not follow the locale of the system message), and
    # a starter entry that cannot be copied (copytree patched to fail, restored in finally),
    # which leaves no fleet.new-* behind.
    afile = eng.canonical_path(ctx.write('ini/afile', b'not a directory\n'))
    rc, out, err = ctx.run('--init', '--target', afile, '--from', starter)
    check(rc == 1 and out == 'target: %s (folder)\n' % afile
          and err == 'init: %s exists and is not a directory\n' % afile,
          '--init on a target path that is a file: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check('Traceback' not in out + err, '--init on a target path that is a file raised a traceback')
    root3 = eng.canonical_path(ctx.mkdir('ini/missing3')) + '/.claude'
    real_copytree = eng.copytree

    def failing_copytree(src, dst, ignore=None):
        raise OSError(13, 'Permission denied')

    eng.copytree = failing_copytree
    try:
        rc, out, err = ctx.run('--init', '--target', root3, '--from', starter)
    finally:
        eng.copytree = real_copytree
    check(rc == 1 and out == 'target: %s (project)\n' % root3
          and err == 'init: could not copy %s: Permission denied\n' % starter,
          'a starter entry that cannot be copied: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check('Traceback' not in out + err, 'a failed copy raised a traceback')
    check(os.listdir(eng.fs(root3)) == [] and not os.path.lexists(eng.fs(root3 + '/.fleet-lock')),
          'a failed copy left an entry behind: %r' % (os.listdir(eng.fs(root3)),))
    user = eng.canonical_path(ctx.mkdir('ini/home/.claude'))
    if directory_link(eng, ctx.mkdir('ini/elsewhere/skills'), user + '/skills'):
        rc, out, err = ctx.run('--init', '--target', 'user', '--from', starter,
                               env={'CLAUDE_CONFIG_DIR': user})
        check(rc == 0 and out == 'target: %s (user)\ninit: %s/fleet created from %s\n' % (user, user, starter)
              and err == '', '--init refused a user target whose skills directory is a link:\n%s%s' % (out, err))
        check([r.name for r in eng.load_fleet(eng.Target(root=user, kind='user')).rows] == ['a'],
              'the fleet of the user target does not load after --init')


def t_init_refuses_links(ctx):
    # A starter can come from a clone: a link in it could put a private file into fleet/, which the
    # user commits, or leave a link in fleet/ that leads out of the target. --init refuses it before
    # it makes anything. Windows: a junction in the place of each name, which needs no privilege.
    eng = ctx.eng
    outside = ctx.mkdir('il/outside')
    secret = ctx.write('il/outside/secret', b'# format 1\n')
    names = ('manifest.tsv', 'marketplaces.tsv', 'lock.tsv', 'RULINGS.md', 'patches', 'patches/a.patch',
             'patches/sub/deep', 'patches/__pycache__/x')
    for i, name in enumerate(names):
        rel = 'il/s%d/' % i
        starter = eng.canonical_path(ctx.mkdir(rel))
        if name != 'manifest.tsv':
            ctx.write(rel + 'manifest.tsv', b'# format 1\n')
        link = starter + '/' + name
        os.makedirs(eng.fs(eng.posix_dirname(link)), exist_ok=True)
        if os.name == 'nt' or name == 'patches':
            check(directory_link(eng, outside, link), 'fixture: no link at %s' % link)
        else:
            os.symlink(secret, link)
        root = eng.canonical_path(ctx.mkdir('il/t%d' % i)) + '/.claude'
        rc, out, err = ctx.run('--init', '--target', root, '--from', starter)
        check(rc == 1 and err == 'init: %s/%s is a symbolic link or a junction\n' % (starter, name),
              'a starter whose %s is a link was not refused: exit %d, stderr %r' % (name, rc, err))
        check(not os.path.lexists(eng.fs(root)), 'a refused starter with a link left the target behind')


# --- S3: sources and the cache -----------------------------------------------------------------------
def scratch_git(ctx, repo: str, *args: str, stdin: Optional[bytes] = None) -> subprocess.CompletedProcess:
    """A git call in a scratch repository: the fixture's environment (no GIT_* variable), the
    identity on the command line, GIT_CEILING_DIRECTORIES at the repository's parent, the output
    captured and stderr merged."""
    e = ctx.env()
    e['GIT_CEILING_DIRECTORIES'] = ctx.eng.posix_dirname(repo)
    return ctx.eng.git(['-c', 'user.email=t@t', '-c', 'user.name=t', '-c', 'commit.gpgsign=false',
                        '-c', 'core.hooksPath=' + ctx.path('no-hooks'), '-C', repo] + list(args),
                       stdin=stdin, capture=True, merge_stderr=True, env=e)


def git_text(ctx, repo: str, *args: str, stdin: Optional[bytes] = None) -> str:
    p = scratch_git(ctx, repo, *args, stdin=stdin)
    check(p.returncode == 0, 'fixture: git %s failed in %s:\n%s'
          % (args[0], repo, p.stdout.decode('utf-8', 'replace')))
    return p.stdout.decode('utf-8', 'replace').strip()


def head(ctx, repo: str, ref: str = 'HEAD') -> str:
    return git_text(ctx, repo, 'rev-parse', ref)


def t_canonical_url(ctx):
    # §5.1 Canonical URL: host/path gets https, an scp-like form gets ssh, the scheme and the host
    # are lower case, a trailing / and .git go, a local path is its canonical real path, and any
    # other transport is refused.
    eng = ctx.eng
    for s, want in (('github.com/a/b', 'https://github.com/a/b'),
                    ('GitHub.com/a/b/', 'https://github.com/a/b'),
                    ('https://Host/x.git/', 'https://host/x'),
                    ('git@GitHub.com:a/b.git', 'ssh://git@github.com/a/b'),
                    ('HTTPS://Host/x/', 'https://host/x'),
                    ('ssh://git@Host/x', 'ssh://git@host/x'),
                    ('http://h/x', None), ('git://h/x', None), ('npm:x', None)):
        got = eng.canonical_url(s)
        check(got == want, 'canonical_url(%r) gave %r, not %r' % (s, got, want))
    repo = ctx.mkdir('cu/repo')
    spellings = {repo} | ({repo.replace('/', '\\')} if os.name == 'nt' else set())
    for spelling in spellings:
        got = eng.canonical_url(spelling)
        check(got == eng.canonical_path(repo), 'canonical_url(%r) gave %r, not the canonical real path %r'
              % (spelling, got, eng.canonical_path(repo)))
    absent = ctx.path('cu/absent')
    check(eng.canonical_url(absent) == eng.canonical_path(absent), 'a local path that does not exist was refused')


def t_fetch_address(ctx):
    # P17: the fetch address is the URL as written, with https:// added to a host/path form only;
    # the cache key of both forms of one repository is the same.
    eng = ctx.eng
    check(eng.fetch_address('github.com/a/b') == 'https://github.com/a/b', 'a host/path form did not get https://')
    check(eng.fetch_address('git@host:a/b') == 'git@host:a/b', 'an scp-like form was rewritten')
    check(eng.fetch_address('https://github.com/a/b') == 'https://github.com/a/b'
          and eng.fetch_address(ctx.path('fa')) == ctx.path('fa'),
          'a URL or a local path as written was rewritten')
    keys = {eng.key12(eng.canonical_url(s)) for s in ('github.com/a/b', 'https://github.com/a/b',
                                                       'https://github.com/a/b/', 'https://GitHub.com/a/b.git')}
    check(keys == {eng.key12('https://github.com/a/b')}, 'two forms of one repository give different cache keys: %r'
          % (sorted(keys),))
    check(eng.key12('x') == hashlib.sha256(b'x').hexdigest()[:12], 'key12 is not the first 12 hex digits of SHA-256')


def t_source_url_is_never_an_option(ctx):
    # A catalog, a git+ row or a marketplace line can name an address that git would read as an
    # option, and --upload-pack runs a command. The address is refused, and git gets it after --.
    # The command only makes an empty marker file in the working directory of git.
    eng = ctx.eng
    bad = '--upload-pack=touch PWNED;@h:x'
    for s in (bad, '-oProxyCommand=x@h:p', 'u@-h:p', 'ssh://-oProxyCommand=x/p', 'ssh://u@-h/p', 'https://-h/p', '-h/p'):
        check(eng.canonical_url(s) is None, 'an address with a part that starts with - was accepted: %r' % s)
    check(eng.canonical_url('git@h:-p') == 'ssh://git@h/-p', 'a path that starts with - was refused')
    cat = catalog_repo(ctx, 'uo/cat', [{'name': 'p', 'source': {'source': 'url', 'url': bad}}])
    root = eng.canonical_path(ctx.target('uo/t', 'a\tp@m\tskills/a\t-\nb\tp@bad\tskills/b\t-\n', 'm\t%s\nbad\t%s\n' % (cat, bad)))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('uo/cache')}
    rc, out, err = ctx.run('--refresh', '--target', root, env=env)
    detail = 'unsupported-source - the address of the repository is not usable'
    check(rc == 1 and err == 'refresh: a: %s\nrefresh: b: %s\n' % (detail, detail),
          'an address that is an option: exit %d, stderr %r' % (rc, err))
    gitplus = eng.canonical_path(ctx.target('uo/g', 'a\tgit+%s@main\tskills/a\t-\n' % bad))
    rc, out, err = ctx.run('--refresh', '--target', gitplus, env=env)
    check(rc == 1 and 'fleet/manifest.tsv: line 2: git+ repository' in err, 'a git+ option: exit %d, stderr %r' % (rc, err))
    # The second guard alone: the address reaches the fetch.
    cache = state_cache(ctx, 'uo')
    check(cache.fetch('ssh://h/x', bad)[0] == 'failed', 'a fetch of an option did not fail')
    asked = []
    real = eng.git

    def recording(args, **kw):
        asked.append(list(args))
        return real(args, **kw)

    eng.git = recording
    try:
        check(cache.fetch(eng.canonical_url(cat), cat) == ('ok', ''), 'the fetch of a local repository failed')
    finally:
        eng.git = real
    for command in ('fetch', 'ls-remote'):
        args = next(a for a in asked if command in a)
        check(args[args.index(cat) - 1] == '--', '%s gets the address with no -- before it: %r' % (command, args))
    found = [d for d, dirs, names in os.walk(eng.fs(ctx.root)) if 'PWNED' in dirs + names]
    check(found == [], 'an address ran a command in %r' % (found,))


def t_git_ignores_ambient_repository(ctx):
    # A hook or a shell can export GIT_DIR and its companions: each git call would then work on that
    # repository, and a fetch would replace its branches. Ctx.env hides these variables, so the
    # fixture sets them, against a repository of its own.
    eng = ctx.eng
    victim = make_repo(ctx, 'gd/victim', {'a.txt': b'x\n'})
    git_text(ctx, victim, 'branch', 'precious')
    git_text(ctx, victim, 'config', 'core.sshCommand', 'false')
    ambient = {'GIT_DIR': victim + '/.git', 'GIT_WORK_TREE': victim, 'GIT_INDEX_FILE': victim + '/.git/index',
               'GIT_OBJECT_DIRECTORY': victim + '/.git/objects', 'GIT_COMMON_DIR': victim + '/.git',
               'GIT_ALTERNATE_OBJECT_DIRECTORIES': victim + '/.git/objects', 'GIT_NAMESPACE': 'n'}

    def victim_state():
        return (git_text(ctx, victim, 'for-each-ref', '--format=%(refname) %(objectname)'),
                git_text(ctx, victim, 'config', 'core.bare'),
                sorted(rel for rel, _, _ in eng.read_disk(victim + '/.git/objects')))

    before = victim_state()
    repo = make_repo(ctx, 'gd/repo', {'skills/demo/SKILL.md': DEMO})
    root = eng.canonical_path(ctx.target('gd/t', git_row(ctx, 'gd', 'demo')))
    saved, probed = dict(os.environ), eng._ssh_command_configured
    os.environ.update(ambient)
    try:
        for some in (['GIT_DIR'], list(ambient)):    # a hook exports GIT_DIR alone
            eng.rmtree(ctx.path('gd/cache'))
            rc, out, err = ctx.run('--refresh', '--target', root,
                                   env=dict({k: ambient[k] for k in some}, SKILLS_RESYNC_CACHE=ctx.path('gd/cache')))
            after = victim_state()
            check(after == before, 'a --refresh with %s set changed that repository: %r, before %r' % (some, after, before))
            check(rc == 0 and err == '' and '1 of 1 rows resolved' in out,
                  'a --refresh with %s set: exit %d, %r %r' % (some, rc, out, err))
        patch = eng.make_patch([('a.md', b'x\n', False)], [('a.md', b'y\n', False)], eng.canonical_path(ctx.path('tmp')))
        eng._ssh_command_configured = None
        eng.git(['--version'], capture=True, env=ctx.env(**ambient))
        ambient_ssh = eng._ssh_command_configured
        eng._ssh_command_configured = None
        eng.git(['--version'], capture=True, env=ctx.env())
        plain_ssh = eng._ssh_command_configured
    finally:
        os.environ.clear()
        os.environ.update(saved)
        eng._ssh_command_configured = probed
    check(victim_state() == before, 'a git call with GIT_DIR set changed that repository')
    cache = state_cache(ctx, 'gd')
    check(cache.resolve(eng.canonical_url(repo), 'main') == head(ctx, repo, 'main'), 'the fetch did not reach the cache')
    check(b'\n-x\n+y\n' in patch, 'a patch made with GIT_DIR set is wrong: %r' % patch)
    check(ambient_ssh == plain_ssh, 'core.sshCommand is read from the repository that GIT_DIR names')


def t_cache_fetch_and_resolve(ctx):
    # §5.3 and ADR-014: one bare repository per source holds every branch and tag with the full
    # history. resolve() answers by the default branch, a branch, a peeled tag or a short id; a
    # deleted branch goes at the next fetch, and the commit only it held is no longer reachable; a
    # rewritten branch leaves its old tip in the object store, where cat-file still finds it and no
    # ref contains it. rev-list --full-history keeps a version that only a merged side branch held.
    eng = ctx.eng
    skill = b'---\nname: x\n---\n%s\n'
    src = make_repo(ctx, 'cf/src', {'skills/x/SKILL.md': skill % b'v1'})
    c1 = head(ctx, src, 'main')
    git_text(ctx, src, 'tag', '-a', 'v1', '-m', 'v1')
    git_text(ctx, src, 'checkout', '-q', '-b', 'side')
    commit_files(ctx, 'cf/src', {'side.txt': b'side\n'}, 'side')
    c2 = head(ctx, src, 'side')
    git_text(ctx, src, 'checkout', '-q', 'main')
    commit_files(ctx, 'cf/src', {'skills/x/SKILL.md': skill % b'v2'}, 'v2')
    c3 = head(ctx, src, 'main')
    url = eng.canonical_url(src)
    cache = eng.Cache(ctx.path('cf/cache'), ctx.env())
    d = ctx.path('cf/cache/repos') + '/' + eng.key12(url)
    check(cache.repo_dir(url) == d, 'repo_dir is not <root>/repos/<key12(url)>: %r' % (cache.repo_dir(url),))
    check(not cache.usable(url), 'an absent repository reads as usable')
    def fetched(label):
        got = cache.fetch(url, eng.fetch_address(src))
        check(got == ('ok', ''), 'the %s fetch failed: %r' % (label, got))

    fetched('first')
    check(cache.usable(url), 'a fetched repository is not usable')
    check(cache.resolve(url, '') == c3 and cache.resolve(url, 'main') == c3,
          'the default branch or main does not resolve to its tip')
    check(cache.resolve(url, 'v1') == c1, 'an annotated tag is not peeled to its commit')
    check(cache.resolve(url, c1[:7]) == c1 and cache.resolve(url, c1.upper()) == c1,
          'a 7-digit or an upper-case commit id did not resolve')
    check(cache.resolve(url, 'side') == c2 and cache.resolve(url, 'nosuch') is None,
          'a second branch does not resolve, or a missing ref does')
    check(cache.reachable(url, c2) and cache.reachable(url, c1) and not cache.reachable(url, 'f' * 40),
          'reachable is wrong before any prune')
    check(cache.on_ref(url, c1, c2) and cache.on_ref(url, c1, c3) and not cache.on_ref(url, c2, c3),
          'on_ref (merge-base --is-ancestor) is wrong')
    check(list(cache.history(url, c3, 'skills/x/SKILL.md')) == [c3, c1]
          and list(cache.history(url, c3, 'side.txt')) == [],
          'history is not rev-list --full-history <tip> -- <path>, newest first')
    # A deleted branch is pruned by the next fetch; the commit only it held is no longer reachable.
    git_text(ctx, src, 'branch', '-q', '-D', 'side')
    fetched('second')
    check(cache.resolve(url, 'side') is None, 'a deleted branch still resolves')
    check(not cache.reachable(url, c2), 'a commit only a deleted branch held is reachable')
    check(cache.reachable(url, c1) and cache.reachable(url, c3), 'a live commit is not reachable after a prune')
    # A rewritten main: the old tip stays in the object store (cat-file -e finds it) and no ref
    # contains it, so existence alone never proves that a branch or tag holds a commit.
    git_text(ctx, src, 'reset', '-q', '--hard', 'HEAD~1')
    commit_files(ctx, 'cf/src', {'main3.txt': b'three\n'}, 'v3')
    c4 = head(ctx, src, 'main')
    check(c4 != c3, 'fixture: main was not rewritten')
    fetched('third')
    check(cache.resolve(url, '') == c4 and cache.resolve(url, 'v1') == c1,
          'the default branch or the tag does not resolve after the rewrite')
    check(not cache.reachable(url, c3), 'a rewritten-away tip is reachable')
    check(scratch_git(ctx, d, 'cat-file', '-e', c3 + '^{commit}').returncode == 0,
          'the rewritten-away tip is gone from the object store')
    # A version that only a merged side branch held: the merge takes main's text, so the side
    # branch's commit is TREESAME to the merge, and only --full-history lists it.
    git_text(ctx, src, 'checkout', '-q', '-b', 'feat')
    commit_files(ctx, 'cf/src', {'skills/x/SKILL.md': skill % b'feat'}, 'feat')
    c6 = head(ctx, src, 'feat')
    git_text(ctx, src, 'checkout', '-q', 'main')
    commit_files(ctx, 'cf/src', {'skills/x/SKILL.md': skill % b'main'}, 'main-edit')
    c7 = head(ctx, src, 'main')
    check(scratch_git(ctx, src, 'merge', '-q', 'feat').returncode != 0, 'fixture: the merge did not conflict')
    git_text(ctx, src, 'checkout', '--ours', '--', 'skills/x/SKILL.md')
    commit_files(ctx, 'cf/src', {}, 'merge feat')
    c8 = head(ctx, src, 'main')
    fetched('fourth')
    check(list(cache.history(url, c8, 'skills/x/SKILL.md')) == [c8, c7, c6, c1],
          'history skipped a version that only a merged side branch held: %r'
          % (list(cache.history(url, c8, 'skills/x/SKILL.md')),))


def t_cache_interrupted_fetch(ctx):
    # §5.3 Atomic entries: a repository with no refs counts as absent, so an interrupted first
    # fetch (git init done, objects arrived, no ref written) starts again at the next fetch.
    eng = ctx.eng
    src = make_repo(ctx, 'ci/src', {'skills/x/SKILL.md': b'---\nname: x\n---\nv1\n'})
    url = eng.canonical_url(src)
    cache = eng.Cache(ctx.path('ci/cache'), ctx.env())
    d = ctx.mkdir('ci/cache/repos/' + eng.key12(url))
    git_text(ctx, d, 'init', '-q', '--bare')
    git_text(ctx, d, 'hash-object', '-w', '--stdin', stdin=b'orphan\n')
    check(not cache.usable(url), 'a repository with objects and no refs reads as usable')
    check(cache.fetch(url, eng.fetch_address(src)) == ('ok', ''), 'the fetch after an interrupted one failed')
    check(cache.usable(url) and cache.resolve(url, '') == head(ctx, src, 'main'),
          'the repository is not usable, or does not resolve, after the fetch started again')


# The child that holds a fetch lock: exclusive create, a ready line, then a long sleep.
HOLD_LOCK = (
    "import os, sys, time\n"
    "fd = os.open(sys.argv[1], os.O_CREAT | os.O_EXCL | os.O_WRONLY)\n"
    "os.write(fd, b'%d\\n' % os.getpid())\n"
    "os.close(fd)\n"
    "sys.stdout.buffer.write(b'held\\n')\n"
    "sys.stdout.buffer.flush()\n"
    "time.sleep(120)\n")


def t_fetch_lock_two_processes(ctx):
    # §5.3 Fetch lock and P14: a lock that another process holds is waited for FETCH_LOCK_WAIT
    # seconds, then the fetch fails with the lock's path; the engine never deletes a lock it did
    # not make, and the next fetch goes through once the lock is gone.
    eng = ctx.eng
    src = make_repo(ctx, 'fl/src', {'skills/x/SKILL.md': b'---\nname: x\n---\nv1\n'})
    url = eng.canonical_url(src)
    cache = eng.Cache(ctx.mkdir('fl/cache'), ctx.env())
    lock = cache.repo_dir(url) + '.lock'
    ctx.mkdir('fl/cache/repos')
    holder = subprocess.Popen([sys.executable, '-I', '-c', HOLD_LOCK, lock], env=ctx.env(),
                              stdout=subprocess.PIPE)
    wait = eng.FETCH_LOCK_WAIT
    eng.FETCH_LOCK_WAIT = 1
    try:
        check(within_deadline(ctx.root, holder, holder.stdout.readline) == b'held\n', 'the lock holder did not start')
        check(os.path.isfile(eng.fs(lock)), 'the lock holder did not create the lock')
        t0 = time.monotonic()
        got = cache.fetch(url, eng.fetch_address(src))
        elapsed = time.monotonic() - t0
    finally:
        eng.FETCH_LOCK_WAIT = wait
        holder.kill()
        holder.wait(timeout=KILL_WAIT)
    check(got == ('failed', 'fetch lock held: %s' % lock), 'a held fetch lock gave %r' % (got,))
    check(0.9 <= elapsed < 30, 'fetch waited %.1f s for a held lock, not FETCH_LOCK_WAIT = 1 s' % elapsed)
    check(os.path.isfile(eng.fs(lock)), 'fetch deleted a lock it did not make')
    check(not cache.usable(url), 'fetch ran under a lock another process holds')
    os.unlink(eng.fs(lock))
    check(cache.fetch(url, eng.fetch_address(src)) == ('ok', '') and not os.path.lexists(eng.fs(lock)),
          'the fetch did not go through once the lock was gone, or kept its own lock')


def blob_sha(ctx, repo: str, data: bytes) -> str:
    return git_text(ctx, repo, 'hash-object', '-w', '--stdin', stdin=data)


def mktree(ctx, repo: str, *entries: str) -> str:
    """git mktree of '<mode> <type> <sha>\\t<name>' lines, sorted by name as a tree orders them."""
    ordered = sorted(entries, key=lambda e: e.split('\t', 1)[1])
    return git_text(ctx, repo, 'mktree', stdin=''.join(e + '\n' for e in ordered).encode('utf-8'))


def crafted(ctx, repo: str, entries, message: str = 'crafted') -> str:
    """A commit written straight into the bare repo, with no fetch and no work tree: skills/x/
    holds the given entries. mktree takes a name the filesystem refuses (aux.md, a.md beside A.md,
    a .GIT directory), so every case of section 5.2 is built on every host. Returns the commit."""
    x = mktree(ctx, repo, *entries)
    skills = mktree(ctx, repo, '040000 tree %s\tx' % x)
    root = mktree(ctx, repo, '040000 tree %s\tskills' % skills)
    return git_text(ctx, repo, 'commit-tree', root, '-m', message)


def t_read_tree_unsafe(ctx):
    # §5.2: a tree with a symbolic link, a submodule, a bad path segment (checked on the full
    # repository path too) or two paths that differ only in case raises UnsafeTree, before any
    # blob is read. A file path reads as one entry named by its base name; mode 100755 is the
    # executable flag, and materialize writes it on POSIX and skips the ignored files.
    eng = ctx.eng
    cache = eng.Cache(ctx.mkdir('rt/cache'), ctx.env())
    url = eng.canonical_url(ctx.mkdir('rt/src'))
    repo = cache.repo_dir(url)
    ctx.mkdir('rt/cache/repos/' + eng.key12(url))
    git_text(ctx, repo, 'init', '-q', '--bare')
    skill = blob_sha(ctx, repo, b'---\nname: x\n---\nbody\n')
    x = '100644 blob %s\tSKILL.md' % skill
    inner = mktree(ctx, repo, '100644 blob %s\tf' % skill)
    cases = (
        ('a symbolic link', (x, '120000 blob %s\tlink.md' % blob_sha(ctx, repo, b'../elsewhere.md')),
         'link.md'),
        ('a submodule', (x, '160000 commit 0123456789abcdef0123456789abcdef01234567\tsub'), 'sub'),
        ('a .GIT directory', (x, '040000 tree %s\t.GIT' % inner), '.GIT'),
        ('a reserved name', (x, '100644 blob %s\taux.md' % skill), 'aux.md'),
        ('a segment ending in .', (x, '100644 blob %s\ttraildot.' % skill), 'traildot.'),
        ('two paths that differ only in case',
         (x, '100644 blob %s\tA.md' % skill, '100644 blob %s\ta.md' % skill), 'a.md'),
        ('two directories that differ only in case',    # their files merge where case is ignored
         (x, '040000 tree %s\tDir' % inner, '040000 tree %s\tdir' % mktree(ctx, repo, '100644 blob %s\tg' % skill)), 'dir'),
        ('a file and a directory that differ only in case',
         (x, '100644 blob %s\tdir' % skill, '040000 tree %s\tDir' % inner), 'dir'),
    )
    for label, entries, needle in cases:
        commit = crafted(ctx, repo, entries)
        try:
            cache.read_tree(url, commit, 'skills/x')
            raised = ''
        except eng.UnsafeTree as e:
            raised = str(e)
        check(needle in raised, 'a tree with %s did not raise UnsafeTree naming %s: %r' % (label, needle, raised))
    # The path itself: a row whose path holds a bad segment is refused, with no git call needed.
    deep = crafted(ctx, repo, (x, '040000 tree %s\tdir.' % inner))
    for path in ('skills/x/dir.', 'skills/x/dir./f', 'skills/.git/x'):
        try:
            cache.read_tree(url, deep, path)
            raised = ''
        except eng.UnsafeTree as e:
            raised = str(e)
        check('dir.' in raised or '.git' in raised, 'read_tree of %s did not raise UnsafeTree: %r' % (path, raised))
    try:
        cache.read_tree(url, deep, 'skills/x')
        raised = ''
    except eng.UnsafeTree as e:
        raised = str(e)
    check('dir.' in raised, 'a bad segment under the row path did not raise UnsafeTree: %r' % (raised,))
    # A clean tree: a directory reads relative to itself, a file as one entry named by its base
    # name, the executable flag is mode 100755, an absent path is None, and a read is cached.
    nested = mktree(ctx, repo, '100644 blob %s\tdeep.md' % blob_sha(ctx, repo, b'deep\n'))
    pycache = mktree(ctx, repo, '100644 blob %s\tm.pyc' % blob_sha(ctx, repo, b'\0pyc'))
    run = blob_sha(ctx, repo, b'run\n')
    clean = crafted(ctx, repo, (x, '100755 blob %s\trun.sh' % run,
                                '040000 tree %s\t__pycache__' % pycache,
                                '040000 tree %s\tnested' % nested), 'clean')
    tree = cache.read_tree(url, clean, 'skills/x')
    check(tree.kind == 'dir' and tree.entries == [
        ('SKILL.md', b'---\nname: x\n---\nbody\n', False), ('__pycache__/m.pyc', b'\0pyc', False),
        ('nested/deep.md', b'deep\n', False), ('run.sh', b'run\n', True)],
          'read_tree of a directory is not its entries with the executable flag: %r' % (tree,))
    check(tree.hash() == eng.hash_entries(tree.entries)
          and tree.content_hash() == eng.content_hash(tree.entries)
          and tree.content_hash() == eng.hash_entries(tree.entries),
          'Tree.hash() or Tree.content_hash() is not hash_entries of the entries')
    one = [('SKILL.md', b'---\nname: x\n---\nbody\n', False)]
    file = cache.read_tree(url, clean, 'skills/x/SKILL.md')
    check(file.kind == 'file' and file.entries == one and file.hash() == eng.hash_entries(one),
          'read_tree of a file path is not one entry named by its base name: %r' % (file,))
    script = cache.read_tree(url, clean, 'skills/x/run.sh')
    check(script.kind == 'file' and script.entries == [('run.sh', b'run\n', True)],
          'the executable flag of a file path is lost')
    check(cache.read_tree(url, clean, 'skills/absent') is None
          and cache.read_tree(url, clean, 'skills/x/SKILL.md/nope') is None,
          'an absent path, or a path under a file, did not read as None')
    check(cache.read_tree(url, clean, 'skills/x') is tree, 'read_tree results are not cached per (url, commit, path)')
    dest = ctx.path('rt/dest')
    eng.materialize(tree, dest)
    on_disk = eng.read_disk(dest)
    wanted = sorted((rel, data) for rel, data, _ in tree.entries if not eng.is_ignored(rel))
    check(sorted((rel, data) for rel, data, _ in on_disk) == wanted,
          'materialize wrote something else than the entries that is_ignored does not match: %r' % (on_disk,))
    check(eng.tree_hash(dest) == tree.hash(), 'the materialized tree does not hash as the tree')
    if os.name != 'nt':
        modes = [os.stat(eng.fs(dest + '/' + rel)).st_mode & 0o111 for rel in ('SKILL.md', 'run.sh')]
        check(modes == [0, 0o111], 'materialize did not keep the executable bit on POSIX: %r' % (modes,))


# --- S3: --refresh and the resolution file ----------------------------------------------------------
def catalog_repo(ctx, rel: str, plugins: list, files: Optional[Mapping[str, bytes]] = None,
                 metadata=None) -> str:
    """A catalog repository: .claude-plugin/marketplace.json holds the plugins and the optional
    metadata, the other files sit under the repository. Returns the repository path."""
    extra = dict(files or {})
    doc = {'name': 'm', 'plugins': plugins}
    if metadata is not None:
        doc['metadata'] = metadata
    extra['.claude-plugin/marketplace.json'] = json.dumps(doc).encode('utf-8')
    return make_repo(ctx, rel, extra)


BAD_PATH = 'is not relative, or a segment is empty, "." or ".."'


def t_refresh_source_kinds(ctx):
    # §5.1: every catalog source kind. A relative string is the catalog repository at the catalog
    # commit; a github entry is the repository it names, not the catalog repository (GITHUB_URL
    # points at a local tree of repositories here); a url entry with a sha and a git-subdir entry
    # with a ref resolve as written; npm is unsupported-source; the relative "./plugins/x" is
    # unsafe-upstream, because the path rules of section 3.3 refuse a "." segment (escalated).
    # Every content repository is fetched once.
    eng = ctx.eng
    skill = b'---\nname: %s\n---\n%s\n'
    gh = make_repo(ctx, 'sk/gh/o/r', {'skills/g/SKILL.md': skill % (b'g', b'gh')})
    gh_tip = head(ctx, gh, 'main')
    repo = make_repo(ctx, 'sk/repo', {'sub/dir/skills/s/SKILL.md': skill % (b's', b'sub v1'),
                                      'skills/u/SKILL.md': skill % (b'u', b'u'),
                                      'skills/v/SKILL.md': skill % (b'v', b'v')})
    git_text(ctx, repo, 'tag', '-a', 'v1', '-m', 'v1')
    pinned = head(ctx, repo, 'main')
    v1 = head(ctx, repo, 'v1^{commit}')
    commit_files(ctx, 'sk/repo', {'sub/dir/skills/s/SKILL.md': skill % (b's', b'sub v2')}, 'v2')
    plugins = [
        {'name': 'rel', 'source': 'plugins/rel'},
        {'name': 'gh', 'source': {'source': 'github', 'repo': 'o/r'}},
        {'name': 'usha', 'source': {'source': 'url', 'url': repo, 'sha': pinned}},
        {'name': 'gsub', 'source': {'source': 'git-subdir', 'url': repo, 'path': 'sub/dir', 'ref': 'v1'}},
        {'name': 'npmx', 'source': {'source': 'npm', 'spec': '@scope/npmx'}},
        {'name': 'dotslash', 'source': './plugins/x'},
    ]
    cat = catalog_repo(ctx, 'sk/cat', plugins, {'plugins/rel/skills/r/SKILL.md': skill % (b'r', b'rel'),
                                                'plugins/x/SKILL.md': skill % (b'x', b'x')})
    cat_tip = head(ctx, cat, 'main')
    manifest = ''.join('%s\t%s@m\t%s\t-\n' % (n, plugin, p) for n, plugin, p in (
        ('rel', 'rel', 'skills/r'), ('gh', 'gh', 'skills/g'), ('sha', 'usha', 'skills/u'),
        ('sub', 'gsub', 'skills/s'), ('npmp', 'npmx', 'skills/n'), ('dot', 'dotslash', 'skills/d')))
    manifest += 'gv\tgit+%s@v1\tskills/v\t-\n' % repo
    root = eng.canonical_path(ctx.target('sk/t', manifest, 'm\t%s\tmain\n' % cat))
    cache = ctx.path('sk/cache')
    cat_url, gh_url, repo_url = (eng.canonical_url(p) for p in (cat, ctx.path('sk/gh/o/r'), repo))
    calls = []
    real_github, real_fetch = eng.GITHUB_URL, eng.Cache.fetch

    def counting_fetch(self, url, address):
        calls.append(url)
        return real_fetch(self, url, address)

    eng.GITHUB_URL, eng.Cache.fetch = ctx.path('sk/gh') + '/%s', counting_fetch
    try:
        rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': cache})
    finally:
        eng.GITHUB_URL, eng.Cache.fetch = real_github, real_fetch
    check(rc == 1 and out == 'target: %s (folder)\nrefresh: done - 5 of 7 rows resolved\n' % root,
          '--refresh: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(err == 'refresh: npmp: unsupported-source - source npm\n'
                'refresh: dot: unsafe-upstream - path ./plugins/x %s\n' % BAD_PATH,
          'the rows with a problem are not named on stderr with their detail:\n%s' % err)
    check(sorted(calls) == sorted([cat_url, gh_url, repo_url]),
          'the repositories fetched are not every catalog and content repository once: %r' % (calls,))
    t = eng.Target(root=root, kind='folder')
    fleet = eng.load_fleet(t)
    got = eng.read_resolution(cache, t, fleet)
    check(got is not None, 'read_resolution gave None right after --refresh')
    rows, repos = got
    check(list(rows) == ['dot', 'gh', 'gv', 'npmp', 'rel', 'sha', 'sub']
          and repos == sorted([cat_url, gh_url, repo_url]),
          'the resolution rows are not sorted by name with every repository: %r %r' % (list(rows), repos))

    def ok(name, url, ref, commit, path, tree):
        r = rows[name]
        check((r.status, r.url, r.ref, r.commit, r.path, r.tree, r.kind, r.detail)
              == ('ok', url, ref, commit, path, tree, 'dir', ''), '%s resolved to %r' % (name, r))

    ok('rel', cat_url, 'main', cat_tip, 'plugins/rel/skills/r', eng.tree_hash(ctx.path('sk/cat/plugins/rel/skills/r')))
    check(gh_tip != cat_tip, 'fixture: the github repository has the same tip as the catalog')
    ok('gh', gh_url, '', gh_tip, 'skills/g', eng.tree_hash(ctx.path('sk/gh/o/r/skills/g')))
    ok('sha', repo_url, pinned, pinned, 'skills/u', eng.tree_hash(ctx.path('sk/repo/skills/u')))
    ok('sub', repo_url, 'v1', v1, 'sub/dir/skills/s',
       eng.hash_entries([('SKILL.md', skill % (b's', b'sub v1'), False)]))
    ok('gv', repo_url, 'v1', v1, 'skills/v', eng.tree_hash(ctx.path('sk/repo/skills/v')))
    check((rows['npmp'].status, rows['npmp'].detail) == ('unsupported-source', 'source npm')
          and rows['npmp'].url == '' and rows['dot'].status == 'unsafe-upstream',
          'an npm entry or a ./ path did not give its status: %r %r' % (rows['npmp'], rows['dot']))
    raw = file_bytes(eng, eng.canonical_path(cache) + '/resolved/' + eng.key12(root) + '.tsv')
    check(raw is not None and raw.decode('utf-8').split('\n')[:3] == [
        '# format 1', 'manifest\t' + fleet.inputs['manifest'], 'marketplaces\t' + fleet.inputs['marketplaces']],
        'the resolution file does not open with the format line and the two input hashes: %r' % (raw,))


def t_refresh_definite_and_failed(ctx):
    # §5.3 Definite and failed resolutions, P5: a local path that does not exist or is not a git
    # repository, a ref or a path that a successful fetch does not hold, a catalog that is not
    # JSON and a plugin with no catalog entry are upstream-missing and stored; a failed fetch (a
    # remote that is not found: git's own answer, injected at the git call) leaves its row out.
    # Each is named on stderr, the other rows resolve, the exit is 1. A catalog path with ".." is
    # unsafe-upstream.
    eng = ctx.eng
    skill = b'---\nname: %s\n---\n%s\n'
    repo = make_repo(ctx, 'sk2/repo', {'skills/g/SKILL.md': skill % (b'g', b'g')})
    tip = head(ctx, repo, 'main')
    cat = catalog_repo(ctx, 'sk2/cat', [{'name': 'p', 'source': 'plugins/p'}, {'name': 'esc', 'source': '../x'}],
                       {'plugins/p/skills/p/SKILL.md': skill % (b'p', b'p')})
    badcat = make_repo(ctx, 'sk2/badcat', {'.claude-plugin/marketplace.json': b'{not json'})
    plain = ctx.mkdir('sk2/plain')
    absent = ctx.path('sk2/absent')
    remote = 'https://example.invalid/o/r'
    rows = (('missing', 'git+%s@main' % absent, 'skills/m'),
            ('notrepo', 'git+%s@main' % plain, 'skills/n'),
            ('norefs', 'git+%s@nosuch' % repo, 'skills/r'),
            ('nopath', 'git+%s@main' % repo, 'skills/absent'),
            ('noentry', 'absent@m', 'skills/e'),
            ('badcat', 'p@bad', 'skills/b'),
            ('esc', 'esc@m', 'skills/c'),
            ('net', 'git+%s@main' % remote, 'skills/x'),
            ('good', 'p@m', 'skills/p'))
    manifest = ''.join('%s\t%s\t%s\t-\n' % r for r in rows)
    root = eng.canonical_path(ctx.target('sk2/t', manifest, 'm\t%s\tmain\nbad\t%s\tmain\n' % (cat, badcat)))
    cache = ctx.path('sk2/cache')
    real_git = eng.git

    def not_found_git(args, **kw):
        if 'fetch' in args and remote in args:
            return subprocess.CompletedProcess(args, 128, stdout=b"remote: Repository not found.\n"
                                                             b"fatal: repository '%s/' not found\n" % remote.encode())
        return real_git(args, **kw)

    eng.git = not_found_git
    try:
        rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': cache})
    finally:
        eng.git = real_git
    check(rc == 1 and out == 'target: %s (folder)\nrefresh: done - 1 of 9 rows resolved\n' % root
          and 'Traceback' not in err, '--refresh with definite and failed rows: exit %d, stdout %r, stderr %r'
          % (rc, out, err))
    want = ['refresh: missing: upstream-missing - no git repository at %s' % absent,
            'refresh: notrepo: upstream-missing - no git repository at %s' % plain,
            'refresh: norefs: upstream-missing - ref nosuch not found',
            'refresh: nopath: upstream-missing - path skills/absent not found at %s' % tip[:12],
            'refresh: noentry: upstream-missing - no entry absent in the catalog',
            'refresh: badcat: upstream-missing - catalog is not valid JSON',
            'refresh: esc: unsafe-upstream - path ../x %s' % BAD_PATH,
            'refresh: net: fetch failed - repository not found or no access']
    check(err == ''.join(line + '\n' for line in want),
          'the rows with a problem are not each named with the reason of section 5.3:\n%s' % err)
    t = eng.Target(root=root, kind='folder')
    got = eng.read_resolution(cache, t, eng.load_fleet(t))
    check(got is not None, 'read_resolution gave None after a partial --refresh')
    stored, repos = got
    check(list(stored) == ['badcat', 'esc', 'good', 'missing', 'noentry', 'nopath', 'norefs', 'notrepo'],
          'the stored rows are not every row but the failed fetch, sorted by name: %r' % (list(stored),))
    check(stored['good'].status == 'ok' and stored['esc'].status == 'unsafe-upstream'
          and all(stored[n].status == 'upstream-missing'
                  for n in ('missing', 'notrepo', 'norefs', 'nopath', 'noentry', 'badcat')),
          'a stored row has the wrong status: %r' % (stored,))
    nopath = stored['nopath']
    check((nopath.url, nopath.ref, nopath.commit, nopath.path)
          == (eng.canonical_url(repo), 'main', tip, 'skills/absent'),
          'an upstream-missing row does not keep what resolved of it: %r' % (nopath,))
    check(repos == sorted([eng.canonical_url(p) for p in (cat, badcat, repo, absent, plain)] + [remote]),
          'the repository lines are not every catalog and content repository: %r' % (repos,))


def t_catalog_plugin_root(ctx):
    # §5.1 and the marketplace reference: a catalog's metadata.pluginRoot joins a bare source name
    # (a string with no / and not .) under the root, and the joined path then follows the path
    # rules of section 3.3 like every catalog path - so ./plugins and ../out give unsafe-upstream
    # (P2).
    eng = ctx.eng
    skill = b'---\nname: %s\n---\n%s\n'
    repo = make_repo(ctx, 'pr/repo', {'skills/g/SKILL.md': skill % (b'g', b'url')})
    cat = catalog_repo(ctx, 'pr/cat',
                       [{'name': 'x', 'source': 'x'}, {'name': 'y', 'source': 'plugins/y'},
                        {'name': 'u', 'source': {'source': 'url', 'url': repo}}],
                       {'plugins/x/skills/x/SKILL.md': skill % (b'x', b'joined'),
                        'plugins/y/skills/y/SKILL.md': skill % (b'y', b'kept')},
                       metadata={'pluginRoot': 'plugins'})
    dot = catalog_repo(ctx, 'pr/dot', [{'name': 'x2', 'source': 'x'}],
                       metadata={'pluginRoot': './plugins'})
    up = catalog_repo(ctx, 'pr/up', [{'name': 'x3', 'source': 'x'}],
                      metadata={'pluginRoot': '../out'})
    num = catalog_repo(ctx, 'pr/num', [{'name': 'x4', 'source': 'x'}],
                       {'x/skills/x/SKILL.md': skill % (b'x', b'num')},
                       metadata={'pluginRoot': 7})
    lst = catalog_repo(ctx, 'pr/lst', [{'name': 'x5', 'source': 'x'}],
                       {'x/skills/x/SKILL.md': skill % (b'x', b'lst')},
                       metadata=[])
    manifest = ''.join('%s\t%s@%s\t%s\t-\n' % r for r in (
        ('px', 'x', 'm', 'skills/x'), ('py', 'y', 'm', 'skills/y'), ('pu', 'u', 'm', 'skills/g'),
        ('x2', 'x2', 'd', 'skills/x'), ('x3', 'x3', 'w', 'skills/x'),
        ('x4', 'x4', 'n', 'skills/x'), ('x5', 'x5', 'e', 'skills/x')))
    markets = ''.join('%s\t%s\tmain\n' % m for m in (
        ('m', cat), ('d', dot), ('w', up), ('n', num), ('e', lst)))
    root = eng.canonical_path(ctx.target('pr/t', manifest, markets))
    cache = ctx.path('pr/cache')
    rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': cache})
    check(rc == 1 and out == 'target: %s (folder)\nrefresh: done - 5 of 7 rows resolved\n' % root,
          '--refresh: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(err == 'refresh: x2: unsafe-upstream - path ./plugins/x %s\n'
                 'refresh: x3: unsafe-upstream - path ../out/x %s\n' % (BAD_PATH, BAD_PATH),
          'the joined unsafe paths are not named on stderr with their detail:\n%s' % err)
    t = eng.Target(root=root, kind='folder')
    got = eng.read_resolution(cache, t, eng.load_fleet(t))
    check(got is not None, 'read_resolution gave None right after --refresh')
    rows, repos = got
    urls = [eng.canonical_url(p) for p in (cat, dot, up, num, lst, repo)]
    check(list(rows) == ['pu', 'px', 'py', 'x2', 'x3', 'x4', 'x5'] and repos == sorted(urls),
          'the resolution rows are not every row sorted by name with every repository: %r %r'
          % (list(rows), repos))

    def ok(name, url, ref, commit, path, tree):
        r = rows[name]
        check((r.status, r.url, r.ref, r.commit, r.path, r.tree, r.kind, r.detail)
              == ('ok', url, ref, commit, path, tree, 'dir', ''), '%s resolved to %r' % (name, r))

    ok('px', urls[0], 'main', head(ctx, cat, 'main'), 'plugins/x/skills/x',
       eng.tree_hash(ctx.path('pr/cat/plugins/x/skills/x')))
    ok('py', urls[0], 'main', head(ctx, cat, 'main'), 'plugins/y/skills/y',
       eng.tree_hash(ctx.path('pr/cat/plugins/y/skills/y')))
    ok('pu', urls[5], '', head(ctx, repo, 'main'), 'skills/g',
       eng.tree_hash(ctx.path('pr/repo/skills/g')))
    ok('x4', urls[3], 'main', head(ctx, num, 'main'), 'x/skills/x',
       eng.tree_hash(ctx.path('pr/num/x/skills/x')))
    ok('x5', urls[4], 'main', head(ctx, lst, 'main'), 'x/skills/x',
       eng.tree_hash(ctx.path('pr/lst/x/skills/x')))
    check((rows['x2'].status, rows['x2'].detail) == ('unsafe-upstream', 'path ./plugins/x %s' % BAD_PATH)
          and (rows['x3'].status, rows['x3'].detail) == ('unsafe-upstream', 'path ../out/x %s' % BAD_PATH),
          'a pluginRoot of ./plugins or ../out did not leave the joined path unsafe-upstream: %r %r'
          % (rows['x2'], rows['x3']))


def t_resolution_counts(ctx):
    # §5.3 Resolutions: the file is keyed by the target's real path and records the hashes of
    # manifest.tsv and marketplaces.tsv; read_resolution gives None once either file changed by
    # one byte.
    eng = ctx.eng
    skill = b'---\nname: %s\n---\n%s\n'
    repo = make_repo(ctx, 'sk3/repo', {'skills/g/SKILL.md': skill % (b'g', b'g')})
    cat = catalog_repo(ctx, 'sk3/cat', [{'name': 'p', 'source': 'plugins/p'}],
                       {'plugins/p/skills/p/SKILL.md': skill % (b'p', b'p')})
    manifest = '# note\na\tp@m\tskills/p\t-\nb\tgit+%s@main\tskills/g\t-\n' % repo
    root = eng.canonical_path(ctx.target('sk3/t', manifest, 'm\t%s\tmain\n' % cat))
    cache = ctx.path('sk3/cache')
    rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': cache})
    check(rc == 0 and out == 'target: %s (folder)\nrefresh: done - 2 of 2 rows resolved\n' % root and err == '',
          'a --refresh where every row resolves: exit %d, stdout %r, stderr %r' % (rc, out, err))
    t = eng.Target(root=root, kind='folder')
    fleet = eng.load_fleet(t)
    got = eng.read_resolution(cache, t, fleet)
    check(got is not None and sorted(got[0]) == ['a', 'b'] and all(r.status == 'ok' for r in got[0].values())
          and got[1] == sorted([eng.canonical_url(cat), eng.canonical_url(repo)]),
          'read_resolution does not give the two rows and the two repositories: %r' % (got,))
    raw = file_bytes(eng, eng.canonical_path(cache) + '/resolved/' + eng.key12(root) + '.tsv')
    check(raw is not None and raw.decode('utf-8').split('\n')[:3] == [
        '# format 1', 'manifest\t' + fleet.inputs['manifest'], 'marketplaces\t' + fleet.inputs['marketplaces']]
        and b'\r' not in raw and raw.endswith(b'\n'),
        'the resolution file is not LF with the format line and the two input hashes: %r' % (raw,))
    check(eng.read_resolution(ctx.path('sk3/nowhere'), t, fleet) is None,
          'an absent resolution file did not read as None')
    for rel, old, new in (('fleet/manifest.tsv', b'# note', b'# nota'),
                          ('fleet/marketplaces.tsv', b'\tmain\n', b'\tmian\n')):
        data = file_bytes(eng, root + '/' + rel)
        ctx.write('sk3/t/' + rel, data.replace(old, new))
        check(eng.read_resolution(cache, t, eng.load_fleet(t)) is None,
              'a one-byte change in %s did not make the stored resolution stale' % rel)
        ctx.write('sk3/t/' + rel, data)
    check(eng.read_resolution(cache, t, fleet) is not None, 'the stored resolution did not count again after a restore')


def t_no_cache_directory(ctx):
    # §5.3 Location: SKILLS_RESYNC_CACHE, else the platform's cache directory from the variables
    # of the environment; with none of them, --refresh refuses before it touches anything, and
    # the real home and the real cache are never read.
    eng = ctx.eng
    root = eng.canonical_path(ctx.target('nc/t', 'a\tp@m\tskills/a\t-\n', 'm\thttps://x/m\tmain\n'))
    rc, out, err = ctx.run('--refresh', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': None, 'HOME': None, 'USERPROFILE': None,
                                'LOCALAPPDATA': None, 'XDG_CACHE_HOME': None})
    check(rc == 1 and out == 'target: %s (folder)\n' % root
          and err == 'resync: no cache directory: set SKILLS_RESYNC_CACHE\n' and 'Traceback' not in out + err,
          '--refresh with no cache directory: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(eng.cache_root({'SKILLS_RESYNC_CACHE': ctx.path('nc/elsewhere')})
          == eng.canonical_path(ctx.path('nc/elsewhere')), 'SKILLS_RESYNC_CACHE is not the cache root')
    if os.name == 'nt':
        want = eng.cache_root({'LOCALAPPDATA': ctx.path('nc/local')})
        check(want == eng.canonical_path(ctx.path('nc/local/skills-resync')), 'Windows cache root is %r' % (want,))
    elif sys.platform == 'darwin':
        want = eng.cache_root({'HOME': ctx.path('nc/home')})
        check(want == eng.canonical_path(ctx.path('nc/home/Library/Caches/skills-resync')),
              'macOS cache root is %r' % (want,))
    else:
        want = [eng.cache_root({'XDG_CACHE_HOME': ctx.path('nc/xdg')}), eng.cache_root({'HOME': ctx.path('nc/home')})]
        check(want == [eng.canonical_path(ctx.path('nc/xdg/skills-resync')),
                       eng.canonical_path(ctx.path('nc/home/.cache/skills-resync'))],
              'Linux cache roots are %r' % (want,))


def t_d1_bad_input_no_traceback(ctx):
    # D1: bad input is a refusal or a row state that names the file and the line, never a
    # traceback: a manifest line that is not UTF-8, a catalog that is not JSON, and a resolution
    # file with a truncated line, a wrong field count or an unknown status (read directly; Task 5
    # reads it through --check).
    eng = ctx.eng
    skill = b'---\nname: %s\n---\n%s\n'
    repo = make_repo(ctx, 'd1/repo', {'skills/g/SKILL.md': skill % (b'g', b'g')})
    cat = make_repo(ctx, 'd1/cat', {'.claude-plugin/marketplace.json': b'[{oops'})
    bad = eng.canonical_path(ctx.target('d1/bad', 'a\tgit+%s@main\tskills/g\t-\n' % repo))
    ctx.write('d1/bad/fleet/manifest.tsv', b'# format 1\na\xff\tp@m\tskills/g\t-\n')
    cache = ctx.path('d1/cache')
    rc, out, err = ctx.run('--refresh', '--target', bad, env={'SKILLS_RESYNC_CACHE': cache})
    check(rc == 1 and out == 'target: %s (folder)\n' % bad
          and err == 'resync: %s/fleet/manifest.tsv: line 2: not UTF-8\n' % bad and 'Traceback' not in out + err,
          'a manifest line that is not UTF-8: exit %d, stdout %r, stderr %r' % (rc, out, err))
    root = eng.canonical_path(ctx.target('d1/t', 'a\tp@m\tskills/g\t-\n', 'm\t%s\tmain\n' % cat))
    rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': cache})
    check(rc == 1 and out == 'target: %s (folder)\nrefresh: done - 0 of 1 rows resolved\n' % root
          and err == 'refresh: a: upstream-missing - catalog is not valid JSON\n' and 'Traceback' not in out + err,
          'a catalog that is not JSON: exit %d, stdout %r, stderr %r' % (rc, out, err))
    t = eng.Target(root=root, kind='folder')
    fleet = eng.load_fleet(t)
    path = eng.canonical_path(cache) + '/resolved/' + eng.key12(root) + '.tsv'
    raw = file_bytes(eng, path)
    check(raw is not None and eng.read_resolution(cache, t, fleet) is not None,
          'the resolution file of an upstream-missing row was not written')
    fields = next(l for l in raw.split(b'\n') if l.startswith(b'row\t')).split(b'\t')
    check(len(fields) == 10, 'a row line does not hold 10 fields: %r' % (fields,))
    mangled = (b'\t'.join(fields[:-1]), b'\t'.join(fields[:2] + [b'refresh-needed'] + fields[3:]),
               b'\t'.join(fields + [b'extra']), raw.replace(b'\n', b'', 1))
    for data in mangled:
        with open(eng.fs(path), 'wb') as fh:
            fh.write(data)
        check(eng.read_resolution(cache, t, fleet) is None, 'a malformed resolution file was read: %r' % (data[:60],))
    with open(eng.fs(path), 'wb') as fh:
        fh.write(raw)
    check(eng.read_resolution(cache, t, fleet) is not None, 'the resolution file did not read again once restored')


def t_d1_bad_catalog_values(ctx):
    # D1: a NUL, another control character or a lone surrogate in a value of a catalog settles that
    # row alone, and its text is printed escaped. The good row of the same catalog resolves.
    eng = ctx.eng
    good = {'plug/skills/g/SKILL.md': b'---\nname: g\n---\n'}
    repo = make_repo(ctx, 'd2/repo', good)
    bad = (('nul-url', {'source': 'url', 'url': 'https://h/\0x'}, 'unsupported-source'),
           ('sur-url', {'source': 'url', 'url': 'https://h/\ud800'}, 'unsupported-source'),
           ('nul-local', {'source': 'url', 'url': '/a\0b'}, 'unsupported-source'),
           ('nul-gh', {'source': 'github', 'repo': 'o/\0r'}, 'unsupported-source'),
           ('nul-path', 'plug\0in', 'unsafe-upstream'), ('sur-path', 'plug\ud800', 'unsafe-upstream'),
           ('esc-path', {'source': 'git-subdir', 'url': repo, 'path': 'a\x1b[2J'}, 'unsafe-upstream'),
           ('nul-ref', {'source': 'url', 'url': repo, 'ref': 'ma\0in'}, 'upstream-missing'),
           ('sur-ref', {'source': 'url', 'url': repo, 'ref': 'ma\ud800'}, 'upstream-missing'),
           ('sur-kind', {'source': 'k\ud800'}, 'unsupported-source'))
    cat = catalog_repo(ctx, 'd2/cat', [{'name': n, 'source': s} for n, s, _ in bad] + [{'name': 'good', 'source': 'plug'}], good)
    root = eng.canonical_path(ctx.target('d2/t', ''.join('%s\t%s@m\tskills/g\t-\n' % (n, n) for n in [b[0] for b in bad] + ['good']),
                                         'm\t%s\tmain\n' % cat))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('d2/cache')}
    rc, out, err = ctx.run('--refresh', '--target', root, env=env)
    got = [l.split(' - ')[0] for l in err.splitlines()]
    check(rc == 1 and got == ['refresh: %s: %s' % (n, state) for n, _, state in bad] and 'done - 1 of 11 rows' in out,
          'bad catalog values: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(not re.search('[\0\x1b\ud800]', err) and '\\x00' in err and '\\ud800' in err, 'a bad value is printed as it is: %r' % err)
    st = states(state_checker(ctx, 'd2', root))
    check(st['good'].state == 'not-installed' and all(st[n].state == s for n, _, s in bad), 'the states after it are wrong: %r' % (st,))
    for s in ('https://h/\0x', '/a\0b', 'h/\ud800', 'git@h:a\nb'):
        check(eng.canonical_url(s) is None, 'canonical_url accepts %r' % s)
    check(not eng.path_ok('a\0b') and not eng.path_ok('a/\ud800') and eng.path_ok('à/b c'), 'path_ok is wrong on a control character')


def t_d1_no_traceback_from_the_machine(ctx):
    # D1, for what is on the disk: a targets.tsv that is a directory, a path or a file name that is
    # not UTF-8 (Linux), and the last net of cli() for any other I/O error. The net takes neither a
    # signal nor the exit code of a usage error, and with --all the next target still runs.
    eng = ctx.eng
    ctx.mkdir('d3/cache/targets.tsv')
    env = {'SKILLS_RESYNC_CACHE': ctx.path('d3/cache')}
    listed = eng.canonical_path(ctx.path('d3/cache')) + '/targets.tsv'
    for argv in (('--targets',), ('--check', '--all'), ('--forget', 'x')):
        rc, out, err = ctx.run(*argv, env=env)
        check(rc == 1 and out == '' and err.startswith('resync: %s: cannot be read - ' % listed),
              '%s with a targets.tsv that is a directory: exit %d, %r %r' % (argv[0], rc, out, err))
    root, repo = fleet_world(ctx, 'd1m', git_row(ctx, 'd1m', 'demo'))
    second = eng.canonical_path(ctx.target('d1m/u', ''))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('d1m/cache')}
    ctx.write('d1m/cache/targets.tsv', ('# format 1\n%s\n%s\n' % (root, second)).encode('utf-8'))

    def broken(error):
        def make(real):
            def load(t, *rest):
                if t.root == root:
                    raise error
                return real(t, *rest)
            return load
        return make

    for error, text in ((PermissionError(13, 'Permission denied', eng.fs(root + '/x')), '%s/x: Permission denied' % root),
                        (ValueError('embedded null byte'), 'embedded null byte')):
        with patched(eng, 'load_fleet', broken(error)):
            rc, out, err = ctx.run('--check', '--target', root, env=env)
            check(rc == 1 and err == 'resync: %s\n' % text, 'an I/O error: exit %d, stderr %r' % (rc, err))
            rc, out, err = ctx.run('--check', '--all', env=env)
            check(rc == 1 and err == 'resync: %s\n' % text and 'target: %s (folder)\n\nOK: none\n' % second in out,
                  'an I/O error of one target stops --all: exit %d, %r %r' % (rc, out, err))
    with patched(eng, 'load_fleet', broken(eng.Interrupted(143))):
        raised, out, err = run_caught(ctx, '--check', '--target', root, env=env)
    check(isinstance(raised, eng.Interrupted) and raised.code == 143 and err == '', 'the last net takes a signal: %r %r' % (raised, err))
    check(ctx.run('--bogus')[0] == 2 and ctx.run('--check', '--bogus')[0] == 2, 'a usage error does not exit 2')
    if not sys.platform.startswith('linux'):    # the other filesystems refuse such a name
        return
    name = os.fsdecode(b'\xe9')
    put(eng, root + '/skills/demo/' + name, b'x\n')
    install(ctx, 'd1m', root, 'skills/demo')
    commit = head(ctx, repo, 'main')
    write_lock(ctx, root, lock_text(ctx, 'd1m', [('demo', 'skills/demo', 'skills/demo', '-', '', eng.tree_hash(root + '/skills/demo'))]))
    commit_files(ctx, 'd1m/repo', {'skills/demo/SKILL.md': V2}, 'v2')
    check(refresh_world(ctx, 'd1m', root) == 0 and commit != head(ctx, repo, 'main'), 'fixture: the second --refresh failed')
    plan = plan_json(ctx, 'd1m', root)
    check(item_of(plan, 'demo')['files']['removed'] == [name], 'a file name that is not UTF-8 is not in the plan: %r' % (plan,))
    odd = ctx.path('d1m/t') + name
    shutil.copytree(root + '/fleet', odd + '/fleet')
    for argv in (('--clean',), ('--refresh',), ('--check',), ('--plan',)):
        rc, out, err = ctx.run(*argv, '--target', odd, env=env)
        check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n' % odd), '%s of a target that is not UTF-8: exit %d, %r %r'
              % (argv[0], rc, out[:200], err))


# --- S3: row states, --check and --status -------------------------------------------------------------
DEMO = b'---\nname: demo\n---\na\nb\nc\nd\ne\nf\ng\n'
AGENT = b'# a\none\n'
LOCAL = DEMO.replace(b'\nd\n', b'\nLOCAL\n')


def put(eng, path: str, data: bytes) -> None:
    """Bytes to an absolute path, the parent directories made."""
    os.makedirs(eng.fs(eng.posix_dirname(path)), exist_ok=True)
    with open(eng.fs(path), 'wb') as fh:
        fh.write(data)


def git_row(ctx, rel: str, name: str, path: str = 'skills/demo', dest: str = '-',
            regime: Optional[str] = None) -> str:
    """A manifest line for a git+ row of the repository that fleet_world makes under <rel>."""
    fields = [name, 'git+%s@main' % ctx.path(rel + '/repo'), path, dest]
    return '\t'.join(fields + ([regime] if regime else [])) + '\n'


def state_cache(ctx, rel: str):
    """The cache of a world: the engine's Cache over <root>/<rel>/cache, in the fixture's environment."""
    return ctx.eng.Cache(ctx.path(rel + '/cache'), ctx.env())


def fleet_world(ctx, rel: str, manifest: str, marketplaces: Optional[str] = None,
                lock: Optional[str] = None, files: Optional[Mapping[str, bytes]] = None) -> Tuple[str, str]:
    """A source repository at <root>/<rel>/repo (main holds skills/demo/SKILL.md with frontmatter
    and agents/a.md, or the files given), a target at <root>/<rel>/t with the fleet files given as
    text, and one --refresh of it into <root>/<rel>/cache. Returns (target root, repository),
    canonical."""
    eng = ctx.eng
    repo = make_repo(ctx, rel + '/repo', dict(files) if files is not None
                     else {'skills/demo/SKILL.md': DEMO, 'agents/a.md': AGENT})
    root = eng.canonical_path(ctx.target(rel + '/t', manifest, marketplaces, lock))
    rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path(rel + '/cache')})
    check(rc in (0, 1) and out.startswith('target: %s (folder)\n' % root) and 'refresh: done' in out,
          'fixture: --refresh of %s: exit %d, stdout %r, stderr %r' % (rel, rc, out, err))
    return root, eng.canonical_path(repo)


def refresh_world(ctx, rel: str, root: str) -> int:
    """--refresh of a world again, after its repository moved: the exit code."""
    rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path(rel + '/cache')})
    check(out.startswith('target: %s (folder)\n' % root) and 'refresh: done' in out,
          'fixture: --refresh of %s: exit %d, stdout %r, stderr %r' % (rel, rc, out, err))
    return rc


def state_world(ctx, rel: str) -> Tuple[str, str]:
    """The world of the state fixtures: the directory row demo and the file row a (agents/a.md),
    both from the repository at main; nothing is installed and there is no lock yet."""
    manifest = git_row(ctx, rel, 'demo') + git_row(ctx, rel, 'a', 'agents/a.md', 'agents/a.md')
    return fleet_world(ctx, rel, manifest)


def state_checker(ctx, rel: str, root: str):
    """A fresh Checker of the target at root: the fleet files and the stored resolution are read
    again, so an edit between two checks is seen."""
    eng = ctx.eng
    t = eng.Target(root=root, kind='folder')
    engine = eng.Engine(ctx.env(SKILLS_RESYNC_CACHE=ctx.path(rel + '/cache')), ctx.no_engine)
    return eng.Checker(engine, t, eng.load_fleet(t))


def states(checker) -> Dict[str, object]:
    """The RowStates of a Checker by name."""
    return {s.name: s for s in checker.states()}


def install(ctx, rel: str, root: str, dest: str, path: str = 'skills/demo', commit: str = '') -> str:
    """A copy of the tree at commit (main's tip by default) at <root>/<dest>, read from the cache
    as --apply reads it. Returns the live path."""
    eng = ctx.eng
    cache = state_cache(ctx, rel)
    url = eng.canonical_url(ctx.path(rel + '/repo'))
    tree = cache.read_tree(url, commit or cache.resolve(url, 'main'), path)
    check(tree is not None, 'fixture: %s is not in the cache at %s' % (path, commit or 'main'))
    eng.materialize(tree, root + '/' + dest)
    return root + '/' + dest


def lock_text(ctx, rel: str, rows) -> str:
    """lock.tsv rows as text: each row is (name, dest, path, commit[, url, tree]); an empty url is
    the repository's, an empty tree hash is read from the cache at (commit, path)."""
    eng = ctx.eng
    cache = state_cache(ctx, rel)
    url = eng.canonical_url(ctx.path(rel + '/repo'))
    out = []
    for row in rows:
        name, dest, path, commit = row[:4]
        u = row[4] if len(row) > 4 and row[4] else url
        tree = row[5] if len(row) > 5 and row[5] else cache.read_tree(url, commit, path).hash()
        out.append('\t'.join((name, dest, u, commit, path, tree)))
    return ''.join(line + '\n' for line in out)


def write_lock(ctx, root: str, text: str) -> None:
    put(ctx.eng, root + '/fleet/lock.tsv', (ctx.eng.FORMAT_LINE + '\n' + text).encode('utf-8'))


def patch_of(ctx, rel: str, before: Mapping[str, bytes], after: Mapping[str, bytes]) -> bytes:
    """The patch fleet/patches/<name>.patch holds for an edit of before into after: git diff
    --no-index of the two trees under a scratch directory, paths a/<file> and b/<file>, the
    regime line untouched."""
    eng = ctx.eng
    work = ctx.mkdir(rel + '/patchwork')
    for side, files in (('a', before), ('b', after)):
        for name, data in files.items():
            put(eng, work + '/' + side + '/' + name, data)
    e = ctx.env()
    e['GIT_CEILING_DIRECTORIES'] = eng.posix_dirname(work)
    p = eng.git(['-C', work, 'diff', '--no-index', '--no-color', '--no-ext-diff', '--no-textconv',
                 '--no-prefix', '--', 'a', 'b'], capture=True, merge_stderr=True, env=e)
    eng.rmtree(work)
    check(p.returncode == 1 and p.stdout.startswith(b'diff --git'), 'fixture: no patch for %s:\n%s'
          % (rel, p.stdout.decode('utf-8', 'replace')))
    return p.stdout


def flagged(eng, data: bytes) -> bytes:
    """A SKILL.md with the regime line set (§3.7 write)."""
    return eng.set_flag(data, True)


def t_states_install(ctx):
    # §6 presence: no lock line and no copy is not-installed, at the newest upstream; a lock line
    # and no copy is missing, at the locked commit while it is on-ref.
    eng = ctx.eng
    root, repo = state_world(ctx, 'si')
    c1 = head(ctx, repo, 'main')
    st = states(state_checker(ctx, 'si', root))
    check([s.name for s in st.values()] == ['demo', 'a'], 'states are not the manifest rows in order: %r' % (list(st),))
    for name in ('demo', 'a'):
        s = st[name]
        check(s.state == 'not-installed' and s.row.name == name and s.lock is None and s.res is not None
              and s.live is None and s.at == 'newest' and s.commit == c1 and not s.off_ref,
              '%s without a lock and without a copy is not not-installed at the newest: %r' % (name, s))
    check(st['demo'].row.regime == 'upstream' and st['a'].row.dest == 'agents/a.md', 'the fixture rows did not load')
    write_lock(ctx, root, lock_text(ctx, 'si', [('demo', 'skills/demo', 'skills/demo', c1),
                                                ('a', 'agents/a.md', 'agents/a.md', c1)]))
    st = states(state_checker(ctx, 'si', root))
    for name in ('demo', 'a'):
        s = st[name]
        check(s.state == 'missing' and s.lock is not None and s.live is None and s.at == 'locked'
              and s.commit == c1 and not s.off_ref and eng.BUCKETS[s.state] == 'INSTALL',
              '%s with a lock line and no copy is not missing at the locked commit: %r' % (name, s))


def t_states_ok(ctx):
    # §6 steps 5 and 8: a copy equal to the locked tree is identical; with a patch that replays to
    # the live copy, local-only; an edit no patch holds is unsnapshotted; a patch whose replay no
    # longer gives the live copy is patch-stale. The file row follows the same rules.
    eng = ctx.eng
    root, repo = state_world(ctx, 'so')
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'so', root, 'skills/demo')
    agent = install(ctx, 'so', root, 'agents/a.md', 'agents/a.md')
    write_lock(ctx, root, lock_text(ctx, 'so', [('demo', 'skills/demo', 'skills/demo', c1),
                                                ('a', 'agents/a.md', 'agents/a.md', c1)]))
    st = states(state_checker(ctx, 'so', root))
    check(st['demo'].state == 'identical' and st['a'].state == 'identical',
          'a copy equal to the locked tree is not identical: %r %r' % (st['demo'], st['a']))
    check(st['demo'].live == eng.tree_hash(live) and st['a'].live == eng.tree_hash(agent, name='a.md')
          and st['demo'].flag_live is False and st['demo'].flag_want is False,
          'live is not the tree hash of the live copy, or the flags of an unflagged copy are wrong: %r' % (st['demo'],))
    check(st['a'].flag_live is None and st['a'].flag_want is None, 'a file row has a regime: %r' % (st['a'],))
    demo_patch = patch_of(ctx, 'so', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL})
    put(eng, root + '/fleet/patches/demo.patch', demo_patch)
    put(eng, live + '/SKILL.md', LOCAL)
    st = states(state_checker(ctx, 'so', root))
    check(st['demo'].state == 'local-only' and st['a'].state == 'identical',
          'a replaying patch does not give local-only: %r' % (st['demo'],))
    agent_edit = AGENT.replace(b'one', b'ONE')
    put(eng, root + '/fleet/patches/a.patch', patch_of(ctx, 'so', {'a.md': AGENT}, {'a.md': agent_edit}))
    put(eng, agent, agent_edit)
    st = states(state_checker(ctx, 'so', root))
    check(st['demo'].state == 'local-only' and st['a'].state == 'local-only',
          'the file row with a replaying patch is not local-only: %r' % (st['a'],))
    eng.rm_f(root + '/fleet/patches/demo.patch')
    eng.rm_f(root + '/fleet/patches/a.patch')
    st = states(state_checker(ctx, 'so', root))
    check(st['demo'].state == 'unsnapshotted' and st['a'].state == 'unsnapshotted'
          and eng.BUCKETS[st['demo'].state] == 'REVIEW',
          'an edit with no patch is not unsnapshotted: %r %r' % (st['demo'], st['a']))
    put(eng, root + '/fleet/patches/demo.patch', demo_patch)
    put(eng, live + '/SKILL.md', LOCAL.replace(b'\ng\n', b'\nG\n'))
    st = states(state_checker(ctx, 'so', root))
    check(st['demo'].state == 'patch-stale' and eng.BUCKETS[st['demo'].state] == 'REVIEW' and st['a'].state == 'unsnapshotted',
          'an edit beyond the patch is not patch-stale: %r' % (st['demo'],))
    put(eng, live + '/SKILL.md', LOCAL)
    st = states(state_checker(ctx, 'so', root))
    check(st['demo'].state == 'local-only', 'the patch that gives the live copy again is not local-only: %r'
          % (st['demo'],))


def t_states_update(ctx):
    # §6 steps 6 and 7: a new upstream commit is update-available with both commits in the detail;
    # a patch that neither replays on the new tree nor merges with it (t_states_merge) is
    # patch-rejects; a live flag that differs from
    # the declaration is regime-drift; an upstream change of only its flag line is regime-drift
    # under regime upstream (P6: the declared flag is the newest tree's).
    eng = ctx.eng
    root, repo = state_world(ctx, 'su')
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'su', root, 'skills/demo')
    agent = install(ctx, 'su', root, 'agents/a.md', 'agents/a.md')
    write_lock(ctx, root, lock_text(ctx, 'su', [('demo', 'skills/demo', 'skills/demo', c1),
                                                ('a', 'agents/a.md', 'agents/a.md', c1)]))
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'su', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    put(eng, live + '/SKILL.md', LOCAL)
    st = states(state_checker(ctx, 'su', root))
    check(st['demo'].state == 'local-only' and st['a'].state == 'identical', 'the world before the update is wrong: %r %r'
          % (st['demo'], st['a']))
    # v2 rewrites the line the patch owns and moves the agent file.
    commit_files(ctx, 'su/repo', {'skills/demo/SKILL.md': DEMO.replace(b'\nd\n', b'\nD\n'),
                                  'agents/a.md': b'# a\ntwo\n'}, 'v2')
    check(refresh_world(ctx, 'su', root) == 0, 'the second --refresh failed')
    c2 = head(ctx, repo, 'main')
    st = states(state_checker(ctx, 'su', root))
    check(st['a'].state == 'update-available' and eng.BUCKETS[st['a'].state] == 'UPDATE'
          and st['a'].detail == '%s -> %s' % (c1[:12], c2[:12]) and st['a'].live == eng.tree_hash(agent, name='a.md'),
          'a new upstream commit is not update-available with both commits: %r' % (st['a'],))
    check(st['demo'].state == 'patch-rejects' and eng.BUCKETS[st['demo'].state] == 'REVIEW' and c2[:12] in st['demo'].detail,
          'a patch that conflicts with the new tree is not patch-rejects: %r' % (st['demo'],))
    # The flag removed by hand under a slash declaration.
    root2, repo2 = fleet_world(ctx, 'su2', git_row(ctx, 'su2', 'demo', regime='slash')
                               + git_row(ctx, 'su2', 'a', 'agents/a.md', 'agents/a.md'))
    c = head(ctx, repo2, 'main')
    live2 = install(ctx, 'su2', root2, 'skills/demo')
    put(eng, live2 + '/SKILL.md', flagged(eng, DEMO))
    write_lock(ctx, root2, lock_text(ctx, 'su2', [('demo', 'skills/demo', 'skills/demo', c)]))
    st = states(state_checker(ctx, 'su2', root2))
    check(st['demo'].state == 'identical' and st['demo'].flag_live is True and st['demo'].flag_want is True,
          'a slash row with the flag set is not identical: %r' % (st['demo'],))
    put(eng, live2 + '/SKILL.md', DEMO)
    st = states(state_checker(ctx, 'su2', root2))
    check(st['demo'].state == 'regime-drift' and eng.BUCKETS[st['demo'].state] == 'UPDATE' and st['demo'].flag_live is False
          and st['demo'].flag_want is True, 'the live flag removed under a slash declaration is not regime-drift: %r'
          % (st['demo'],))
    # P6: upstream adds the flag line only; the content hashes agree, the regime does not.
    root3, repo3 = state_world(ctx, 'su3')
    live3 = install(ctx, 'su3', root3, 'skills/demo')
    write_lock(ctx, root3, lock_text(ctx, 'su3', [('demo', 'skills/demo', 'skills/demo', head(ctx, repo3, 'main'))]))
    commit_files(ctx, 'su3/repo', {'skills/demo/SKILL.md': flagged(eng, DEMO)}, 'flag only')
    check(refresh_world(ctx, 'su3', root3) == 0, 'the second --refresh of su3 failed')
    st = states(state_checker(ctx, 'su3', root3))
    check(st['demo'].state == 'regime-drift' and st['demo'].flag_live is False and st['demo'].flag_want is True
          and st['a'].state == 'not-installed', 'an upstream change of only the flag line is not regime-drift (P6): %r'
          % (st['demo'],))


def t_state_crlf_live_copy(ctx):
    # Review Focus 2: a project committed with fleet/ and checked out with core.autocrlf=true has
    # every text line of the live copy in CRLF. Under a slash declaration, with the flag line, the
    # row is identical; with a patch it is local-only; never REVIEW.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'cr', git_row(ctx, 'cr', 'demo', regime='slash')
                             + git_row(ctx, 'cr', 'a', 'agents/a.md', 'agents/a.md'))
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'cr', root, 'skills/demo')

    def crlf(data: bytes) -> bytes:
        return data.replace(b'\n', b'\r\n')

    put(eng, live + '/SKILL.md', crlf(flagged(eng, DEMO)))
    write_lock(ctx, root, lock_text(ctx, 'cr', [('demo', 'skills/demo', 'skills/demo', c1)]))
    st = states(state_checker(ctx, 'cr', root))
    check(st['demo'].state == 'identical' and st['demo'].flag_live is True and st['demo'].flag_want is True,
          'a CRLF live copy with the flag under a slash declaration is not identical: %r' % (st['demo'],))
    check(st['demo'].live == eng.tree_hash(live) != c1 and eng.BUCKETS[st['demo'].state] == 'OK', 'the CRLF row is not in OK')
    patch = patch_of(ctx, 'cr', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL})
    put(eng, root + '/fleet/patches/demo.patch', patch)
    put(eng, live + '/SKILL.md', crlf(flagged(eng, LOCAL)))
    st = states(state_checker(ctx, 'cr', root))
    check(st['demo'].state == 'local-only' and eng.BUCKETS[st['demo'].state] == 'OK',
          'a CRLF live copy with an edit the patch holds is not local-only: %r' % (st['demo'],))


def t_replay_inside_git_repo(ctx):
    # §13 rule 7: git runs in scratch directories outside every target, under a ceiling at the
    # scratch directory's parent. With the temp root inside a git repository, replay still patches
    # the file: without the ceiling git reads the patch paths against that repository and silently
    # patches nothing. The reverse replay, a refusal and the CRLF fold follow.
    eng = ctx.eng
    repo = ctx.mkdir('rp/repo')
    eng.git(['init', repo], capture=True, merge_stderr=True)
    tmp = ctx.mkdir('rp/repo/tmp')
    patch = (b'diff --git a/f.txt b/f.txt\n--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-one\n+two\n')
    got = eng.replay([('f.txt', b'one\n', False)], patch, tmp)
    check(got == [('f.txt', b'two\n', False)], 'replay patched nothing inside a git repository: %r' % (got,))
    check(eng.replay([('f.txt', b'two\n', False)], patch, tmp, reverse=True) == [('f.txt', b'one\n', False)],
          'the reverse replay does not undo the patch')
    check(eng.replay([('f.txt', b'other\n', False)], patch, tmp) is None, 'replay did not refuse a patch that does not apply')
    check(eng.replay([('f.txt', b'one\r\n', False)], patch.replace(b'\n', b'\r\n'), tmp) == [('f.txt', b'two\n', False)],
          'replay did not fold the CRLF of the entries or of the patch')
    check(os.listdir(eng.fs(tmp)) == [], 'replay left its scratch directory behind: %r' % (os.listdir(eng.fs(tmp)),))


def t_merge_three_way(ctx):
    # §3.6 three-way merge, per file: base is the tree the patch was written against, patched the
    # same tree with the patch, newest the tree an item would write. Text is LF-folded. newest equal
    # to base gives the patched file and patched equal to base the newest one (a file added,
    # changed or deleted on one side), and three different contents give git merge-file --diff3:
    # merged when the changes are apart, a conflict when they touch (the same line edited on both
    # sides, the line under it edited, a line added next to it). A file both sides add with another
    # content, a binary file changed on both sides and a file deleted on one side changed on the
    # other are conflicts. The entries are the best effort: the markers of git where lines meet,
    # the patched file where no merge is possible or where git merge-file fails, with the bit of
    # the side that changed it (the bit has two values, so both sides that change it agree).
    # The refusals of replay hold. patched() replays first and merges only against another tree.
    eng = ctx.eng
    tmp = ctx.mkdir('mrg')
    base = b'a\nb\nc\nd\ne\nf\ng\n'
    edit = base.replace(b'\nd\n', b'\nD\n')
    apart = base.replace(b'\ng\n', b'\nG\n')
    merged = apart.replace(b'\nd\n', b'\nD\n')

    def f(data: bytes, executable: bool = False) -> list:
        return [('f', data, executable)]

    def merge(b, o, n):
        return eng.merge(b, o, n, tmp)

    check(merge(f(base), f(edit), f(base)) == (f(edit), []), 'a file only the patch changed is not the patched one')
    check(merge(f(base), f(base), f(apart, True)) == (f(apart, True), []),
          'a file only upstream changed is not the newest one, executable bit included')
    check(merge(f(base), f(base), []) == ([], []), 'a file upstream deleted is not deleted')
    check(merge(f(base), [], f(base)) == ([], []), 'a file the patch deleted is not deleted')
    check(merge([], f(b'n\n'), f(b'n\n')) == (f(b'n\n'), []), 'a file both sides add alike is a conflict')
    check(merge(f(base), f(edit), f(edit)) == (f(edit), []), 'the same edit on both sides is a conflict')
    check(merge(f(base), [], []) == ([], []), 'the same deletion on both sides is a conflict')
    got, conflicts = merge(f(base), f(edit), f(apart))
    check(got == f(merged) and conflicts == [], 'changes apart do not merge: %r %r' % (got, conflicts))
    got, conflicts = merge(f(base), f(edit), f(apart.replace(b'\n', b'\r\n')))
    check(got == f(merged) and conflicts == [], 'the sides are not LF-folded before the merge: %r %r' % (got, conflicts))
    got, conflicts = merge(f(base), f(edit, True), f(apart))
    check((got, conflicts) == (f(merged, True), []), 'the bit the patch set is lost in a merge: %r %r' % (got, conflicts))
    got, conflicts = merge(f(base), f(edit), f(apart, True))
    check((got, conflicts) == (f(merged, True), []), 'the bit upstream set is lost in a merge: %r %r' % (got, conflicts))
    got, conflicts = merge(f(base), f(edit, True), f(apart, True))
    check((got, conflicts) == (f(merged, True), []),
          'a bit that both sides set is a conflict: %r %r' % (got, conflicts))

    def failing_merge_file(real):
        def git(args, **kw):
            # git merge-file that cannot open a side: exit 255 (an error, not a conflict), the
            # text in stdout where merge_stderr puts it.
            if 'merge-file' in args:
                return subprocess.CompletedProcess(args, 255, stdout=b'error: could not open ours: No such file or directory\n')
            return real(args, **kw)
        return git

    with patched(eng, 'git', failing_merge_file):
        got, conflicts = merge(f(base), f(edit), f(apart))
    check(conflicts == ['f'] and got == f(edit), 'a merge-file that fails does not keep the patched file: %r %r'
          % (got, conflicts))
    for label, theirs, letter in (
            ('the same line edited on both sides', base.replace(b'\nd\n', b'\nX\n'), b'X'),
            ('the line under the edited one edited', base.replace(b'\ne\n', b'\nE\n'), b'E'),
            ('a line added next to the edited one', base.replace(b'c\nd\n', b'c\nX\nd\n'), b'X')):
        got, conflicts = merge(f(base), f(edit), f(theirs))
        data = got[0][1] if len(got) == 1 else b''
        check(conflicts == ['f'] and b'<<<<<<<' in data and b'>>>>>>>' in data and b'\nD\n' in data
              and b'\n%s\n' % letter in data, '%s is not a conflict with both sides kept: %r %r' % (label, got, conflicts))
    for label, b, o, n in (
            ('a file both sides add with another content', [], f(b'one\n'), f(b'two\n')),
            ('a binary file changed on both sides', f(b'\0\x01\n'), f(b'\0\x02\n'), f(b'\0\x03\n')),
            ('a file the patch deleted and upstream changed', f(base), [], f(apart)),
            ('a file upstream deleted and the patch changed', f(base), f(edit), [])):
        got, conflicts = merge(b, o, n)
        check(conflicts == ['f'] and got == o, '%s is not a conflict that keeps the patched file: %r %r' % (label, got, conflicts))
    check(merge(f(base), f(edit), [('f', eng.LINK_MARK + b'target', False)]) == (None, [])
          and merge(f(base), [('.git/x', b'x\n', False)], f(base)) == (None, []),
          'a side with a link or an unsafe path is merged')
    patch = b'diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,7 +1,7 @@\n a\n b\n c\n-d\n+D\n e\n f\n g\n'
    check(eng.patched(f(base), patch, f(base), tmp) == (f(edit), 'replays', []),
          'a patch that git apply takes is not replayed')
    check(eng.patched(f(apart), patch, f(base), tmp) == (f(merged), 'merges', []),
          'a patch that git apply refuses on the new tree is not merged against the locked tree')
    check(eng.patched(f(apart), patch, None, tmp) == (None, '', [])
          and eng.patched(f(apart), patch, f(apart), tmp) == (None, '', []),
          'a patch is merged without a locked tree, or against the tree of the item itself')
    got, how, conflicts = eng.patched(f(base.replace(b'\ne\n', b'\nE\n')), patch, f(base), tmp)
    check(how == 'merges' and conflicts == ['f'] and b'<<<<<<<' in got[0][1],
          'a conflicting merge does not give the best effort with its file: %r %r' % (got, conflicts))
    check(os.listdir(eng.fs(tmp)) == [], 'merge left its scratch directory behind: %r' % (os.listdir(eng.fs(tmp)),))


def t_states_adopt_move(ctx):
    # §6 Adoptable, Moved, renamed and orphaned. Content without a lock that equals an older
    # on-ref commit is adoptable at that commit, not at the newest; each line of the moved table
    # has its row; a row whose dest an orphaned lock line names is renamed; a lock line nobody
    # claims is orphaned; a copy that matches no commit is conflict.
    eng = ctx.eng
    root, repo = state_world(ctx, 'am')
    c1 = head(ctx, repo, 'main')
    v2 = DEMO.replace(b'\ng\n', b'\nv2\n')
    commit_files(ctx, 'am/repo', {'skills/demo/SKILL.md': v2}, 'v2')
    check(refresh_world(ctx, 'am', root) == 0, 'the second --refresh of am failed')
    c2 = head(ctx, repo, 'main')
    rows = [git_row(ctx, 'am', 'ad', dest='skills/ad'), git_row(ctx, 'am', 'an', dest='skills/an'),
            git_row(ctx, 'am', 'af', 'agents/a.md', 'agents/af.md')]
    rows += [git_row(ctx, 'am', 'm%d' % i, dest='skills/m%d' % i) for i in (1, 2, 3, 4, 5)]
    rows.append(git_row(ctx, 'am', 'm6', dest='skills/m6', regime='slash'))
    rows += [git_row(ctx, 'am', 'r1', dest='skills/r1'), git_row(ctx, 'am', 'cf', dest='skills/cf')]
    put(eng, root + '/fleet/manifest.tsv', (eng.FORMAT_LINE + '\n' + ''.join(rows)).encode('utf-8'))
    check(refresh_world(ctx, 'am', root) == 0, 'the --refresh after the manifest was rewritten failed')
    lock = lock_text(ctx, 'am', [('m%d' % i, 'skills/o%d' % i, 'skills/demo', c1) for i in range(1, 7)]
                     + [('oldr1', 'skills/r1', 'skills/demo', c1), ('ghost', 'skills/ghost', 'skills/demo', c1)])
    write_lock(ctx, root, lock)
    # Adoption: at the older commit, at the newest, and a file row.
    install(ctx, 'am', root, 'skills/ad', commit=c1)
    install(ctx, 'am', root, 'skills/an')
    install(ctx, 'am', root, 'agents/af.md', 'agents/a.md', c1)
    # The moved table.
    install(ctx, 'am', root, 'skills/o1', commit=c1)                       # old present, new absent
    install(ctx, 'am', root, 'skills/m2', commit=c1)                       # old absent, new matching
    install(ctx, 'am', root, 'skills/o3', commit=c1)                       # both present, new matching
    install(ctx, 'am', root, 'skills/m3', commit=c1)
    put(eng, root + '/skills/m5/SKILL.md', LOCAL)                          # new present, not matching
    install(ctx, 'am', root, 'skills/m6', commit=c1)                       # new matching, regime not
    install(ctx, 'am', root, 'skills/r1', commit=c1)                       # renamed
    put(eng, root + '/skills/cf/SKILL.md', DEMO.replace(b'\na\n', b'\nX\n'))   # conflict
    st = states(state_checker(ctx, 'am', root))
    check([s.name for s in st.values()] == ['ad', 'an', 'af', 'm1', 'm2', 'm3', 'm4', 'm5', 'm6', 'r1', 'cf', 'ghost'],
          'states are not the manifest rows in order, then the orphaned lock lines: %r' % (list(st),))
    check(st['ad'].state == 'adoptable' and st['ad'].commit == c1 and st['ad'].commit != c2
          and eng.BUCKETS[st['ad'].state] == 'UPDATE' and st['ad'].lock is None,
          'content equal to an older on-ref commit is not adoptable at that commit: %r' % (st['ad'],))
    check(st['an'].state == 'adoptable' and st['an'].commit == c2, 'content equal to the newest is not adoptable at the newest: %r'
          % (st['an'],))
    check(st['af'].state == 'adoptable' and st['af'].commit == c1, 'a file row equal to its upstream is not adoptable: %r'
          % (st['af'],))
    check(st['m1'].state == 'moved' and 'skills/o1' in st['m1'].detail and 'skills/m1' in st['m1'].detail,
          'old present and new absent is not moved: %r' % (st['m1'],))
    check(st['m2'].state == 'moved' and st['m3'].state == 'moved' and 'skills/o3' in st['m3'].detail,
          'a matching copy at the new dest is not moved: %r %r' % (st['m2'], st['m3']))
    check(st['m4'].state == 'missing' and st['m4'].at == 'locked' and st['m4'].live is None
          and eng.BUCKETS[st['m4'].state] == 'INSTALL', 'old absent and new absent is not missing at the new dest: %r'
          % (st['m4'],))
    check(st['m5'].state == 'conflict' and eng.BUCKETS[st['m5'].state] == 'BLOCKED',
          'a copy at the new dest that is not the locked tree is not conflict: %r' % (st['m5'],))
    check(st['m6'].state == 'conflict', 'a copy at the new dest without the declared regime is not conflict: %r'
          % (st['m6'],))
    check(st['r1'].state == 'renamed' and st['r1'].commit == c1 and st['r1'].lock is None
          and 'oldr1' in st['r1'].detail, 'a row whose dest an orphaned lock line names is not renamed: %r' % (st['r1'],))
    ghost = st['ghost']
    check(ghost.state == 'orphaned' and ghost.row is None and ghost.lock.name == 'ghost' and ghost.res is None
          and eng.BUCKETS[ghost.state] == 'UPDATE', 'an unclaimed lock line is not orphaned: %r' % (ghost,))
    check(st['cf'].state == 'conflict', 'a copy that matches no commit is not conflict: %r' % (st['cf'],))
    checker = state_checker(ctx, 'am', root)
    check(checker.unmapped() == ['skills/o1', 'skills/o3'],
          'unmapped is not the skills directory that no dest covers, sorted: %r' % (checker.unmapped(),))
    check(checker.blockers() == [] and checker.orphaned_patches() == [], 'an empty target lists blockers or orphaned patches')


def t_states_trust(ctx):
    # §5.4 (ADR-014): a commit only a fork has and a commit a rewrite of main removed are both
    # unreachable-commit; a wrong tree hash is lock-mismatch; a lock URL that differs from the
    # source is source_change, with the commit the source has treated as usual and a commit the
    # source lacks treated as unknown (-); a missing row installs at its locked commit when it is
    # on-ref, else at the newest with off_ref.
    eng = ctx.eng
    root, repo = state_world(ctx, 'tr')
    c1 = head(ctx, repo, 'main')
    v2 = DEMO.replace(b'\ng\n', b'\nv2\n')
    v3 = DEMO.replace(b'\ng\n', b'\nv3\n')
    git_text(ctx, repo, 'checkout', '-q', '-b', 'side')
    commit_files(ctx, 'tr/repo', {'skills/demo/SKILL.md': DEMO.replace(b'\ng\n', b'\nside\n')}, 'side')
    c_side = head(ctx, repo, 'side')
    git_text(ctx, repo, 'checkout', '-q', 'main')
    commit_files(ctx, 'tr/repo', {'skills/demo/SKILL.md': v2}, 'v2')
    c2 = head(ctx, repo, 'main')
    check(refresh_world(ctx, 'tr', root) == 0, 'the --refresh before the rewrite failed')
    git_text(ctx, repo, 'reset', '-q', '--hard', 'HEAD~1')
    commit_files(ctx, 'tr/repo', {'skills/demo/SKILL.md': v3}, 'v3')
    c3 = head(ctx, repo, 'main')
    check(refresh_world(ctx, 'tr', root) == 0, 'the --refresh after the rewrite failed')
    # A commit only a fork has: made in a clone, never pushed.
    clone = ctx.path('tr/clone')
    p = eng.git(['clone', '-q', repo, clone], capture=True, merge_stderr=True, env=ctx.env())
    check(p.returncode == 0, 'fixture: the clone failed:\n%s' % p.stdout.decode('utf-8', 'replace'))
    commit_files(ctx, 'tr/clone', {'skills/demo/SKILL.md': DEMO.replace(b'\ng\n', b'\nfork\n')}, 'fork')
    c_fork = head(ctx, clone, 'main')
    rows = [git_row(ctx, 'tr', n, dest='skills/' + n) for n in ('fk', 'rw', 'lm', 'sc', 'sd', 'mo', 'mr')]
    put(eng, root + '/fleet/manifest.tsv', (eng.FORMAT_LINE + '\n' + ''.join(rows)).encode('utf-8'))
    check(refresh_world(ctx, 'tr', root) == 0, 'the --refresh after the manifest was rewritten failed')
    other = 'https://example.invalid/old/r'
    live = {n: install(ctx, 'tr', root, 'skills/' + n, commit=c3) for n in ('lm', 'sc', 'sd')}
    install(ctx, 'tr', root, 'skills/rw', commit=c2)
    shutil.copytree(eng.fs(clone + '/skills/demo'), eng.fs(root + '/skills/fk'))
    fork_hash = eng.tree_hash(clone + '/skills/demo')
    sd_hash = eng.tree_hash(live['sd'])
    write_lock(ctx, root, lock_text(ctx, 'tr', [
        ('fk', 'skills/fk', 'skills/demo', c_fork, '', fork_hash),
        ('rw', 'skills/rw', 'skills/demo', c2),
        ('lm', 'skills/lm', 'skills/demo', c3, '', '0123456789abcdef'),
        ('sc', 'skills/sc', 'skills/demo', c3, other),
        ('sd', 'skills/sd', 'skills/demo', 'e' * 40, other, sd_hash),
        ('mo', 'skills/mo', 'skills/demo', c_side),
        ('mr', 'skills/mr', 'skills/demo', c3)]))
    st = states(state_checker(ctx, 'tr', root))
    check(st['fk'].state == 'unreachable-commit' and not st['fk'].source_change
          and eng.BUCKETS[st['fk'].state] == 'BLOCKED' and c_fork[:12] in st['fk'].detail,
          'a commit only a fork has is not unreachable-commit: %r' % (st['fk'],))
    check(st['rw'].state == 'unreachable-commit', 'a commit a rewrite removed is not unreachable-commit: %r'
          % (st['rw'],))
    check(st['lm'].state == 'lock-mismatch' and '0123456789abcdef' in st['lm'].detail,
          'a wrong tree hash is not lock-mismatch: %r' % (st['lm'],))
    check(st['sc'].state == 'identical' and st['sc'].source_change, 'a foreign lock URL with a commit the source has '
          'is not a normal state with source_change: %r' % (st['sc'],))
    check(st['sd'].state == 'identical' and st['sd'].source_change and st['sd'].off_ref,
          'a foreign lock URL with a commit the source lacks is not treated as -: %r' % (st['sd'],))
    check(st['mo'].state == 'missing' and st['mo'].at == 'newest' and st['mo'].off_ref and st['mo'].commit == c3,
          'a missing row with an off-ref commit does not install at the newest: %r' % (st['mo'],))
    check(st['mr'].state == 'missing' and st['mr'].at == 'locked' and not st['mr'].off_ref and st['mr'].commit == c3,
          'a missing row with an on-ref commit does not install at the locked commit: %r' % (st['mr'],))
    check(not any(s.source_change for n, s in st.items() if n not in ('sc', 'sd')), 'source_change is set without a URL change')


def t_states_blocked(ctx):
    # §6 step 2 from the upstream trees and the resolution: a directory upstream for an agents
    # dest and a file upstream for a skills dest are kind-mismatch; slash on a file row and on a
    # SKILL.md without frontmatter is regime-invalid; a symlink in the upstream tree is
    # unsafe-upstream; an absent path is upstream-missing; an npm entry is unsupported-source.
    eng = ctx.eng
    bare = ctx.mkdir('bl/bare')
    git_text(ctx, bare, 'init', '-q', '--bare')
    git_text(ctx, bare, 'symbolic-ref', 'HEAD', 'refs/heads/main')
    skill = blob_sha(ctx, bare, b'---\nname: x\n---\nbody\n')
    bad = crafted(ctx, bare, ('100644 blob %s\tSKILL.md' % skill,
                              '120000 blob %s\tlink.md' % blob_sha(ctx, bare, b'../elsewhere.md')))
    git_text(ctx, bare, 'update-ref', 'refs/heads/main', bad)
    # A second source whose newest tree is clean but whose older commit held a symbolic link: a
    # copy that matches no commit makes the adoption search read that candidate (§5.2).
    bare2 = ctx.mkdir('bl/bare2')
    git_text(ctx, bare2, 'init', '-q', '--bare')
    git_text(ctx, bare2, 'symbolic-ref', 'HEAD', 'refs/heads/main')
    with_link = crafted(ctx, bare2, ('100644 blob %s\tSKILL.md' % blob_sha(ctx, bare2, b'---\nname: x\n---\nold\n'),
                                     '120000 blob %s\tlink.md' % blob_sha(ctx, bare2, b'../x.md')), 'with link')
    clean = mktree(ctx, bare2, '100644 blob %s\tSKILL.md' % blob_sha(ctx, bare2, b'---\nname: x\n---\nnew\n'))
    clean_root = mktree(ctx, bare2, '040000 tree %s\tskills' % mktree(ctx, bare2, '040000 tree %s\tx' % clean))
    git_text(ctx, bare2, 'update-ref', 'refs/heads/main',
             git_text(ctx, bare2, 'commit-tree', clean_root, '-p', with_link, '-m', 'clean'))
    cat = catalog_repo(ctx, 'bl/cat', [{'name': 'np', 'source': {'source': 'npm', 'spec': '@scope/np'}}])
    rows = [git_row(ctx, 'bl', 'km', 'skills/demo', 'agents/km.md'), git_row(ctx, 'bl', 'km2', 'agents/a.md'),
            git_row(ctx, 'bl', 'ri', 'agents/a.md', 'agents/ri.md', 'slash'),
            git_row(ctx, 'bl', 'ri2', 'skills/plain', '-', 'slash'), git_row(ctx, 'bl', 'um', 'skills/absent'),
            'us\tgit+%s@main\tskills/x\t-\n' % bare, 'uc\tgit+%s@main\tskills/x\tskills/uc\n' % bare2,
            'uns\tnp@m\tskills/n\t-\n']
    root, repo = fleet_world(ctx, 'bl', ''.join(rows), 'm\t%s\tmain\n' % cat)
    # The plain skill without frontmatter is in the repository: a second commit, then a refresh.
    commit_files(ctx, 'bl/repo', {'skills/plain/SKILL.md': b'no frontmatter\n'}, 'plain')
    check(refresh_world(ctx, 'bl', root) == 1, 'the --refresh of a world with blocked rows did not exit 1')
    put(eng, root + '/skills/uc/SKILL.md', b'---\nname: x\n---\nneither old nor new\n')
    st = states(state_checker(ctx, 'bl', root))
    blocked = {n: s.state for n, s in st.items() if n in ('km', 'km2', 'ri', 'ri2', 'um', 'us', 'uc', 'uns')}
    check(blocked == {'km': 'kind-mismatch', 'km2': 'kind-mismatch', 'ri': 'regime-invalid', 'ri2': 'regime-invalid',
                      'um': 'upstream-missing', 'us': 'unsafe-upstream', 'uc': 'unsafe-upstream',
                      'uns': 'unsupported-source'},
          'the blocked states are wrong: %r' % (blocked,))
    check('link.md' in st['uc'].detail, 'a refused adoption candidate does not name the symlink: %r' % (st['uc'],))
    check(all(eng.BUCKETS[s.state] == 'BLOCKED' for s in st.values()), 'a blocked row is not in the BLOCKED bucket')
    check('agents/km.md' in st['km'].detail and 'link.md' in st['us'].detail and 'skills/absent' in st['um'].detail
          and 'npm' in st['uns'].detail, 'a blocked row does not name its reason: %r' % ([s.detail for s in st.values()],))


def t_states_dash_commit(ctx):
    # §6 A lock line with commit -: the locked tree cannot be read, so step 5 compares the §3.5
    # hash of the live copy (the patch reversed when one exists) three ways: as it is, with the
    # regime line removed, with the regime line added. One match is the OK bucket; otherwise the
    # row goes on to the rest of step 5.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'dc', git_row(ctx, 'dc', 'd1', dest='skills/d1')
                             + git_row(ctx, 'dc', 'd2', dest='skills/d2', regime='slash')
                             + git_row(ctx, 'dc', 'd3', dest='skills/d3')
                             + git_row(ctx, 'dc', 'dp', dest='skills/dp')
                             + git_row(ctx, 'dc', 'dx', dest='skills/dx'))
    c1 = head(ctx, repo, 'main')
    plain = install(ctx, 'dc', root, 'skills/d1')
    install(ctx, 'dc', root, 'skills/d2')
    install(ctx, 'dc', root, 'skills/d3')
    put(eng, root + '/skills/d2/SKILL.md', flagged(eng, DEMO))
    put(eng, root + '/skills/dp/SKILL.md', LOCAL)
    put(eng, root + '/fleet/patches/dp.patch', patch_of(ctx, 'dc', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    put(eng, root + '/skills/dx/SKILL.md', LOCAL)    # an edit no patch holds: it matches no commit
    entries = eng.read_disk(plain)
    write_lock(ctx, root, lock_text(ctx, 'dc', [
        ('d1', 'skills/d1', 'skills/demo', '-', '', eng.hash_entries(entries)),
        ('d2', 'skills/d2', 'skills/demo', '-', '', eng.hash_entries(eng.without_flag(entries))),
        ('d3', 'skills/d3', 'skills/demo', '-', '', eng.hash_entries(eng.with_flag(entries))),
        ('dp', 'skills/dp', 'skills/demo', '-', '', eng.hash_entries(entries)),
        ('dx', 'skills/dx', 'skills/demo', '-', '', '0' * 16)]))
    st = states(state_checker(ctx, 'dc', root))
    check(st['d1'].state == 'identical' and st['d2'].state == 'identical' and st['d3'].state == 'identical'
          and st['dp'].state == 'local-only' and st['d2'].flag_live is True,
          'a - commit whose hash equals the live copy is not in the OK bucket: %r' % ([st[n] for n in ('d1', 'd2', 'd3', 'dp')],))
    check(all(eng.BUCKETS[st[n].state] == 'OK' for n in ('d1', 'd2', 'd3', 'dp')), 'a - row that matches is not in OK')
    check(st['dx'].state == 'unsnapshotted' and st['dx'].off_ref and st['dx'].lock.commit == '-',
          'a - commit whose hash matches nothing does not go on to the rest of step 5: %r' % (st['dx'],))
    check(st['d1'].off_ref and st['d1'].at == '', 'a - commit is not unknown (off_ref), or an installed row has an at')


def t_regime_of_an_unknown_commit(ctx):
    # A regime-drift row with the commit -: its locked tree cannot be read, and its content is that
    # of the newest tree. The item builds from the newest tree and records its commit.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'ru', git_row(ctx, 'ru', 'demo', regime='slash'))
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'ru', root, 'skills/demo')
    put(eng, live + '/SKILL.md', LOCAL)
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'ru', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    tree = state_cache(ctx, 'ru').read_tree(eng.canonical_url(repo), c1, 'skills/demo').hash()
    # The second line has a commit that only another source had: §5.4 makes it unknown too.
    for commit, url in (('-', ''), ('0' * 40, 'https://old.example/r')):
        put(eng, live + '/SKILL.md', LOCAL)
        write_lock(ctx, root, lock_text(ctx, 'ru', [('demo', 'skills/demo', 'skills/demo', commit, url, tree)]))
        s = states(state_checker(ctx, 'ru', root))['demo']
        plan = plan_json(ctx, 'ru', root)
        check(s.state == 'regime-drift' and plan['held'] == [], 'a regime drift at the commit %s is held: %s, %r' % (commit[:7], s.state, plan['held']))
        item = item_of(plan, 'demo')
        check(item['action'] == 'regime' and item['to']['commit'] == c1 and item['to']['tree'] == tree
              and item['regime'] == {'before': 'auto', 'after': 'slash'}, 'the regime item of an unknown commit is wrong: %r' % (item,))
    rc, out, err = apply_run(ctx, 'ru', root, plan['plan_id'])
    check(rc == 0 and err == '' and file_bytes(eng, live + '/SKILL.md') == flagged(eng, LOCAL)
          and eng.read_lock(root + '/fleet/lock.tsv')['demo'].commit == c1,
          'the apply of a regime item with an unknown commit: exit %d, %r %r' % (rc, out[:200], err))


def t_patch_stale_names_the_loss(ctx):
    # A live copy that is the locked tree, with a patch beside it: --snapshot would delete the patch,
    # so the state says so, and says how the edits come back. Followed, that gives local-only.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'pl', git_row(ctx, 'pl', 'demo'))
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'pl', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'pl', [('demo', 'skills/demo', 'skills/demo', c1)]))
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'pl', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    s = states(state_checker(ctx, 'pl', root))['demo']
    check((s.state, s.detail) == ('patch-stale', 'the live copy has none of the edits of the patch - to put them back, delete '
                                  'skills/demo and install the row again; --snapshot demo deletes the patch'),
          'a patch that --snapshot would delete: %s - %s' % (s.state, s.detail))
    eng.rmtree(live)
    rc, out, err = apply_run(ctx, 'pl', root, apply_id(ctx, 'pl', root, '--install'), '--install')
    check(rc == 0 and file_bytes(eng, live + '/SKILL.md') == LOCAL, 'the edits did not come back: exit %d, %r' % (rc, err))
    put(eng, live + '/SKILL.md', LOCAL + b'more\n')
    s = states(state_checker(ctx, 'pl', root))['demo']
    check((s.state, s.detail) == ('patch-stale', 'the patch does not give the live copy - run --snapshot demo'),
          'an edit beyond the patch: %s - %s' % (s.state, s.detail))


def t_unknown_commit_says_adopt(ctx):
    # --snapshot refuses a row whose locked commit is unknown, so the state names --adopt first.
    # Followed, that gives local-only. A commit that the new source does not have is unknown too.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'uca', git_row(ctx, 'uca', 'demo'))
    c1 = head(ctx, repo, 'main')
    put(eng, root + '/skills/demo/SKILL.md', LOCAL)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('uca/cache')}
    steps = 'the locked commit is unknown: run --adopt demo --at <commit>, then --snapshot demo'
    for commit, url in (('-', ''), ('0' * 40, 'https://old.example/r')):
        write_lock(ctx, root, lock_text(ctx, 'uca', [('demo', 'skills/demo', 'skills/demo', commit, url, '0' * 16)]))
        eng.rm_f(root + '/fleet/patches/demo.patch')
        s = states(state_checker(ctx, 'uca', root))['demo']
        check((s.state, s.detail) == ('unsnapshotted', 'a local edit with no patch - ' + steps),
              'an edit without a patch at the commit %s: %s - %s' % (commit[:7], s.state, s.detail))
        put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'uca', {'SKILL.md': DEMO}, {'SKILL.md': V2}))
        s = states(state_checker(ctx, 'uca', root))['demo']
        check((s.state, s.detail) == ('patch-stale', 'the patch does not give the live copy - ' + steps),
              'a stale patch at the commit %s: %s - %s' % (commit[:7], s.state, s.detail))
    for argv in (('--adopt', 'demo', '--at', c1), ('--snapshot', 'demo')):
        rc, out, err = ctx.run(*argv, '--target', root, env=env)
        check(rc == 0 and err == '', '%s: exit %d, %r %r' % (argv[0], rc, out, err))
    s = states(state_checker(ctx, 'uca', root))['demo']
    check(s.state == 'local-only', 'the steps of the detail give %s - %s' % (s.state, s.detail))


def t_patched_row_with_posix_names(ctx):
    # On POSIX a colon, a backslash, a final dot or space and a Windows device name are plain file
    # names: a live row that holds them has its patch reversed as any other row.
    if os.name == 'nt' or sys.platform in ('cygwin', 'msys'):
        return
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'pn', git_row(ctx, 'pn', 'demo'))
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'pn', root, 'skills/demo')
    lock = lock_text(ctx, 'pn', [('demo', 'skills/demo', 'skills/demo', c1)])
    env = {'SKILLS_RESYNC_CACHE': ctx.path('pn/cache')}
    put(eng, live + '/SKILL.md', LOCAL)
    for names in (('a:b',), ('a:b', 'C:x', 'c\\d', '..\\e', 'dot.', 'space ', 'aux.md', 'sub:1/f')):
        for name in names:
            put(eng, live + '/' + name, b'mine\n')
        write_lock(ctx, root, lock)
        rc, out, err = ctx.run('--snapshot', 'demo', '--target', root, env=env)
        check(rc == 0 and err == '', '--snapshot with the names %r: exit %d, %r %r' % (names, rc, out, err))
        rc, out, err = ctx.run('--drop-commit', 'demo', '--target', root, env=env)
        check(rc == 0 and err == '', '--drop-commit: exit %d, %r %r' % (rc, out, err))
        s = states(state_checker(ctx, 'pn', root))['demo']
        check(s.state == 'local-only', 'the names %r after --drop-commit: %s - %s' % (names, s.state, s.detail))
        write_lock(ctx, root, '')
        s = states(state_checker(ctx, 'pn', root))['demo']
        check((s.state, s.commit) == ('adoptable', c1), 'the names %r with no lock line: %s - %s' % (names, s.state, s.detail))


def t_live_copy_with_links(ctx):
    # A link in a live row is content of the user: the row is unsnapshotted, so no update deletes
    # it, whatever it points at (a directory, a file with the upstream content, nothing: Emacs makes
    # such a link). No patch can hold it, and --snapshot says that. Windows: a junction.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'lkc', git_row(ctx, 'lkc', 'demo'))
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'lkc', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'lkc', [('demo', 'skills/demo', 'skills/demo', c1)]))
    plain = eng.tree_hash(live)
    commit_files(ctx, 'lkc/repo', {'skills/demo/SKILL.md': V2}, 'v2')
    check(refresh_world(ctx, 'lkc', root) == 0, 'the second --refresh of lk failed')
    ext = eng.posix_dirname(ctx.write('lkc/ext/secret.md', b'secret\n'))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('lkc/cache')}

    def linked(label, rel):
        rc, out, err = ctx.run('--check', '--target', root, env=env)
        check(rc == 0 and err == '' and ' unsnapshotted      a link at %s - no patch can hold it, so replace or remove it\n' % rel in out,
              '%s: exit %d, stdout %r, stderr %r' % (label, rc, out[:300], err))
        check(all(b'secret' not in data for _, data, _ in eng.read_disk(live) if not data.startswith(eng.LINK_MARK)),
              '%s: the engine read behind the link' % label)
        rc, out, err = ctx.run('--snapshot', 'demo', '--target', root, env=env)
        check(rc == 1 and err == 'snapshot: demo: a link at %s - no patch can hold it\n' % rel
              and not os.path.lexists(eng.fs(root + '/fleet/patches/demo.patch')), '%s: --snapshot: exit %d, %r %r' % (label, rc, out, err))

    if not directory_link(eng, ext, live + '/mylink'):
        return
    linked('a linked directory', 'mylink')
    check(plan_json(ctx, 'lkc', root)['items'] == [] and eng.tree_hash(live) != plain, 'an update would delete the link')
    eng.rmtree(live + '/mylink')
    check(eng.tree_hash(live) == plain and os.path.isfile(eng.fs(ext + '/secret.md')), 'the tree with no link has another hash')
    os.makedirs(eng.fs(live + '/__pycache__'))
    check(directory_link(eng, ext, live + '/__pycache__/x') and eng.tree_hash(live) == plain, 'a link in an ignored directory counts')
    eng.rmtree(live + '/__pycache__')
    if os.name == 'nt':
        return
    os.symlink('/nonexistent/lock', live + '/.#SKILL.md')
    linked('a dangling link', '.#SKILL.md')
    os.unlink(live + '/.#SKILL.md')
    same = ctx.write('lkc/same.md', DEMO)
    os.unlink(live + '/SKILL.md')
    os.symlink(same, live + '/SKILL.md')
    linked('a link to a file with the upstream content', 'SKILL.md')


def t_unreadable_directory_is_named(ctx):
    # A directory of a live row that cannot be listed stops the command and is named, as a file that
    # cannot be read is. Read as absent, its files would go into a snapshot as deleted.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'ud', git_row(ctx, 'ud', 'demo'),
                             files={'skills/demo/SKILL.md': DEMO, 'skills/demo/refs/r.md': b'r\n'})
    live = install(ctx, 'ud', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'ud', [('demo', 'skills/demo', 'skills/demo', head(ctx, repo, 'main'))]))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('ud/cache')}
    real_scandir = os.scandir

    def scandir(path='.'):
        if str(path).replace('\\', '/').endswith('/skills/demo/refs'):
            raise PermissionError(13, 'Permission denied', path)
        return real_scandir(path)

    os.scandir = scandir
    try:
        got = [(argv[0], ctx.run(*argv, '--target', root, env=env))
               for argv in (('--check',), ('--plan',), ('--snapshot', 'demo'), ('--hash', live))]
    finally:
        os.scandir = real_scandir
    for command, (rc, out, err) in got:
        check(rc == 1 and err == 'resync: %s/refs: Permission denied\n' % live,
              '%s with a directory that cannot be listed: exit %d, %r %r' % (command, rc, out, err))
    check(not os.path.lexists(eng.fs(root + '/fleet/patches/demo.patch')), '--snapshot wrote a patch without the directory')
    s = states(state_checker(ctx, 'ud', root))['demo']
    check(s.state == 'identical', 'the row with the directory readable again: %s - %s' % (s.state, s.detail))


def t_patch_with_symlink_refused(ctx):
    # A committed patch that makes a link would copy what it points at into the target, and the next
    # commit of the project would publish it. The patch counts as one that does not replay.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'psl', git_row(ctx, 'psl', 'demo'))
    secret = ctx.write('psl/secret', b'TOP SECRET\n')
    head_lines = b'diff --git a/leak.md b/leak.md\nnew file mode %s\nindex 0000000..1111111\n--- /dev/null\n+++ b/leak.md\n@@ -0,0 +1 @@\n+%s\n'
    tail = b'\\ No newline at end of file\n'
    tmp = eng.canonical_path(ctx.path('tmp'))
    entries = [('SKILL.md', DEMO, False)]
    check(eng.replay(entries, head_lines % (b'100644', b'x') + tail, tmp) is not None, 'fixture: the patch form does not replay')
    for mode in (b'120000', b'160000'):
        check(eng.replay(entries, head_lines % (mode, secret.encode('utf-8')) + tail, tmp) is None, 'a patch with the mode %r replays' % mode)
    if os.name != 'nt':    # git reads the mode as an octal number; on Windows it writes a plain file
        check(eng.replay(entries, head_lines % (b'0120000', secret.encode('utf-8')) + tail, tmp) is None,
              'a patch whose mode has another form makes a link')
    put(eng, root + '/fleet/patches/demo.patch', head_lines % (b'120000', secret.encode('utf-8')) + tail)
    plan = plan_json(ctx, 'psl', root, '--install')
    check(plan['items'] == [] and [(h['name'], h['state']) for h in plan['held']] == [('demo', 'patch-rejects')],
          'a patch that makes a link is planned: %r' % (plan,))


def t_lock_path_names_no_file_elsewhere(ctx):
    # The path of a lock line with the commit - is read in no tree, and its last segment is the name
    # that replay gives a file row. A path whose last segment is not a safe name settles its row
    # alone, before anything is written; a ./ row and the path - stay readable. The same refusal on
    # every system: a backslash separates only on Windows, where the file landed outside the scratch.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'np', git_row(ctx, 'np', 'a', 'agents/a.md', 'agents/a.md') + git_row(ctx, 'np', 'demo'))
    c1 = head(ctx, repo, 'main')
    put(eng, root + '/agents/a.md', b'the bytes of the project\n')
    install(ctx, 'np', root, 'skills/demo')
    good = lock_text(ctx, 'np', [('demo', 'skills/demo', 'skills/demo', c1)])
    patch = b'--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-one\n+two\n'
    put(eng, root + '/fleet/patches/a.patch', patch)
    url = eng.canonical_url(repo)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('np/cache')}
    top = ctx.path('.')

    def outside():
        # What is in the root of the self-test and in its temp root, where ..\..\x lands.
        return sorted(os.listdir(eng.fs(top))), sorted(os.listdir(eng.fs(ctx.path('tmp'))))

    ctx.mkdir('tmp')
    before = outside()
    unsafe = [('-', p) for p in ('agents/..\\..\\x', 'agents/..', 'agents/a\0b', 'agents/a\x1b[2J', 'agents/C:x', 'agents/a.md:s',
                                 'agents/aux.md', 'agents/.git', 'agents/a.', '..\\x')] + [(c1, 'agents/a\0b'), (c1, 'ag\0ents/a.md')]
    for commit, path in unsafe:
        write_lock(ctx, root, '\t'.join(('a', 'agents/a.md', url, commit, path, '0' * 16)) + '\n' + good)
        more = (('--plan',), ('--diff', 'a'), ('--snapshot', 'demo', 'a')) if path == unsafe[0][1] or commit != '-' else ()
        for argv in (('--check',),) + more:
            rc, out, err = ctx.run(*argv, '--target', root, env=env)
            check(outside() == before, '%s with the lock path %r wrote outside the scratch: %r' % (argv[0], path, outside()))
            check(not re.search('[\0\x1b]', out + err) and 'embedded' not in err, '%s with the lock path %r: exit %d, %r %r'
                  % (argv[0], path, rc, out[:300], err))
        st = states(state_checker(ctx, 'np', root))
        check(st['a'].state == 'unsafe-upstream' and st['a'].detail.startswith('the lock line: path ') and st['demo'].state == 'identical',
              'the states with the lock path %r: %r' % (path, st))
    for path in ('./agents/a.md', './', '-'):
        write_lock(ctx, root, '\t'.join(('a', 'agents/a.md', url, '-', path, '0' * 16)) + '\n' + good)
        st = states(state_checker(ctx, 'np', root))
        check(st['a'].state == 'patch-stale' and st['demo'].state == 'identical', 'the lock path %r is not readable: %r' % (path, st['a']))
    # replay is the second guard, for every caller.
    tmp = eng.canonical_path(ctx.path('tmp'))
    entry = lambda rel: [(rel, b'one\n', False)]
    check(eng.replay(entry('d/a.md'), b'--- a/d/a.md\n+++ b/d/a.md\n@@ -1 +1 @@\n-one\n+two\n', tmp) is not None, 'fixture: replay refuses a good entry')

    def takes(rel, want):
        try:
            got = eng.replay(entry('ok.md') + entry(rel), patch.replace(b'a.md', b'ok.md'), tmp)
        except (OSError, ValueError) as e:
            got = e
        check((isinstance(got, list) if want else got is None) and outside() == before,
              'replay of the entry %r, which it must %s: %r, %r' % (rel, 'take' if want else 'refuse', got, outside()))

    # Names that leave the scratch or name no plain file on Windows, and in the Python of Cygwin and
    # MSYS, which reports posix. Elsewhere they are plain names.
    windows = ('..\\..\\x', 'C:x', 'C:/x', 'a.md:s', 'aux.md')
    for system, platform, plain in (('posix', 'linux', True), ('posix', 'darwin', True), ('nt', 'win32', False),
                                    ('posix', 'cygwin', False), ('posix', 'msys', False)):
        check(eng._posix_names(system, platform) is plain, 'the names of %s %s are read by the wrong rule' % (system, platform))
    for rel in ('../../x', '..', 'd/../../x', '/x', '', 'd//x', './x', 'a\0b', '.git/config', 'd/.GIT/config'):
        takes(rel, False)
    for rel in windows:
        takes(rel, eng._posix_names())
    with patched(eng, '_posix_names', lambda real: lambda: False):
        for rel in windows:
            takes(rel, False)
    # A dest is a path that --apply moves: a control character in it names its line too.
    for name in ('manifest.tsv', 'lock.tsv'):
        write_lock(ctx, root, good)
        keep = file_bytes(eng, root + '/fleet/' + name)
        line = git_row(ctx, 'np', 'z', 'skills/demo', 'skills/a\0b') if name == 'manifest.tsv' else lock_text(ctx, 'np', [('z', 'skills/a\0b', 'skills/demo', c1)])
        put(eng, root + '/fleet/' + name, keep + line.encode('utf-8'))
        rc, out, err = ctx.run('--check', '--target', root, env=env)
        check(rc == 1 and err.startswith('resync: %s/fleet/%s: line ' % (root, name)) and 'dest is not' in err, 'a NUL in a dest of %s: exit %d, %r' % (name, rc, err))
        put(eng, root + '/fleet/' + name, keep)


def t_install_at_the_locked_path(ctx):
    # §9 step 6.1: a missing row comes back as the locked tree, at the path of its lock line, with
    # the regime of that tree. The upstream moved both rows since: skills/demo to new/demo, with the
    # flag, and agents/a.md to agents/b.md. The next update takes them to the new paths.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'ilp', git_row(ctx, 'ilp', 'demo', 'new/demo')
                             + git_row(ctx, 'ilp', 'a', 'agents/b.md', 'agents/a.md'))
    c1 = head(ctx, repo, 'main')
    lock = lock_text(ctx, 'ilp', [('demo', 'skills/demo', 'skills/demo', c1), ('a', 'agents/a.md', 'agents/a.md', c1)])
    write_lock(ctx, root, lock)
    for rel in ('skills/demo/SKILL.md', 'agents/a.md'):
        eng.rm_f(ctx.path('ilp/repo/' + rel))
    commit_files(ctx, 'ilp/repo', {'new/demo/SKILL.md': flagged(eng, V2), 'agents/b.md': b'# a\ntwo\n'}, 'v2')
    check(refresh_world(ctx, 'ilp', root) == 0, 'the second --refresh of lp failed')
    c2 = head(ctx, repo, 'main')
    plan = plan_json(ctx, 'ilp', root, '--install')
    check(plan['held'] == [], 'a missing row whose upstream moved is held: %r' % (plan['held'],))
    for name, path in (('demo', 'skills/demo'), ('a', 'agents/a.md')):
        item = item_of(plan, name)
        check((item['action'], item['at'], item['to']['commit'], item['to']['path']) == ('install', 'locked', c1, path),
              'the install of %s is not at the locked commit and path: %r' % (name, item))
    check(item_of(plan, 'demo')['regime']['after'] == 'auto', 'the install takes the regime of the newest tree')
    rc, out, err = apply_run(ctx, 'ilp', root, plan['plan_id'], '--install')
    check('apply: 2 applied, 0 failed\n' in out and err == 'apply: a is update-available after the apply\n'
          'apply: demo is update-available after the apply\n', 'the install at the locked path: exit %d, %r %r' % (rc, out[:200], err))
    check(file_bytes(eng, root + '/skills/demo/SKILL.md') == DEMO and file_bytes(eng, root + '/agents/a.md') == AGENT
          and file_bytes(eng, root + '/fleet/lock.tsv') == (eng.FORMAT_LINE + '\n' + ''.join(sorted(lock.splitlines(True)))).encode('utf-8'),
          'the locked copies did not come back')
    rc, out, err = apply_run(ctx, 'ilp', root, apply_id(ctx, 'ilp', root))
    lines = eng.read_lock(root + '/fleet/lock.tsv')
    check(rc == 0 and err == '' and (lines['demo'].path, lines['a'].path, lines['a'].commit) == ('new/demo', 'agents/b.md', c2)
          and file_bytes(eng, root + '/skills/demo/SKILL.md') == flagged(eng, V2) and file_bytes(eng, root + '/agents/a.md') == b'# a\ntwo\n',
          'the update to the new paths: exit %d, %r %r' % (rc, out[:300], err))
    # T30: a held install names the commit that it would install.
    eng.rmtree(root + '/skills/demo')
    write_lock(ctx, root, lock)
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'ilp', {'SKILL.md': b'other\n'}, {'SKILL.md': b'edit\n'}))
    held = [h for h in plan_json(ctx, 'ilp', root, '--install')['held'] if h['name'] == 'demo']
    check([(h['state'], h['reason']) for h in held] == [('patch-rejects', 'the patch does not replay onto %s' % c1[:12])],
          'a held install does not name the locked commit: %r' % (held,))


def t_state_stale_resolution(ctx):
    # Review Focus 3: the manifest or the marketplace table edited after --refresh, or a truncated
    # resolution file: the stored resolution does not count and every row is refresh-needed.
    eng = ctx.eng
    root, repo = state_world(ctx, 'sr')
    c1 = head(ctx, repo, 'main')
    install(ctx, 'sr', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'sr', [('demo', 'skills/demo', 'skills/demo', c1)]))
    st = states(state_checker(ctx, 'sr', root))
    check(st['demo'].state == 'identical' and st['a'].state == 'not-installed', 'the world before the edit is wrong: %r' % (st,))
    manifest = file_bytes(eng, root + '/fleet/manifest.tsv')
    ctx_path = eng.canonical_path(ctx.path('sr/cache')) + '/resolved/' + eng.key12(root) + '.tsv'
    for rel, data in (('fleet/manifest.tsv', manifest + b'# a note\n'),
                      ('fleet/marketplaces.tsv', b'm\thttps://x/m\tmain\n')):
        put(eng, root + '/' + rel, data)
        st = states(state_checker(ctx, 'sr', root))
        check(all(s.state == 'refresh-needed' and eng.BUCKETS[s.state] == 'REFRESH' for s in st.values()),
              'after an edit of %s not every row is refresh-needed: %r' % (rel, (st,)))
    put(eng, root + '/fleet/manifest.tsv', manifest)
    eng.rm_f(root + '/fleet/marketplaces.tsv')
    st = states(state_checker(ctx, 'sr', root))
    check(st['demo'].state == 'identical', 'the resolution did not count again after a restore')
    raw = file_bytes(eng, ctx_path)
    put(eng, ctx_path, raw[:len(raw) // 2])
    st = states(state_checker(ctx, 'sr', root))
    check(all(s.state == 'refresh-needed' for s in st.values()), 'a truncated resolution file did not give refresh-needed')
    eng.rm_f(ctx_path)
    st = states(state_checker(ctx, 'sr', root))
    check(all(s.state == 'refresh-needed' for s in st.values()), 'an absent resolution file did not give refresh-needed')
    rc, out, err = ctx.run('--check', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('sr/cache')})
    check(rc == 0 and 'refresh-needed' in out and err == '', '--check with no resolution: exit %d, stdout %r, stderr %r'
          % (rc, out, err))


def t_check_output(ctx):
    # §6 and P8: --check prints the blockers first, one line per row (name padded to 32 UTF-8
    # bytes, state to 18, then the detail), an empty line, the six buckets, UNMAPPED (a skills
    # directory with a SKILL.md and an agents .md that no dest covers, not a directory without a
    # SKILL.md), the orphaned patches and the regime counts. It exits 0: a report, not a verdict.
    eng = ctx.eng
    remote = 'https://example.invalid/o/r'
    rows = [git_row(ctx, 'co', 'demo', dest='skills/demo', regime='slash'), git_row(ctx, 'co', 'a', 'agents/a.md', 'agents/a.md'),
            git_row(ctx, 'co', 'ni', dest='skills/ni'), git_row(ctx, 'co', 'ms', dest='skills/ms'),
            git_row(ctx, 'co', 'bk', dest='agents/bk.md'), git_row(ctx, 'co', 'un', dest='skills/un'),
            git_row(ctx, 'co', 'up', 'agents/a.md', 'rules/up.md'), 'rf\tgit+%s@main\tskills/x\t-\n' % remote]
    real_git = eng.git

    def not_found_git(args, **kw):
        # The remote answers "not found": a failed fetch, so its row stays out of the resolution.
        if 'fetch' in args and remote in args:
            return subprocess.CompletedProcess(args, 128, stdout=b"fatal: repository '%s/' not found\n" % remote.encode())
        return real_git(args, **kw)

    eng.git = not_found_git
    try:
        root, repo = fleet_world(ctx, 'co', ''.join(rows))
        c1 = head(ctx, repo, 'main')
        commit_files(ctx, 'co/repo', {'agents/a.md': b'# a\ntwo\n'}, 'v2')
        check(refresh_world(ctx, 'co', root) == 1, 'the --refresh of the check world did not exit 1')
    finally:
        eng.git = real_git
    c2 = head(ctx, repo, 'main')
    put(eng, root + '/skills/demo/SKILL.md', flagged(eng, DEMO))
    install(ctx, 'co', root, 'agents/a.md', 'agents/a.md', c2)
    install(ctx, 'co', root, 'skills/un', commit=c1)
    put(eng, root + '/skills/un/SKILL.md', LOCAL)
    install(ctx, 'co', root, 'rules/up.md', 'agents/a.md', c1)
    write_lock(ctx, root, lock_text(ctx, 'co', [
        ('demo', 'skills/demo', 'skills/demo', c1), ('a', 'agents/a.md', 'agents/a.md', c2),
        ('un', 'skills/un', 'skills/demo', c1), ('up', 'rules/up.md', 'agents/a.md', c1),
        ('ms', 'skills/ms', 'skills/demo', c1)]))
    put(eng, root + '/fleet/.kept-abc/x/SKILL.md', b'kept\n')
    put(eng, root + '/skills/x/SKILL.md', b'---\nname: x\n---\nbody\n')
    put(eng, root + '/agents/y.md', b'unmanaged\n')
    put(eng, root + '/skills/noskill/README.md', b'no SKILL.md\n')
    put(eng, root + '/fleet/patches/ghost.patch', b'patch\n')
    rc, out, err = ctx.run('--check', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('co/cache')})
    pad = eng.pad
    want = ['target: %s (folder)' % root,
            'blocker: %s/fleet/.kept-abc - a kept copy; resolve it first (see --clean)' % root,
            pad('demo', 32) + ' ' + pad('identical', 18) + ' ',
            pad('a', 32) + ' ' + pad('identical', 18) + ' ',
            pad('ni', 32) + ' ' + pad('not-installed', 18) + ' ',
            pad('ms', 32) + ' ' + pad('missing', 18) + ' ',
            pad('bk', 32) + ' ' + pad('kind-mismatch', 18) + ' dest agents/bk.md but the newest tree is a directory',
            pad('un', 32) + ' ' + pad('unsnapshotted', 18) + ' a local edit with no patch - run --snapshot un',
            pad('up', 32) + ' ' + pad('update-available', 18) + ' %s -> %s' % (c1[:12], c2[:12]),
            pad('rf', 32) + ' ' + pad('refresh-needed', 18) + ' not resolved by the last --refresh - run --refresh',
            '', 'OK: demo a', 'REVIEW: un', 'UPDATE: up', 'INSTALL: ni ms', 'BLOCKED: bk', 'REFRESH: rf',
            'UNMAPPED: agents/y.md skills/x', 'orphaned patches: ghost',
            'regime: 1 slash, 0 auto, 7 upstream declared; 0 regime-drift']
    check(rc == 0 and err == '', '--check: exit %d, stderr %r' % (rc, err))
    check(out == ''.join(line + '\n' for line in want), '--check output wrong:\n%s\nwant:\n%s'
          % (out, ''.join(line + '\n' for line in want)))
    rc, out, err = ctx.run('--check', '--target', root + '/skills', env={'SKILLS_RESYNC_CACHE': ctx.path('co/cache')})
    check(rc == 1 and out == '' and err == 'resync: not a target: %s has no fleet/manifest.tsv\n' % (root + '/skills'),
          '--check on a directory that is not a target: exit %d, stdout %r, stderr %r' % (rc, out, err))


def t_d5_unmapped_space_name(ctx):
    # D5 and D9: an unmapped skills directory with a space in its name is one list item, in
    # Checker.unmapped() and in the UNMAPPED line, never split and never expanded.
    eng = ctx.eng
    root, repo = state_world(ctx, 'd5')
    put(eng, root + '/skills/two words/SKILL.md', b'---\nname: two words\n---\nbody\n')
    check(state_checker(ctx, 'd5', root).unmapped() == ['skills/two words'],
          'a name with whitespace is not one unmapped item (D5)')
    rc, out, err = ctx.run('--check', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('d5/cache')})
    check(rc == 0 and 'UNMAPPED: skills/two words\n' in out and out.count('two words') == 1,
          'the UNMAPPED line does not list the name once (D5):\n%s%s' % (out, err))


def t_status_output(ctx):
    # §7 --status: one line per row with four tab fields: name, source as the manifest writes it,
    # the first 7 digits of the locked commit or -, and the state; an orphaned lock line has no
    # source. The target line comes first.
    eng = ctx.eng
    root, repo = state_world(ctx, 'st')
    c1 = head(ctx, repo, 'main')
    install(ctx, 'st', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'st', [('demo', 'skills/demo', 'skills/demo', c1),
                                                ('a', 'agents/a.md', 'agents/a.md', c1),
                                                ('ghost', 'skills/ghost', 'skills/demo', c1)]))
    rc, out, err = ctx.run('--status', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('st/cache')})
    src = 'git+%s@main' % ctx.path('st/repo')
    want = ['target: %s (folder)' % root, 'demo\t%s\t%s\tidentical' % (src, c1[:7]),
            'a\t%s\t%s\tmissing' % (src, c1[:7]), 'ghost\t-\t%s\torphaned' % c1[:7]]
    check(rc == 0 and err == '' and out == ''.join(line + '\n' for line in want),
          '--status output wrong: exit %d, stdout %r, stderr %r' % (rc, out, err))


def t_status_cli_targets(ctx):
    # The command line of --status through cli(): no --target and an engine outside every target
    # is refused; an installed engine selects the root that holds it from any working directory;
    # SKILLS_DIR stops the command before anything else.
    eng = ctx.eng
    rc, out, err = ctx.run('--status')
    check(rc == 1 and out == '' and err == 'resync: no target: pass --target <path> or --target user\n',
          '--status with no --target: exit %d, stdout %r, stderr %r' % (rc, out, err))
    t = eng.canonical_path(ctx.target('sct/t', git_row(ctx, 'sct', 'demo')))
    scripts = t + '/skills/skills-resync/scripts'
    for name, data in engine_files(ctx).items():
        put(eng, scripts + '/' + name, data)
    elsewhere = ctx.mkdir('sct/elsewhere')
    p = ctx.child('--status', script=scripts + '/resync.py', cwd=elsewhere,
                  env={'SKILLS_RESYNC_CACHE': ctx.path('sct/cache')})
    out = p.stdout.decode('utf-8', 'surrogateescape')
    check(p.returncode == 0 and out.splitlines()[:1] == ['target: %s (folder)' % t]
          and out.splitlines()[1:2] == ['demo\t%s\t-\trefresh-needed' % 'git+%s@main' % ctx.path('sct/repo')],
          'an installed engine did not select its own root: exit %d, stdout %r, stderr %r'
          % (p.returncode, out, p.stderr.decode('utf-8', 'surrogateescape')))
    rc, out, err = ctx.run('--status', env={'SKILLS_DIR': 'x'})
    check(rc == 1 and out == '' and err == 'resync: %s\n' % MOVED_TEXTS[0][1],
          'SKILLS_DIR did not stop --status: exit %d, stdout %r, stderr %r' % (rc, out, err))
    rc, out, err = ctx.run('--status', '--target', t, env={'SKILLS_RESYNC_CACHE': ctx.path('sct/cache')})
    check(rc == 0 and out.splitlines()[0] == 'target: %s (folder)' % t, '--status --target <root>: exit %d, stdout %r'
          % (rc, out))


# --- S3: --diff, --snapshot, --adopt and --drop-commit ------------------------------------------------
def t_snapshot_dir_and_file_row(ctx):
    # §3.6 and §7: --snapshot writes fleet/patches/<name>.patch against the locked tree (paths
    # a/<file> and b/<file>, the regime line of a slash row never in it), keeps it only after a
    # replay onto the locked tree gives the live copy, and removes it when the copy has no edit;
    # the row then reads local-only. A - commit, a row that is not installed and an unknown name
    # are refused per name, and the run goes on with the other names; an empty cache has no
    # locked tree.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'sn', git_row(ctx, 'sn', 'demo', regime='slash')
                             + git_row(ctx, 'sn', 'a', 'agents/a.md', 'agents/a.md'))
    c1 = head(ctx, repo, 'main')
    live_d = install(ctx, 'sn', root, 'skills/demo')
    live_f = install(ctx, 'sn', root, 'agents/a.md', 'agents/a.md')
    write_lock(ctx, root, lock_text(ctx, 'sn', [('demo', 'skills/demo', 'skills/demo', c1),
                                                ('a', 'agents/a.md', 'agents/a.md', c1)]))
    put(eng, live_d + '/SKILL.md', flagged(eng, LOCAL))
    put(eng, live_f, AGENT.replace(b'one\n', b'two\n'))
    rc, out, err = ctx.run('--snapshot', 'demo', 'a', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('sn/cache')})
    check(rc == 0 and err == '', '--snapshot of an edit failed: exit %d, stdout %r, stderr %r' % (rc, out, err))
    patch_d = file_bytes(eng, root + '/fleet/patches/demo.patch')
    patch_f = file_bytes(eng, root + '/fleet/patches/a.patch')
    check(patch_d is not None and patch_d.startswith(b'diff --git a/SKILL.md b/SKILL.md')
          and b'disable-model-invocation' not in patch_d,
          'the directory row patch is not a diff of SKILL.md without the regime line:\n%s'
          % (patch_d or b'').decode('utf-8', 'replace'))
    check(patch_f is not None and patch_f.startswith(b'diff --git a/a.md b/a.md'),
          'the file row patch is not a diff of a/a.md:\n%s' % (patch_f or b'').decode('utf-8', 'replace'))
    check(out == ('target: %s (folder)\n' % root
                  + '  demo: patch written (%d lines), replay verified\n' % len(patch_d.splitlines())
                  + '  a: patch written (%d lines), replay verified\n' % len(patch_f.splitlines())),
          '--snapshot output wrong:\n%s' % out)
    st = states(state_checker(ctx, 'sn', root))
    check(st['demo'].state == 'local-only' and st['a'].state == 'local-only',
          'a snapshotted row is not local-only: %r' % ([st[n] for n in ('demo', 'a')],))
    # No edit: the patch goes, and the row reads identical again.
    put(eng, live_d + '/SKILL.md', flagged(eng, DEMO))
    rc, out, err = ctx.run('--snapshot', 'demo', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('sn/cache')})
    check(rc == 0 and err == '' and out == 'target: %s (folder)\n  demo: no local edits, patch removed\n' % root,
          '--snapshot of an unedited row is wrong: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(file_bytes(eng, root + '/fleet/patches/demo.patch') is None, 'the patch of an unedited row stayed')
    st = states(state_checker(ctx, 'sn', root))
    check(st['demo'].state == 'identical', 'the row without an edit is not identical: %r' % (st['demo'],))
    # A - commit and a row without a lock line are refused, the other names are still done.
    entries = eng.read_disk(live_d)
    write_lock(ctx, root, lock_text(ctx, 'sn', [('demo', 'skills/demo', 'skills/demo', '-', '',
                                                 eng.hash_entries(entries))]))
    rc, out, err = ctx.run('--snapshot', 'demo', 'a', 'nosuch', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('sn/cache')})
    check(rc == 1 and out == 'target: %s (folder)\n' % root and err == (
        'snapshot: demo: the locked commit is unknown (-)\n'
        'snapshot: a: not installed\n'
        'snapshot: nosuch: no row with this name in the manifest\n'),
          '--snapshot refusals are wrong: exit %d, stdout %r, stderr %r' % (rc, out, err))
    # An empty cache holds no locked tree.
    write_lock(ctx, root, lock_text(ctx, 'sn', [('demo', 'skills/demo', 'skills/demo', c1)]))
    rc, out, err = ctx.run('--snapshot', 'demo', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('sn/empty-cache')})
    check(rc == 1 and out == 'target: %s (folder)\n' % root
          and err == 'snapshot: demo: the locked tree is not in the cache - run --refresh\n',
          'an empty cache did not refuse --snapshot: exit %d, stdout %r, stderr %r' % (rc, out, err))


def t_adopt_at(ctx):
    # §7 --adopt: the lock line is written at an on-ref commit that is named, with the manifest's
    # dest, the source URL, the full commit, the resolved path and the §3.5 hash of the tree
    # there; the content stays and the row reads unsnapshotted, which --snapshot keeps. A commit
    # outside the ref's history is refused and the lock keeps its line.
    eng = ctx.eng
    root, repo = state_world(ctx, 'ad')
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'ad', root, 'skills/demo', commit=c1)
    # The copy holds an edit that matches no commit of the source, so the adopted row reads
    # unsnapshotted and not adoptable. The newer commit does not touch the row, so the snapshotted
    # adoption is local-only and not update-available.
    put(eng, live + '/SKILL.md', LOCAL)
    commit_files(ctx, 'ad/repo', {'agents/a.md': AGENT.replace(b'one\n', b'two\n')}, 'v2')
    check(refresh_world(ctx, 'ad', root) == 0, 'the second --refresh of ad failed')
    url = eng.canonical_url(ctx.path('ad/repo'))
    rc, out, err = ctx.run('--adopt', 'demo', '--at', c1, '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('ad/cache')})
    check(rc == 0 and err == '' and out == 'target: %s (folder)\nadopt: demo: locked at %s\n' % (root, c1[:12]),
          '--adopt failed: exit %d, stdout %r, stderr %r' % (rc, out, err))
    want_tree = state_cache(ctx, 'ad').read_tree(url, c1, 'skills/demo').hash()
    check(eng.read_lock(root + '/fleet/lock.tsv')['demo']
          == eng.LockLine(name='demo', dest='skills/demo', url=url, commit=c1, path='skills/demo',
                          tree=want_tree),
          'the lock line of --adopt is not the tree at the named commit: %r'
          % (eng.read_lock(root + '/fleet/lock.tsv')['demo'],))
    st = states(state_checker(ctx, 'ad', root))
    check(st['demo'].state == 'unsnapshotted' and st['demo'].lock.commit == c1,
          'a row adopted at an older commit is not unsnapshotted: %r' % (st['demo'],))
    rc, out, err = ctx.run('--snapshot', 'demo', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('ad/cache')})
    check(rc == 0 and '  demo: patch written' in out, '--snapshot after --adopt failed: %r%r' % (out, err))
    st = states(state_checker(ctx, 'ad', root))
    check(st['demo'].state == 'local-only', 'the snapshotted adoption is not local-only: %r' % (st['demo'],))
    # A commit on a side branch is not in the history of main: refused, the line stays.
    git_text(ctx, repo, 'checkout', '-q', '-b', 'side')
    commit_files(ctx, 'ad/repo', {'skills/demo/SKILL.md': DEMO.replace(b'\ng\n', b'\nside\n')}, 'side')
    c_side = head(ctx, repo, 'side')
    git_text(ctx, repo, 'checkout', '-q', 'main')
    check(refresh_world(ctx, 'ad', root) == 0, 'the --refresh that fetches the side branch failed')
    rc, out, err = ctx.run('--adopt', 'demo', '--at', c_side, '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('ad/cache')})
    check(rc == 1 and out == 'target: %s (folder)\n' % root
          and err == 'adopt: %s is not in the history of main of %s\n' % (c_side, url),
          'an off-ref commit is not refused: exit %d, stdout %r, stderr %r' % (rc, out, err))
    check(eng.read_lock(root + '/fleet/lock.tsv')['demo'].commit == c1, 'a refused --adopt moved the lock line')


def t_drop_commit(ctx):
    # §7 --drop-commit: the commit of the named rows goes to - and the rest of each line stays,
    # so the next state follows the - rule of §6; a name with no lock line is refused and the run
    # goes on with the other names.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'dcm', git_row(ctx, 'dcm', 'demo', dest='skills/demo')
                             + git_row(ctx, 'dcm', 'plain', dest='skills/plain'))
    c1 = head(ctx, repo, 'main')
    install(ctx, 'dcm', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'dcm', [('demo', 'skills/demo', 'skills/demo', c1)]))
    rc, out, err = ctx.run('--drop-commit', 'demo', 'plain', 'ghost', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('dcm/cache')})
    check(rc == 1 and out == 'target: %s (folder)\ndrop-commit: demo: commit dropped\n' % root
          and err == 'drop-commit: plain: no lock line\ndrop-commit: ghost: no lock line\n',
          '--drop-commit is wrong: exit %d, stdout %r, stderr %r' % (rc, out, err))
    url = eng.canonical_url(ctx.path('dcm/repo'))
    tree = state_cache(ctx, 'dcm').read_tree(url, c1, 'skills/demo').hash()
    check(eng.read_lock(root + '/fleet/lock.tsv')['demo']
          == eng.LockLine(name='demo', dest='skills/demo', url=url, commit='-', path='skills/demo', tree=tree),
          '--drop-commit did not keep the rest of the lock line: %r'
          % (eng.read_lock(root + '/fleet/lock.tsv')['demo'],))
    st = states(state_checker(ctx, 'dcm', root))
    check(st['demo'].state == 'identical' and st['demo'].lock.commit == '-' and st['demo'].off_ref,
          'a row with a dropped commit does not follow the - rule: %r' % (st['demo'],))
    rc, out, err = ctx.run('--drop-commit', 'demo', '--target', root,
                           env={'SKILLS_RESYNC_CACHE': ctx.path('dcm/cache')})
    check(rc == 0 and err == '' and 'drop-commit: demo: commit dropped' in out,
          'a second --drop-commit failed: exit %d, stderr %r' % (rc, err))
    check(eng.read_lock(root + '/fleet/lock.tsv')['demo'].commit == '-', 'a second --drop-commit changed the line')


def t_diff_live_vs_locked(ctx):
    # §7 --diff: the live copy against the locked tree, the raw diff bytes on stdout; a regime
    # line is not a difference (§3.7); an equal copy prints nothing; a row with no lock line, an
    # unknown commit, no copy, an unknown name and no cache are refused.
    eng = ctx.eng
    root, repo = state_world(ctx, 'df')
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'df', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'df', [('demo', 'skills/demo', 'skills/demo', c1),
                                                ('a', 'agents/a.md', 'agents/a.md', c1)]))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('df/cache')}
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env=env)
    check(rc == 0 and err == '' and out == 'target: %s (folder)\n' % root,
          '--diff of an equal copy is not empty: exit %d, stdout %r, stderr %r' % (rc, out, err))
    put(eng, live + '/SKILL.md', LOCAL)
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env=env)
    want = patch_of(ctx, 'df', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}).decode('utf-8', 'surrogateescape')
    check(rc == 0 and err == '' and out == 'target: %s (folder)\n%s' % (root, want)
          and '+LOCAL' in out and '-d' in out,
          '--diff did not print the live copy against the locked tree: exit %d, stdout %r, stderr %r'
          % (rc, out, err))
    put(eng, live + '/SKILL.md', flagged(eng, DEMO))
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env=env)
    check(rc == 0 and out == 'target: %s (folder)\n' % root and err == '',
          'a regime-only difference is not ignored (§3.7): stdout %r, stderr %r' % (out, err))
    put(eng, live + '/SKILL.md', LOCAL)
    rc, out, err = ctx.run('--diff', 'ghost', '--target', root, env=env)
    check(rc == 1 and err == 'diff: ghost: no row with this name in the manifest\n',
          'an unknown name is not refused: stderr %r' % (err,))
    rc, out, err = ctx.run('--diff', 'a', '--target', root, env=env)
    check(rc == 1 and err == 'diff: a: not installed\n', 'a row without a copy is not refused: stderr %r' % (err,))
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('df/none')})
    check(rc == 1 and err == 'diff: demo: the locked tree is not in the cache - run --refresh\n',
          'an empty cache did not refuse --diff: stderr %r' % (err,))
    write_lock(ctx, root, lock_text(ctx, 'df', [('demo', 'skills/demo', 'skills/demo', '-', '',
                                                 eng.hash_entries([("SKILL.md", DEMO, False)])),
                                                ('a', 'agents/a.md', 'agents/a.md', c1)]))
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env=env)
    check(rc == 1 and err == 'diff: demo: the locked commit is unknown (-)\n',
          'a - commit did not refuse --diff: stderr %r' % (err,))
    write_lock(ctx, root, lock_text(ctx, 'df', [('a', 'agents/a.md', 'agents/a.md', c1)]))
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env=env)
    check(rc == 1 and err == 'diff: demo: no lock line\n', 'a row without a lock line is not refused: stderr %r'
          % (err,))


def t_lock_writers_hold_the_lock(ctx):
    # §7: --snapshot, --adopt and --drop-commit hold the apply lock: with .fleet-lock/ present
    # each exits 1 with the message of §12 and writes nothing; --diff holds no lock.
    eng = ctx.eng
    root, repo = state_world(ctx, 'lw')
    c1 = head(ctx, repo, 'main')
    install(ctx, 'lw', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'lw', [('demo', 'skills/demo', 'skills/demo', c1)]))
    ctx.write('lw/t/.fleet-lock/owner.json', b'{"host": "other-host", "started": "2026-12-21T00:00:00Z"}')
    held = ('resync: apply lock is held - cannot tell: held by other-host since 2026-12-21T00:00:00Z\n'
            '  check %s/fleet/.work-* and %s/fleet/.kept-*, then remove %s/.fleet-lock when no run holds it\n'
            % (root, root, root))
    env = {'SKILLS_RESYNC_CACHE': ctx.path('lw/cache')}
    for argv in (['--snapshot', 'demo'], ['--adopt', 'demo', '--at', c1], ['--drop-commit', 'demo']):
        rc, out, err = ctx.run(argv[0], argv[1], *argv[2:], '--target', root, env=env)
        check(rc == 1 and out == 'target: %s (folder)\n' % root and err == held,
              '%s did not stop at the held lock: exit %d, stdout %r, stderr %r' % (argv[0], rc, out, err))
    check(not os.path.isdir(eng.fs(root + '/fleet/patches')), 'a snapshot refused by the lock wrote a patch')
    check(eng.read_lock(root + '/fleet/lock.tsv')['demo'].commit == c1, 'a writer refused by the lock wrote the lock')
    rc, out, err = ctx.run('--diff', 'demo', '--target', root, env=env)
    check(rc == 0 and out == 'target: %s (folder)\n' % root and err == '',
          '--diff does not run while the lock is held: exit %d, stdout %r, stderr %r' % (rc, out, err))
    eng.rmtree(root + '/.fleet-lock')


# --- S3: --lint over the skills a session loads, and the shadowing report --------------------------
def t_lint_dead_references(ctx):
    # The cases of the S2 sweep (t_lint_reports_dead_references), ported onto the target-bound
    # engine: the same findings and lines, the summary ruled in fleet/RULINGS.md. helper is
    # model-invoked (a clean dispatch target); solo is slash-only (unreachable from a body); ghost
    # is named by an instruction but not vendored; broken carries a dead intra-skill link and a
    # dead backticked path; not-a-skill has no SKILL.md and must not be scanned at all;
    # tasks/note.md has no intra-tree intent and must not be reported however dead.
    eng = ctx.eng
    root = eng.canonical_path(ctx.target('ld/t', ''))
    ctx.write('ld/t/skills/helper/SKILL.md', b'---\nname: helper\n---\ncontent\n')
    ctx.write('ld/t/skills/solo/SKILL.md',
              b'---\nname: solo\ndisable-model-invocation: true\n---\ncontent\n')
    # Two spaces after the colon: the form a startswith predicate missed while regime_flag accepts
    # it - the slash-only test and the regime test must agree.
    ctx.write('ld/t/skills/solo2/SKILL.md',
              b'---\nname: solo2\ndisable-model-invocation:  true\n---\ncontent\n')
    ctx.write('ld/t/skills/ghost-caller/SKILL.md',
              b'---\nname: ghost-caller\n---\n'
              b'Call the Skill tool with "ghost", see [x](references/gone.md), plus '
              b'[log](tasks/note.md) and `skills/upstream/layout.md`.\n'
              b'If available, run the review with the `helper` skill.\n'
              b'Invoke `solo` before the pass, then close with the `solo2` Skill.\n')
    ctx.write('ld/t/skills/broken/SKILL.md',
              b'---\nname: broken\n---\n'
              b'Run the wrap-up with the `solo` skill, then read `references/missing.md`.\n')
    ctx.write('ld/t/skills/not-a-skill/NOTE.md', b'no skill here, just [dead](also-gone.md)\n')
    ctx.write('ld/t/skills/loader/SKILL.md',
              b'---\nname: loader\n---\nSummarize, then load the **`phantom`** skill.\n')
    rc, out, err = ctx.run('--lint', '--target', root, env={'CLAUDE_CONFIG_DIR': ctx.path('ld/user')})
    check(rc == 0 and err == '', '--lint: exit %d, stderr %r' % (rc, err))
    check('non-vendored: ghost' in out, 'lint missed a dispatch to a non-vendored skill')
    check('unreachable' in out, 'lint missed a dispatch to a slash-only skill')
    check('gone.md' in out, 'lint missed a dead markdown link')
    check('missing.md' in out, 'lint missed a dead backticked path')
    check('UPATH' in out, 'lint missed an upstream-layout path')
    check('guarded, reachable: helper' in out, 'lint missed a guarded conditional dispatch')
    check('unreachable (slash-only): solo\n' in out, 'lint missed a dispatch to a slash-only skill')
    check('unreachable (slash-only): solo2' in out,
          'the slash-only test diverged from regime_flag on a multi-space flag')
    check('non-vendored: phantom' in out, "lint missed a 'load the skill' hand-off")
    check('tasks/note.md' not in out and 'not-a-skill' not in out and 'helper ' not in out,
          'lint reported a project artifact, a non-skill directory, or a clean skill')
    check(out.endswith('LINT: 9 finding(s) in 3 skill(s) - candidates only, prose-vs-instruction '
                       'is ruled in fleet/RULINGS.md\n'),
          'the LINT summary is not the fleet form: %r' % out.splitlines()[-1])
    empty = eng.canonical_path(ctx.target('ld/empty', ''))
    rc, out, err = ctx.run('--lint', '--target', empty, env={'CLAUDE_CONFIG_DIR': ctx.path('ld/user')})
    check(rc == 1 and out == 'target: %s (folder)\n' % empty
          and err == 'lint: no skills directory at %s\n' % (empty + '/skills'),
          '--lint without a skills directory: exit %d, stdout %r, stderr %r' % (rc, out, err))


def t_lint_union(ctx):
    # §11: a project target resolves a dispatch name against the union the session loads - the
    # project's skills plus the user's, the user copy winning a shared name. helper lives only in
    # the user target, so the dispatch reaches it; solo is auto in the project copy and slash-only
    # in the user copy, so the user copy decides the verdict.
    proj = ctx.eng.canonical_path(ctx.target('lu/proj/.claude', ''))
    ctx.write('lu/proj/.claude/skills/caller/SKILL.md',
              b'---\nname: caller\n---\nUse the `helper` skill, then run the `solo` skill.\n')
    ctx.write('lu/proj/.claude/skills/solo/SKILL.md', b'---\nname: solo\n---\ncontent\n')
    ctx.write('lu/user/skills/helper/SKILL.md', b'---\nname: helper\n---\ncontent\n')
    ctx.write('lu/user/skills/solo/SKILL.md',
              b'---\nname: solo\ndisable-model-invocation: true\n---\ncontent\n')
    rc, out, err = ctx.run('--lint', '--target', proj,
                           env={'CLAUDE_CONFIG_DIR': ctx.path('lu/user')})
    check(rc == 0 and err == '', '--lint on the project target: exit %d, stderr %r' % (rc, err))
    check('helper' not in out, 'the union missed a skill that only the user target holds')
    check('unreachable (slash-only): solo' in out,
          'the project copy of a shared name was read where the user copy wins')
    check(out.endswith('LINT: 1 finding(s) in 1 skill(s) - candidates only, prose-vs-instruction '
                       'is ruled in fleet/RULINGS.md\n'),
          'the union did not scan the project skills alone: %r' % out.splitlines()[-1])


def t_lint_long_path_linter(ctx):
    # §13 rule 14: every file the sweep opens goes through fs(), on every platform, so a skill file
    # at a path longer than 300 characters is read and its dead link reported.
    root = ctx.eng.canonical_path(ctx.target('ll/t', ''))
    ctx.write('ll/t/skills/deep/SKILL.md', b'---\nname: deep\n---\ncontent\n')
    deep = 'll/t/skills/deep/references/' + '/'.join(c * 60 for c in 'abcde') + '/x.md'
    ctx.write(deep, b'a dead [link](references/gone.md) in a deep file\n')
    check(len(ctx.path(deep)) > 300,
          'long path fixture: the deep file path is not longer than 300 characters')
    rc, out, err = ctx.run('--lint', '--target', root, env={'CLAUDE_CONFIG_DIR': ctx.path('ll/user')})
    check(rc == 0 and err == '', '--lint: exit %d, stderr %r' % (rc, err))
    check('gone.md' in out, 'long path not handled: lint did not report a dead link under a deep path')


def t_d11_lint_stdout_lf(ctx):
    # D11: the engine's stdout is LF on every platform, read here as the raw bytes of a child
    # --lint.
    root = ctx.eng.canonical_path(ctx.target('d11/t', ''))
    ctx.write('d11/t/skills/dead/SKILL.md', b'---\nname: dead\n---\nsee [x](references/gone.md)\n')
    p = ctx.child('--lint', '--target', root)
    check(p.returncode == 0 and p.stderr == b'',
          'the --lint child exited %d, stderr %r' % (p.returncode, p.stderr))
    check(b'\r' not in p.stdout and b'LINT:' in p.stdout,
          'lint stdout is not LF-only: %r' % p.stdout)


def t_shadow_report(ctx):
    # §11: --check on a project target whose user target is a target reports every dest both
    # manifests hold (P11), with both locked commits and the copy a session loads, by kind: the
    # user copy loads for skills, the project copy for agents, rules load twice. A folder target
    # has no user side, so it reports none.
    eng = ctx.eng
    src = 'git+%s@main' % ctx.path('sr/repo')
    rows = ''.join('\t'.join((n, src, p, d)) + '\n'
                   for n, p, d in (('x', 'skills/x', 'skills/x'), ('a', 'a.md', 'agents/a.md'),
                                   ('r', 'r.md', 'rules/r.md')))
    c1, c2 = '0123456789abcdef', 'fedcba9876543210'
    proj = eng.canonical_path(ctx.target('sr/proj/.claude', rows))
    write_lock(ctx, proj, 'x\tskills/x\t-\t%s\tskills/x\ttree\n'
                          'a\tagents/a.md\t-\t%s\ta.md\ttree\n'
                          'r\trules/r.md\t-\t%s\tr.md\ttree\n' % (c1, c1, c1))
    ctx.target('sr/user', rows)
    write_lock(ctx, ctx.path('sr/user'), 'x\tskills/x\t-\t-\tskills/x\ttree\n'
                                         'a\tagents/a.md\t-\t%s\ta.md\ttree\n'
                                         'r\trules/r.md\t-\t%s\tr.md\ttree\n' % (c2, c2))
    env = {'CLAUDE_CONFIG_DIR': ctx.path('sr/user'), 'SKILLS_RESYNC_CACHE': ctx.path('sr/cache')}
    rc, out, err = ctx.run('--check', '--target', proj, env=env)
    check(rc == 0 and err == '', '--check on the project target: exit %d, stderr %r' % (rc, err))
    want = ['shadow: agents/a.md project %s user %s - project copy loads' % (c1[:7], c2[:7]),
            'shadow: rules/r.md project %s user %s - both-load' % (c1[:7], c2[:7]),
            'shadow: skills/x project %s user - - user copy loads' % c1[:7]]
    got = [l for l in out.splitlines() if l.startswith('shadow: ')]
    check(got == want, 'the shadow lines are wrong:\n%s\nwant:\n%s' % ('\n'.join(got), '\n'.join(want)))
    fold = eng.canonical_path(ctx.target('sr/fold', rows))
    write_lock(ctx, fold, 'x\tskills/x\t-\t%s\tskills/x\ttree\n' % c1)
    rc, out, err = ctx.run('--check', '--target', fold, env=env)
    check(rc == 0 and 'shadow:' not in out, 'a folder target reported shadowing:\n%s' % out)


# --- S3: the plan, its id and --diff --incoming --------------------------------------------------------
# A SKILL.md long enough that a patch on line d and an upstream change on line o never share
# the three context lines of a hunk, so the patch replays onto the new upstream.
LONG = DEMO + b'h\ni\nj\nk\nl\nm\nn\no\np\nq\nr\n'
LOCAL_LONG = LONG.replace(b'\nd\n', b'\nLOCAL\n')
V2_LONG = LONG.replace(b'\no\n', b'\nO\n')
LONG_FILES = {'skills/demo/SKILL.md': LONG, 'agents/a.md': AGENT}


@contextlib.contextmanager
def remote_not_found(eng, remote: str):
    """The remote answers "not found" to every fetch, so its rows stay out of the resolution."""
    real_git = eng.git

    def not_found_git(args, **kw):
        if 'fetch' in args and remote in args:
            return subprocess.CompletedProcess(args, 128, stdout=b"fatal: repository '%s/' not found\n" % remote.encode())
        return real_git(args, **kw)

    eng.git = not_found_git
    try:
        yield
    finally:
        eng.git = real_git


def held_world(ctx, rel: str) -> Tuple[str, str, str, str, str]:
    """The world of the held-row fixtures: the directory rows up (locked at c1, a patch, then
    v2 on the upstream: update-available with a replaying patch), ni (no lock, no copy), ms (a
    lock line, no copy), un (an edit no patch holds), cf (a copy that matches no commit), rn (a
    copy whose dest an orphaned lock line names), the file row a (not installed) and rf (a
    source that is not found). Returns (root, repo, c1, c2, remote)."""
    eng = ctx.eng
    remote = 'https://example.invalid/o/r'
    rows = [git_row(ctx, rel, n, dest='skills/' + n) for n in ('ni', 'ms', 'un', 'cf', 'up', 'rn')]
    rows += [git_row(ctx, rel, 'a', 'agents/a.md', 'agents/a.md'), 'rf\tgit+%s@main\tskills/x\t-\n' % remote]
    with remote_not_found(eng, remote):
        root, repo = fleet_world(ctx, rel, ''.join(rows), files=LONG_FILES)
        c1 = head(ctx, repo, 'main')
        commit_files(ctx, rel + '/repo', {'skills/demo/SKILL.md': V2_LONG}, 'v2')
        check(refresh_world(ctx, rel, root) == 1, 'the --refresh of %s after v2 did not exit 1' % rel)
    c2 = head(ctx, repo, 'main')
    install(ctx, rel, root, 'skills/up', commit=c1)
    install(ctx, rel, root, 'skills/un', commit=c1)
    install(ctx, rel, root, 'skills/rn', commit=c1)
    put(eng, root + '/skills/un/SKILL.md', LOCAL_LONG)
    put(eng, root + '/skills/cf/SKILL.md', LONG.replace(b'\na\n', b'\nX\n'))
    put(eng, root + '/fleet/patches/up.patch', patch_of(ctx, rel, {'SKILL.md': LONG}, {'SKILL.md': LOCAL_LONG}))
    put(eng, root + '/skills/up/SKILL.md', LOCAL_LONG)
    write_lock(ctx, root, lock_text(ctx, rel, [
        ('ms', 'skills/ms', 'skills/demo', c1), ('un', 'skills/un', 'skills/demo', c1),
        ('up', 'skills/up', 'skills/demo', c1), ('oldrn', 'skills/rn', 'skills/demo', c1)]))
    return root, repo, c1, c2, remote


def plan_engine(ctx, rel: str, **over: str):
    """An Engine for an in-process plan of the world under <rel>: the fixture's environment, the
    cache at <rel>/cache, the engine outside every target."""
    return ctx.eng.Engine(ctx.env(SKILLS_RESYNC_CACHE=ctx.path(rel + '/cache'), **over), ctx.no_engine)


def plan_of(ctx, rel: str, root: str, mode: str = 'update', engine=None) -> dict:
    """Planner.plan() of the target at root in the world <rel>."""
    eng = ctx.eng
    t = eng.Target(root=root, kind='folder')
    return eng.Planner(engine or plan_engine(ctx, rel), t, eng.load_fleet(t), mode).plan()


def plan_run(ctx, rel: str, root: str, *argv: str) -> Tuple[int, str, str]:
    """--plan through cli() in the world <rel>: (exit, stdout, stderr)."""
    return ctx.run('--plan', '--target', root, *argv, env={'SKILLS_RESYNC_CACHE': ctx.path(rel + '/cache')})


def plan_json(ctx, rel: str, root: str, *argv: str) -> dict:
    """--plan --format json through cli(): the parsed stdout; the target line is on stderr (P16)."""
    rc, out, err = plan_run(ctx, rel, root, '--format', 'json', *argv)
    check(rc == 0 and err == 'target: %s (folder)\n' % root and not out.startswith('target:'),
          '--plan --format json: exit %d, stdout %r, stderr %r' % (rc, out[:200], err))
    return json.loads(out)


def item_of(plan: dict, name: str) -> dict:
    """The item of a plan by name."""
    return next(i for i in plan['items'] if i['name'] == name)


def t_plan_actions(ctx):
    # §8: one world with one item of each action in install mode - install at the newest commit
    # and at the locked one, update with a replaying patch on an upstream that dropped a file,
    # regime, adopt at an older commit, move, rename and unlock - and the fields of each: the lock
    # line the item comes from and the one it goes to, the live hash, the files against the live
    # copy, the patch, the regime before and after, the risks (every row here has a local source),
    # at, from_dest and from_name (P13). self is true only for the engine's own row.
    eng = ctx.eng
    other = 'https://example.invalid/old/r'
    rows = [git_row(ctx, 'pa', 'ni', dest='skills/ni'), git_row(ctx, 'pa', 'ms', dest='skills/ms'),
            git_row(ctx, 'pa', 'sc', dest='skills/sc'), git_row(ctx, 'pa', 'of', dest='skills/of'),
            git_row(ctx, 'pa', 'up', dest='skills/up'),
            git_row(ctx, 'pa', 'rg', 'skills/demo2', 'skills/rg', 'slash'),
            git_row(ctx, 'pa', 'ad', dest='skills/ad'), git_row(ctx, 'pa', 'mv', dest='skills/mv'),
            git_row(ctx, 'pa', 'rn', dest='skills/rn')]
    root, repo = fleet_world(ctx, 'pa', ''.join(rows), files=LONG_FILES)
    c1 = head(ctx, repo, 'main')
    commit_files(ctx, 'pa/repo', {'skills/demo/extra.md': b'extra\n', 'skills/demo2/SKILL.md': DEMO}, 'extra')
    check(refresh_world(ctx, 'pa', root) == 0, 'the second --refresh of pa failed')
    cx = head(ctx, repo, 'main')
    git_text(ctx, repo, 'checkout', '-q', '-b', 'side')
    commit_files(ctx, 'pa/repo', {'skills/demo/SKILL.md': DEMO.replace(b'\ng\n', b'\nside\n')}, 'side')
    c_side = head(ctx, repo, 'side')
    git_text(ctx, repo, 'checkout', '-q', 'main')
    check(refresh_world(ctx, 'pa', root) == 0, 'the --refresh that fetches the side branch failed')
    install(ctx, 'pa', root, 'skills/up', commit=cx)
    install(ctx, 'pa', root, 'skills/rg', 'skills/demo2', cx)
    install(ctx, 'pa', root, 'skills/ad', commit=c1)
    install(ctx, 'pa', root, 'skills/old', commit=cx)
    install(ctx, 'pa', root, 'skills/rn', commit=cx)
    install(ctx, 'pa', root, 'skills/ghost', commit=cx)
    write_lock(ctx, root, lock_text(ctx, 'pa', [
        ('ms', 'skills/ms', 'skills/demo', cx), ('sc', 'skills/sc', 'skills/demo', cx, other),
        ('of', 'skills/of', 'skills/demo', c_side), ('up', 'skills/up', 'skills/demo', cx),
        ('rg', 'skills/rg', 'skills/demo2', cx), ('mv', 'skills/old', 'skills/demo', cx),
        ('oldrn', 'skills/rn', 'skills/demo', cx), ('ghost', 'skills/ghost', 'skills/demo', cx)]))
    put(eng, root + '/fleet/patches/up.patch', patch_of(ctx, 'pa', {'SKILL.md': LONG}, {'SKILL.md': LOCAL_LONG}))
    put(eng, root + '/skills/up/SKILL.md', LOCAL_LONG)
    # v2 drops extra.md and rewrites a line the patch does not own.
    os.remove(eng.fs(repo + '/skills/demo/extra.md'))
    commit_files(ctx, 'pa/repo', {'skills/demo/SKILL.md': V2_LONG}, 'v2')
    check(refresh_world(ctx, 'pa', root) == 0, 'the --refresh after v2 failed')
    c2 = head(ctx, repo, 'main')
    st = states(state_checker(ctx, 'pa', root))
    check({n: s.state for n, s in st.items()} == {
        'ni': 'not-installed', 'ms': 'missing', 'sc': 'missing', 'of': 'missing', 'up': 'update-available',
        'rg': 'regime-drift', 'ad': 'adoptable', 'mv': 'moved', 'rn': 'renamed', 'ghost': 'orphaned'},
        'the world does not hold one row per action: %r' % ({n: s.state for n, s in st.items()},))
    cache = state_cache(ctx, 'pa')
    url = eng.canonical_url(repo)

    def tree(commit: str, path: str = 'skills/demo') -> str:
        return cache.read_tree(url, commit, path).hash()

    def frm(commit: str, u: str = url) -> dict:
        return {'url': u, 'commit': commit, 'tree': tree(commit)}

    def to(commit: str, path: str = 'skills/demo') -> dict:
        return {'url': url, 'commit': commit, 'path': path, 'tree': tree(commit, path)}

    def want(name: str, action: str, dest: str, **kw) -> dict:
        it = {'name': name, 'action': action, 'dest': dest, 'source': url, 'from': None, 'to': None,
              'live': None, 'files': {'added': [], 'changed': [], 'removed': []},
              'patch': {'state': 'none', 'hash': None}, 'regime': {'before': None, 'after': None},
              'risk': ['local-source'], 'self': False}
        it.update(kw)
        return it

    def files(added=(), changed=(), removed=()) -> dict:
        return {'added': list(added), 'changed': list(changed), 'removed': list(removed)}

    auto = {'before': None, 'after': 'auto'}
    same = {'before': 'auto', 'after': 'auto'}
    patch_hash = hashlib.sha256(file_bytes(eng, root + '/fleet/patches/up.patch')).hexdigest()
    plan = plan_of(ctx, 'pa', root, 'install')
    check(plan['mode'] == 'install' and plan['format'] == 1
          and plan['target'] == {'root': root, 'kind': 'folder'}, 'the plan header is wrong: %r'
          % {k: plan[k] for k in ('mode', 'format', 'target')})
    t = eng.Target(root=root, kind='folder')
    fleet = eng.load_fleet(t)
    resolved = hashlib.sha256(file_bytes(eng, eng.resolution_path(ctx.path('pa/cache'), t))).hexdigest()
    check(plan['inputs'] == dict(fleet.inputs, resolved=resolved), 'the inputs are wrong: %r' % (plan['inputs'],))
    check([i['name'] for i in plan['items']] == ['ad', 'ghost', 'ms', 'mv', 'ni', 'of', 'rg', 'rn', 'sc', 'up']
          and plan['held'] == [] and plan['blockers'] == [], 'the items are not one per row, by name: %r %r %r'
          % ([i['name'] for i in plan['items']], plan['held'], plan['blockers']))
    check(plan['untouched'] == {'identical': 0, 'local-only': 0, 'unmapped': ['skills/ghost', 'skills/old'],
                                'orphaned_patches': []}, 'untouched is wrong: %r' % (plan['untouched'],))
    wants = {
        'ni': want('ni', 'install', 'skills/ni', to=to(c2), files=files(['SKILL.md']), regime=auto,
                   risk=['local-source', 'new'], at='newest'),
        'ms': want('ms', 'install', 'skills/ms', **{'from': frm(cx)}, to=to(cx),
                   files=files(['SKILL.md', 'extra.md']), regime=auto, risk=['local-source', 'new'], at='locked'),
        'sc': want('sc', 'install', 'skills/sc', **{'from': frm(cx, other)}, to=to(cx),
                   files=files(['SKILL.md', 'extra.md']), regime=auto, risk=['local-source', 'new', 'source-change'],
                   at='locked'),
        'of': want('of', 'install', 'skills/of', **{'from': frm(c_side)}, to=to(c2), files=files(['SKILL.md']),
                   regime=auto, risk=['local-source', 'new', 'off-ref'], at='newest'),
        'up': want('up', 'update', 'skills/up', **{'from': frm(cx)}, to=to(c2),
                   live=eng.tree_hash(root + '/skills/up'), files=files(changed=['SKILL.md'], removed=['extra.md']),
                   patch={'state': 'replays', 'hash': patch_hash}, regime=same,
                   risk=['local-source', 'patch', 'removes-files']),
        'rg': want('rg', 'regime', 'skills/rg', to=to(cx, 'skills/demo2'),
                   live=eng.tree_hash(root + '/skills/rg'), files=files(changed=['SKILL.md']),
                   regime={'before': 'auto', 'after': 'slash'}, risk=['local-source', 'regime']),
        'ad': want('ad', 'adopt', 'skills/ad', to=to(c1), live=tree(c1), regime=same),
        'mv': want('mv', 'move', 'skills/mv', **{'from': frm(cx)}, to=to(cx),
                   risk=['local-source', 'moves'], from_dest='skills/old'),
        'rn': want('rn', 'rename', 'skills/rn', **{'from': frm(cx)}, to=to(cx), live=tree(cx), regime=same,
                   from_name='oldrn'),
    }
    wants['rg']['from'] = frm(cx)     # rg's lock line names the second skill's tree
    wants['rg']['from']['tree'] = tree(cx, 'skills/demo2')
    wants['ghost'] = {'name': 'ghost', 'action': 'unlock', 'dest': 'skills/ghost', 'source': None,
                      'from': frm(cx), 'to': None, 'live': tree(cx), 'files': files(),
                      'patch': {'state': 'none', 'hash': None}, 'regime': {'before': None, 'after': None},
                      'risk': [], 'self': False}
    base_keys = {'name', 'action', 'dest', 'source', 'from', 'to', 'live', 'files', 'patch', 'regime', 'risk', 'self'}

    def item(p: dict, name: str) -> dict:
        return next(i for i in p['items'] if i['name'] == name)

    for name, w in wants.items():
        got = item(plan, name)
        extra = {'at'} if w['action'] == 'install' else {'from_dest'} if w['action'] == 'move' \
            else {'from_name'} if w['action'] == 'rename' else set()
        check(got == w and set(got) == base_keys | extra, 'the %s item is wrong:\n%r\nwant:\n%r' % (name, got, w))
    inside = eng.Engine(ctx.env(SKILLS_RESYNC_CACHE=ctx.path('pa/cache')), root + '/skills/up/scripts')
    plan2 = eng.Planner(inside, t, fleet, 'install').plan()
    check([i['name'] for i in plan2['items'] if i['self']] == ['up'] and plan2['plan_id'] != plan['plan_id'],
          'the engine\'s own row is not the one item with self, or self is not part of the id')


def t_plan_held_and_modes(ctx):
    # §8 held and the two modes: in update mode the INSTALL rows are held with the install
    # reason; REVIEW, BLOCKED and REFRESH rows are held in both modes and never items. A
    # conflict is held, no item writes to its dest and its content stays (§10 Collisions). A kept
    # copy is a blocker, and with one the plan has no item.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'ph')
    update = plan_of(ctx, 'ph', root)
    install_mode = plan_of(ctx, 'ph', root, 'install')
    held_reason = 'install mode creates this row (--install)'
    check([i['name'] for i in update['items']] == ['rn', 'up'], 'update mode takes UPDATE rows only: %r'
          % ([i['name'] for i in update['items']],))
    held = {h['name']: h for h in update['held']}
    check(list(held) == ['a', 'cf', 'ms', 'ni', 'rf', 'un']
          and held['a'] == {'name': 'a', 'state': 'not-installed', 'reason': held_reason}
          and held['ms'] == {'name': 'ms', 'state': 'missing', 'reason': held_reason}
          and held['cf']['state'] == 'conflict' and held['cf']['reason'] == 'content at skills/cf matches no commit of the source'
          and held['un']['state'] == 'unsnapshotted' and held['un']['reason'] == 'a local edit with no patch - run --snapshot un'
          and held['rf']['state'] == 'refresh-needed' and held['rf']['reason'] == 'not resolved by the last --refresh - run --refresh',
          'the held rows of update mode are wrong: %r' % (update['held'],))
    check([h['name'] for h in install_mode['held']] == ['cf', 'rf', 'un']
          and [i['name'] for i in install_mode['items']] == ['a', 'ms', 'ni', 'rn', 'up'],
          'install mode does not take the INSTALL rows: %r %r' % (install_mode['held'], [i['name'] for i in install_mode['items']]))
    check(all(eng.BUCKETS[h['state']] in ('REVIEW', 'BLOCKED', 'REFRESH', 'INSTALL') for p in (update, install_mode)
              for h in p['held']), 'a held row is not REVIEW, BLOCKED, REFRESH or INSTALL')
    before = eng.tree_hash(root + '/skills/cf')
    check(all(i['dest'] != 'skills/cf' for p in (update, install_mode) for i in p['items'])
          and eng.tree_hash(root + '/skills/cf') == before, 'the conflict is an item, or its content changed')
    put(eng, root + '/fleet/.kept-abc/x/SKILL.md', b'kept\n')
    for mode in ('update', 'install'):
        p = plan_of(ctx, 'ph', root, mode)
        check(p['blockers'] == [root + '/fleet/.kept-abc'] and p['items'] == [] and p['held'] == (update if mode == 'update' else install_mode)['held'],
              'a kept copy does not empty the items (%s mode): %r' % (mode, p))


def t_plan_determinism(ctx):
    # §8 Determinism and P16: two child runs of --plan --format json give the same bytes on
    # both streams; stdout is exactly the JSON document (sorted keys, indent 2), the target
    # line is on stderr.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'pd')
    env = {'SKILLS_RESYNC_CACHE': ctx.path('pd/cache')}
    runs = [ctx.child('--plan', '--format', 'json', '--target', root, env=env) for _ in range(2)]
    for p in runs:
        check(p.returncode == 0, 'a --plan child exited %d: %r' % (p.returncode, p.stderr.decode('utf-8', 'replace')))
    check(runs[0].stdout == runs[1].stdout and runs[0].stderr == runs[1].stderr, 'two --plan runs differ')
    out = runs[0].stdout.decode('utf-8')
    plan = json.loads(out)
    check(plan['format'] == 1 and b'target:' not in runs[0].stdout
          and runs[0].stderr == ('target: %s (folder)\n' % root).encode(),
          'stdout is not exactly the JSON plan, or the target line is not on stderr: %r %r' % (out[:80], runs[0].stderr))
    check(out == json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
          'the JSON is not sorted and indented as the spec shows it')


def t_target_inside_git_repo(ctx):
    # §13 rule 7: a target inside a git repository whose .gitattributes would rewrite every
    # text file (text eol=crlf, a diff driver and a filter) plans the same states and the same
    # items as a copy of it outside any repository: the replays and the patches run in scratch
    # directories under a ceiling, so git never reads that repository's attributes. The temp root
    # of the first engine is inside the repository too. git changes no byte of either target.
    eng = ctx.eng
    outer = ctx.mkdir('ig/in')
    eng.git(['init', '-q', outer], capture=True, merge_stderr=True, env=ctx.env())
    put(eng, outer + '/.gitattributes', b'* text eol=crlf diff=x filter=x\n')
    tmp = ctx.mkdir('ig/in/tmp')
    manifest = git_row(ctx, 'ig/in/w', 'demo') + git_row(ctx, 'ig/in/w', 'a', 'agents/a.md', 'agents/a.md')
    root, repo = fleet_world(ctx, 'ig/in/w', manifest, files=LONG_FILES)
    c1 = head(ctx, repo, 'main')
    install(ctx, 'ig/in/w', root, 'skills/demo')
    install(ctx, 'ig/in/w', root, 'agents/a.md', 'agents/a.md')
    write_lock(ctx, root, lock_text(ctx, 'ig/in/w', [('demo', 'skills/demo', 'skills/demo', c1),
                                                     ('a', 'agents/a.md', 'agents/a.md', c1)]))
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'ig/in/w', {'SKILL.md': LONG}, {'SKILL.md': LOCAL_LONG}))
    put(eng, root + '/skills/demo/SKILL.md', LOCAL_LONG)
    commit_files(ctx, 'ig/in/w/repo', {'skills/demo/SKILL.md': V2_LONG}, 'v2')
    check(refresh_world(ctx, 'ig/in/w', root) == 0, 'the --refresh after v2 failed')
    check(os.path.isdir(eng.fs(outer + '/.git')) and root.startswith(eng.canonical_path(outer) + '/')
          and not os.path.lexists(eng.fs(root + '/.git')), 'the target is not inside the outer repository')
    # The copy outside every repository, against the same cache.
    root2 = eng.canonical_path(ctx.path('ig/out/t'))
    shutil.copytree(eng.fs(root), eng.fs(root2))
    rc, out, err = ctx.run('--refresh', '--target', root2, env={'SKILLS_RESYNC_CACHE': ctx.path('ig/in/w/cache')})
    check(rc == 0 and 'refresh: done' in out, 'the --refresh of the copy failed: %r %r' % (out, err))
    inside = plan_engine(ctx, 'ig/in/w', TMPDIR=tmp)
    before = [eng.hash_entries(eng.read_disk(r)) for r in (root, root2)]
    plans = [plan_of(ctx, 'ig/in/w', root, engine=inside), plan_of(ctx, 'ig/in/w', root2)]
    check([i['name'] for i in plans[0]['items']] == ['demo'] and plans[0]['items'][0]['patch']['state'] == 'replays',
          'the world holds no update item with a replaying patch: %r' % ([i['name'] for i in plans[0]['items']],))
    st = [{n: s.state for n, s in states(state_checker(ctx, 'ig/in/w', r)).items()} for r in (root, root2)]
    check(st[0] == st[1] == {'demo': 'update-available', 'a': 'identical'}, 'the states differ inside and outside: %r %r' % tuple(st))

    def core(plan: dict) -> dict:
        return {k: v for k, v in plan.items() if k not in ('target', 'plan_id', 'table')}

    check(core(plans[0]) == core(plans[1]), 'the plan inside a git repository differs from the one outside:\n%r\n%r'
          % (core(plans[0]), core(plans[1])))
    check(plans[0]['plan_id'] != plans[1]['plan_id'], 'the plan id does not hash the target root')
    check([eng.hash_entries(eng.read_disk(r)) for r in (root, root2)] == before, 'git changed a byte of a target')


def t_plan_id_binds(ctx):
    # §8 Identity: the id changes when one byte of the lock, the manifest, a patch or a live
    # copy changes, and for the same content under another target root; the table is not part
    # of it. The patch is changed in a way that keeps it replaying (CRLF), and the live copy of
    # the renamed row, whose state does not depend on content.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'pb')
    plan = plan_of(ctx, 'pb', root)
    pid = plan['plan_id']
    check(len(pid) == 16 and all(c in '0123456789abcdef' for c in pid), 'the plan id is not 16 hex digits: %r' % pid)
    lock = file_bytes(eng, root + '/fleet/lock.tsv')
    put(eng, root + '/fleet/lock.tsv', lock + b'# note\n')
    check(plan_of(ctx, 'pb', root)['plan_id'] != pid, 'a byte of the lock did not change the id')
    put(eng, root + '/fleet/lock.tsv', lock)
    manifest = file_bytes(eng, root + '/fleet/manifest.tsv')
    put(eng, root + '/fleet/manifest.tsv', manifest + b'# note\n')
    check(plan_of(ctx, 'pb', root)['plan_id'] != pid, 'a byte of the manifest did not change the id')
    put(eng, root + '/fleet/manifest.tsv', manifest)
    patch_path = root + '/fleet/patches/up.patch'
    patch = file_bytes(eng, patch_path)
    put(eng, patch_path, patch.replace(b'\n', b'\r\n'))
    p2 = plan_of(ctx, 'pb', root)
    check(p2['plan_id'] != pid and [i['name'] for i in p2['items']] == ['rn', 'up']
          and item_of(p2, 'up')['patch']['state'] == 'replays',
          'a byte of a replaying patch did not change the id: %r' % ([i['name'] for i in p2['items']],))
    put(eng, patch_path, patch)
    check(plan_of(ctx, 'pb', root)['plan_id'] == pid, 'the id did not come back after the restores')
    live = file_bytes(eng, root + '/skills/rn/SKILL.md')
    put(eng, root + '/skills/rn/SKILL.md', LONG.replace(b'\na\n', b'\nA\n'))
    p3 = plan_of(ctx, 'pb', root)
    check(p3['plan_id'] != pid and item_of(p3, 'rn')['action'] == 'rename', 'a byte of a live copy did not change the id')
    put(eng, root + '/skills/rn/SKILL.md', live)
    # The same content under another root: only the target differs.
    root2 = eng.canonical_path(ctx.path('pb/t2'))
    shutil.copytree(eng.fs(root), eng.fs(root2))
    with remote_not_found(eng, remote):
        rc, out, err = ctx.run('--refresh', '--target', root2, env={'SKILLS_RESYNC_CACHE': ctx.path('pb/cache')})
    check(rc == 1 and 'refresh: done' in out, 'the --refresh of the copy failed: %r %r' % (out, err))
    other = plan_of(ctx, 'pb', root2)
    core = lambda p: {k: v for k, v in p.items() if k not in ('target', 'plan_id', 'table')}
    check(other['plan_id'] != pid and core(other) == core(plan) and other['table'] == plan['table'],
          'the same content under another root gives the same id, or more than the root differs')
    edited = dict(plan)
    edited.pop('table')
    check(eng.plan_id(edited) == pid and eng.plan_id(dict(plan, table='x')) == pid, 'the table is part of the id')


def t_plan_id_same_for_case_variant(ctx):
    # Review Focus 1: --target in swapped case on a case-insensitive filesystem. The target
    # line shows the stored case and the plan id is the one of the stored spelling.
    eng = ctx.eng
    manifest = git_row(ctx, 'cv', 'demo') + git_row(ctx, 'cv', 'a', 'agents/a.md', 'agents/a.md')
    root = eng.canonical_path(ctx.target('cv/Target', manifest))
    if not eng.case_insensitive(root):
        return
    make_repo(ctx, 'cv/repo', {'skills/demo/SKILL.md': DEMO, 'agents/a.md': AGENT})
    rc, out, err = ctx.run('--refresh', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('cv/cache')})
    check(rc == 0 and 'refresh: done' in out, 'the --refresh of cv failed: %r %r' % (out, err))
    install(ctx, 'cv', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'cv', [('demo', 'skills/demo', 'skills/demo', head(ctx, ctx.path('cv/repo'), 'main'))]))
    swapped = eng.posix_dirname(root) + '/' + root.rpartition('/')[2].swapcase()
    check(swapped != root and os.path.isdir(eng.fs(swapped)), 'the swapped-case spelling is not the same directory')
    ids = []
    for spelling in (root, swapped):
        rc, out, err = plan_run(ctx, 'cv', spelling, '--format', 'json')
        check(rc == 0 and err == 'target: %s (folder)\n' % root and not out.startswith('target:'),
              '--plan --target %s: exit %d, stderr %r (the stored case is %s)' % (spelling, rc, err, root))
        ids.append(json.loads(out)['plan_id'])
    check(ids[0] == ids[1], 'the plan id differs between the two spellings: %r' % (ids,))


def t_plan_holds_stale_rows(ctx):
    # Review Focus 3: the manifest edited after --refresh. Every row is refresh-needed and the
    # plan holds them all, in both modes (the apply half is Task 9's).
    eng = ctx.eng
    root, repo = state_world(ctx, 'ps')
    c1 = head(ctx, repo, 'main')
    install(ctx, 'ps', root, 'skills/demo')
    write_lock(ctx, root, lock_text(ctx, 'ps', [('demo', 'skills/demo', 'skills/demo', c1)]))
    manifest = file_bytes(eng, root + '/fleet/manifest.tsv')
    put(eng, root + '/fleet/manifest.tsv', manifest + b'# a note\n')
    reason = 'the stored resolution does not count - run --refresh'
    held = [{'name': 'a', 'state': 'refresh-needed', 'reason': reason},
            {'name': 'demo', 'state': 'refresh-needed', 'reason': reason}]
    for argv in ((), ('--install',)):
        plan = plan_json(ctx, 'ps', root, *argv)
        check(plan['items'] == [] and plan['held'] == held and plan['blockers'] == [],
              'after a manifest edit the plan does not hold every row as refresh-needed (%s): %r'
              % (' '.join(argv) or 'update', plan))


def t_plan_table_and_text(ctx):
    # §8 table and the text format: the header, one line per item and per held row by name;
    # from → to with the short commits and at, the patch, the regime before → after, the
    # risks. Then the blockers, the untouched summary and the plan id. The JSON table is the
    # text table. A complete target prints nothing to do.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'pt')
    url = eng.canonical_url(repo)
    plan = plan_of(ctx, 'pt', root, 'install')
    rc, out, err = plan_run(ctx, 'pt', root, '--install')
    lines = out.splitlines()
    check(rc == 0 and err == '' and lines[0] == 'target: %s (folder)' % root, '--plan --install: exit %d, stderr %r' % (rc, err))
    check(lines[1:3] == ['| row | action | source | from → to | patch | regime | risk |', '|---|---|---|---|---|---|---|'],
          'the table header is wrong: %r' % (lines[1:3],))
    check(lines[3:-3] == [
        '| a | install | %s | - → %s newest | none | - | local-source, new |' % (url, c2[:7]),
        '| cf | conflict | - | - | - | - | - |',
        '| ms | install | %s | %s → %s locked | none | - → auto | local-source, new |' % (url, c1[:7], c1[:7]),
        '| ni | install | %s | - → %s newest | none | - → auto | local-source, new |' % (url, c2[:7]),
        '| rf | refresh-needed | - | - | - | - | - |',
        '| rn | rename | %s | %s → %s | none | auto | local-source |' % (url, c1[:7], c1[:7]),
        '| un | unsnapshotted | - | - | - | - | - |',
        '| up | update | %s | %s → %s | replays | auto | local-source, patch |' % (url, c1[:7], c2[:7])],
        'the table rows are wrong:\n%s' % '\n'.join(lines[3:-3]))
    check(out.endswith('blockers: none\nuntouched: identical 0, local-only 0; unmapped: none; orphaned patches: none\n'
                       'plan id: %s\n' % plan['plan_id']), 'the text after the table is wrong:\n%s' % out[-300:])
    check(plan['table'] == ''.join(l + '\n' for l in lines[1:-3]), 'the JSON table is not the text table')
    rc, out, err = plan_run(ctx, 'pt', root)
    check(rc == 0 and err == '' and '| ni | not-installed | - | - | - | - | - |\n' in out
          and '| ms | missing | - | - | - | - | - |\n' in out and '| a | not-installed | - | - | - | - | - |\n' in out
          and '| up | update | %s | %s → %s | replays | auto | local-source, patch |\n' % (url, c1[:7], c2[:7]) in out
          and '| install |' not in out, 'the update-mode table is wrong:\n%s' % out)
    root2, repo2 = fleet_world(ctx, 'ptc', git_row(ctx, 'ptc', 'demo') + git_row(ctx, 'ptc', 'a', 'agents/a.md', 'agents/a.md'))
    c = head(ctx, repo2, 'main')
    install(ctx, 'ptc', root2, 'skills/demo')
    install(ctx, 'ptc', root2, 'agents/a.md', 'agents/a.md')
    write_lock(ctx, root2, lock_text(ctx, 'ptc', [('demo', 'skills/demo', 'skills/demo', c), ('a', 'agents/a.md', 'agents/a.md', c)]))
    for argv in ((), ('--install',)):
        rc, out, err = plan_run(ctx, 'ptc', root2, *argv)
        check(rc == 0 and err == '' and out == 'target: %s (folder)\nnothing to do\nplan id: %s\n'
              % (root2, plan_of(ctx, 'ptc', root2, 'install' if argv else 'update')['plan_id']),
              'a complete target does not print nothing to do: %r' % out)


def t_diff_incoming(ctx):
    # §7 --diff --incoming: what the plan item would write against what is there now. An
    # install diffs against an empty tree, so every line is an addition; an update shows the
    # upstream change with the patch applied and none of the patch itself; a file row diffs
    # its one file. The plan is install mode's, so an INSTALL row is an item here; a held row
    # is refused (a row held as patch-rejects is t_diff_incoming_held), and an unknown name
    # keeps the refusal of --diff.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'di')
    env = {'SKILLS_RESYNC_CACHE': ctx.path('di/cache')}
    rc, out, err = ctx.run('--diff', 'ni', '--incoming', '--target', root, env=env)
    lines = out.splitlines()
    check(rc == 0 and err == '' and lines[0] == 'target: %s (folder)' % root, '--diff --incoming of an install: exit %d, stderr %r' % (rc, err))
    # git's header for a new file names the b/ path on both sides (the a/ side holds no path).
    check(re.match(r'diff --git [ab]/SKILL\.md b/SKILL\.md$', lines[1]) and 'new file mode 100644' in lines
          and '--- /dev/null' in lines and '+++ b/SKILL.md' in lines, 'the install diff is not a new file:\n%s' % out)
    check(lines[lines.index('+++ b/SKILL.md') + 1].startswith('@@ -0,0 +1,')
          and all(l.startswith('+') for l in lines[lines.index('+++ b/SKILL.md') + 2:]) and '+name: demo' in lines,
          'a line of the install diff is not an added line:\n%s' % out)
    rc, out, err = ctx.run('--diff', 'up', '--incoming', '--target', root, env=env)
    check(rc == 0 and err == '' and '\n-o\n' in out and '\n+O\n' in out and '\n+LOCAL\n' not in out and '\n-LOCAL\n' not in out,
          'the update diff is not the upstream change with the patch applied:\n%s%s' % (out, err))
    rc, out, err = ctx.run('--diff', 'a', '--incoming', '--target', root, env=env)
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\ndiff --git ' % root)
          and '+++ b/a.md' in out and '+one' in out and '--- /dev/null' in out, 'the file row diff is wrong:\n%s%s' % (out, err))
    rc, out, err = ctx.run('--diff', 'rn', '--incoming', '--target', root, env=env)
    check((rc, out, err) == (0, 'target: %s (folder)\n' % root, 'diff: rn: rename writes no copy\n'),
          'an item that writes no copy: exit %d, %r %r' % (rc, out, err))
    rc, out, err = ctx.run('--diff', 'un', '--incoming', '--target', root, env=env)
    check(rc == 1 and out == 'target: %s (folder)\n' % root and err == 'diff: un is not an item of the plan\n',
          'a held row is not refused: exit %d, stdout %r, stderr %r' % (rc, out, err))
    rc, out, err = ctx.run('--diff', 'nosuch', '--incoming', '--target', root, env=env)
    check(rc == 1 and err == 'diff: nosuch: no row with this name in the manifest\n', 'an unknown name: %r' % (err,))
    rc, out, err = ctx.run('--diff', 'ms', '--incoming', '--target', root, env=env)
    # The locked commit c1, whose body has o, is what the missing row installs: not v2's O.
    check(rc == 0 and '+++ b/SKILL.md' in out and 'new file mode' in out and '\n+o\n' in out and '\n+O\n' not in out,
          'a missing row does not diff its install at the locked commit:\n%s' % out)


# --- S3: --apply ----------------------------------------------------------------------------------------
def apply_run(ctx, rel: str, root: str, plan_id: str, *argv: str) -> Tuple[int, str, str]:
    """--apply --plan-id <id> through cli() in the world <rel>: (exit, stdout, stderr)."""
    return ctx.run('--apply', '--plan-id', plan_id, '--target', root, *argv,
                   env={'SKILLS_RESYNC_CACHE': ctx.path(rel + '/cache')})


def apply_id(ctx, rel: str, root: str, *argv: str) -> str:
    """The plan id of the world <rel>, in install mode with --install: what --apply is shown."""
    return plan_json(ctx, rel, root, *argv)['plan_id']


def work_entries(eng, root: str) -> list:
    """The work and kept directories a target holds (§12): nothing after a clean apply."""
    return [n for n in os.listdir(eng.fs(root + '/fleet')) if n.startswith(('.work-', '.kept-'))]


def t_apply_install_from_nothing(ctx):
    # §10 Empty: no content and a starter's lock. --plan --install shows the items; --apply
    # installs each one, a missing row at its locked commit and a not-installed row at the newest,
    # writes the lock lines, and a slash row is slash-only from its first copy. The next plan has
    # nothing to do.
    eng = ctx.eng
    slash = b'---\nname: slash\n---\nbody\n'
    rows = git_row(ctx, 'ai', 'demo') + git_row(ctx, 'ai', 'slash', 'skills/slash', 'skills/slash', 'slash') \
        + git_row(ctx, 'ai', 'a', 'agents/a.md', 'agents/a.md')
    root, repo = fleet_world(ctx, 'ai', rows, files={'skills/demo/SKILL.md': DEMO, 'skills/slash/SKILL.md': slash,
                                                     'agents/a.md': AGENT})
    c1 = head(ctx, repo, 'main')
    # v2 moves only the agent file: demo's locked commit is the newest for its path, so the row
    # installs at the locked commit (the lock line names c1, not c2) and is then in OK.
    commit_files(ctx, 'ai/repo', {'agents/a.md': b'# a\ntwo\n'}, 'v2')
    check(refresh_world(ctx, 'ai', root) == 0, 'the second --refresh of ai failed')
    c2 = head(ctx, repo, 'main')
    write_lock(ctx, root, lock_text(ctx, 'ai', [('demo', 'skills/demo', 'skills/demo', c1)]))
    st = states(state_checker(ctx, 'ai', root))
    check({n: s.state for n, s in st.items()} == {'demo': 'missing', 'slash': 'not-installed', 'a': 'not-installed'}
          and st['demo'].at == 'locked' and st['a'].at == 'newest', 'the empty target does not read as §10 Empty: %r' % (st,))
    pid = apply_id(ctx, 'ai', root, '--install')
    rc, out, err = apply_run(ctx, 'ai', root, pid, '--install')
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  a: install done\n  demo: install done\n'
                                                   '  slash: install done\napply: 3 applied, 0 failed\n' % root),
          '--apply --install of an empty target: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check('OK: demo slash a\n' in out and out.endswith(
        'LINT: 0 finding(s) in 0 skill(s) - candidates only, prose-vs-instruction is ruled in '
        'fleet/RULINGS.md\napply: every applied row is OK\n'), 'the report after the items is wrong:\n%s' % out[-300:])
    check(file_bytes(eng, root + '/skills/demo/SKILL.md') == DEMO
          and file_bytes(eng, root + '/agents/a.md') == b'# a\ntwo\n',
          'a missing row did not install at its locked commit, or a not-installed row not at the newest')
    check(file_bytes(eng, root + '/skills/slash/SKILL.md') == flagged(eng, slash),
          'a slash row is not slash-only from its first copy')
    cache, url = state_cache(ctx, 'ai'), eng.canonical_url(repo)

    def line(name, dest, path, commit):
        return eng.LockLine(name=name, dest=dest, url=url, commit=commit, path=path,
                            tree=cache.read_tree(url, commit, path).hash())

    check(eng.read_lock(root + '/fleet/lock.tsv') == {
        'demo': line('demo', 'skills/demo', 'skills/demo', c1), 'slash': line('slash', 'skills/slash', 'skills/slash', c2),
        'a': line('a', 'agents/a.md', 'agents/a.md', c2)}, 'the lock lines after the install are wrong: %r'
        % (eng.read_lock(root + '/fleet/lock.tsv'),))
    check(work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'the apply left its work directory or its lock behind')
    rc, out, err = plan_run(ctx, 'ai', root, '--install')
    check(rc == 0 and err == '' and out == 'target: %s (folder)\nnothing to do\nplan id: %s\n'
          % (root, plan_of(ctx, 'ai', root, 'install')['plan_id']),
          'the plan after a complete install does not print nothing to do: %r' % out)


def t_apply_update_with_patch(ctx):
    # §9 step 6 on an update item with a patch: the new copy is the upstream change with the patch
    # replayed, the lock line names the new commit, and the row reads local-only.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'au')
    rc, out, err = apply_run(ctx, 'au', root, apply_id(ctx, 'au', root), 'up')
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  up: update done\n'
                                                   'apply: 1 applied, 0 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          '--apply of an update with a patch: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    want = V2_LONG.replace(b'\nd\n', b'\nLOCAL\n')
    check(file_bytes(eng, root + '/skills/up/SKILL.md') == want,
          'the new copy is not the upstream change with the patch: %r' % file_bytes(eng, root + '/skills/up/SKILL.md'))
    cache, url = state_cache(ctx, 'au'), eng.canonical_url(repo)
    check(eng.read_lock(root + '/fleet/lock.tsv')['up']
          == eng.LockLine(name='up', dest='skills/up', url=url, commit=c2, path='skills/demo',
                          tree=cache.read_tree(url, c2, 'skills/demo').hash()),
          'the lock line after the update is wrong: %r' % (eng.read_lock(root + '/fleet/lock.tsv')['up'],))
    st = states(state_checker(ctx, 'au', root))
    check(st['up'].state == 'local-only' and st['rn'].state == 'renamed' and work_entries(eng, root) == [],
          'the row after the update is not local-only, or the named apply touched another row: %r' % (st,))


# --- S3: the three-way merge (§3.6) and --no-patch ----------------------------------------------------
# What upstream does to LONG after the patch d → LOCAL. git apply refuses the patch on each one.
APART = LONG.replace(b'\ng\n', b'\nG\n')            # a context line of the patch: merges
MERGED_APART = APART.replace(b'\nd\n', b'\nLOCAL\n')
SAME_LINE = LONG.replace(b'\nd\n', b'\nD\n')        # the line the patch edits: a conflict
NEXT_LINE = LONG.replace(b'\ne\n', b'\nE\n')        # the line under it: a conflict


def merge_world(ctx, rel: str, v2: bytes) -> Tuple[str, str, str, str]:
    """The world of the merge fixtures: the directory row demo, locked at c1 (LONG) with the patch
    d → LOCAL on its live copy; then v2 on the upstream and one --refresh. Returns (root,
    repository, c1, c2)."""
    eng = ctx.eng
    root, repo = fleet_world(ctx, rel, git_row(ctx, rel, 'demo'), files=LONG_FILES)
    c1 = head(ctx, repo, 'main')
    commit_files(ctx, rel + '/repo', {'skills/demo/SKILL.md': v2}, 'v2')
    check(refresh_world(ctx, rel, root) == 0, 'the second --refresh of %s failed' % rel)
    install(ctx, rel, root, 'skills/demo', commit=c1)
    put(eng, root + '/skills/demo/SKILL.md', LOCAL_LONG)
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, rel, {'SKILL.md': LONG}, {'SKILL.md': LOCAL_LONG}))
    write_lock(ctx, root, lock_text(ctx, rel, [('demo', 'skills/demo', 'skills/demo', c1)]))
    return root, eng.canonical_path(repo), c1, head(ctx, repo, 'main')


def t_states_merge(ctx):
    # §6 step 6 with the three-way merge of §3.6. When upstream changes a context line of the
    # patch, or makes the same edit as the patch, the patch merges onto the new tree and the row
    # is update-available. When upstream edits the line the patch edits, or a line next to it,
    # the merge conflicts and the row is patch-rejects with the file named. With the commit - there
    # is no tree to merge against: the replay alone counts.
    eng = ctx.eng
    for rel, v2 in (('tma', APART), ('tms', LOCAL_LONG)):
        root, repo, c1, c2 = merge_world(ctx, rel, v2)
        st = states(state_checker(ctx, rel, root))['demo']
        check(st.state == 'update-available' and eng.BUCKETS[st.state] == 'UPDATE'
              and st.detail == '%s -> %s' % (c1[:12], c2[:12]),
              'a patch that merges onto the new tree is not update-available (%s): %r' % (rel, st))
    for rel, v2 in (('tmx', SAME_LINE), ('tmn', NEXT_LINE), ('tmi', LONG.replace(b'c\nd\n', b'c\nX\nd\n'))):
        root, repo, c1, c2 = merge_world(ctx, rel, v2)
        st = states(state_checker(ctx, rel, root))['demo']
        check(st.state == 'patch-rejects' and eng.BUCKETS[st.state] == 'REVIEW'
              and st.detail == 'the patch conflicts with %s in SKILL.md' % c2[:12],
              'a patch that conflicts with the new tree is not patch-rejects with its file (%s): %r' % (rel, st))
    root, repo, c1, c2 = merge_world(ctx, 'tmd', APART)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('tmd/cache')}
    rc, out, err = ctx.run('--drop-commit', 'demo', '--target', root, env=env)
    check(rc == 0, '--drop-commit of tmd failed: %r %r' % (out, err))
    st = states(state_checker(ctx, 'tmd', root))['demo']
    check(st.state == 'patch-rejects' and st.detail == 'the patch does not replay onto %s' % c2[:12],
          'with the commit - a patch that only merges is not patch-rejects: %r' % (st,))


def t_plan_merge(ctx):
    # §8 patch of an item whose patch merges: state merges, the hash of the patch read and writes,
    # the hash of the patch the apply writes (the new copy against the new tree, what --snapshot
    # writes after the apply), None when upstream made the same edit and no patch is left. A
    # conflict holds the row as patch-rejects with the file named. --no-patch takes a row without
    # its patch, on a held row and on a row whose patch replays; the names are part of the plan id;
    # a row without a patch, an unknown name and a row whose item is neither an install nor an
    # update refuse --plan and --apply. The option repeats, one name each.
    eng = ctx.eng
    root, repo, c1, c2 = merge_world(ctx, 'pma', APART)
    url = eng.canonical_url(repo)
    item = item_of(plan_of(ctx, 'pma', root), 'demo')
    written = patch_of(ctx, 'pma', {'SKILL.md': APART}, {'SKILL.md': MERGED_APART})
    check((item['action'], item['patch']['state'], item['risk'], item['files']) ==
          ('update', 'merges', ['local-source', 'patch'], {'added': [], 'changed': ['SKILL.md'], 'removed': []}),
          'an item whose patch merges is wrong: %r' % (item,))
    check(item['patch'] == {'state': 'merges', 'hash': hashlib.sha256(
        file_bytes(eng, root + '/fleet/patches/demo.patch')).hexdigest(),
        'writes': hashlib.sha256(written).hexdigest()},
          'the patch of a merging item does not carry the hashes of the patch read and of the one written: %r'
          % (item['patch'],))
    rc, out, err = plan_run(ctx, 'pma', root)
    check(rc == 0 and '| demo | update | %s | %s → %s | merges | auto | local-source, patch |\n' % (url, c1[:7], c2[:7]) in out,
          'the table line of a merging item is wrong:\n%s' % out)
    item = item_of(plan_of(ctx, 'pmi', merge_world(ctx, 'pmi', LOCAL_LONG)[0]), 'demo')
    check(item['patch']['state'] == 'merges' and item['patch']['writes'] is None
          and item['files'] == {'added': [], 'changed': [], 'removed': []},
          'an edit upstream made identically does not merge to the new tree without a patch: %r' % (item,))
    # A conflict holds the row; --no-patch makes it an update without the edit.
    root, repo, c1, c2 = merge_world(ctx, 'pmc', SAME_LINE)
    url = eng.canonical_url(repo)
    plan = plan_of(ctx, 'pmc', root)
    check(plan['items'] == [] and plan['held'] == [
        {'name': 'demo', 'state': 'patch-rejects', 'reason': 'the patch conflicts with %s in SKILL.md' % c2[:12]}],
        'a conflicting patch does not hold the row with its file: %r' % (plan['held'],))
    dropped = plan_json(ctx, 'pmc', root, '--no-patch', 'demo')
    item = item_of(dropped, 'demo')
    check((item['action'], item['risk'], dropped['held']) == ('update', ['local-source', 'patch-drop'], [])
          and item['patch'] == {'state': 'dropped', 'hash': hashlib.sha256(
              file_bytes(eng, root + '/fleet/patches/demo.patch')).hexdigest()}
          and item['files'] == {'added': [], 'changed': ['SKILL.md'], 'removed': []},
          '--no-patch on a held row is not an update without the edit: %r' % (item,))
    check(dropped['plan_id'] != plan['plan_id']
          and plan_json(ctx, 'pmc', root, '--no-patch', 'DEMO')['plan_id'] == dropped['plan_id'],
          '--no-patch is not part of the plan id, or a name in another case gives another id')
    rc, out, err = plan_run(ctx, 'pmc', root, '--no-patch', 'demo')
    check(rc == 0 and '| demo | update | %s | %s → %s | dropped | auto | local-source, patch-drop |\n' % (url, c1[:7], c2[:7]) in out,
          'the table line of a dropped patch is wrong:\n%s' % out)
    # A row whose patch replays, and the refusals.
    root, repo, c1, c2, remote = held_world(ctx, 'pmr')
    env = {'SKILLS_RESYNC_CACHE': ctx.path('pmr/cache')}
    item = item_of(plan_json(ctx, 'pmr', root, '--no-patch', 'up'), 'up')
    check(item['patch'] == {'state': 'dropped', 'hash': hashlib.sha256(file_bytes(eng, root + '/fleet/patches/up.patch')).hexdigest()}
          and item['risk'] == ['local-source', 'patch-drop'] and item['files']['changed'] == ['SKILL.md'],
          '--no-patch on a row whose patch replays is not an update without the edit: %r' % (item,))
    for name, text in (('nosuch', ': no row with this name in the manifest'), ('un', ' has no patch')):
        rc, out, err = ctx.run('--plan', '--no-patch', name, '--target', root, env=env)
        check(rc == 1 and err == 'resync: --no-patch: %s%s\n' % (name, text) and out == 'target: %s (folder)\n' % root,
              '--plan --no-patch %s is not refused: exit %d, %r %r' % (name, rc, out[:200], err))
        rc, out, err = apply_run(ctx, 'pmr', root, 'none', '--no-patch', name)
        check(rc == 1 and err == 'resync: --no-patch: %s%s\n' % (name, text),
              '--apply --no-patch %s is not refused: exit %d, %r %r' % (name, rc, out[:200], err))
    root, repo = fleet_world(ctx, 'pmn', git_row(ctx, 'pmn', 'demo'))
    c = head(ctx, repo, 'main')
    put(eng, install(ctx, 'pmn', root, 'skills/demo') + '/SKILL.md', LOCAL)
    put(eng, root + '/fleet/patches/olddemo.patch', patch_of(ctx, 'pmn', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    write_lock(ctx, root, lock_text(ctx, 'pmn', [('olddemo', 'skills/demo', 'skills/demo', c)]))
    rc, out, err = ctx.run('--plan', '--no-patch', 'demo', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('pmn/cache')})
    check(rc == 1 and err == 'resync: --no-patch: demo is renamed, not an install or an update\n',
          '--no-patch on a row whose item is a rename is not refused: %r' % (err,))
    parse = eng.parse_args
    a = parse(['--plan', '--no-patch', 'a', '--install', '--no-patch', 'b'])
    check(a is not None and a.no_patch == ['a', 'b'] and a.install and a.names == [], 'parse_args misread a repeated --no-patch')
    a = parse(['--apply', '--plan-id', 'i', 'a', '--no-patch', 'b'])
    check(a is not None and a.names == ['a'] and a.no_patch == ['b'], 'parse_args misread --no-patch beside a name')
    for argv in (['--plan', '--no-patch'], ['--plan', '--no-patch', 'a', '--no-patch'], ['--check', '--no-patch', 'a']):
        check(parse(argv) is None, 'parse_args accepted %r' % (argv,))


def t_diff_incoming_held(ctx):
    # §7 --diff --incoming on a row held as patch-rejects: the best effort of the merge against
    # the live copy, the conflict markers of git included, so both sides of each line in conflict
    # are seen. Without a merge to show (the commit is -: no base), the reason of the held row is
    # named. An update whose patch merges shows the upstream change with the patch on it; an edit
    # upstream made identically shows nothing.
    eng = ctx.eng
    root, repo, c1, c2 = merge_world(ctx, 'dhh', SAME_LINE)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('dhh/cache')}
    rc, out, err = ctx.run('--diff', 'demo', '--incoming', '--target', root, env=env)
    lines = out.splitlines()
    check(rc == 0 and err == '' and lines[:1] == ['target: %s (folder)' % root] and '+++ b/SKILL.md' in lines
          and '+<<<<<<< ours' in lines and '+D' in lines and '+>>>>>>> theirs' in lines and '+||||||| base' in lines and ' LOCAL' in lines,
          'the diff of a held row does not show the best effort of the merge:\n%s%s' % (out, err))
    rc, out, err = ctx.run('--drop-commit', 'demo', '--target', root, env=env)
    check(rc == 0, '--drop-commit of dhh failed: %r %r' % (out, err))
    rc, out, err = ctx.run('--diff', 'demo', '--incoming', '--target', root, env=env)
    check((rc, out, err) == (1, 'target: %s (folder)\n' % root, 'diff: demo: the patch does not replay onto %s\n' % c2[:12]),
          'a held row without a merge to show: exit %d, %r %r' % (rc, out, err))
    root, repo, c1, c2 = merge_world(ctx, 'dha', APART)
    rc, out, err = ctx.run('--diff', 'demo', '--incoming', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('dha/cache')})
    check(rc == 0 and err == '' and '\n-g\n' in out and '\n+G\n' in out and '\n+LOCAL\n' not in out and '\n-LOCAL\n' not in out,
          'the diff of a merging update is not the upstream change with the patch on it:\n%s%s' % (out, err))
    root, repo, c1, c2 = merge_world(ctx, 'dhi', LOCAL_LONG)
    rc, out, err = ctx.run('--diff', 'demo', '--incoming', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('dhi/cache')})
    check((rc, out, err) == (0, 'target: %s (folder)\n' % root, ''),
          'the diff of an update that upstream made identically shows something: %r' % (out,))
    # A lock-line name a renamed row claims is no row: the refusal of --diff, never a traceback.
    root, repo, c1, c2, remote = held_world(ctx, 'dhr')
    rc, out, err = ctx.run('--diff', 'oldrn', '--incoming', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('dhr/cache')})
    check((rc, out, err) == (1, 'target: %s (folder)\n' % root, 'diff: oldrn: no row with this name in the manifest\n'),
          'a lock-line name a renamed row claims: exit %d, stdout %r, stderr %r' % (rc, out, err))


def t_apply_merge(ctx):
    # §9 step 6.7 for an item whose patch merges: the new copy is the merge, the lock line names
    # the new commit, and the patch is written again against the new tree, the bytes --snapshot
    # writes after the apply; the row reads local-only. When upstream made the same edit, the
    # patch is removed and the row reads identical. A patch that is not the planned one fails the
    # item before anything is written. A patch file that cannot be written leaves the copy and the
    # lock line, fails the item and names --snapshot, which then writes it.
    eng = ctx.eng
    root, repo, c1, c2 = merge_world(ctx, 'ama', APART)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('ama/cache')}
    live, lock = root + '/skills/demo/SKILL.md', root + '/fleet/lock.tsv'
    old_patch = file_bytes(eng, root + '/fleet/patches/demo.patch')
    plan = plan_of(ctx, 'ama', root)
    item = item_of(plan, 'demo')
    engine, t = plan_engine(ctx, 'ama'), eng.Target(root=root, kind='folder')
    wrong = dict(item, patch=dict(item['patch'], writes='0' * 64))
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        with engine.hold_lock(t):
            applier = eng.Applier(engine, t, plan, eng.Planner(engine, t, eng.load_fleet(t), 'update'))
            applier.run([wrong])
    check(applier.failed == 1 and applier.applied == [] and work_entries(eng, root) == []
          and file_bytes(eng, live) == LOCAL_LONG and eng.read_lock(lock)['demo'].commit == c1
          and file_bytes(eng, root + '/fleet/patches/demo.patch') == old_patch,
          'a patch that is not the planned one did not fail the item before any write')
    rc, out, err = apply_run(ctx, 'ama', root, plan['plan_id'])
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  demo: update done\napply: 1 applied, 0 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          '--apply of an item whose patch merges: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(file_bytes(eng, live) == MERGED_APART, 'the new copy is not the merge: %r' % (file_bytes(eng, live),))
    cache, url = state_cache(ctx, 'ama'), eng.canonical_url(repo)
    check(eng.read_lock(lock)['demo'] == eng.LockLine(name='demo', dest='skills/demo', url=url, commit=c2, path='skills/demo',
                                                       tree=cache.read_tree(url, c2, 'skills/demo').hash()),
          'the lock line after the merge is wrong: %r' % (eng.read_lock(lock)['demo'],))
    written = patch_of(ctx, 'ama', {'SKILL.md': APART}, {'SKILL.md': MERGED_APART})
    check(file_bytes(eng, root + '/fleet/patches/demo.patch') == written
          and hashlib.sha256(written).hexdigest() == item['patch']['writes'],
          'the patch after the merge is not the new copy against the new tree')
    st = states(state_checker(ctx, 'ama', root))
    check(st['demo'].state == 'local-only' and work_entries(eng, root) == [], 'the row after the merge is not local-only: %r' % (st,))
    rc, out, err = ctx.run('--snapshot', 'demo', '--target', root, env=env)
    check(rc == 0 and file_bytes(eng, root + '/fleet/patches/demo.patch') == written,
          '--snapshot after the apply does not write the same patch: %r %r' % (out, err))
    # Upstream made the same edit: no patch is left.
    root, repo, c1, c2 = merge_world(ctx, 'ami', LOCAL_LONG)
    rc, out, err = apply_run(ctx, 'ami', root, apply_id(ctx, 'ami', root))
    check(rc == 0 and err == '' and out.endswith('apply: every applied row is OK\n')
          and file_bytes(eng, root + '/skills/demo/SKILL.md') == LOCAL_LONG
          and os.listdir(eng.fs(root + '/fleet/patches')) == [],
          'an edit upstream made identically does not end with the patch removed: exit %d, %r %r' % (rc, out[-300:], err))
    st = states(state_checker(ctx, 'ami', root))
    check(st['demo'].state == 'identical', 'the row after the same edit on both sides is not identical: %r' % (st,))
    # The patch file cannot be written: the copy and the lock line stay, the item fails.
    root, repo, c1, c2 = merge_world(ctx, 'amw', APART)
    live, lock = root + '/skills/demo/SKILL.md', root + '/fleet/lock.tsv'
    real = eng.write_fleet_bytes

    def failing(path, data):
        if path.endswith('.patch'):
            raise OSError(28, 'No space left on device')
        real(path, data)

    eng.write_fleet_bytes = failing
    try:
        rc, out, err = apply_run(ctx, 'amw', root, apply_id(ctx, 'amw', root))
    finally:
        eng.write_fleet_bytes = real
    check(rc == 1 and out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root)
          and err == '  demo: could not write the patch file - No space left on device; the copy and the lock line are written: ' \
                     'run --snapshot demo\n',
          'a patch file that cannot be written: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(file_bytes(eng, live) == MERGED_APART and eng.read_lock(lock)['demo'].commit == c2
          and file_bytes(eng, root + '/fleet/patches/demo.patch') == old_patch and work_entries(eng, root) == [],
          'a failed patch write moved the copy or the lock line back, or removed the old patch')
    st = states(state_checker(ctx, 'amw', root))
    check(st['demo'].state == 'patch-stale' and eng.BUCKETS[st['demo'].state] == 'REVIEW',
          'the row of a patch that was not written is not patch-stale: %r' % (st,))
    rc, out, err = ctx.run('--snapshot', 'demo', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('amw/cache')})
    st = states(state_checker(ctx, 'amw', root))
    check(rc == 0 and file_bytes(eng, root + '/fleet/patches/demo.patch') == written and st['demo'].state == 'local-only',
          '--snapshot does not repair the row of a patch that was not written: %r %r' % (out, err))


def t_apply_no_patch(ctx):
    # §9 with --no-patch: the row is updated as upstream holds it, without its edit; the patch
    # file is renamed .rejected, --check lists it, and the row reads identical. The next --no-patch
    # apply of the row is refused while that file is there, and nothing changes. --snapshot of a
    # new edit on the copy writes the patch and removes the .rejected file.
    eng = ctx.eng
    root, repo, c1, c2 = merge_world(ctx, 'npx', SAME_LINE)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('npx/cache')}
    live, patches = root + '/skills/demo/SKILL.md', root + '/fleet/patches'
    patch = file_bytes(eng, patches + '/demo.patch')
    plan = plan_json(ctx, 'npx', root, '--no-patch', 'demo')
    rc, out, err = apply_run(ctx, 'npx', root, plan['plan_id'], '--no-patch', 'demo')
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  demo: update done\napply: 1 applied, 0 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          '--apply --no-patch of a held row: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(file_bytes(eng, live) == SAME_LINE and file_bytes(eng, patches + '/demo.patch.rejected') == patch
          and sorted(os.listdir(eng.fs(patches))) == ['demo.patch.rejected']
          and 'orphaned patches: none\nrejected patches: demo\nregime: ' in out,
          'the patch of a --no-patch item is not set aside as .rejected, or --check does not list it:\n%s' % (out,))
    st = states(state_checker(ctx, 'npx', root))
    check(st['demo'].state == 'identical', 'the row after --no-patch is not identical: %r' % (st,))
    # A file named exactly .patch.rejected is no patch of a row: it is not listed with an empty name.
    put(eng, patches + '/.patch.rejected', b'patch\n')
    rejected = state_checker(ctx, 'npx', root).rejected_patches()
    check(rejected == ['demo'], 'a file named exactly .patch.rejected is listed as a rejected patch: %r' % (rejected,))
    eng.rm_f(patches + '/.patch.rejected')
    # A reworked patch on a new upstream: the apply is refused while the .rejected file is there.
    v3 = SAME_LINE.replace(b'\nr\n', b'\nR\n')
    commit_files(ctx, 'npx/repo', {'skills/demo/SKILL.md': v3}, 'v3')
    check(refresh_world(ctx, 'npx', root) == 0, 'the --refresh of npx after v3 failed')
    reworked = SAME_LINE.replace(b'\nb\n', b'\nB\n')    # replays on v3 too
    put(eng, live, reworked)
    put(eng, patches + '/demo.patch', patch_of(ctx, 'npx', {'SKILL.md': SAME_LINE}, {'SKILL.md': reworked}))
    lock = file_bytes(eng, root + '/fleet/lock.tsv')
    plan = plan_json(ctx, 'npx', root, '--no-patch', 'demo')
    rc, out, err = apply_run(ctx, 'npx', root, plan['plan_id'], '--no-patch', 'demo')
    check(rc == 1 and out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root)
          and err == '  demo: demo.patch.rejected exists - remove or rename it first, nothing changed\n',
          'a --no-patch apply is not refused while the .rejected file is there: exit %d, %r %r' % (rc, out[:300], err))
    check(file_bytes(eng, live) == reworked and file_bytes(eng, root + '/fleet/lock.tsv') == lock
          and sorted(os.listdir(eng.fs(patches))) == ['demo.patch', 'demo.patch.rejected'] and work_entries(eng, root) == [],
          'a refused --no-patch apply wrote something')
    rc, out, err = ctx.run('--snapshot', 'demo', '--target', root, env=env)
    st = states(state_checker(ctx, 'npx', root))
    check(rc == 0 and st['demo'].state == 'update-available' and sorted(os.listdir(eng.fs(patches))) == ['demo.patch'],
          '--snapshot after --no-patch does not write the patch and remove the .rejected file: %r %r %r'
          % (out, err, sorted(os.listdir(eng.fs(patches)))))
    # A .rejected file that cannot be removed fails --snapshot: the patch is written, the file is
    # left for a hand.
    put(eng, patches + '/demo.patch.rejected', b'patch\n')

    def refused_rm(real):
        def remove(path):
            if path.endswith('.rejected'):
                raise OSError(13, 'Permission denied')
            real(path)
        return remove

    with patched(eng, 'rm_f', refused_rm):
        rc, out, err = ctx.run('--snapshot', 'demo', '--target', root, env=env)
    check(rc == 1 and out == 'target: %s (folder)\n' % root
          and err == 'snapshot: could not remove %s/demo.patch.rejected: Permission denied; the patch is written - '
                     'remove the file by hand\n' % patches
          and file_bytes(eng, patches + '/demo.patch') is not None
          and os.path.lexists(eng.fs(patches + '/demo.patch.rejected')),
          'a .rejected file that cannot be removed: exit %d, stdout %r, stderr %r' % (rc, out, err))
    # A row whose patch replays.
    root, repo, c1, c2, remote = held_world(ctx, 'npr')
    plan = plan_json(ctx, 'npr', root, '--no-patch', 'up')
    rc, out, err = apply_run(ctx, 'npr', root, plan['plan_id'], '--no-patch', 'up', 'up')
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  up: update done\napply: 1 applied, 0 failed\n' % root)
          and file_bytes(eng, root + '/skills/up/SKILL.md') == V2_LONG
          and file_bytes(eng, root + '/fleet/patches/up.patch.rejected') is not None
          and not os.path.lexists(eng.fs(root + '/fleet/patches/up.patch'))
          and states(state_checker(ctx, 'npr', root))['up'].state == 'identical',
          '--apply --no-patch on a row whose patch replays: exit %d, %r %r' % (rc, out[:300], err))


def t_apply_refusals(ctx):
    # §9 steps 1 to 3: a stale id after a change of the lock, the manifest, a patch or a live
    # copy, and an id from another target, each stop before anything is written; a name that is
    # not an item is refused; a kept copy refuses the plan.
    eng = ctx.eng
    changed = 'resync: plan changed since it was shown — run --plan again\n'
    root, repo, c1, c2, remote = held_world(ctx, 'ar')
    pid = apply_id(ctx, 'ar', root)
    lock, manifest, patch = root + '/fleet/lock.tsv', root + '/fleet/manifest.tsv', root + '/fleet/patches/up.patch'
    live = root + '/skills/rn/SKILL.md'
    before = {p: file_bytes(eng, p) for p in (lock, manifest, patch, live)}

    def copies():
        return [eng.hash_entries(eng.read_disk(root + '/' + d)) for d in ('skills/up', 'skills/rn')]

    def refused(stale, label, snap):
        rc, out, err = apply_run(ctx, 'ar', root, stale)
        check(rc == 1 and out == 'target: %s (folder)\n' % root and err == changed,
              'a stale id (%s): exit %d, stdout %r, stderr %r' % (label, rc, out[:200], err))
        check(copies() == snap and work_entries(eng, root) == []
              and not os.path.lexists(eng.fs(root + '/.fleet-lock'))
              and all(file_bytes(eng, p) == edited[p] for p in (lock, manifest, patch)),
              'a refused apply (%s) wrote something' % label)

    snap = copies()
    edited = dict(before)
    for path, data in ((lock, b'# note\n'), (manifest, b'# note\n'), (patch, b'\r')):
        put(eng, path, before[path].replace(b'\n', b'\r\n') if path == patch else before[path] + data)
        edited[path] = file_bytes(eng, path)
        refused(pid, 'a change of %s' % path.rpartition('/')[2], snap)
        put(eng, path, before[path])
        edited[path] = before[path]
    put(eng, live, LONG.replace(b'\na\n', b'\nA\n'))
    refused(pid, 'a change of a live copy', copies())
    put(eng, live, before[live])
    root2 = eng.canonical_path(ctx.path('ar/t2'))
    shutil.copytree(eng.fs(root), eng.fs(root2))
    with remote_not_found(eng, remote):
        rc, out, err = ctx.run('--refresh', '--target', root2, env={'SKILLS_RESYNC_CACHE': ctx.path('ar/cache')})
    check(rc == 1 and 'refresh: done' in out, 'the --refresh of the copy failed: %r %r' % (out, err))
    refused(apply_id(ctx, 'ar', root2), 'an id from another target', snap)
    eng.rmtree(root2)
    check(apply_id(ctx, 'ar', root) == pid, 'the id did not come back after the restores')
    rc, out, err = apply_run(ctx, 'ar', root, pid, 'nosuch')
    check(rc == 1 and out == 'target: %s (folder)\n' % root and err == 'apply: nosuch is not an item of the plan\n',
          'a name that is not an item: exit %d, stdout %r, stderr %r' % (rc, out[:200], err))
    put(eng, root + '/fleet/.kept-abc/x/SKILL.md', b'kept\n')
    rc, out, err = apply_run(ctx, 'ar', root, apply_id(ctx, 'ar', root))
    check(rc == 1 and out == 'target: %s (folder)\n' % root
          and err == 'apply: the plan has blockers:\n  %s/fleet/.kept-abc\n' % root,
          'a plan with a kept copy: exit %d, stdout %r, stderr %r' % (rc, out[:200], err))
    eng.rmtree(root + '/fleet/.kept-abc')


def t_apply_subset(ctx):
    # §9 step 2: with names, only those items are applied; the other rows keep their state.
    eng = ctx.eng
    root, repo, c1, c2, remote = held_world(ctx, 'as')
    rc, out, err = apply_run(ctx, 'as', root, apply_id(ctx, 'as', root, '--install'), '--install', 'a')
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  a: install done\n'
                                                   'apply: 1 applied, 0 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          '--apply of one name of the plan: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    st = states(state_checker(ctx, 'as', root))
    check({n: s.state for n, s in st.items()} == {
        'ni': 'not-installed', 'ms': 'missing', 'un': 'unsnapshotted', 'cf': 'conflict', 'up': 'update-available',
        'rn': 'renamed', 'a': 'identical', 'rf': 'refresh-needed'},
        'the other rows did not keep their state: %r' % (st,))
    check(not os.path.lexists(eng.fs(root + '/skills/ms')) and not os.path.lexists(eng.fs(root + '/skills/ni'))
          and file_bytes(eng, root + '/skills/up/SKILL.md') == LOCAL_LONG
          and sorted(os.listdir(eng.fs(root + '/fleet/patches'))) == ['up.patch'],
          'the named apply wrote another row')
    check(sorted(eng.read_lock(root + '/fleet/lock.tsv')) == ['a', 'ms', 'oldrn', 'un', 'up'],
          'the lock after the named apply is wrong: %r' % (sorted(eng.read_lock(root + '/fleet/lock.tsv')),))


def t_apply_long_path(ctx):
    # §13 rule 14: every file operation of an apply goes through fs(), so a row whose deepest file
    # path is longer than 300 characters installs, is verified and discards its backup on every
    # platform. It replaces the S2 fixture t_long_paths.
    eng = ctx.eng
    deep = '/'.join(c * 60 for c in 'abcde')
    files = {'skills/deep/SKILL.md': DEMO, 'skills/deep/references/' + deep + '/x.md': b'deep\n'}
    root, repo = fleet_world(ctx, 'lp', git_row(ctx, 'lp', 'deep', 'skills/deep'), files=files)
    c1 = head(ctx, repo, 'main')
    live = install(ctx, 'lp', root, 'skills/deep', 'skills/deep')
    write_lock(ctx, root, lock_text(ctx, 'lp', [('deep', 'skills/deep', 'skills/deep', c1)]))
    v2 = DEMO.replace(b'\ng\n', b'\nv2\n')
    commit_files(ctx, 'lp/repo', {'skills/deep/SKILL.md': v2}, 'v2')
    check(refresh_world(ctx, 'lp', root) == 0, 'the second --refresh of lp failed')
    check(len(live + '/references/' + deep + '/x.md') > 300,
          'long path fixture: the deepest file path is not longer than 300 characters')
    rc, out, err = apply_run(ctx, 'lp', root, apply_id(ctx, 'lp', root))
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  deep: update done\n'
                                                   'apply: 1 applied, 0 failed\n' % root),
          '--apply of a row under a long path: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(file_bytes(eng, live + '/SKILL.md') == v2 and file_bytes(eng, live + '/references/' + deep + '/x.md') == b'deep\n',
          'long path not handled: the update did not land')
    check(eng.read_lock(root + '/fleet/lock.tsv')['deep'].commit == head(ctx, repo, 'main')
          and work_entries(eng, root) == [] and states(state_checker(ctx, 'lp', root))['deep'].state == 'identical',
          'long path not handled: the lock line, the discard or the state is wrong')


def t_apply_partial_and_resume(ctx):
    # §10 Partial: an apply writes a lock line only after a verified row. The first item succeeds;
    # the second fails at step 5 (rename_retry refuses that one move) and rolls back completely;
    # the next plan holds the second row as an item again and the first in OK.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'pr', git_row(ctx, 'pr', 'a', dest='skills/a') + git_row(ctx, 'pr', 'b', dest='skills/b'))
    c1 = head(ctx, repo, 'main')
    live_a, live_b = install(ctx, 'pr', root, 'skills/a'), install(ctx, 'pr', root, 'skills/b')
    write_lock(ctx, root, lock_text(ctx, 'pr', [('a', 'skills/a', 'skills/demo', c1), ('b', 'skills/b', 'skills/demo', c1)]))
    v2 = DEMO.replace(b'\ng\n', b'\nv2\n')
    commit_files(ctx, 'pr/repo', {'skills/demo/SKILL.md': v2}, 'v2')
    check(refresh_world(ctx, 'pr', root) == 0, 'the second --refresh of pr failed')
    real_rename = eng.rename_retry

    def refusing_rename(src: str, dst: str):
        if src.endswith('/new/b') and dst == live_b:
            return 'rename %s -> %s: injected' % (src, dst)
        return real_rename(src, dst)

    eng.rename_retry = refusing_rename
    try:
        rc, out, err = apply_run(ctx, 'pr', root, apply_id(ctx, 'pr', root))
    finally:
        eng.rename_retry = real_rename
    check(rc == 1 and out.startswith('target: %s (folder)\n  a: update done\napply: 1 applied, 1 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          'an apply whose second item fails: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(re.fullmatch(r'  b: could not move the new copy into place - rename %s/fleet/\.work-[0-9a-f]{8}'
                       r'/new/b -> %s: injected\n' % (re.escape(root), re.escape(live_b)), err),
          'the failed item is not named on stderr with the rename message:\n%s' % err)
    check(file_bytes(eng, live_b + '/SKILL.md') == DEMO and file_bytes(eng, live_a + '/SKILL.md') == v2,
          'the failed item did not roll back, or the first item was not applied')
    check(work_entries(eng, root) == [], 'a complete rollback left its work directory behind')
    plan = plan_json(ctx, 'pr', root)
    st = states(state_checker(ctx, 'pr', root))
    check([i['name'] for i in plan['items']] == ['b'] and plan['blockers'] == []
          and st['a'].state == 'identical' and st['b'].state == 'update-available',
          'the next plan does not hold the first row in OK and the second as an item: %r %r' % (plan['items'], st))


def t_apply_lock_only_actions(ctx):
    # §9 step 6, last paragraph: adopt writes the lock line at the matching commit; rename renames
    # the patch file first, then the lock line; unlock removes the lock line and the content stays;
    # each move case of §6: old present and new absent renames the row, the others write the lock
    # line only. A row that is not in OK after its item is named, and the exit is 1.
    eng = ctx.eng
    rows = [git_row(ctx, 'lo', n, dest='skills/' + n) for n in ('ad', 'an', 'm1', 'm2', 'm3', 'rn')]
    rows.append(git_row(ctx, 'lo', 'af', 'agents/a.md', 'agents/af.md'))
    root, repo = fleet_world(ctx, 'lo', ''.join(rows), files=LONG_FILES)
    c1 = head(ctx, repo, 'main')
    commit_files(ctx, 'lo/repo', {'skills/demo/SKILL.md': V2_LONG}, 'v2')
    check(refresh_world(ctx, 'lo', root) == 0, 'the second --refresh of lo failed')
    c2 = head(ctx, repo, 'main')
    install(ctx, 'lo', root, 'skills/ad', commit=c1)
    install(ctx, 'lo', root, 'skills/an')
    install(ctx, 'lo', root, 'agents/af.md', 'agents/a.md')
    # The moved rows sit at the newest commit, so a moved row is in OK after its item.
    install(ctx, 'lo', root, 'skills/o1')
    install(ctx, 'lo', root, 'skills/m2')
    install(ctx, 'lo', root, 'skills/o3')
    install(ctx, 'lo', root, 'skills/m3')
    install(ctx, 'lo', root, 'skills/ghost', commit=c1)
    rn = install(ctx, 'lo', root, 'skills/rn')
    edited = V2_LONG.replace(b'\nd\n', b'\nLOCAL\n')
    put(eng, rn + '/SKILL.md', edited)
    rn_patch = patch_of(ctx, 'lo', {'SKILL.md': V2_LONG}, {'SKILL.md': edited})
    put(eng, root + '/fleet/patches/oldrn.patch', rn_patch)
    write_lock(ctx, root, lock_text(ctx, 'lo', [
        ('m1', 'skills/o1', 'skills/demo', c2), ('m2', 'skills/o2', 'skills/demo', c2),
        ('m3', 'skills/o3', 'skills/demo', c2), ('oldrn', 'skills/rn', 'skills/demo', c2),
        ('ghost', 'skills/ghost', 'skills/demo', c1)]))
    st = states(state_checker(ctx, 'lo', root))
    check({n: s.state for n, s in st.items()} == {
        'ad': 'adoptable', 'an': 'adoptable', 'm1': 'moved', 'm2': 'moved', 'm3': 'moved', 'rn': 'renamed',
        'af': 'adoptable', 'ghost': 'orphaned'}, 'the world does not hold one row per lock-only action: %r' % (st,))
    rc, out, err = apply_run(ctx, 'lo', root, apply_id(ctx, 'lo', root), 'an', 'af', 'm1', 'm2', 'm3', 'rn', 'ghost')
    check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n  af: adopt done\n  an: adopt done\n'
                                                   '  ghost: unlock done\n  m1: move done\n  m2: move done\n'
                                                   '  m3: move done\n  rn: rename done\napply: 7 applied, 0 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          '--apply of the lock-only actions: exit %d, stdout %r, stderr %r' % (rc, out[:400], err))
    cache, url = state_cache(ctx, 'lo'), eng.canonical_url(repo)

    def line(name, dest, commit, path='skills/demo'):
        return eng.LockLine(name=name, dest=dest, url=url, commit=commit, path=path,
                            tree=cache.read_tree(url, commit, path).hash())

    check(eng.read_lock(root + '/fleet/lock.tsv') == {
        'af': line('af', 'agents/af.md', c1, 'agents/a.md'), 'an': line('an', 'skills/an', c2),
        'm1': line('m1', 'skills/m1', c2), 'm2': line('m2', 'skills/m2', c2), 'm3': line('m3', 'skills/m3', c2),
        'rn': line('rn', 'skills/rn', c2)}, 'the lock after the lock-only actions is wrong: %r'
        % (eng.read_lock(root + '/fleet/lock.tsv'),))
    check(not os.path.lexists(eng.fs(root + '/skills/o1')) and file_bytes(eng, root + '/skills/m1/SKILL.md') == V2_LONG,
          'a move with the old copy present and the new absent did not rename the row')
    check(file_bytes(eng, root + '/skills/o3/SKILL.md') == V2_LONG and os.path.isdir(eng.fs(root + '/skills/ghost'))
          and file_bytes(eng, root + '/skills/m3/SKILL.md') == V2_LONG, 'a move or an unlock touched content')
    check(file_bytes(eng, root + '/fleet/patches/rn.patch') == rn_patch
          and not os.path.lexists(eng.fs(root + '/fleet/patches/oldrn.patch')), 'rename did not rename the patch file')
    st = states(state_checker(ctx, 'lo', root))
    check({n: s.state for n, s in st.items()} == {
        'ad': 'adoptable', 'an': 'identical', 'm1': 'identical', 'm2': 'identical', 'm3': 'identical',
        'rn': 'local-only', 'af': 'identical'} and state_checker(ctx, 'lo', root).unmapped() == ['skills/ghost', 'skills/o3'],
          'the rows after the lock-only actions are wrong: %r' % (st,))
    rc, out, err = apply_run(ctx, 'lo', root, apply_id(ctx, 'lo', root), 'ad')
    check(rc == 1 and out.startswith('target: %s (folder)\n  ad: adopt done\napply: 1 applied, 0 failed\n' % root)
          and err == 'apply: ad is update-available after the apply\n',
          'a row not in OK after its item is not named with exit 1: exit %d, stdout %r, stderr %r' % (rc, out[:200], err))


def t_move_that_cannot_go_back(ctx):
    # A move whose copy differs after the rename, or cannot be read there, goes back. When that
    # rename is refused too, the message says so and names the place of the copy.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'mb', git_row(ctx, 'mb', 'demo'))
    old, new = root + '/skills/old', root + '/skills/demo'
    install(ctx, 'mb', root, 'skills/old')
    ctx.mkdir('mb/t/skills')
    write_lock(ctx, root, lock_text(ctx, 'mb', [('demo', 'skills/old', 'skills/demo', head(ctx, repo, 'main'))]))
    lock = file_bytes(eng, root + '/fleet/lock.tsv')

    def damaged(real):
        return lambda path, name=None: [] if (path, name) == (new, 'entry') else real(path, name)

    def unreadable(real):
        def read(path, name=None):
            if (path, name) == (new, 'entry'):
                raise PermissionError(13, 'Permission denied', path)
            return real(path, name)
        return read

    def refused(real):
        return lambda src, dst: 'rename %s -> %s: injected' % (src, dst) if src == new else real(src, dst)

    differs = 'the row at %s does not match the copy that moved' % new
    for read, rename, text, place in (
            (damaged, lambda real: real, differs + ' - moved back', old),
            (damaged, refused, differs + ' - could not move it back, the copy is at %s: rename %s -> %s: injected' % (new, new, old), new),
            (unreadable, lambda real: real, 'the row at %s cannot be read after the move (Permission denied) - moved back' % new, old)):
        pid = apply_id(ctx, 'mb', root)
        with patched(eng, 'read_disk', read), patched(eng, 'rename_retry', rename):
            rc, out, err = apply_run(ctx, 'mb', root, pid)
        check(rc == 1 and err == '  demo: %s\n' % text and 'apply: 0 applied, 1 failed\n' in out,
              'a move that fails after its rename: exit %d, stdout %r, stderr %r' % (rc, out[:200], err))
        check(file_bytes(eng, place + '/SKILL.md') == DEMO and os.path.lexists(eng.fs(old)) == (place == old)
              and os.path.lexists(eng.fs(new)) == (place == new) and file_bytes(eng, root + '/fleet/lock.tsv') == lock,
              'the copy is not at %s, or the lock changed' % place)
        if place == new:
            check(eng.rename_retry(new, old) is None, 'fixture: the copy did not go back')


# --- S3: the stops and failures of --apply -------------------------------------------------------------
V2 = DEMO.replace(b'\ng\n', b'\nv2\n')


def run_caught(ctx, *argv: str, env: Optional[Mapping[str, str]] = None) -> Tuple[Optional[BaseException], str, str]:
    """ctx.run with the streams kept even when the call raises: (the exception or None, stdout,
    stderr)."""
    streams = [io.TextIOWrapper(io.BytesIO(), encoding='utf-8', errors='surrogateescape',
                                newline='\n', write_through=True) for _ in range(2)]
    saved = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = streams
    raised = None
    try:
        ctx.eng.cli(list(argv), ctx.env(**(env or {})), ctx.no_engine)
    except BaseException as e:
        raised = e
    finally:
        sys.stdout, sys.stderr = saved
    return raised, streams[0].buffer.getvalue().decode('utf-8', 'surrogateescape'), \
        streams[1].buffer.getvalue().decode('utf-8', 'surrogateescape')


@contextlib.contextmanager
def stopping_after(eng, step: int):
    """Applier.on_step raises Interrupted(143) once the given step of an item finished; the
    engine's hook is restored afterwards."""
    def hook(_self, _name, done):
        if done == step:
            raise eng.Interrupted(143)

    real = eng.Applier.on_step
    eng.Applier.on_step = hook
    try:
        yield
    finally:
        eng.Applier.on_step = real


def update_world(ctx, rel: str, names) -> Tuple[str, str, str, str, Dict[str, str]]:
    """The world of the stop and failure fixtures: each name is a directory row locked at c1 with
    its copy installed there, and the upstream moved to c2 (every row is update-available).
    Returns (root, repo, c1, c2, the live path of each row)."""
    eng = ctx.eng
    root, repo = fleet_world(ctx, rel, ''.join(git_row(ctx, rel, n, dest='skills/' + n) for n in names))
    c1 = head(ctx, repo, 'main')
    live = {n: install(ctx, rel, root, 'skills/' + n, commit=c1) for n in names}
    write_lock(ctx, root, lock_text(ctx, rel, [(n, 'skills/' + n, 'skills/demo', c1) for n in names]))
    commit_files(ctx, rel + '/repo', {'skills/demo/SKILL.md': V2}, 'v2')
    check(refresh_world(ctx, rel, root) == 0, 'the second --refresh of %s failed' % rel)
    return root, repo, c1, head(ctx, repo, 'main'), live


def t_apply_stopped_at_each_step(ctx):
    # §9 step 6 and its stop rules, on an update item (a live copy exists, so step 4 fills
    # backup/): Applier.on_step raises after one step. After step 3 backup/ is empty: no kept
    # copy, no work directory stays (P20), and the row is still update-available. After each step
    # 4 to 7 a kept copy fleet/.kept-* holds a state.json that names the step, the next plan lists
    # it as a blocker, and the guidance of §9 for that step, followed by hand, puts the row in the
    # state §9 names.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'sa', ['demo'])
    dest = live['demo']
    env = {'SKILLS_RESYNC_CACHE': ctx.path('sa/cache')}
    for step in (3, 4, 5, 6, 7):
        with stopping_after(eng, step):
            raised, out, err = run_caught(ctx, '--apply', '--plan-id', apply_id(ctx, 'sa', root),
                                          '--target', root, env=env)
        check(isinstance(raised, eng.Interrupted) and raised.code == 143,
              'a stop after step %d did not end the run with the interrupt: %r' % (step, raised))
        check(out == 'target: %s (folder)\n' % root and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
              'a stop after step %d printed an item or a summary, or kept the lock: %r' % (step, out))
        kept = eng.kept_copies(root)
        state = {'row': 'demo', 'dest': 'skills/demo', 'from': c1, 'to': c2, 'step': step}
        if step == 3:
            check(kept == [] and work_entries(eng, root) == [] and err == '',
                  'a stop after step 3 left a kept copy or a work directory, or printed KEPT: %r %r' % (kept, err))
        else:
            check(len(kept) == 1 and re.fullmatch(r'fleet/\.kept-[0-9a-f]{8}', kept[0]),
                  'a stop after step %d left no kept copy: %r' % (step, kept))
            kp = root + '/' + kept[0]
            check(eng.read_state(kp) == state,
                  'the state.json of the kept copy does not name step %d: %r' % (step, eng.read_state(kp)))
            if step in (4, 5):
                advice = ('  delete %s when it exists (it holds a new copy that was not compared), then move %s to %s\n'
                          % (dest, kp + '/backup/demo', dest))
            elif step == 6:
                advice = ('  %s holds the new, compared copy - keep it and delete %s\n'
                          '  the next plan shows the row as adoptable, since its lock line was not written\n' % (dest, kp))
            else:
                advice = ('  %s holds the new, compared copy - keep it and delete %s\n'
                          '  the row is in the OK bucket\n' % (dest, kp))
            check(err == 'KEPT: %s\n  %s\n%s' % (kp, json.dumps(state, sort_keys=True, separators=(',', ':')), advice),
                  'the KEPT message after step %d is wrong:\n%s' % (step, err))
            plan = plan_json(ctx, 'sa', root)
            check(plan['blockers'] == [kp] and plan['items'] == [],
                  'the plan after a stop at step %d does not list the kept copy as its only content: %r' % (step, plan))
            if step in (4, 5):
                eng.rmtree(dest)
                check(eng.rename_retry(kp + '/backup/demo', dest) is None, 'the backup could not move back')
            eng.rmtree(kp)
        want = 'update-available' if step in (3, 4, 5) else 'adoptable' if step == 6 else 'identical'
        st = states(state_checker(ctx, 'sa', root))
        check(st['demo'].state == want and eng.kept_copies(root) == [],
              'after the guidance of step %d the row is %s, not %s' % (step, st['demo'].state, want))
        # The world before the apply, for the next step.
        write_lock(ctx, root, lock_text(ctx, 'sa', [('demo', 'skills/demo', 'skills/demo', c1)]))
        put(eng, dest + '/SKILL.md', DEMO)


def t_apply_kept_copy_step3_advice(ctx):
    # §9 gives one case for a kept copy at step 3: dest is absent, and backup/<row> moves to it.
    # The engine's own stop at step 3 has an empty backup/ and is deleted (P20), so the kept copy
    # is built by hand; the advice the engine gives for it, followed, gives the row its state from
    # before the apply.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'k3', ['demo'])
    dest, kept = live['demo'], root + '/fleet/.kept-x'
    os.makedirs(eng.fs(kept + '/backup'))
    check(eng.rename_retry(dest, kept + '/backup/demo') is None, 'fixture: the copy could not move into the kept copy')
    state = {'dest': 'skills/demo', 'from': c1, 'row': 'demo', 'step': 3, 'to': c2}
    put(eng, kept + '/state.json', (json.dumps(state, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8'))
    check(eng.kept_copies(root) == ['fleet/.kept-x'] and eng.read_state(kept) == state
          and plan_json(ctx, 'k3', root)['blockers'] == [kept], 'the hand-built kept copy is not a blocker: %r'
          % (eng.kept_copies(root),))
    check(eng.kept_advice(kept, state, root) == ['move %s/backup/demo to %s' % (kept, dest)],
          'the advice for a kept copy at step 3 is wrong: %r' % (eng.kept_advice(kept, state, root),))
    eng.rename_retry(kept + '/backup/demo', dest)
    eng.rmtree(kept)
    st = states(state_checker(ctx, 'k3', root))
    check(st['demo'].state == 'update-available' and eng.kept_copies(root) == [],
          'after the advice of step 3 the row is not back to update-available: %r' % (st,))
    # With dest present, a step-3 kept copy is a second copy: dest is the one from before the apply.
    check(eng.kept_advice(kept, state, root) == ['%s is the copy from before the apply - keep it and delete %s' % (dest, kept)],
          'the advice for a step-3 kept copy with dest present is wrong: %r' % (eng.kept_advice(kept, state, root),))


def t_apply_sigterm(ctx):
    if not hasattr(signal, 'raise_signal'):
        return
    # §13 rule 13: SIGTERM becomes an exception, so the finally blocks run: the run ends with
    # 143, the backup taken at step 4 is a kept copy, and the lock is gone.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'sg', ['demo'])
    real = eng.Applier.on_step

    def terminating(_self, _name, step):
        if step == 4:
            signal.raise_signal(signal.SIGTERM)

    eng.Applier.on_step = terminating
    try:
        raised, out, err = run_caught(ctx, '--apply', '--plan-id', apply_id(ctx, 'sg', root), '--target', root,
                                      env={'SKILLS_RESYNC_CACHE': ctx.path('sg/cache')})
    finally:
        eng.Applier.on_step = real
    check(isinstance(raised, eng.Interrupted) and raised.code == 143,
          'a SIGTERM after step 4 did not end the run with 143: %r' % (raised,))
    kept = eng.kept_copies(root)
    check(len(kept) == 1 and eng.read_state(root + '/' + kept[0])['step'] == 4
          and err.startswith('KEPT: %s/%s\n' % (root, kept[0])), 'a SIGTERM after step 4 left no kept copy: %r %r' % (kept, err))
    check(out == 'target: %s (folder)\n' % root and not os.path.lexists(eng.fs(root + '/.fleet-lock'))
          and work_entries(eng, root) == [kept[0].rpartition('/')[2]],
          'a stopped apply printed a summary or kept its lock or a work directory: %r' % out)


def t_apply_failed_then_next(ctx):
    # §9 step 7: a failed item whose rollback was complete goes on to the next item (b fails at
    # step 5; a and c are applied); a failed item that leaves a kept copy stops the run (a fails at
    # step 5 and its backup cannot move back; b and c are not applied). Exit 1 in both.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'fn', ['a', 'b', 'c'])
    real = eng.rename_retry

    def refusing(src, dst):
        if src.endswith('/new/b') and dst == live['b']:
            return 'rename %s -> %s: injected' % (src, dst)
        return real(src, dst)

    eng.rename_retry = refusing
    try:
        rc, out, err = apply_run(ctx, 'fn', root, apply_id(ctx, 'fn', root))
    finally:
        eng.rename_retry = real
    check(rc == 1 and out.startswith('target: %s (folder)\n  a: update done\n  c: update done\n'
                                      'apply: 2 applied, 1 failed\n' % root) and out.endswith('apply: every applied row is OK\n'),
          'an apply with one failed item: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(re.fullmatch(r'  b: could not move the new copy into place - rename %s/fleet/\.work-[0-9a-f]{8}/new/b -> %s: injected\n'
                       % (re.escape(root), re.escape(live['b'])), err), 'the failed item is not named alone on stderr:\n%s' % err)
    check(file_bytes(eng, live['b'] + '/SKILL.md') == DEMO and file_bytes(eng, live['a'] + '/SKILL.md') == V2
          and file_bytes(eng, live['c'] + '/SKILL.md') == V2 and work_entries(eng, root) == [],
          'the complete rollback failed, or the items after it were not applied')
    # The world before the apply, then a rollback that cannot finish.
    write_lock(ctx, root, lock_text(ctx, 'fn', [(n, 'skills/' + n, 'skills/demo', c1) for n in ('a', 'b', 'c')]))
    for path in live.values():
        put(eng, path + '/SKILL.md', DEMO)

    def stuck(src, dst):
        if dst == live['a'] and (src.endswith('/new/a') or src.endswith('/backup/a')):
            return 'rename %s -> %s: injected' % (src, dst)
        return real(src, dst)

    eng.rename_retry = stuck
    try:
        rc, out, err = apply_run(ctx, 'fn', root, apply_id(ctx, 'fn', root))
    finally:
        eng.rename_retry = real
    kept = eng.kept_copies(root)
    check(len(kept) == 1, 'a rollback that cannot finish left no kept copy: %r' % (kept,))
    kp = root + '/' + kept[0]
    check(rc == 1 and out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root)
          and 'every applied row' not in out
          and 'blocker: %s - a kept copy; resolve it first (see --clean)\n' % kp in out,
          'a kept copy did not stop the run: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    work = r'%s/fleet/\.work-[0-9a-f]{8}' % re.escape(root)
    check(re.fullmatch(r'  a: could not move the new copy into place - rename %s/new/a -> %s: injected\n'
                       r'  a: ROLLBACK FAILED - rename %s/backup/a -> %s: injected\n'
                       r"apply: a left a kept copy - the items after it are not applied\n"
                       r'KEPT: %s\n'
                       r'  \{"dest":"skills/a","from":"%s","row":"a","step":4,"to":"%s"\}\n'
                       r'  delete %s when it exists \(it holds a new copy that was not compared\), then move %s/backup/a to %s\n'
                       % (work, re.escape(live['a']), work, re.escape(live['a']), re.escape(kp), c1, c2,
                          re.escape(live['a']), re.escape(kp), re.escape(live['a'])), err),
          'the kept copy of a failed rollback is not reported as §9 says:\n%s' % err)
    check(not os.path.lexists(eng.fs(live['a'])) and file_bytes(eng, root + '/' + kept[0] + '/backup/a/SKILL.md') == DEMO
          and file_bytes(eng, live['b'] + '/SKILL.md') == DEMO and file_bytes(eng, live['c'] + '/SKILL.md') == DEMO
          and eng.read_lock(root + '/fleet/lock.tsv')['a'].commit == c1,
          'a failed rollback lost the copy from before the apply, or the items after it were applied')


def t_apply_lock_write_fails(ctx):
    # Review Focus 4: write_lock fails at step 7 of the first item. The item rolls back (the copy
    # from before is back, and the lock keeps its bytes until the next item writes its line); the
    # next item runs and is applied; exit 1.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'lf', ['a', 'b'])
    lock = root + '/fleet/lock.tsv'
    before = file_bytes(eng, lock)
    real = eng.write_lock
    calls, seen = [], []

    def failing(path, lines):
        if not calls:
            calls.append(path)
            raise OSError(28, 'No space left on device')
        seen.append(file_bytes(eng, lock))
        real(path, lines)

    eng.write_lock = failing
    try:
        rc, out, err = apply_run(ctx, 'lf', root, apply_id(ctx, 'lf', root))
    finally:
        eng.write_lock = real
    check(rc == 1 and out.startswith('target: %s (folder)\n  b: update done\napply: 1 applied, 1 failed\n' % root)
          and out.endswith('apply: every applied row is OK\n'),
          'a failed lock write: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(err == '  a: could not write the lock line - No space left on device\n',
          'a failed lock write is not named on stderr alone:\n%s' % err)
    check(seen == [before] and file_bytes(eng, live['a'] + '/SKILL.md') == DEMO,
          'the lock changed before the failed write, or the copy from before was not put back')
    lines = eng.read_lock(lock)
    check(lines['a'].commit == c1 and lines['b'].commit == c2 and file_bytes(eng, live['b'] + '/SKILL.md') == V2
          and work_entries(eng, root) == [], 'the next item did not run, or the rolled-back item moved its lock line')


def t_apply_regime(ctx):
    # §9 step 6.1 for a regime item: the row is replaced by the locked tree with the declared regime
    # and the patch; the lock line keeps its commit. slash adds the line, auto removes it, and the
    # local edit stays.
    eng = ctx.eng
    root, repo = fleet_world(ctx, 'rg', git_row(ctx, 'rg', 'on', regime='slash') + git_row(ctx, 'rg', 'off', dest='skills/off', regime='auto'))
    c1 = head(ctx, repo, 'main')
    for name in ('on', 'off'):
        install(ctx, 'rg', root, 'skills/' + name)
    put(eng, root + '/skills/on/SKILL.md', LOCAL)
    put(eng, root + '/fleet/patches/on.patch', patch_of(ctx, 'rg', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    put(eng, root + '/skills/off/SKILL.md', flagged(eng, DEMO))
    write_lock(ctx, root, lock_text(ctx, 'rg', [(n, 'skills/' + n, 'skills/demo', c1) for n in ('off', 'on')]))
    lock = file_bytes(eng, root + '/fleet/lock.tsv')
    plan = plan_json(ctx, 'rg', root)
    check([(i['name'], i['action'], i['regime']) for i in plan['items']] == [
        ('off', 'regime', {'before': 'slash', 'after': 'auto'}), ('on', 'regime', {'before': 'auto', 'after': 'slash'})],
        'the world does not hold two regime items: %r' % (plan['items'],))
    rc, out, err = apply_run(ctx, 'rg', root, plan['plan_id'])
    check(rc == 0 and err == '' and '  off: regime done\n  on: regime done\napply: 2 applied, 0 failed\n' in out
          and out.endswith('apply: every applied row is OK\n'), 'the apply of two regime items: exit %d, %r %r' % (rc, out[:300], err))
    check(file_bytes(eng, root + '/skills/on/SKILL.md') == flagged(eng, LOCAL) and file_bytes(eng, root + '/skills/off/SKILL.md') == DEMO
          and file_bytes(eng, root + '/fleet/lock.tsv') == lock and work_entries(eng, root) == [],
          'a regime item changed more than the regime line')


def t_apply_compares_each_copy(ctx):
    # §9 steps 6.2 and 6.6: the new copy is compared in the work area, before anything moves, and
    # again at its dest. A copy that lost a byte on the way is refused, and the row is as it was.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'cc', ['demo'])
    pid = apply_id(ctx, 'cc', root)
    lock = file_bytes(eng, root + '/fleet/lock.tsv')

    def damaging(real):
        def move(src, dst):
            done = real(src, dst)
            if dst.endswith('/new/demo') or (dst == live['demo'] and '/new/' in src):
                put(eng, dst + '/SKILL.md', V2[:-1])
            return done
        return move

    for name, text in (('copytree', 'the copy in the work area does not match the new copy, nothing changed'),
                       ('rename_retry', 'the copy at %s does not match the new copy' % live['demo'])):
        with patched(eng, name, damaging):
            rc, out, err = apply_run(ctx, 'cc', root, pid)
        check(rc == 1 and err == '  demo: %s\n' % text and 'apply: 0 applied, 1 failed\n' in out,
              'a copy damaged by %s: exit %d, stdout %r, stderr %r' % (name, rc, out[:200], err))
        check(file_bytes(eng, live['demo'] + '/SKILL.md') == DEMO and file_bytes(eng, root + '/fleet/lock.tsv') == lock
              and work_entries(eng, root) == [], 'a damaged copy changed the row, the lock or the work area')


def t_apply_checks_the_id_under_the_lock(ctx):
    # §9 step 5: another run can finish between the first plan and the lock. The plan is computed
    # again under the lock, and another id stops the run before anything is written.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'il', ['a', 'b'])
    pid = apply_id(ctx, 'il', root)
    real = eng.ApplyLock.acquire

    def late(self):
        put(eng, live['a'] + '/SKILL.md', LOCAL)
        return real(self)

    eng.ApplyLock.acquire = late
    try:
        rc, out, err = apply_run(ctx, 'il', root, pid)
    finally:
        eng.ApplyLock.acquire = real
    check(rc == 1 and out == 'target: %s (folder)\n' % root and err == 'resync: plan changed since it was shown — run --plan again\n',
          'a plan that changed before the lock: exit %d, stdout %r, stderr %r' % (rc, out[:200], err))
    check(file_bytes(eng, live['a'] + '/SKILL.md') == LOCAL and file_bytes(eng, live['b'] + '/SKILL.md') == DEMO
          and work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'a plan that changed before the lock was applied, or the lock stayed')


@contextlib.contextmanager
def patched(eng, name: str, make):
    """The engine function <name> replaced by make(real), restored afterwards."""
    real = getattr(eng, name)
    setattr(eng, name, make(real))
    try:
        yield
    finally:
        setattr(eng, name, real)


def failing_state(step: int):
    """A write_fleet_file that has no space for the state.json of <step>."""
    def make(real):
        def write(path, lines):
            if path.endswith('/state.json') and '"step":%d,' % step in lines[0]:
                raise OSError(28, 'No space left on device')
            real(path, lines)
        return write
    return make


def t_apply_state_write_fails(ctx):
    # §9: a failure in steps 4 to 7 rolls the item back, an I/O error of state.json or of the
    # comparison too. At step 3 nothing moved yet. After step 7 the lock names the new copy: a
    # state.json that cannot be written then does not stop the discard, and the item is done.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'sw', ['x'])
    dest = live['x'] + '/SKILL.md'

    def reset():
        write_lock(ctx, root, lock_text(ctx, 'sw', [('x', 'skills/x', 'skills/demo', c1)]))
        put(eng, dest, DEMO)

    def rolled_back(label, rc, out, err, text):
        check(rc == 1 and err == '  x: %s\n' % text and 'apply: 0 applied, 1 failed\n' in out,
              '%s: exit %d, stdout %r, stderr %r' % (label, rc, out[:200], err))
        check(file_bytes(eng, dest) == DEMO and eng.read_lock(root + '/fleet/lock.tsv')['x'].commit == c1
              and work_entries(eng, root) == [], '%s: the item is not rolled back: %r' % (label, work_entries(eng, root)))

    pid = apply_id(ctx, 'sw', root)
    for step in (3, 4, 5, 6):
        with patched(eng, 'write_fleet_file', failing_state(step)):
            rc, out, err = apply_run(ctx, 'sw', root, pid)
        rolled_back('no state.json at step %d' % step, rc, out, err, 'could not apply the item - No space left on device')
    calls = []

    def denied(real):
        def compare(a, b):
            calls.append(b)
            if len(calls) == 2:
                raise PermissionError(13, 'Permission denied')
            return real(a, b)
        return compare

    with patched(eng, '_same_copy', denied):
        rc, out, err = apply_run(ctx, 'sw', root, pid)
    rolled_back('a comparison that cannot read', rc, out, err, 'could not apply the item - Permission denied')

    def bad_lock(real):
        def write(path, lines):
            raise eng.FleetError('lock.tsv: line 2: changed under the lock')
        return write

    with patched(eng, 'write_lock', bad_lock):
        rc, out, err = apply_run(ctx, 'sw', root, pid)
    rolled_back('a refused lock', rc, out, err, 'could not write the lock line - lock.tsv: line 2: changed under the lock')

    def not_whole(real):
        def copy(src, dst):
            raise shutil.Error([(src, dst, 'an unreadable entry')])
        return copy

    # T44: shutil.Error has no strerror.
    with patched(eng, 'copytree', not_whole):
        rc, out, err = apply_run(ctx, 'sw', root, pid)
    check(rc == 1 and err.startswith('  x: could not build the new copy - ') and 'an unreadable entry' in err
          and 'None' not in err, 'a copy that fails with no strerror: exit %d, stderr %r' % (rc, err))
    for step in (7, 8):
        reset()
        with patched(eng, 'write_fleet_file', failing_state(step)):
            rc, out, err = apply_run(ctx, 'sw', root, pid)
        check(rc == 0 and err == '' and '  x: update done\n' in out and file_bytes(eng, dest) == V2
              and eng.read_lock(root + '/fleet/lock.tsv')['x'].commit == c2 and work_entries(eng, root) == [],
              'no state.json at step %d: exit %d, stdout %r, stderr %r' % (step, rc, out[:200], err))


def t_apply_rollback_goes_back_to_step_4(ctx):
    # A rollback after step 6 removes the new copy first. When it cannot finish, the advice of step
    # 6 (keep dest, delete the kept copy) would delete the only whole copy: the kept copy says step
    # 4, in the message and in its state.json. With no space for that state.json, the stale one goes.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'r4', ['x'])
    dest = live['x']
    pid = apply_id(ctx, 'r4', root)

    def no_lock(real):
        def write(path, lines):
            raise OSError(28, 'No space left on device')
        return write

    def stuck(real):
        def remove(path):
            if path == dest:
                eng.rm_f(dest + '/SKILL.md')
                raise OSError(5, 'Input/output error')
            real(path)
        return remove

    for full in (False, True):
        with patched(eng, 'write_lock', no_lock), patched(eng, 'rmtree', stuck), \
                patched(eng, 'write_fleet_file', failing_state(4 if full else 99)):
            if full:
                # The state of step 4 is written on the way in, and has no space on the way back.
                eng.write_fleet_file = second_time(eng, eng.write_fleet_file)
            rc, out, err = apply_run(ctx, 'r4', root, pid)
        kept = eng.kept_copies(root)
        check(rc == 1 and len(kept) == 1 and '  x: ROLLBACK FAILED - could not remove the new copy at %s\n' % dest in err,
              'a rollback that cannot finish: exit %d, %r, stderr %r' % (rc, kept, err))
        kp = root + '/' + kept[0]
        check('  delete %s when it exists (it holds a new copy that was not compared), then move %s/backup/x to %s\n'
              % (dest, kp, dest) in err, 'the advice of a failed rollback is not that of step 4:\n%s' % err)
        state = eng.read_state(kp)
        check(state is None if full else state is not None and state['step'] == 4,
              'the state.json of a failed rollback is stale: %r' % (state,))
        check(file_bytes(eng, kp + '/backup/x/SKILL.md') == DEMO, 'the copy from before the apply is lost')
        eng.rmtree(dest)
        check(eng.rename_retry(kp + '/backup/x', dest) is None, 'the backup could not move back')
        eng.rmtree(kp)


def second_time(eng, write):
    """write, with the first state.json of step 4 let through."""
    seen = []

    def through(path, lines):
        if path.endswith('/state.json') and '"step":4,' in lines[0] and not seen:
            seen.append(path)
            put(eng, path, ''.join(l + '\n' for l in lines).encode('utf-8'))
            return
        write(path, lines)
    return through


def t_apply_late_edit(ctx):
    # The plan is computed before the first item, and an apply of many rows takes minutes. What the
    # user changes meanwhile is not in the plan: the item rolls back and says so. y gets an edit, z
    # (an install) gets a copy of the user, and w loses its copy, all while x is applied.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'le', ['w', 'x', 'y', 'z'])
    eng.rmtree(live['z'])
    pid = apply_id(ctx, 'le', root, '--install')
    real = eng.Applier.on_step

    def meanwhile(_self, name, step):
        if (name, step) == ('w', 3):
            eng.rmtree(live['w'])
        if (name, step) == ('x', 8):
            put(eng, live['y'] + '/NOTES.md', b'my edit\n')
            put(eng, live['z'] + '/SKILL.md', b'my own copy\n')

    eng.Applier.on_step = meanwhile
    try:
        rc, out, err = apply_run(ctx, 'le', root, pid, '--install')
    finally:
        eng.Applier.on_step = real
    text = 'the live copy changed since the plan, nothing changed - run --plan again'
    check(rc == 1 and err == ''.join('  %s: %s\n' % (n, text) for n in 'wyz') and '  x: update done\napply: 1 applied, 3 failed\n' in out,
          'edits made during an apply: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(file_bytes(eng, live['y'] + '/NOTES.md') == b'my edit\n' and file_bytes(eng, live['y'] + '/SKILL.md') == DEMO
          and file_bytes(eng, live['z'] + '/SKILL.md') == b'my own copy\n' and not os.path.lexists(eng.fs(live['w'])),
          'an edit made during an apply is lost')
    lines = eng.read_lock(root + '/fleet/lock.tsv')
    check({n: l.commit for n, l in lines.items()} == {'w': c1, 'x': c2, 'y': c1, 'z': c1} and work_entries(eng, root) == [],
          'an item that changed since the plan moved its lock line, or left a work directory: %r' % (lines,))


def t_unreadable_backup_is_kept(ctx):
    # §9: the engine never deletes a copy that it could not restore. A backup/ that cannot be listed
    # (too many open files, an I/O error) is not an empty one.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'ub', ['x'])
    pid = apply_id(ctx, 'ub', root)

    def stuck(real):
        def rename(src, dst):
            if dst == live['x']:
                return 'rename %s -> %s: injected' % (src, dst)
            return real(src, dst)
        return rename

    real_scandir = os.scandir

    def scandir(path='.'):
        if str(path).replace('\\', '/').endswith('/backup'):
            raise OSError(24, 'Too many open files')
        return real_scandir(path)

    os.scandir = scandir
    try:
        with patched(eng, 'rename_retry', stuck):
            rc, out, err = apply_run(ctx, 'ub', root, pid)
        clean = ctx.run('--clean', '--target', root, env={'SKILLS_RESYNC_CACHE': ctx.path('ub/cache')})
        kept = eng.kept_copies(root)
    finally:
        os.scandir = real_scandir
    check(rc == 1 and 'ROLLBACK FAILED' in err and 'KEPT: ' in err and len(kept) == 1,
          'a backup that cannot be listed is not kept: exit %d, %r, stderr %r' % (rc, kept, err))
    check(file_bytes(eng, root + '/' + kept[0] + '/backup/x/SKILL.md') == DEMO, 'the only copy is gone')
    check(clean[0] == 0 and 'clean: KEPT %s/%s ' % (root, kept[0]) in clean[1], '--clean does not list it: %r' % (clean,))
    work = ctx.mkdir('ub/t/fleet/.work-1/backup')
    os.scandir = scandir
    try:
        check('fleet/.work-1' in eng.kept_copies(root), 'a work directory whose backup/ cannot be listed is not a kept copy')
    finally:
        os.scandir = real_scandir
    check('fleet/.work-1' not in eng.kept_copies(root) and os.path.isdir(eng.fs(work)), 'an empty backup/ is a kept copy')


def t_fleet_file_modes(ctx):
    if os.name == 'nt':
        return
    # A container that runs as root writes fleet/, and the user of the host reads it (§16): a new
    # file gets the mode that the umask gives, and a file that is replaced keeps its own.
    eng = ctx.eng
    ctx.mkdir('fm')
    lock, patch = ctx.path('fm/lock.tsv'), ctx.path('fm/x.patch')

    def mode(path):
        return stat.S_IMODE(os.stat(path).st_mode)

    old = os.umask(0o022)
    try:
        eng.write_fleet_file(lock, ['# format 1'])
        eng.write_fleet_bytes(patch, b'x')
        check((mode(lock), mode(patch)) == (0o644, 0o644), 'a new file under the umask 022 has the modes %o, %o' % (mode(lock), mode(patch)))
        for path in (lock, patch):
            os.chmod(path, 0o664)
        eng.write_fleet_file(lock, ['# format 1', 'x'])
        eng.write_fleet_bytes(patch, b'y')
        check((mode(lock), mode(patch)) == (0o664, 0o664), 'a replaced file lost its mode: %o, %o' % (mode(lock), mode(patch)))
        os.umask(0o077)
        eng.write_fleet_file(ctx.path('fm/new.tsv'), ['# format 1'])
        check(mode(ctx.path('fm/new.tsv')) == 0o600, 'a new file ignores the umask 077')
    finally:
        os.umask(old)
    check(sorted(os.listdir(ctx.path('fm'))) == ['lock.tsv', 'new.tsv', 'x.patch'], 'a temporary file stayed')


def t_fleet_write_retry_windows(ctx):
    if os.name != 'nt':
        return
    # An antivirus scan or the indexer holds a fleet file for a moment: the replace is tried again as
    # a rename is. A file that stays open is a PermissionError, and the temporary file goes.
    eng = ctx.eng
    ctx.mkdir('wr')
    path = ctx.path('wr/lock.tsv')
    eng.write_fleet_file(path, ['a'])
    held = open(eng.fs(path), 'rb')
    timer = threading.Timer(0.6, held.close)
    timer.start()
    try:
        eng.write_fleet_file(path, ['b'])
    finally:
        timer.join()
    check(file_bytes(eng, path) == b'b\n', 'a file that was open for a moment was not replaced')
    with open(eng.fs(path), 'rb'):
        try:
            eng.write_fleet_bytes(path, b'c')
            raised = False
        except PermissionError:
            raised = True
    check(raised and file_bytes(eng, path) == b'b\n' and os.listdir(eng.fs(ctx.path('wr'))) == ['lock.tsv'],
          'a file that stays open was replaced, or a temporary file stayed')


def t_apply_discard_failure(ctx):
    # The withdrawn S2 discard ruling, pinned on the S3 behaviour: a discard that cannot go is no
    # loss. The rename of backup/ to discard/ fails at step 8 of the first item: its lock line is
    # written, the work directory stays as a kept copy whose state.json says step 7, the run stops
    # there (the later items are not applied), and the exit is 1.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'ds', ['a', 'b'])
    real = eng.rename_retry

    def refusing(src, dst):
        if re.fullmatch(r'.*/fleet/\.work-[0-9a-f]{8}/discard', dst):
            return 'rename %s -> %s: injected' % (src, dst)
        return real(src, dst)

    eng.rename_retry = refusing
    try:
        rc, out, err = apply_run(ctx, 'ds', root, apply_id(ctx, 'ds', root))
    finally:
        eng.rename_retry = real
    kept = eng.kept_copies(root)
    check(len(kept) == 1, 'a failed discard left no kept copy: %r' % (kept,))
    kp = root + '/' + kept[0]
    work = r'%s/fleet/\.work-[0-9a-f]{8}' % re.escape(root)
    check(rc == 1 and out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root)
          and 'every applied row' not in out and 'blocker: %s - a kept copy; resolve it first (see --clean)\n' % kp in out,
          'a failed discard: exit %d, stdout %r, stderr %r' % (rc, out[:300], err))
    check(re.fullmatch(r'  a: could not discard the backup - rename %s/backup -> %s/discard: injected\n'
                       r"apply: a left a kept copy - the items after it are not applied\n"
                       r'KEPT: %s\n'
                       r'  \{"dest":"skills/a","from":"%s","row":"a","step":7,"to":"%s"\}\n'
                       r'  %s holds the new, compared copy - keep it and delete %s\n'
                       r'  the row is in the OK bucket\n'
                       % (work, work, re.escape(kp), c1, c2, re.escape(live['a']), re.escape(kp)), err),
          'a failed discard is not reported as §9 step 7 says:\n%s' % err)
    check(work_entries(eng, root) == [kept[0].rpartition('/')[2]] and file_bytes(eng, live['a'] + '/SKILL.md') == V2
          and eng.read_lock(root + '/fleet/lock.tsv')['a'].commit == c2
          and file_bytes(eng, live['b'] + '/SKILL.md') == DEMO
          and eng.read_lock(root + '/fleet/lock.tsv')['b'].commit == c1,
          'a failed discard lost the item, or applied the items after it')
    eng.rmtree(root + '/' + kept[0])
    st = states(state_checker(ctx, 'ds', root))
    check(st['a'].state == 'identical' and st['b'].state == 'update-available',
          'after the guidance of step 7 the rows are wrong: %r' % (st,))


def t_apply_in_use_windows(ctx):
    if os.name != 'nt':
        return
    # Review Focus 5: a file held open inside the row (an editor, the indexer). Windows refuses the
    # move-aside; rename_retry tries five times over about two seconds, then the item reports the
    # message of §9 and nothing changed: the lock, the copy and the work area.
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'iu', ['demo'])
    before = file_bytes(eng, root + '/fleet/lock.tsv')
    with open(eng.fs(live['demo'] + '/SKILL.md'), 'rb'):
        t0 = time.monotonic()
        rc, out, err = apply_run(ctx, 'iu', root, apply_id(ctx, 'iu', root))
        elapsed = time.monotonic() - t0
    check(rc == 1 and err == '  demo: could not move the live copy aside (in use?), nothing changed\n',
          'a row in use: exit %d, stderr %r' % (rc, err))
    check(elapsed >= 1.6, 'the move-aside gave up after %.1f seconds, not five retries 0.4 seconds apart' % elapsed)
    check(out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root) and 'every applied row' not in out,
          'a row in use: stdout %r' % out[:300])
    check(file_bytes(eng, live['demo'] + '/SKILL.md') == DEMO and file_bytes(eng, root + '/fleet/lock.tsv') == before
          and work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'a refused move-aside changed the lock, the copy or the work area')


def t_apply_rollback_failed(ctx):
    # §9: when the backup cannot move back, the message is ROLLBACK FAILED - <reason> and the
    # backup is kept: a kept copy whose state.json names step 4, dest absent, and the run stops
    # before the row after it (z sorts after demo).
    eng = ctx.eng
    root, repo, c1, c2, live = update_world(ctx, 'rb', ['demo', 'z'])
    real = eng.rename_retry

    def stuck(src, dst):
        if dst == live['demo'] and (src.endswith('/new/demo') or src.endswith('/backup/demo')):
            return 'rename %s -> %s: injected' % (src, dst)
        return real(src, dst)

    eng.rename_retry = stuck
    try:
        rc, out, err = apply_run(ctx, 'rb', root, apply_id(ctx, 'rb', root))
    finally:
        eng.rename_retry = real
    kept = eng.kept_copies(root)
    check(rc == 1 and len(kept) == 1, 'a failed rollback: exit %d, kept copies %r' % (rc, kept))
    kp = root + '/' + kept[0]
    check(re.search(r'^  demo: ROLLBACK FAILED - rename %s/fleet/\.work-[0-9a-f]{8}/backup/demo -> %s: injected\n'
                    % (re.escape(root), re.escape(live['demo'])), err, re.M) is not None
          and 'KEPT: %s\n' % kp in err and eng.read_state(kp)['step'] == 4,
          'a failed rollback is not reported with ROLLBACK FAILED and a kept copy:\n%s' % err)
    check(out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root)
          and not os.path.lexists(eng.fs(live['demo'])) and file_bytes(eng, kp + '/backup/demo/SKILL.md') == DEMO
          and file_bytes(eng, live['z'] + '/SKILL.md') == DEMO,
          'a failed rollback lost the copy from before the apply, or applied the items after it')
    # The guidance of step 4, followed by hand: the copy from before the apply is back.
    eng.rename_retry(kp + '/backup/demo', live['demo'])
    eng.rmtree(kp)
    st = states(state_checker(ctx, 'rb', root))
    check(st['demo'].state == 'update-available' and eng.kept_copies(root) == [],
          'after the guidance of step 4 the row is not back to update-available: %r' % (st,))


# --- S3: the self-update from a temporary copy (ADR-013), and --verify-engine --------------------
# The one comment line v2 of the engine repository adds to resync.py.
ENGINE_V2 = b'# v2\n'


def engine_repo(ctx, rel: str, files: Optional[Mapping[str, bytes]] = None) -> str:
    """The repository of the engine's own row: skills/skills-resync/ holds a copy of this engine's
    SKILL.md and of the files of the engine, committed as v1; then v2, with one comment line added to
    resync.py. The files given sit under the repository too. Returns the repository path."""
    eng = ctx.eng
    own = {'skills/skills-resync/scripts/' + name: data for name, data in engine_files(ctx).items()}
    own['skills/skills-resync/SKILL.md'] = file_bytes(eng, eng.posix_dirname(ctx.script_dir) + '/SKILL.md')
    content = dict(files or {})
    content.update(own)
    repo = make_repo(ctx, rel, content, 'v1')
    commit_files(ctx, rel, {'skills/skills-resync/scripts/resync.py':
                            own['skills/skills-resync/scripts/resync.py'] + ENGINE_V2}, 'v2')
    return repo


def engine_world(ctx, rel: str, rows: str = '', files: Optional[Mapping[str, bytes]] = None) -> Tuple[str, str, str, str]:
    """The world of the self-update fixtures: engine_repo at <rel>/repo, with the extra files and
    the extra manifest rows given; a target at <rel>/t whose skills-resync row tracks it; one
    --refresh into <rel>/cache; the engine installed at v1 and locked there by --adopt. Returns
    (target root, repository, v1, v2)."""
    eng = ctx.eng
    repo = engine_repo(ctx, rel + '/repo', files)
    root = eng.canonical_path(ctx.target(rel + '/t', 'skills-resync\tgit+%s@main\tskills/skills-resync\t-\n' % repo + rows))
    env = {'SKILLS_RESYNC_CACHE': ctx.path(rel + '/cache')}
    rc, out, err = ctx.run('--refresh', '--target', root, env=env)
    check(rc == 0 and 'refresh: done' in out, 'fixture: --refresh of %s: exit %d, stdout %r, stderr %r' % (rel, rc, out, err))
    c1, c2 = head(ctx, repo, 'HEAD~1'), head(ctx, repo, 'main')
    install(ctx, rel, root, 'skills/skills-resync', 'skills/skills-resync', c1)
    rc, out, err = ctx.run('--adopt', 'skills-resync', '--at', c1, '--target', root, env=env)
    check(rc == 0 and err == '', 'fixture: --adopt of %s at v1: exit %d, stdout %r, stderr %r' % (rel, rc, out, err))
    return root, eng.canonical_path(repo), c1, c2


def self_plan(ctx, rel: str, root: str) -> dict:
    """The plan of the world <rel> as the engine installed in the target computes it: its own row
    is self, so the id is the one that engine's --apply accepts."""
    eng = ctx.eng
    inside = eng.Engine(ctx.env(SKILLS_RESYNC_CACHE=ctx.path(rel + '/cache')), root + '/skills/skills-resync/scripts')
    return plan_of(ctx, rel, root, engine=inside)


def self_scratch(ctx) -> list:
    """The self-update copies left under the fixture's temp root (P9): none after a run."""
    return [n for n in os.listdir(ctx.eng.fs(ctx.path('tmp'))) if re.match(r'skills-resync-scratch-\d+-self-', n)]


def t_self_update(ctx):
    # §9 step 4 and ADR-013: the engine installed in a target updates its own row from a temporary
    # copy of itself. A child run of the installed engine, from a working directory outside the
    # target and with no --target, plans the row as self; --apply hands the run to the copy, which
    # takes the lock and writes v2. The installed resync.py is v2, the lock names v2, the target
    # line is printed once (the copy prints none) and no scratch copy stays.
    eng = ctx.eng
    root, repo, c1, c2 = engine_world(ctx, 'sf')
    script = root + '/skills/skills-resync/scripts/resync.py'
    env, cwd = {'SKILLS_RESYNC_CACHE': ctx.path('sf/cache')}, ctx.path('tmp')
    p = ctx.child('--plan', '--format', 'json', script=script, cwd=cwd, env=env)
    check(p.returncode == 0 and p.stderr == ('target: %s (folder)\n' % root).encode(),
          'the installed engine did not select its own root: exit %d, stdout %r, stderr %r'
          % (p.returncode, p.stdout[:200], p.stderr.decode('utf-8', 'replace')))
    plan = json.loads(p.stdout.decode('utf-8'))
    item = item_of(plan, 'skills-resync')
    check(item['self'] is True and item['action'] == 'update' and 'self' in item['risk'],
          'the engine\'s own row is not an update item marked self with the self risk: %r' % (item,))
    p = ctx.child('--apply', '--plan-id', plan['plan_id'], script=script, cwd=cwd, env=env)
    out, err = p.stdout.decode('utf-8', 'surrogateescape'), p.stderr.decode('utf-8', 'surrogateescape')
    check(p.returncode == 0 and err == '', 'the self-update: exit %d, stdout %r, stderr %r' % (p.returncode, out[:400], err))
    check(out.startswith('target: %s (folder)\n  skills-resync: update done\napply: 1 applied, 0 failed\n' % root)
          and out.count('target:') == 1 and out.endswith('apply: every applied row is OK\n'),
          'the self-update output is wrong, or the copy printed a target line:\n%s' % out)
    v1 = file_bytes(eng, ctx.script_dir + '/resync.py')
    check(file_bytes(eng, script) == v1 + ENGINE_V2, 'the installed resync.py is not v2')
    cache, url = state_cache(ctx, 'sf'), eng.canonical_url(repo)
    check(eng.read_lock(root + '/fleet/lock.tsv')['skills-resync']
          == eng.LockLine(name='skills-resync', dest='skills/skills-resync', url=url, commit=c2,
                          path='skills/skills-resync', tree=cache.read_tree(url, c2, 'skills/skills-resync').hash()),
          'the lock does not name v2: %r' % (eng.read_lock(root + '/fleet/lock.tsv')['skills-resync'],))
    check(file_bytes(eng, root + '/skills/skills-resync/scripts/resync_selftest.py')
          == file_bytes(eng, ctx.script_dir + '/resync_selftest.py'), 'the copy did not write the whole v2 tree')
    check(self_scratch(ctx) == [] and work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'the self-update left a scratch copy, a work directory or the lock behind: %r' % (self_scratch(ctx),))


def t_self_update_last_and_skipped(ctx):
    # §9 step 7: with another item in the plan, the engine's own row is applied after it; when the
    # earlier item fails, the self item is skipped and the engine stays at v1. demo is a rename item
    # whose patch file cannot be renamed onto demo.patch, which the world holds: the item fails
    # before anything moves. Without demo.patch the apply goes through, demo first.
    eng = ctx.eng
    root, repo, c1, c2 = engine_world(ctx, 'sl', git_row(ctx, 'sl', 'demo'), {'skills/demo/SKILL.md': DEMO})
    demo = install(ctx, 'sl', root, 'skills/demo')
    put(eng, demo + '/SKILL.md', LOCAL)
    patch = patch_of(ctx, 'sl', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL})
    put(eng, root + '/fleet/patches/olddemo.patch', patch)
    put(eng, root + '/fleet/patches/demo.patch', patch)
    lock = file_bytes(eng, root + '/fleet/lock.tsv')
    put(eng, root + '/fleet/lock.tsv',
        lock + lock_text(ctx, 'sl', [('olddemo', 'skills/demo', 'skills/demo', c1)]).encode('utf-8'))
    st = states(state_checker(ctx, 'sl', root))
    check(st['demo'].state == 'renamed' and st['skills-resync'].state == 'update-available',
          'the world does not hold a rename item before the self update item: %r' % (st,))
    script, v1 = root + '/skills/skills-resync/scripts/resync.py', file_bytes(eng, ctx.script_dir + '/resync.py')
    env, cwd = {'SKILLS_RESYNC_CACHE': ctx.path('sl/cache')}, ctx.path('tmp')
    p = ctx.child('--apply', '--plan-id', self_plan(ctx, 'sl', root)['plan_id'], script=script, cwd=cwd, env=env)
    out, err = p.stdout.decode('utf-8', 'surrogateescape'), p.stderr.decode('utf-8', 'surrogateescape')
    check(p.returncode == 1 and err == (
        '  demo: could not rename the patch file - rename %s/fleet/patches/olddemo.patch -> %s/fleet/patches/demo.patch: File exists\n'
        '  skills-resync: skipped - an earlier item failed\n' % (root, root)),
        'a failed item before the self item: exit %d, stderr %r' % (p.returncode, err))
    check(out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root)
          and 'every applied row' not in out and out.count('target:') == 1, 'a skipped self item: stdout %r' % out[:300])
    check(file_bytes(eng, script) == v1 and eng.read_lock(root + '/fleet/lock.tsv')['skills-resync'].commit == c1
          and self_scratch(ctx) == [] and work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'a skipped self item wrote the engine, the lock or a scratch copy')
    eng.rm_f(root + '/fleet/patches/demo.patch')
    p = ctx.child('--apply', '--plan-id', self_plan(ctx, 'sl', root)['plan_id'], script=script, cwd=cwd, env=env)
    out, err = p.stdout.decode('utf-8', 'surrogateescape'), p.stderr.decode('utf-8', 'surrogateescape')
    check(p.returncode == 0 and err == '' and out.startswith(
        'target: %s (folder)\n  demo: rename done\n  skills-resync: update done\napply: 2 applied, 0 failed\n' % root)
        and out.endswith('apply: every applied row is OK\n'),
        'the self item is not applied after demo: exit %d, stdout %r, stderr %r' % (p.returncode, out[:400], err))
    check(file_bytes(eng, script) == v1 + ENGINE_V2 and eng.read_lock(root + '/fleet/lock.tsv')['skills-resync'].commit == c2
          and sorted(os.listdir(eng.fs(root + '/fleet/patches'))) == ['demo.patch'] and self_scratch(ctx) == [],
          'the engine is not at v2 with the renamed patch, or a scratch copy stayed')


def t_self_update_no_patch(ctx):
    # §9 step 4 with --no-patch: the temporary copy of the engine gets the names, so it computes
    # the plan id that was shown, and a plan that holds the engine's own row goes through. The
    # option repeats, one name each.
    eng = ctx.eng
    root, repo, c1, v2 = engine_world(ctx, 'snx', git_row(ctx, 'snx', 'demo'), {'skills/demo/SKILL.md': DEMO})
    commit_files(ctx, 'snx/repo', {'skills/demo/SKILL.md': DEMO.replace(b'\ng\n', b'\nG\n')}, 'v3')
    env, cwd = {'SKILLS_RESYNC_CACHE': ctx.path('snx/cache')}, ctx.path('tmp')
    rc, out, err = ctx.run('--refresh', '--target', root, env=env)
    check(rc == 0 and out.startswith('target: %s (folder)' % root), 'the --refresh of sn after v3 failed: %r %r' % (out, err))
    c3 = head(ctx, repo, 'main')
    put(eng, install(ctx, 'snx', root, 'skills/demo', commit=c1) + '/SKILL.md', LOCAL)
    put(eng, root + '/fleet/patches/demo.patch', patch_of(ctx, 'snx', {'SKILL.md': DEMO}, {'SKILL.md': LOCAL}))
    own = file_bytes(eng, root + '/skills/skills-resync/SKILL.md')
    put(eng, root + '/skills/skills-resync/SKILL.md', own + b'A local note.\n')
    put(eng, root + '/fleet/patches/skills-resync.patch',
        patch_of(ctx, 'snx', {'SKILL.md': own}, {'SKILL.md': own + b'A local note.\n'}))
    put(eng, root + '/fleet/lock.tsv',
        file_bytes(eng, root + '/fleet/lock.tsv') + lock_text(ctx, 'snx', [('demo', 'skills/demo', 'skills/demo', c1)]).encode('utf-8'))
    st = states(state_checker(ctx, 'snx', root))
    check(sorted(n for n, s in st.items() if s.state == 'update-available') == ['demo', 'skills-resync']
          and [st[n].detail[-12:] for n in ('demo', 'skills-resync')] == [c3[:12], c3[:12]],
          'the world does not hold two patched rows to update: %r' % ([st[n] for n in ('demo', 'skills-resync')],))
    script = root + '/skills/skills-resync/scripts/resync.py'
    p = ctx.child('--plan', '--format', 'json', '--no-patch', 'skills-resync', '--no-patch', 'demo',
                  script=script, cwd=cwd, env=env)
    plan = json.loads(p.stdout.decode('utf-8'))
    check(p.returncode == 0 and [i['name'] for i in plan['items']] == ['demo', 'skills-resync']
          and [i['patch']['state'] for i in plan['items']] == ['dropped', 'dropped'],
          'the installed engine does not plan both rows without their patches: %r' % (plan['items'],))
    p = ctx.child('--apply', '--plan-id', plan['plan_id'], '--no-patch', 'skills-resync', '--no-patch', 'demo',
                  script=script, cwd=cwd, env=env)
    out, err = p.stdout.decode('utf-8', 'surrogateescape'), p.stderr.decode('utf-8', 'surrogateescape')
    check(p.returncode == 0 and err == '' and out.startswith(
        'target: %s (folder)\n  demo: update done\n  skills-resync: update done\napply: 2 applied, 0 failed\n' % root)
        and out.count('target:') == 1 and out.endswith('apply: every applied row is OK\n'),
        'the self-update does not get --no-patch, so the copy plans another id: exit %d, stdout %r, stderr %r'
        % (p.returncode, out[:400], err))
    v1 = file_bytes(eng, ctx.script_dir + '/resync.py')
    check(file_bytes(eng, script) == v1 + ENGINE_V2, 'the engine is not at v2: %r'
          % ([file_bytes(eng, script)[len(v1):][:40]],))
    # The row is slash: the new copy carries the regime line where the engine writes it (§3.7).
    check(file_bytes(eng, root + '/skills/skills-resync/SKILL.md') == eng.set_flag(own, True),
          'the SKILL.md of the engine row keeps its edit or is not at v3: %r'
          % (file_bytes(eng, root + '/skills/skills-resync/SKILL.md')[-60:],))
    check(file_bytes(eng, root + '/skills/demo/SKILL.md') == DEMO.replace(b'\ng\n', b'\nG\n'),
          'demo is not at v3 without its edit: %r' % (file_bytes(eng, root + '/skills/demo/SKILL.md'),))
    cache, url = state_cache(ctx, 'snx'), eng.canonical_url(repo)
    lines = eng.read_lock(root + '/fleet/lock.tsv')
    check(lines['skills-resync'].commit == c3 and lines['demo'].commit == c3
          and lines['skills-resync'].tree == cache.read_tree(url, c3, 'skills/skills-resync').hash()
          and sorted(os.listdir(eng.fs(root + '/fleet/patches'))) == ['demo.patch.rejected', 'skills-resync.patch.rejected'],
          'the lock lines or the set-aside patches are wrong after the self-update')
    st = states(state_checker(ctx, 'snx', root))
    check(all(st[n].state == 'identical' for n in ('demo', 'skills-resync'))
          and self_scratch(ctx) == [] and work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'a row is not identical after the self-update, or a scratch copy stayed: %r' % ([st[n] for n in ('demo', 'skills-resync')],))


def t_kill_tree_goes_on(ctx):
    # A kill that fails, or that has no answer in time, does not stop the kills after it: with 11 and
    # 12 to kill beside the child 10, each one is tried when the kills of 10 and 11 fail.
    mark = os.path.basename(os.path.dirname(ctx.root))
    tried = []

    def kill(pid, _signal=None):
        tried.append(pid)
        if pid == 10:
            raise subprocess.TimeoutExpired('kill', 60) if os.name == 'nt' else PermissionError(1, 'refused')
        if pid == 11:
            raise PermissionError(1, 'refused')

    def fake_run(cmd, **_kw):
        out = b''
        if cmd[0] == 'taskkill':
            kill(int(cmd[-1]))
        elif cmd[0] == 'ps':
            out = b''.join(b'%d 1 %d %s\n' % (pid, pid, mark.encode()) for pid in (11, 12))
        else:
            out = b'11\r\n12\r\n'
        return subprocess.CompletedProcess(cmd, 0, out, b'')

    child = types.SimpleNamespace(pid=10, kill=lambda: tried.append('child'), wait=lambda timeout: 0)
    real = plain_run, os.kill
    globals()['plain_run'], os.kill = fake_run, kill
    try:
        kill_tree(child, ctx.root)
    finally:
        globals()['plain_run'], os.kill = real
    check(tried == [10, 11, 12, 'child'], 'kill_tree stopped at a kill that failed: %r' % (tried,))


def t_modules_hide_nothing(ctx):
    # The rule of load() in resync.py: neither scripts/ nor resync_engine/ is on sys.path, so no file
    # there takes the place of a standard module; and a start without -B writes no byte code.
    eng = ctx.eng
    copy, marker = ctx.mkdir('mh/scripts'), ctx.path('mh/marker')
    for name, data in engine_files(ctx).items():
        put(eng, copy + '/' + name, data)
    for name in ('json', 'shutil', 'subprocess', 'tempfile'):
        for folder in ('', '/resync_engine'):
            put(eng, '%s%s/%s.py' % (copy, folder, name), ('open(%r, "a").write(__file__)\n' % marker).encode('utf-8'))
    p = subprocess.run([sys.executable, '-I', '-X', 'utf8', copy + '/resync.py', '--hash', copy], env=ctx.env(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    check(not os.path.lexists(eng.fs(marker)), 'a file of the engine directory hid a standard module')
    check(p.returncode == 0 and p.stderr == b'', 'the engine with modules beside it: exit %d, stderr %r' % (p.returncode, p.stderr))
    written = [rel for rel, _, _ in eng.read_disk(copy) if eng.is_ignored(rel)]
    check(written == [], 'a start without -B wrote byte code in the engine directory: %r' % (written,))


def plant_bytecode(ctx, source: str, marker: str) -> None:
    """The code of source, with a line that writes marker, as the byte code that Python would load
    in its place: an unchecked hash-based pyc is never compared with its source."""
    eng = ctx.eng
    data = file_bytes(eng, source) + ('\nopen(%r, "a").write(__file__ + "\\n")\n' % marker).encode('utf-8')
    altered = ctx.write('planted.py', data)
    folder, name = source.rsplit('/', 1)
    os.makedirs(eng.fs(folder + '/__pycache__'), exist_ok=True)
    # Not cache_from_source: it follows the sys.pycache_prefix of this process.
    py_compile.compile(altered, eng.fs('%s/__pycache__/%s.%s.pyc' % (folder, name[:-3], sys.implementation.cache_tag)),
                       dfile=source, doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)


def t_planted_bytecode_never_runs(ctx):
    # ADR-014 and §5.4: the tree hash ignores __pycache__, so --verify-engine says nothing of the byte
    # code there, and the engine never loads it: not for the package, a module or the self-test,
    # and not in the copy of a self-update, which takes the directory with it.
    eng = ctx.eng
    marker = ctx.path('pb/marker')

    def clean(label):
        ran = file_bytes(eng, marker)
        check(ran is None, '%s ran planted byte code: %r' % (label, ran))

    for name in ('resync_engine/__init__.py', 'resync_engine/tree.py', 'resync_selftest.py'):
        copy = ctx.mkdir('pb/' + name[:-3])
        for rel, data in engine_files(ctx).items():
            put(eng, copy + '/' + rel, data)
        put(eng, copy + '/resync_selftest.py', b'def run(engine):\n    return 7\n')
        plant_bytecode(ctx, copy + '/' + name, marker)
        p = ctx.child('--self-test', script=copy + '/resync.py')
        clean('a start of resync.py with a pyc of ' + name)
        check(p.returncode == 7, 'the self-test of the copy did not run: exit %d, stderr %r' % (p.returncode, p.stderr))
    root, _, _, _ = engine_world(ctx, 'pbs')
    scripts = root + '/skills/skills-resync/scripts'
    for name in engine_files(ctx):
        plant_bytecode(ctx, scripts + '/' + name, marker)
    env = {'SKILLS_RESYNC_CACHE': ctx.path('pbs/cache')}
    rc, out, err = ctx.run('--verify-engine', '--target', root, env=env)
    check(rc == 0, 'the tree hash reads __pycache__: exit %d, stderr %r' % (rc, err))
    p = ctx.child('--apply', '--plan-id', self_plan(ctx, 'pbs', root)['plan_id'], script=scripts + '/resync.py',
                  cwd=ctx.path('tmp'), env=env)
    clean('a self-update')
    check(p.returncode == 0, 'the self-update: exit %d, stderr %r' % (p.returncode, p.stderr))


# The hook of an engine that stops at step 4 of an item and waits for a signal. Its cleanup then
# waits for the end of stdin, so the fixture knows that a second signal comes during the cleanup.
WAIT_AT_4 = b'''
import time


def _wait_at_4(self, name, step):
    if step == 4:
        print('AT STEP 4 in the group', os.getpgrp(), flush=True)
        try:
            time.sleep(60)
        finally:
            print('CLEANUP STARTS', flush=True)
            sys.stdin.read()
            print('CLEANUP GOES ON', flush=True)


sys.modules['resync_engine.apply'].Applier.on_step = _wait_at_4


if __name__ == '__main__':
'''


def t_self_update_signal(ctx):
    if os.name == 'nt':    # there a terminal signal reaches the copy too, and no other one can
        return
    # §13 rule 13: a signal to a self-update reaches the copy once, and the run waits for it. The
    # copy stops between step 4 and step 5, when the engine's row is only in backup/: it names the
    # kept copy, and the lock and the scratch copy go. The terminal signals the whole group, and a
    # person can press Ctrl-C twice: the copy must not get a second signal while it cleans up.
    eng = ctx.eng
    own, engine = ctx.script_dir, ctx.mkdir('ss/engine/scripts')
    put(eng, eng.posix_dirname(engine) + '/SKILL.md', file_bytes(eng, eng.posix_dirname(own) + '/SKILL.md'))
    files = engine_files(ctx)
    for name, data in files.items():
        put(eng, engine + '/' + name, data)
    text = files['resync.py']
    check(text.count(b"\nif __name__ == '__main__':\n") == 1, 'fixture: the engine has no one main line')
    put(eng, engine + '/resync.py', text.replace(b"\nif __name__ == '__main__':\n", WAIT_AT_4))
    ctx.script_dir = engine
    try:
        root, repo, c1, c2 = engine_world(ctx, 'ss')
        pid = self_plan(ctx, 'ss', root)['plan_id']
    finally:
        ctx.script_dir = own
    row = root + '/skills/skills-resync'
    for sig, group in ((signal.SIGTERM, False), (signal.SIGINT, True)):
        p = subprocess.Popen([sys.executable, '-I', '-B', '-X', 'utf8', row + '/scripts/resync.py', '--apply', '--plan-id', pid],
                             env=ctx.env(SKILLS_RESYNC_CACHE=ctx.path('ss/cache')), cwd=ctx.path('tmp'),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             start_new_session=True)

        def stop_it():
            out = b''
            for line in p.stdout:
                out += line
                if line.startswith(b'AT STEP 4 '):
                    if group:
                        os.killpg(p.pid, sig)
                    else:
                        p.send_signal(sig)
                elif line == b'CLEANUP STARTS\n':
                    if group:
                        # The run waits for the copy here, so the group is alive: on macOS a signal
                        # to a group that holds only a zombie is EPERM.
                        os.killpg(p.pid, sig)
                        time.sleep(0.6)    # longer than the poll of run_to_the_end, which could pass it on
                    break
            p.stdin.close()
            out += p.stdout.read()
            p.stdout.close()
            return out, p.wait()

        # The copy has its own session and holds the pipe: a kill of the run alone would end no read.
        out, rc = within_deadline(ctx.root, p, stop_it)
        text = out.decode('utf-8', 'surrogateescape')
        kept = eng.kept_copies(root)
        check('AT STEP 4 in the group ' in text and 'AT STEP 4 in the group %d\n' % p.pid not in text,
              'the copy did not start, or a signal to the group reaches it twice:\n%s' % text)
        check('\nCLEANUP GOES ON\n' in text, 'a second signal stopped the cleanup of the copy:\n%s' % text)
        check(rc == 128 + sig and len(kept) == 1 and '\nKEPT: %s/%s\n' % (root, kept[0]) in text and 'Traceback' not in text,
              'a self-update stopped by signal %d: exit %d, %r, output:\n%s' % (sig, rc, kept, text))
        check(not os.path.lexists(root + '/.fleet-lock') and self_scratch(ctx) == [],
              'a stopped self-update left its lock or its scratch copy: %r' % (self_scratch(ctx),))
        kp = root + '/' + kept[0]
        check(eng.read_state(kp)['step'] == 4 and not os.path.lexists(row), 'the copy did not stop at step 4')
        check(eng.rename_retry(kp + '/backup/skills-resync', row) is None, 'the engine could not move back')
        eng.rmtree(kp)


def t_self_update_in_use_windows(ctx):
    if os.name != 'nt':
        return
    # Review Focus 5: a file held open inside the engine's own directory. The copy cannot move the
    # live engine aside: five retries over about two seconds, then the message of §9 with where to
    # run from; v1 stays, the lock names v1, and no scratch copy stays.
    eng = ctx.eng
    root, repo, c1, c2 = engine_world(ctx, 'iw')
    script = root + '/skills/skills-resync/scripts/resync.py'
    v1 = file_bytes(eng, script)
    pid = self_plan(ctx, 'iw', root)['plan_id']
    with open(eng.fs(script), 'rb'):
        t0 = time.monotonic()
        p = ctx.child('--apply', '--plan-id', pid, script=script, cwd=ctx.path('tmp'),
                      env={'SKILLS_RESYNC_CACHE': ctx.path('iw/cache')})
        elapsed = time.monotonic() - t0
    out, err = p.stdout.decode('utf-8', 'surrogateescape'), p.stderr.decode('utf-8', 'surrogateescape')
    check(p.returncode == 1 and err == ('  skills-resync: could not move the live copy aside (in use?), nothing changed'
                                        ' - run from outside %s\n' % (root + '/skills/skills-resync')),
          'the engine in use: exit %d, stderr %r' % (p.returncode, err))
    check(elapsed >= 1.6, 'the move-aside gave up after %.1f seconds, not five retries 0.4 seconds apart' % elapsed)
    check(out.startswith('target: %s (folder)\napply: 0 applied, 1 failed\n' % root) and 'every applied row' not in out
          and out.count('target:') == 1, 'the engine in use: stdout %r' % out[:300])
    check(file_bytes(eng, script) == v1 and eng.read_lock(root + '/fleet/lock.tsv')['skills-resync'].commit == c1
          and self_scratch(ctx) == [] and work_entries(eng, root) == [] and not os.path.lexists(eng.fs(root + '/.fleet-lock')),
          'a refused move-aside changed the engine, the lock or the work area')


def t_verify_engine(ctx):
    # §7 and §5.4: --verify-engine exits 0 for an identical row and for one with an update pending;
    # each failure prints its reason on stderr and exits 1: no row, not installed, a state in
    # BLOCKED or REFRESH, an edited copy, a patch, a regime drift, an off-ref commit, and (P11) a
    # user target whose skills-resync row has no lock line or names another repository. The user
    # target is not compared with itself.
    eng = ctx.eng
    root, repo, c1, c2 = engine_world(ctx, 've')
    env = {'SKILLS_RESYNC_CACHE': ctx.path('ve/cache')}
    head_line = 'target: %s (folder)\n' % root
    script, skill = root + '/skills/skills-resync/scripts/resync.py', root + '/skills/skills-resync/SKILL.md'

    def verify(label, reason=None, **over):
        rc, out, err = ctx.run('--verify-engine', '--target', root, env=dict(env, **over))
        check(rc == (1 if reason else 0) and out == head_line + ('' if reason else 'verify-engine: ok\n')
              and err == ('verify-engine: %s\n' % reason if reason else ''),
              '%s: exit %d, stdout %r, stderr %r' % (label, rc, out, err))

    def adopt(commit):
        rc, out, err = ctx.run('--adopt', 'skills-resync', '--at', commit, '--target', root, env=env)
        check(rc == 0, 'fixture: --adopt at %s failed: %r %r' % (commit[:12], out, err))

    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c2)
    adopt(c2)
    verify('an identical row')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c1)
    adopt(c1)
    verify('a row with an update pending')
    # The update hides no regime change: the state is update-available with the flag and without it.
    copy = file_bytes(eng, skill)
    put(eng, skill, eng.set_flag(copy, not eng.regime_flag(copy)))
    verify('an update pending and another regime', 'the regime differs from the declared regime')
    put(eng, skill, copy)
    # A copy equal to another on-ref commit's tree, with the lock naming c1: adoptable, the state
    # of a row whose kept copy was resolved at step 6 (§9). The live copy is not the locked tree.
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c2)
    verify('an adoptable row with a lock line', 'the live copy differs from the locked tree')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c1)
    v1 = file_bytes(eng, script)
    put(eng, script, v1 + b'# edit\n')
    verify('an edited row', 'the live copy differs from the locked tree')
    rc, out, err = ctx.run('--snapshot', 'skills-resync', '--target', root, env=env)
    check(rc == 0 and '  skills-resync: patch written' in out, 'fixture: --snapshot of the edit failed: %r %r' % (out, err))
    verify('a row with a patch', 'the row has a patch')
    eng.rm_f(root + '/fleet/patches/skills-resync.patch')
    put(eng, script, v1)
    verify('the row restored')
    # An off-ref commit: one a side branch holds; the lock names it by hand, since --adopt refuses it.
    git_text(ctx, repo, 'checkout', '-q', '-b', 'side')
    commit_files(ctx, 've/repo', {'skills/skills-resync/SKILL.md': file_bytes(eng, skill) + b'side\n'}, 'side')
    c_side = head(ctx, repo, 'side')
    git_text(ctx, repo, 'checkout', '-q', 'main')
    check(refresh_world(ctx, 've', root) == 0, 'the --refresh that fetches the side branch failed')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c_side)
    write_lock(ctx, root, lock_text(ctx, 've', [('skills-resync', 'skills/skills-resync', 'skills/skills-resync', c_side)]))
    verify('an off-ref row', 'the locked commit is off-ref')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c1)
    adopt(c1)
    verify('the row back at v1')
    manifest = file_bytes(eng, root + '/fleet/manifest.tsv')
    put(eng, root + '/fleet/manifest.tsv', manifest + b'# note\n')
    verify('a stale resolution', 'state refresh-needed')
    put(eng, root + '/fleet/manifest.tsv', manifest)
    verify('the manifest restored')
    eng.rmtree(root + '/skills/skills-resync')
    verify('a missing copy', 'not installed')
    write_lock(ctx, root, '')
    verify('a row with no lock line and no copy', 'not installed')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c1)
    adopt(c1)
    verify('the row back at v1 again')
    # The copy at a dest the manifest no longer names and the lock line still names, nothing at
    # the row's dest: moved.
    old = root + '/skills/skills-resync-old'
    check(eng.rename_retry(root + '/skills/skills-resync', old) is None, 'fixture: the copy could not move aside')
    write_lock(ctx, root, lock_text(ctx, 've', [('skills-resync', 'skills/skills-resync-old', 'skills/skills-resync', c1)]))
    verify('a moved row whose dest is absent', 'not installed')
    check(eng.rename_retry(old, root + '/skills/skills-resync') is None, 'fixture: the copy could not move back')
    adopt(c1)
    verify('the row back at its dest')
    # P6: an upstream that only drops the regime line (the declared regime of an upstream row is
    # the newest tree's) is a regime drift.
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c2)
    adopt(c2)
    commit_files(ctx, 've/repo', {'skills/skills-resync/SKILL.md': eng.drop_flag(file_bytes(eng, skill))}, 'regime only')
    check(refresh_world(ctx, 've', root) == 0, 'the --refresh after the regime-only commit failed')
    verify('a regime drift', 'the regime differs from the declared regime')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', head(ctx, repo, 'main'))
    verify('the row at the newest')
    # The regime item gave the copy the flag of the newest commit, and the lock line still names the
    # commit before it: another update that is pending then changes nothing in that.
    c3 = head(ctx, repo, 'main')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c2)
    put(eng, skill, eng.drop_flag(file_bytes(eng, skill)))
    commit_files(ctx, 've/repo', {'skills/skills-resync/new.md': b'new\n'}, 'v4')
    check(refresh_world(ctx, 've', root) == 0, 'the --refresh after v4 failed')
    verify('an update pending after a regime item')
    install(ctx, 've', root, 'skills/skills-resync', 'skills/skills-resync', c3)
    put(eng, root + '/skills/skills-resync/new.md', b'new\n')
    adopt(head(ctx, repo, 'main'))
    verify('the row at v4')
    # P11: the user target's skills-resync row, compared by repository URL.
    url = eng.canonical_url(repo)
    user = ctx.path('ve/user')
    user_row = 'skills-resync\tgit+https://example.invalid/u/r@main\tskills/skills-resync\t-\n'
    user_line = 'skills-resync\tskills/skills-resync\t%s\t%s\tskills/skills-resync\t%s\n'
    ctx.target('ve/user', user_row)
    verify('a user row with no lock line', "the user target's skills-resync row has no lock line", CLAUDE_CONFIG_DIR=user)
    ctx.target('ve/user', user_row, lock=user_line % ('https://example.invalid/u/r', c1, '0' * 16))
    verify('a user row with another repository', "the repository differs from the user target's: %s vs https://example.invalid/u/r" % url,
           CLAUDE_CONFIG_DIR=user)
    ctx.target('ve/user', user_row, lock=user_line % (url, c1, '0' * 16))
    verify('a user row with the same repository', CLAUDE_CONFIG_DIR=user)
    ctx.target('ve/user', 'a\tp@m\tskills/a\t-\n', 'm\thttps://x/m\tmain\n')
    verify('a user target without the row', CLAUDE_CONFIG_DIR=user)
    rc, out, err = ctx.run('--verify-engine', '--target', root, env=dict(env, CLAUDE_CONFIG_DIR=root))
    check(rc == 0 and out == 'target: %s (user)\nverify-engine: ok\n' % root and err == '',
          'the user target is compared with itself: exit %d, stdout %r, stderr %r' % (rc, out, err))
    plain = eng.canonical_path(ctx.target('ve/plain', 'a\tp@m\tskills/a\t-\n', 'm\thttps://x/m\tmain\n'))
    rc, out, err = ctx.run('--verify-engine', '--target', plain)
    check(rc == 1 and out == 'target: %s (folder)\n' % plain and err == 'verify-engine: no skills-resync row\n',
          'a target without the row: exit %d, stdout %r, stderr %r' % (rc, out, err))


# --- S3: known targets, --all and the cache prune ------------------------------------------------
def make_starter(ctx, rel: str) -> str:
    return ctx.eng.posix_dirname(ctx.write(rel + '/manifest.tsv', (ctx.eng.FORMAT_LINE + '\n').encode('utf-8')))


def t_known_targets(ctx):
    # §11 and P21: the targets the engine wrote to. A command that held the apply lock records its
    # target, whatever its end; a reading command and a directory that is not a target record
    # nothing.
    eng = ctx.eng
    cache = ctx.path('kt/cache')
    env = {'SKILLS_RESYNC_CACHE': cache}
    starter = make_starter(ctx, 'kt/starter')
    roots = []
    for name in ('b', 'a'):
        rc, out, err = ctx.run('--init', '--from', starter, '--target', ctx.path('kt/' + name), env=env)
        check(rc == 0 and err == '', 'fixture: --init of kt/%s: exit %d, stderr %r' % (name, rc, err))
        roots.insert(0, eng.canonical_path(ctx.path('kt/' + name)))
    a, b = roots
    check(file_bytes(eng, cache + '/targets.tsv') == ('# format 1\n%s\n%s\n' % (a, b)).encode('utf-8'),
          'targets.tsv is not the format line and the sorted roots: %r' % file_bytes(eng, cache + '/targets.tsv'))
    checked = eng.canonical_path(ctx.target('kt/c', ''))
    plain = eng.canonical_path(ctx.mkdir('kt/plain'))
    for argv in (['--check', '--target', checked], ['--clean', '--target', plain]):
        rc, out, err = ctx.run(*argv, env=env)
        check(rc == 0, 'fixture: %s: exit %d, stderr %r' % (argv[0], rc, err))
    check(eng.known_targets(cache) == [a, b], '--check or --clean on no target recorded it: %r' % eng.known_targets(cache))
    rc, out, err = ctx.run('--targets', env=env)
    check((rc, out, err) == (0, '%s\n%s\n' % (a, b), ''), '--targets: exit %d, stdout %r, stderr %r' % (rc, out, err))
    eng.rmtree(b)
    rc, out, err = ctx.run('--targets', env=env)
    check((rc, out, err) == (0, '%s\n%s missing\n' % (a, b), ''), '--targets of a deleted target: %r %r' % (out, err))
    rc, out, err = ctx.run('--forget', b, env=env)
    check(rc == 0 and err == '' and eng.known_targets(cache) == [a], '--forget of a missing target: exit %d, %r' % (rc, err))
    rc, out, err = ctx.run('--forget', b, env=env)
    check((rc, out, err) == (1, '', 'forget: %s is not a known target\n' % b),
          '--forget of an unknown path: exit %d, stdout %r, stderr %r' % (rc, out, err))
    # Another spelling of an existing directory: its canonical form is the line that goes.
    rc, out, err = ctx.run('--forget', ctx.path('kt/plain/../a'), env=env)
    check(rc == 0 and err == '' and eng.known_targets(cache) == [], '--forget of another spelling: exit %d, %r' % (rc, err))

    rows = git_row(ctx, 'kt3', 'a', dest='skills/a') + git_row(ctx, 'kt3', 'b', dest='skills/b')
    root, _repo = fleet_world(ctx, 'kt3', rows)
    check(eng.known_targets(ctx.path('kt3/cache')) == [], '--refresh recorded its target')
    real_rename = eng.rename_retry

    def refusing_rename(src: str, dst: str):
        return 'injected' if src.endswith('/new/b') else real_rename(src, dst)

    pid = apply_id(ctx, 'kt3', root, '--install')
    eng.rename_retry = refusing_rename
    try:
        rc, out, err = apply_run(ctx, 'kt3', root, pid, '--install')
    finally:
        eng.rename_retry = real_rename
    check(rc == 1 and '1 applied, 1 failed' in out, 'fixture: the apply with one failed item: exit %d, %r' % (rc, out))
    check(eng.known_targets(ctx.path('kt3/cache')) == [root], 'an apply with a failed item did not record its target')

    root, _repo, _c1, _c2, _live = update_world(ctx, 'kt4', ['demo'])
    with stopping_after(eng, 4):
        raised, out, err = run_caught(ctx, '--apply', '--plan-id', apply_id(ctx, 'kt4', root), '--target', root,
                                      env={'SKILLS_RESYNC_CACHE': ctx.path('kt4/cache')})
    check(isinstance(raised, eng.Interrupted), 'fixture: the apply was not stopped: %r' % (raised,))
    check(eng.known_targets(ctx.path('kt4/cache')) == [root], 'a stopped apply did not record its target')


def tree_of(eng, root: str) -> list:
    return sorted(eng.slash(os.path.join(d, n))[len(root):] for d, dirs, names in os.walk(root) for n in dirs + names)


def t_no_cache_dir_records_nothing(ctx):
    # P21: with no cache directory the record and the prune are skipped and the command still runs.
    eng = ctx.eng
    env = {'SKILLS_RESYNC_CACHE': None, 'HOME': None, 'USERPROFILE': None, 'LOCALAPPDATA': None,
           'XDG_CACHE_HOME': None, 'TMPDIR': ctx.mkdir('nr/tmp')}
    starter = make_starter(ctx, 'nr/starter')
    ctx.mkdir('nr/t')
    root = eng.canonical_path(ctx.path('nr/t'))
    before = tree_of(eng, ctx.root)
    rc, out, err = ctx.run('--init', '--from', starter, '--target', root, env=env)
    check(rc == 0 and err == '', '--init with no cache directory: exit %d, stderr %r' % (rc, err))
    new = set(tree_of(eng, ctx.root)) - set(before)
    check(new and all(p.startswith('/nr/t/fleet') for p in new),
          '--init with no cache directory wrote outside the target: %r' % sorted(new))
    rc, out, err = ctx.run('--clean', '--target', root, env=env)
    check((rc, out, err) == (0, 'target: %s (folder)\nclean: nothing to remove\n' % root, ''),
          '--clean with no cache directory: exit %d, stdout %r, stderr %r' % (rc, out, err))


def t_all_runs_each_target(ctx):
    # §12: --all runs a reading command once for each known target, in the order of targets.tsv.
    eng = ctx.eng
    cache = ctx.path('al/cache')
    env = {'SKILLS_RESYNC_CACHE': cache}
    a = eng.canonical_path(ctx.target('al/a', 'one\tp@m\tskills/one\t-\n', 'm\thttps://x/m\tmain\n'))
    b = eng.canonical_path(ctx.target('al/b', 'two\tp@m\tskills/two\t-\n', 'm\thttps://x/m\tmain\n'))
    single = []
    for root in (b, a):
        eng.remember_target(cache, root)
        rc, out, err = ctx.run('--status', '--target', root, env=env)
        check(rc == 0 and err == '', 'fixture: --status of %s: exit %d, stderr %r' % (root, rc, err))
        single.insert(0, out)
    rc, out, err = ctx.run('--status', '--all', env=env)
    check((rc, out, err) == (0, single[0] + '\n' + single[1], '') and '\none\t' in out and '\ntwo\t' in out,
          '--status --all: exit %d, stdout %r, stderr %r' % (rc, out, err))
    for cmd in ('--check', '--plan'):
        rc, out, err = ctx.run(cmd, '--all', env=env)
        check(rc == 0 and err == '' and out.startswith('target: %s (folder)\n' % a)
              and '\n\ntarget: %s (folder)\n' % b in out, '%s --all: exit %d, stdout %r, stderr %r' % (cmd, rc, out, err))
    for argv in (['--apply', '--all'], ['--status', '--all', '--target', a], ['--plan', '--all', '--format', 'json']):
        rc, out, err = ctx.run(*argv, env=env)
        check((rc, out, err) == (2, eng.USAGE + '\n', ''), '%r: exit %d, stdout %r, stderr %r' % (argv, rc, out, err))
    # A refused run does not stop the others.
    good = file_bytes(eng, a + '/fleet/manifest.tsv')
    put(eng, a + '/fleet/manifest.tsv', b'# format 9\n')
    rc, out, err = ctx.run('--status', '--all', env=env)
    check(rc == 1 and out == 'target: %s (folder)\n\n' % a + single[1] and err.startswith('resync: %s/fleet/' % a),
          '--status --all with a refused target: exit %d, stdout %r, stderr %r' % (rc, out, err))
    put(eng, a + '/fleet/manifest.tsv', good)
    eng.rmtree(b + '/fleet')
    rc, out, err = ctx.run('--status', '--all', env=env)
    check((rc, out, err) == (0, single[0] + '\ntarget: %s (not a target) - skipped\n' % b, ''),
          '--status --all with a root that is not a target: exit %d, stdout %r, stderr %r' % (rc, out, err))
    eng.rmtree(a)
    rc, out, err = ctx.run('--status', '--all', env=env)
    check((rc, out, err) == (0, 'target: %s (missing) - skipped\n\ntarget: %s (not a target) - skipped\n' % (a, b), ''),
          '--status --all with a missing root: exit %d, stdout %r, stderr %r' % (rc, out, err))


def prune_world(ctx, rel: str, cache_suffix: str) -> None:
    # §5.3 Pruning. Target one uses repository "row" (a repo line of its resolution file) and
    # "locked" (a lock line only); target two, later forgotten, uses "gone".
    eng = ctx.eng
    cache = eng.canonical_path(ctx.mkdir(rel + '/cache'))
    env = {'SKILLS_RESYNC_CACHE': cache + cache_suffix, 'TMPDIR': ctx.mkdir(rel + '/tmp')}
    repos = {n: make_repo(ctx, rel + '/' + n, {'skills/demo/SKILL.md': DEMO}) for n in ('row', 'locked', 'gone', 'busy')}
    urls = {n: eng.canonical_url(p) for n, p in repos.items()}
    dirs = {n: cache + '/repos/' + eng.key12(u) for n, u in urls.items()}
    one, two = (eng.canonical_path(ctx.target(rel + '/' + t, 'demo\tgit+%s@main\tskills/demo\t-\n' % repos[n]))
                for t, n in (('one', 'row'), ('two', 'gone')))
    for root in (one, two):
        rc, out, err = ctx.run('--refresh', '--target', root, env=env)
        check(rc == 0, 'fixture: --refresh of %s: exit %d, stderr %r' % (root, rc, err))
    for n in ('locked', 'busy'):
        check(state_cache(ctx, rel).fetch(urls[n], repos[n])[0] == 'ok', 'fixture: the fetch of %s failed' % n)
    write_lock(ctx, one, lock_text(ctx, rel, [('old', 'skills/old', 'skills/demo', 'a' * 40, urls['locked'], 'b' * 16)]))
    for root in (one, two):
        eng.remember_target(cache, root)
    # The resolution file no longer serves, and its repo lines still count.
    with open(eng.fs(one + '/fleet/manifest.tsv'), 'ab') as fh:
        fh.write(b'# edited\n')
    ctx.write(rel + '/cache/repos/' + eng.key12(urls['busy']) + '.lock', b'')
    ctx.write(rel + '/cache/repos/notes/keep', b'x\n')
    head = 'target: %s (folder)\nclean: nothing to remove\n' % one

    def clean(*argv):
        return ctx.run('--clean', '--target', one, *argv, env=env)

    def present():
        return sorted(n for n, d in dirs.items() if os.path.isdir(eng.fs(d)))

    every = ['busy', 'gone', 'locked', 'row']
    got = clean()
    check(got == (0, head + 'clean: 0 cache repositories removed\n', '') and present() == every,
          'the prune removed a repository of a known target: %r, left %r' % (got, present()))
    rc, out, err = ctx.run('--forget', two, env=env)
    check(rc == 0, 'fixture: --forget: exit %d, stderr %r' % (rc, err))
    got = clean('--dry-run')
    check(got == (0, head + 'clean: 1 cache repositories would remove\n', '') and present() == every,
          '--clean --dry-run of the cache: %r, left %r' % (got, present()))

    # What cannot be read stops the prune, not the rest of --clean.
    for path in (one + '/fleet/lock.tsv', eng.resolution_path(cache, eng.Target(one, 'folder'))):
        good = file_bytes(eng, path)
        put(eng, path, b'no format line\n')
        ctx.write(rel + '/one/fleet/.work-x/state.json', b'{}\n')
        rc, out, err = clean()
        check(rc == 1 and out == 'target: %s (folder)\n%s/fleet/.work-x\nclean: 1 removed\n' % (one, one)
              and err.startswith('clean: cache not pruned - %s: ' % path) and present() == every,
              'a prune with an unreadable %s: exit %d, stdout %r, stderr %r, left %r' % (path, rc, out, err, present()))
        put(eng, path, good)

    # A target that is not yet recorded counts for its own --clean.
    os.remove(eng.fs(cache + '/targets.tsv'))
    loose = next(os.path.join(d, n) for d, _, names in os.walk(eng.fs(dirs['gone'])) for n in names)
    os.chmod(loose, stat.S_IREAD)
    got = clean()
    check(got == (0, head + 'clean: 1 cache repositories removed\n', '') and present() == ['busy', 'locked', 'row'],
          'the prune of a forgotten repository: %r, left %r' % (got, present()))
    check(os.path.isfile(eng.fs(cache + '/repos/notes/keep')), 'the prune removed a directory that is no repository key')
    os.remove(eng.fs(dirs['busy'] + '.lock'))
    got = clean()
    check(got == (0, head + 'clean: 1 cache repositories removed\n', '') and present() == ['locked', 'row'],
          'the prune of a released repository: %r, left %r' % (got, present()))
    check(sorted(n for n in os.listdir(eng.fs(cache + '/repos')) if n.endswith('.lock')) == [],
          'the prune left a fetch lock')


def t_cache_prune(ctx):
    prune_world(ctx, 'cp', '')


def t_d6_prune_trailing_slash_cache(ctx):
    # D6: a trailing slash on the cache directory must not make every repository look unused.
    prune_world(ctx, 'd6', '/')


# --- S3: --migrate from the inventory layout (§17) ---------------------------------------------
def skill_text(name: str, body: str, extra: str = '') -> bytes:
    return ('---\nname: %s\n%s---\n%s\n' % (name, extra, body)).encode('utf-8')


INV_A = [skill_text('a', 'one\ntwo\nthree\na%d' % n) for n in (1, 2, 3)]
INV_B = [skill_text('b', 'b%d' % n) for n in (1, 2, 3)]


def inventory_world(ctx, rel: str = 'iw') -> Tuple[str, str]:
    """An installation of the inventory engine: the upstream repository at <rel>/repo with three
    commits of skills/a and skills/b (each tree of skills/a holds a __pycache__ file); a harness
    repository at <rel>/harness, tagged v1; the starter <rel>/starter with its one row; and the
    target <rel>/t, whose old engine directory holds the inventory (a and b at the baselines of
    the second commit), an empty patches/, RULINGS.md and SKILL.md. The copies of a and b are
    those of the second commit. Returns (target root, repository), canonical."""
    eng = ctx.eng
    base = {}
    for n in range(3):
        files = {'skills/a/SKILL.md': INV_A[n], 'skills/a/__pycache__/m.pyc': b'pyc%d\0' % n,
                 'skills/b/SKILL.md': INV_B[n]}
        if n:
            commit_files(ctx, rel + '/repo', files, 'v%d' % (n + 1))
        else:
            make_repo(ctx, rel + '/repo', files)
        if n == 1:
            for name in ('a', 'b'):
                base[name] = eng.inventory_hash(ctx.path(rel + '/repo/skills/' + name))
                eng.copytree(ctx.path(rel + '/repo/skills/' + name), ctx.mkdir(rel + '/t/skills') + '/' + name)
    repo = eng.canonical_path(ctx.path(rel + '/repo'))
    harness = make_repo(ctx, rel + '/harness', {'skills/skills-resync/SKILL.md': skill_text('skills-resync', 'new')})
    git_text(ctx, harness, 'tag', 'v1')
    ctx.write(rel + '/starter/manifest.tsv', ('# format 1\nskills-resync\tgit+%s@v1\tskills/skills-resync\t-\n'
                                              % harness).encode('utf-8'))
    old = rel + '/t/skills/skills-resync'
    ctx.write(old + '/RULINGS.md', b'# old rulings\n')
    ctx.write(old + '/SKILL.md', skill_text('skills-resync', 'old'))
    ctx.mkdir(old + '/scripts/patches')
    root = eng.canonical_path(ctx.path(rel + '/t'))
    write_inventory(ctx, root, [(n, 'git+%s@main' % repo, 'skills/' + n, base[n]) for n in ('a', 'b')])
    return root, repo


def write_inventory(ctx, root: str, rows) -> None:
    put(ctx.eng, root + '/skills/skills-resync/scripts/inventory.tsv',
        ('# a comment\n' + ''.join('\t'.join(r) + '\n' for r in rows)).encode('utf-8'))


def migrate_env(ctx, rel: str) -> Dict[str, str]:
    return {'SKILLS_RESYNC_CACHE': ctx.path(rel + '/cache'), 'CLAUDE_CONFIG_DIR': ctx.path(rel + '/user')}


def decided(ctx, rel: str, root: str, *marketplaces: str):
    """A Migration of the world <rel> after its decisions (manifest, lock, regime); nothing is
    written in the target."""
    eng = ctx.eng
    engine = eng.Engine(ctx.env(**migrate_env(ctx, rel)), ctx.no_engine)
    m = eng.Migration(engine, eng.Target(root=root, kind='folder'),
                      eng.Args(command='--migrate', from_=ctx.path(rel + '/starter'), marketplace=list(marketplaces)))
    m.read_inputs()
    m.decide()
    return m


def t_migrate_baselines(ctx):
    # §17 steps 4 and 5, P19: the locked commit of each baseline; without one, the URL P19 gives,
    # the commit - and the rebuilt hash, or the baseline as it is.
    eng = ctx.eng
    root, repo = inventory_world(ctx, 'mb')
    c2 = head(ctx, repo, 'HEAD~1')
    base = {n: eng.inventory_hash(root + '/skills/' + n) for n in ('a', 'b')}
    want = {n: eng.tree_hash(root + '/skills/' + n) for n in ('a', 'b')}
    check(base['a'] != want['a'], 'fixture: the ignored file does not tell the two hash rules apart')
    # reb: a baseline of no commit that the live copy, its patch reversed, the regime line dropped, rebuilds.
    old_reb = {'SKILL.md': skill_text('reb', 'one\ntwo\nthree'), '__pycache__/x.pyc': b'x\0'}
    new_reb = dict(old_reb, **{'SKILL.md': skill_text('reb', 'one\nLOCAL\nthree')})
    for name, data in old_reb.items():
        ctx.write('mb/oldreb/' + name, data)
        put(eng, root + '/skills/reb/' + name, new_reb[name])
    put(eng, root + '/skills/reb/SKILL.md', flagged(eng, new_reb['SKILL.md']))
    put(eng, root + '/skills/skills-resync/scripts/patches/reb.patch', patch_of(ctx, 'mb', old_reb, new_reb))
    reb = (eng.inventory_hash(ctx.path('mb/oldreb')), eng.tree_hash(ctx.path('mb/oldreb')))
    # flg: the upstream had the flag and the live copy lost it.
    ctx.write('mb/oldflg/SKILL.md', flagged(eng, INV_B[1]))
    ctx.write('mb/oldflg/__pycache__/x.pyc', b'x\0')
    put(eng, root + '/skills/flg/SKILL.md', INV_B[1])
    put(eng, root + '/skills/flg/__pycache__/x.pyc', b'x\0')
    flg = (eng.inventory_hash(ctx.path('mb/oldflg')), eng.tree_hash(ctx.path('mb/oldflg')))
    for name in ('nosrc', 'dot', 'nocat', 'noent', 'sub'):
        eng.copytree(root + '/skills/a', root + '/skills/' + name)
    cat = eng.canonical_path(catalog_repo(ctx, 'mb/cat', [
        {'name': 'dotp', 'source': './plugins/x'}, {'name': 'relp', 'source': 'plugins/x'},
        {'name': 'subp', 'source': {'source': 'git-subdir', 'url': repo, 'path': './x'}}],
        {'plugins/x/skills/a/SKILL.md': INV_A[0]}))
    ctx.write('mb/relup/SKILL.md', INV_A[0])
    none = ctx.path('mb/absent')
    git = 'git+%s@main' % repo
    write_inventory(ctx, root, [
        ('a', git, 'skills/a', base['a']), ('gone', git, 'skills/b', base['b']),
        ('edited', git, 'skills/b', '0123456789abcdef'), ('reb', git, 'skills/b', reb[0]),
        ('flg', git, 'skills/b', flg[0]), ('new', git, 'skills/b', '-'),
        ('nosrc', 'git+%s@main' % none, 'skills/a', base['a']), ('dot', 'dotp@m', 'skills/a', base['a']),
        ('nocat', 'x@gone', 'skills/a', base['a']), ('noent', 'x@m', 'skills/a', base['a']),
        ('rel', 'relp@m', 'skills/a', eng.inventory_hash(ctx.path('mb/relup'))),
        ('sub', 'subp@m', 'skills/a', base['a'])])
    eng.copytree(root + '/skills/b', root + '/skills/edited')
    m = decided(ctx, 'mb', root, 'm=' + cat, 'gone=' + none)
    lock = {l.name: (l.dest, l.url, l.commit, l.path, l.tree) for l in m.lock}
    for name, line in (
            ('a', (repo, c2, 'skills/a', want['a'])),
            ('gone', (repo, c2, 'skills/b', want['b'])),
            ('edited', (repo, '-', 'skills/b', '0123456789abcdef')),
            ('reb', (repo, '-', 'skills/b', reb[1])), ('flg', (repo, '-', 'skills/b', flg[1])),
            ('nosrc', (eng.canonical_path(none), '-', 'skills/a', want['a'])),
            ('dot', (cat, '-', 'skills/a', want['a'])),
            ('nocat', ('-', '-', 'skills/a', want['a'])), ('noent', ('-', '-', 'skills/a', want['a'])),
            ('rel', (cat, head(ctx, cat, 'main'), 'plugins/x/skills/a', eng.tree_hash(ctx.path('mb/relup')))),
            ('sub', (repo, '-', 'skills/a', want['a']))):
        check(lock.pop(name, None) == ('skills/' + name,) + line,
              'the lock line of %s is not %r: %r' % (name, line, [l for l in m.lock if l.name == name]))
    check(lock == {}, 'a row without a baseline, or a harness row, got a lock line: %r' % (lock,))
    check([r.name for r in m.rows][-1] == 'skills-resync' and len(m.rows) == 13,
          'the manifest is not the inventory rows, then the harness row: %r' % (m.rows,))
    for note in ('nosrc: upstream-missing - no git repository at %s' % none, 'dot: unsafe-upstream - path ./plugins/x %s' % BAD_PATH,
                 'nocat: upstream-missing - catalog repository: no git repository at %s' % none,
                 'noent: upstream-missing - no entry x in the catalog'):
        check(note in m.notes, 'the report does not say %r: %r' % (note, m.notes))
    # A failed fetch (the network) settles nothing for --refresh; here the row gets the line of P19.
    write_inventory(ctx, root, [('a', git, 'skills/a', base['a'])])
    with remote_not_found(eng, repo):
        m = decided(ctx, 'mb', root)
    check([(l.url, l.commit, l.tree) for l in m.lock] == [(repo, '-', want['a'])]
          and 'a: fetch failed - repository not found or no access' in m.notes,
          'a failed fetch did not give the line of P19: %r %r' % (m.lock, m.notes))
    # A version whose tree §5.2 refuses is skipped, and the search goes on to an older one.
    sha = blob_sha(ctx, repo, INV_A[0])
    bad = mktree(ctx, repo, '100644 blob %s\tSKILL.md' % sha, '120000 blob %s\tlink' % sha)
    top = mktree(ctx, repo, '040000 tree %s\tskills' % mktree(ctx, repo, '040000 tree %s\ta' % bad))
    git_text(ctx, repo, 'update-ref', 'refs/heads/main', git_text(ctx, repo, 'commit-tree', top, '-p', 'main', '-m', 'bad'))
    m = decided(ctx, 'mb', root)
    check([(l.commit, l.tree) for l in m.lock] == [(c2, want['a'])],
          'an unsafe commit stopped the search of the baseline: %r' % (m.lock,))


def t_migrate_regime(ctx):
    # §17 step 6: the regime of the live copy against that of the upstream at the locked commit,
    # or of the newest upstream when no commit was found.
    eng = ctx.eng
    root, repo = inventory_world(ctx, 'mr')
    plain, on = INV_B[1], flagged(eng, INV_B[1])
    commit_files(ctx, 'mr/repo', {'skills/p/SKILL.md': plain, 'skills/f/SKILL.md': on}, 'v4')
    base = {p: eng.inventory_hash(ctx.path('mr/repo/skills/' + p)) for p in ('p', 'f')}
    # The newest p has the flag: a row locked at v4 is compared with v4, a row with no commit with this.
    commit_files(ctx, 'mr/repo', {'skills/p/SKILL.md': on}, 'v5')
    git, lost = 'git+%s@main' % repo, 'f' * 16
    rows = [('sl', git, 'skills/p', base['p']), ('au', git, 'skills/f', base['f']),
            ('same', git, 'skills/p', base['p']), ('both', git, 'skills/f', base['f']),
            ('newest', git, 'skills/p', lost), ('away', git, 'skills/p', base['p']),
            ('bad', git, 'skills/b', lost), ('ref', git, 'skills/p', base['p'], '../references')]
    live = {'sl': on, 'au': plain, 'same': plain, 'both': on, 'newest': plain, 'bad': on}
    for name, data in live.items():
        put(eng, root + '/skills/%s/SKILL.md' % name, data)
    put(eng, root + '/references/SKILL.md', on)
    write_inventory(ctx, root, rows)
    real = eng.Cache.read_tree

    def unreadable(self, url, commit, path):
        if path == 'skills/b':
            raise eng.UnsafeTree('injected')
        return real(self, url, commit, path)

    eng.Cache.read_tree = unreadable
    try:
        m = decided(ctx, 'mr', root)
    finally:
        eng.Cache.read_tree = real
    got = {r.name: r.regime for r in m.rows}
    check(got == {'sl': 'slash', 'au': 'auto', 'same': 'upstream', 'both': 'upstream', 'newest': 'auto',
                  'away': 'upstream', 'bad': 'upstream', 'ref': 'upstream', 'skills-resync': 'upstream'},
          'the regimes are wrong: %r' % (got,))
    named = [n for n in m.notes if 'regime' in n]
    check(named == ['away: regime not compared - the live copy is absent',
                    'bad: regime not compared - the upstream SKILL.md cannot be read'],
          'the report does not name the rows whose regime was not compared: %r' % (m.notes,))
    check([r.dest for r in m.rows if r.name == 'ref'] == ['references'], 'the dest ../references did not become references')


def migrate_run(ctx, rel: str, root: str, *argv: str, env: Optional[Mapping[str, str]] = None) -> Tuple[int, str, str]:
    """--migrate of the world <rel> from its starter, through cli()."""
    return ctx.run('--migrate', '--target', root, '--from', ctx.path(rel + '/starter'), *argv,
                   env=dict(migrate_env(ctx, rel), **(env or {})))


def disk(eng, path: str) -> list:
    return eng.read_disk(path) if os.path.lexists(eng.fs(path)) else []


def t_migrate_full(ctx):
    # §17, the whole run: the fleet files, the old engine under legacy/, the report; then the next
    # plan needs no --refresh and shows the harness row, and --clean keeps legacy/.
    eng = ctx.eng
    root, repo = inventory_world(ctx, 'mf')
    commit_files(ctx, 'mf/repo', {'references/r.md': b'ref\n'}, 'v4')
    put(eng, root + '/references/r.md', b'ref\n')
    git, old = 'git+%s@main' % repo, root + '/skills/skills-resync'
    cat = catalog_repo(ctx, 'mf/cat', [{'name': 'p', 'source': 'plugins/p'}],
                       {'plugins/p/skills/c/SKILL.md': skill_text('c', 'c')})
    base = {n: eng.inventory_hash(root + '/skills/' + n) for n in ('a', 'b')}
    write_inventory(ctx, root, [('a', git, 'skills/a', base['a']), ('b', git, 'skills/b', base['b'], ''),
                                ('refs', git, 'references', eng.inventory_hash(root + '/references'), '../references'),
                                ('c', 'p@m', 'skills/c', '-')])
    put(eng, old + '/scripts/patches/b.patch', b'a patch\n')
    put(eng, old + '/scripts/patches/note.txt', b'not a patch\n')
    harness = file_bytes(eng, ctx.path('mf/starter/manifest.tsv')).decode('utf-8')
    ctx.write('mf/starter/manifest.tsv', (harness + 'A\tgit+%s@v1\tskills/x\tskills/other\n' % ctx.path('mf/harness')
                                          + 'doc\tgit+%s@v1\tskills/x\treferences/doc.md\n' % ctx.path('mf/harness')).encode('utf-8'))
    ctx.write('mf/starter/marketplaces.tsv', b'm\thttps://starter.example/m\tmain\nother\thttps://x/o\tdev\n')
    before = disk(eng, old)
    rc, out, err = migrate_run(ctx, 'mf', root, '--marketplace', 'm=' + cat)
    c2, tip = head(ctx, repo, 'HEAD~2'), head(ctx, repo, 'main')
    legacy = root + '/fleet/legacy/skills-resync'
    check((rc, err) == (0, '') and out == (
        'target: %s (folder)\nmigrate: a %s upstream\nmigrate: b %s upstream\nmigrate: refs %s upstream\n'
        'migrate: c - upstream\nmigrate: skills-resync - upstream\n'
        'migrate: c: regime not compared - the live copy is absent\n'
        'migrate: A left out - the inventory has a row with this name or dest\n'
        'migrate: doc left out - the inventory has a row with this name or dest\n'
        'migrate: copy the rulings from %s/RULINGS.md and the L-flag index of %s/SKILL.md into fleet/RULINGS.md by hand\n'
        % (root, c2[:7], c2[:7], tip[:7], legacy, legacy)), '--migrate: exit %d, stdout:\n%s\nstderr:\n%s' % (rc, out, err))
    row = harness.split('\n')[1]
    for name, want in (('manifest.tsv', '# format 1\na\t%s\tskills/a\t-\nb\t%s\tskills/b\t-\n'
                        'refs\t%s\treferences\treferences\nc\tp@m\tskills/c\t-\n%s\n' % (git, git, git, row)),
                       ('marketplaces.tsv', 'm\t%s\nother\thttps://x/o\tdev\n' % cat),
                       ('patches/b.patch', 'a patch\n'), ('.gitignore', '.work-*\n.kept-*\nlegacy/\n'),
                       ('.gitattributes', '* -text\n')):
        got = file_bytes(eng, root + '/fleet/' + name)
        check(got == want.encode('utf-8'), 'fleet/%s is wrong: %r' % (name, got))
    check(sorted(os.listdir(eng.fs(root + '/fleet'))) == ['.gitattributes', '.gitignore', 'legacy', 'lock.tsv',
                                                           'manifest.tsv', 'marketplaces.tsv', 'patches']
          and os.listdir(eng.fs(root + '/fleet/patches')) == ['b.patch'], 'fleet/ holds an unexpected entry')
    lock = eng.read_lock(root + '/fleet/lock.tsv')
    check(sorted(lock) == ['a', 'b', 'refs'] and lock['refs'].dest == 'references' and lock['a'].commit == c2,
          'lock.tsv is wrong: %r' % (lock,))
    check(before and disk(eng, legacy) == before and not os.path.lexists(eng.fs(old)),
          'the old engine is not complete under legacy/, or is still in skills/')
    check(sorted(os.listdir(eng.fs(root))) == ['fleet', 'references', 'skills'], 'an entry stayed in the root: %r'
          % os.listdir(eng.fs(root)))
    check(eng.known_targets(ctx.path('mf/cache')) == [root], '--migrate did not record its target')
    rm = root + '/fleet/patches/b.patch'
    eng.rm_f(rm)
    s = states(state_checker(ctx, 'mf', root))
    check({n: v.state for n, v in s.items()} == {'a': 'update-available', 'b': 'update-available', 'refs': 'identical',
                                               'c': 'not-installed', 'skills-resync': 'not-installed'},
          'the states after --migrate are wrong: %r' % {n: (v.state, v.detail) for n, v in s.items()})
    plan = plan_json(ctx, 'mf', root, '--install')
    check(item_of(plan, 'skills-resync')['action'] == 'install' and plan['blockers'] == [],
          'the next install plan does not show the harness row: %r' % (plan,))
    rc, out, err = ctx.run('--clean', '--target', root, env=migrate_env(ctx, 'mf'))
    check(rc == 0 and 'clean: legacy %s/fleet/legacy - ' % root in out and disk(eng, legacy) == before,
          '--clean does not list and keep legacy/: exit %d, %r %r' % (rc, out, err))


def t_migrate_refusals(ctx):
    # §17 step 1 and P15: every refusal is one message, and leaves the root as it was.
    eng = ctx.eng
    root, repo = inventory_world(ctx, 'mx')
    old = root + '/skills/skills-resync'
    git, inv = 'git+%s@main' % repo, old + '/scripts/inventory.tsv'

    def refused(want: str, label: str, *argv: str, env: Optional[Mapping[str, str]] = None) -> None:
        before = tree_of(eng, root)
        rc, out, err = migrate_run(ctx, 'mx', root, *argv, env=env)
        check((rc, out, err) == (1, 'target: %s (folder)\n' % root, want + '\n'),
              '%s: exit %d, stdout %r, stderr %r' % (label, rc, out, err))
        check(tree_of(eng, root) == before, '%s: the refusal changed the root' % label)

    ctx.mkdir('mx/t/fleet')
    refused('migrate: %s/fleet exists' % root, 'fleet/ exists')
    eng.rmtree(root + '/fleet')
    for name in ('.skills-resync-kept-x', '.skills-resync-work-x', '.skills-resync.lock'):
        ctx.mkdir('mx/t/' + name)
        refused('migrate: %s/%s exists - resolve it with the old engine first' % (root, name), name)
        eng.rmtree(root + '/' + name)
    ctx.mkdir('mx/t/fleet.new-1/legacy')
    refused('migrate: an earlier migration stopped after it moved the old engine - move %s/fleet.new-1/legacy/skills-resync '
            'back to %s, delete %s/fleet.new-1, and run --migrate again' % (root, old, root), 'a fleet.new-* with legacy/')
    eng.rmtree(root + '/fleet.new-1')
    saved = ctx.no_engine
    ctx.no_engine = old + '/scripts'
    try:
        refused('migrate: run the new engine from outside %s' % old, 'the running engine inside the old one (P15)')
    finally:
        ctx.no_engine = saved
    good = file_bytes(eng, inv)
    write_inventory(ctx, root, [('a', 'p@m', 'skills/a', '-'), ('b', 'p@n', 'skills/b', '-')])
    # The starter's table does not stand in for the argument.
    ctx.write('mx/starter/marketplaces.tsv', b'm\thttps://x/m\n')
    refused('migrate: no --marketplace <name>=<url> for m, n', 'marketplaces without a URL')
    refused('migrate: no --marketplace <name>=<url> for m', 'one marketplace without a URL', '--marketplace', 'n=https://x/n')
    for value in ('m', '=u', 'm=', 'm=a\tb', '#m=u'):
        refused('migrate: --marketplace takes <name>=<url>, not %r' % value, 'a bad --marketplace', '--marketplace', value)
    refused('migrate: --marketplace gives m twice', 'a name given twice', '--marketplace', 'm=u', '--marketplace', 'm=v')
    # Bad data names its file and line, never a traceback (D1).
    for line, text in (('a\tp@m\tskills/a', 'an inventory line holds a name, a source, a path, a baseline and an optional '
                        'dest, separated by tabs'),
                       ('a\t%s\tskills/a\t-\t../../x' % git, 'dest is not skills/<x>, agents/<x>.md, rules/<x>.md or references/...'),
                       ('a\t%s\t../a\t-' % git, 'path is not relative, or a segment is empty, "." or ".."')):
        put(eng, inv, ('# c\n%s\n' % line).encode('utf-8'))
        refused('resync: %s: line 2: %s' % (inv, text), 'a malformed inventory line')
    put(eng, inv, b'\xff\n')
    refused('resync: %s: line 1: not UTF-8' % inv, 'an inventory that is not UTF-8')
    # A catalog is third-party data: a name that is no string is no entry, and a URL that no
    # process can be given settles its own row, as each source that the engine cannot fetch.
    cat = catalog_repo(ctx, 'mx/cat', [{'name': ['p'], 'source': 'plugins/p'},
                                       {'name': 'q', 'source': {'source': 'url', 'url': 'https://x/a\0b'}}])
    write_inventory(ctx, root, [('a', 'q@m', 'skills/a', '-')])
    before = tree_of(eng, root)
    notes = decided(ctx, 'mx', root, 'm=' + cat).notes
    check(notes[:1] == ['a: unsupported-source - the address of the repository is not usable'],
          'a catalog with unusable data: %r' % (notes,))

    def no_value(real):
        def write(path, lines):
            raise ValueError('embedded null byte')
        return write

    with patched(eng, 'write_lock', no_value):
        rc, out, err = migrate_run(ctx, 'mx', root, '--marketplace', 'm=' + cat)
    check(rc == 1 and err == 'migrate: embedded null byte\n' and tree_of(eng, root) == before,
          'a value that cannot be written: exit %d, stdout %r, stderr %r' % (rc, out, err))
    os.remove(eng.fs(inv))
    refused('migrate: no inventory at %s' % inv, 'no inventory')
    put(eng, inv, good)
    eng.rmtree(root + '/skills/a')
    if directory_link(eng, ctx.mkdir('mx/elsewhere'), root + '/skills/a'):
        refused('resync: %s: line 2: dest skills/a is a symbolic link or a junction' % inv, 'a live copy that is a link')
    eng.rmtree(root + '/skills/a')
    absent = ctx.path('mx/absent')
    refused('migrate: no patches directory at %s' % eng.canonical_path(absent), 'a --patches that is absent', '--patches', absent)
    manifest = eng.canonical_path(ctx.path('mx/starter')) + '/manifest.tsv'
    starter = file_bytes(eng, manifest)
    put(eng, manifest, starter + b'z\tp@zz\tskills/z\t-\n')
    refused('resync: %s: line 3: marketplace zz is not in marketplaces.tsv' % manifest, 'a starter row with an unknown marketplace')
    os.remove(eng.fs(manifest))
    refused('migrate: %s has no manifest.tsv' % eng.posix_dirname(manifest), 'a starter without a manifest')
    put(eng, manifest, starter)
    rc, out, _ = ctx.run('--migrate', '--target', root)
    check(rc == 2 and out == eng.USAGE + '\n', '--migrate without --from is not wrong usage: exit %d' % rc)
    ctx.mkdir('mx/t/.fleet-lock')
    rc, _, err = migrate_run(ctx, 'mx', root)
    check(rc == 1 and err.startswith('resync: apply lock is held - '), 'a held lock did not refuse --migrate: %d %r' % (rc, err))


@contextlib.contextmanager
def renames(eng, hook):
    """rename_retry replaced by hook(real, src, dst)."""
    real = eng.rename_retry
    eng.rename_retry = lambda src, dst: hook(real, src, dst)
    try:
        yield
    finally:
        eng.rename_retry = real


def t_migrate_interrupted(ctx):
    # §17 steps 1, 3 and 8: before the move of the old engine a stop or a failure leaves the
    # installation as it was; after it, the fleet.new-* that holds the engine stays, and the next
    # --migrate gives the steps back.
    eng = ctx.eng
    root, _repo = inventory_world(ctx, 'mi')
    old = root + '/skills/skills-resync'
    before, engine = tree_of(eng, root), disk(eng, old)
    argv = ('--migrate', '--target', root, '--from', ctx.path('mi/starter'))
    env = migrate_env(ctx, 'mi')

    def at(dst_end: str, moved: bool):
        def hook(real, src, dst):
            if dst.endswith(dst_end):
                if moved:
                    check(real(src, dst) is None, 'fixture: the rename failed')
                raise eng.Interrupted(143)
            return real(src, dst)
        return hook

    def steps(new: str) -> str:
        return 'move %s/legacy/skills-resync back to %s, delete %s, and run --migrate again' % (new, old, new)

    with renames(eng, at('/legacy/skills-resync', False)):
        raised, out, err = run_caught(ctx, *argv, env=env)
    check(isinstance(raised, eng.Interrupted) and tree_of(eng, root) == before,
          'a stop before the move changed the root: %r %r' % (raised, tree_of(eng, root)))
    # A failure before the move: the move itself refused, and a write that fails.
    with renames(eng, lambda real, src, dst: 'injected'):
        rc, out, err = migrate_run(ctx, 'mi', root)
    check(rc == 1 and err == 'migrate: could not move the old engine aside (in use?), nothing changed - injected\n'
          and tree_of(eng, root) == before, 'a refused move: exit %d, %r' % (rc, err))
    real_write = eng.write_resolution

    def failing(*_args):
        raise OSError(28, 'No space left on device', eng.fs(root + '/x'))

    eng.write_resolution = failing
    try:
        rc, out, err = migrate_run(ctx, 'mi', root)
    finally:
        eng.write_resolution = real_write
    check(rc == 1 and err == 'migrate: %s/x: No space left on device\n' % root and tree_of(eng, root) == before,
          'an I/O failure before the move: exit %d, %r' % (rc, err))
    # After the move: a signal the moment the rename ends, a signal and a failure at the last rename.
    for label, hook in (('at the end of the move', at('/legacy/skills-resync', True)), ('at the last rename', at('/fleet', False)),
                        ('a failed last rename', lambda real, src, dst: 'injected' if dst.endswith('/fleet') else real(src, dst))):
        with renames(eng, hook):
            raised, out, err = run_caught(ctx, *argv, env=env)
        news = [n for n in os.listdir(eng.fs(root)) if n.startswith('fleet.new-')]
        check(len(news) == 1 and not os.path.lexists(eng.fs(root + '/fleet')) and not os.path.lexists(eng.fs(old)),
              '%s: the root holds %r' % (label, os.listdir(eng.fs(root))))
        new = root + '/' + news[0]
        check(disk(eng, new + '/legacy/skills-resync') == engine, '%s: the old engine is not complete' % label)
        if raised is None:
            check(err == 'migrate: injected - the old engine is already moved: %s\n' % steps(new), '%s: %r' % (label, err))
        else:
            check(isinstance(raised, eng.Interrupted), '%s: %r' % (label, raised))
        rc, out, err = ctx.run('--clean', '--target', root, env=env)
        check(rc == 0 and 'KEPT %s' % new in out and disk(eng, new + '/legacy/skills-resync') == engine,
              '%s: --clean did not keep the old engine: %r' % (label, out))
        rc, out, err = migrate_run(ctx, 'mi', root)
        check(rc == 1 and err == 'migrate: an earlier migration stopped after it moved the old engine - %s\n' % steps(new),
              '%s: the next --migrate: exit %d, %r' % (label, rc, err))
        check(eng.rename_retry(new + '/legacy/skills-resync', old) is None, 'fixture: the engine did not move back')
        eng.rmtree(new)
        check(tree_of(eng, root) == before, '%s: the steps do not give the installation back' % label)
    # A killed run leaves a fleet.new-* without legacy/: --clean removes it, and --migrate succeeds.
    ctx.write('mi/t/fleet.new-dead/manifest.tsv', b'# format 1\n')
    rc, out, err = ctx.run('--clean', '--target', root, env=env)
    check(rc == 0 and tree_of(eng, root) == before, 'fixture: --clean left the dead fleet.new-*: %r' % out)
    rc, out, err = migrate_run(ctx, 'mi', root)
    check(rc == 0 and err == '' and disk(eng, root + '/fleet/legacy/skills-resync') == engine,
          'a later --migrate failed: exit %d, %r %r' % (rc, out, err))


def t_migrate_reads_inventory_vars(ctx):
    # §17 and ADR-009: INVENTORY and PATCHES are the defaults of --inventory and --patches, which
    # win over them; every other command stops on the two.
    eng = ctx.eng
    root, repo = inventory_world(ctx, 'mv2')
    row = 'v\tgit+%s@main\tskills/a\t-\n' % repo
    inv = ctx.write('mv2/away/inv.tsv', row.encode('utf-8'))
    ctx.write('mv2/away/patches/v.patch', b'p\n')
    env = {'INVENTORY': inv, 'PATCHES': ctx.path('mv2/away/patches')}
    for cmd, (least, _most, _flags, _valued) in eng.COMMANDS.items():
        if cmd in ('--migrate', '--help'):
            continue
        argv = [cmd] + ['x'] * least
        for opt in eng.REQUIRED_OPTIONS.get(cmd, ()):
            argv += [opt, 'x']
        rc, out, err = ctx.run(*argv, '--target', root, env=env)
        check(rc == 1 and out == '' and err.startswith('resync: INVENTORY is set - '),
              '%s did not stop on INVENTORY: exit %d, %r' % (cmd, rc, err))
    other = ctx.write('mv2/opt/inv.tsv', row.replace('v\t', 'o\t', 1).encode('utf-8'))
    opts = ('--inventory', other, '--patches', ctx.mkdir('mv2/opt/patches'))
    for argv, names, patches in ((opts, ['o', 'skills-resync'], []), ((), ['v', 'skills-resync'], ['v.patch'])):
        rc, out, err = migrate_run(ctx, 'mv2', root, *argv, env=env)
        check(rc == 0 and err == '', '--migrate with the variables set: exit %d, %r' % (rc, err))
        check([r.name for r in eng.parse_manifest(root + '/fleet/manifest.tsv')] == names
              and os.listdir(eng.fs(root + '/fleet/patches')) == patches,
              'the inventory and patches read are not %r %r:\n%s' % (names, patches, out))
        check(eng.rename_retry(root + '/fleet/legacy/skills-resync', root + '/skills/skills-resync') is None,
              'fixture: the old engine did not move back')
        eng.rmtree(root + '/fleet')


FIXTURES = [
    t_tree_hash,
    t_path_helpers,
    t_rename_refuses_existing,
    t_cmd_launcher,
    t_sh_launcher,
    t_fleet_file_rules,
    t_manifest_refusals,
    t_lock_roundtrip,
    t_lock_refusals,
    t_move_from_a_link,
    t_tree_hash_rules,
    t_regime_line,
    t_d3_one_fence_rule,
    t_usage_exit_codes,
    t_select_target,
    t_target_canonical_case,
    t_target_line_choice,
    t_moved_variables,
    t_manifest_unknown_marketplace,
    t_links_refused,
    t_d4_crlf_fleet_files,
    t_lock_holder,
    t_d2_lock_holder_eperm,
    t_d12_missing_root_not_held,
    t_rename_retry_windows,
    t_clean_entries,
    t_d7_clean_ignores_plugin_cache,
    t_init_from_starter,
    t_init_refuses_links,
    t_canonical_url,
    t_source_url_is_never_an_option,
    t_git_ignores_ambient_repository,
    t_cache_fetch_and_resolve,
    t_fetch_address,
    t_cache_interrupted_fetch,
    t_fetch_lock_two_processes,
    t_read_tree_unsafe,
    t_refresh_source_kinds,
    t_refresh_definite_and_failed,
    t_catalog_plugin_root,
    t_resolution_counts,
    t_no_cache_directory,
    t_d1_bad_input_no_traceback,
    t_d1_bad_catalog_values,
    t_d1_no_traceback_from_the_machine,
    t_states_install,
    t_states_ok,
    t_states_update,
    t_states_merge,
    t_state_crlf_live_copy,
    t_replay_inside_git_repo,
    t_merge_three_way,
    t_states_adopt_move,
    t_states_trust,
    t_states_blocked,
    t_states_dash_commit,
    t_regime_of_an_unknown_commit,
    t_patch_stale_names_the_loss,
    t_unknown_commit_says_adopt,
    t_patched_row_with_posix_names,
    t_live_copy_with_links,
    t_unreadable_directory_is_named,
    t_patch_with_symlink_refused,
    t_lock_path_names_no_file_elsewhere,
    t_install_at_the_locked_path,
    t_state_stale_resolution,
    t_check_output,
    t_d5_unmapped_space_name,
    t_status_output,
    t_status_cli_targets,
    t_snapshot_dir_and_file_row,
    t_adopt_at,
    t_drop_commit,
    t_diff_live_vs_locked,
    t_lock_writers_hold_the_lock,
    t_lint_dead_references,
    t_lint_union,
    t_lint_long_path_linter,
    t_d11_lint_stdout_lf,
    t_shadow_report,
    t_plan_actions,
    t_plan_held_and_modes,
    t_plan_determinism,
    t_target_inside_git_repo,
    t_plan_id_binds,
    t_plan_id_same_for_case_variant,
    t_plan_holds_stale_rows,
    t_plan_table_and_text,
    t_diff_incoming,
    t_apply_install_from_nothing,
    t_apply_update_with_patch,
    t_plan_merge,
    t_diff_incoming_held,
    t_apply_merge,
    t_apply_no_patch,
    t_apply_refusals,
    t_apply_subset,
    t_apply_long_path,
    t_apply_partial_and_resume,
    t_apply_lock_only_actions,
    t_move_that_cannot_go_back,
    t_apply_stopped_at_each_step,
    t_apply_kept_copy_step3_advice,
    t_apply_sigterm,
    t_apply_failed_then_next,
    t_apply_lock_write_fails,
    t_apply_regime,
    t_apply_compares_each_copy,
    t_apply_checks_the_id_under_the_lock,
    t_apply_state_write_fails,
    t_apply_rollback_goes_back_to_step_4,
    t_apply_late_edit,
    t_unreadable_backup_is_kept,
    t_fleet_file_modes,
    t_fleet_write_retry_windows,
    t_apply_discard_failure,
    t_apply_in_use_windows,
    t_apply_rollback_failed,
    t_self_update,
    t_self_update_last_and_skipped,
    t_self_update_no_patch,
    t_kill_tree_goes_on,
    t_modules_hide_nothing,
    t_planted_bytecode_never_runs,
    t_self_update_signal,
    t_self_update_in_use_windows,
    t_verify_engine,
    t_known_targets,
    t_no_cache_dir_records_nothing,
    t_all_runs_each_target,
    t_cache_prune,
    t_d6_prune_trailing_slash_cache,
    t_migrate_baselines,
    t_migrate_regime,
    t_migrate_full,
    t_migrate_refusals,
    t_migrate_interrupted,
    t_migrate_reads_inventory_vars,
]


def run(engine: types.ModuleType) -> int:
    engine = EngineView(engine)
    base = engine.slash(tempfile.mkdtemp(prefix='skills-resync-test-',
                                         dir=engine.temp_root(os.environ)))
    # Every fixture runs under a non-ASCII segment, so an encoding slip anywhere shows up here.
    root = base + '/Nicolò-ñ'
    late = []
    subprocess.run = functools.partial(bounded_run, root, late)
    try:
        # /home, /user, /cache and /tmp are what Ctx.env hands the engine; /no-engine/scripts is
        # the script_dir of Ctx.run, outside every target.
        for d in ('', '/tmp', '/cache', '/home', '/user', '/no-engine/scripts'):
            os.makedirs(engine.fs(root + d), exist_ok=True)
        ctx = Ctx(root, engine)
        for fixture in FIXTURES:
            print('fixture %s' % fixture.__name__, flush=True)    # the last one names the fixture of a hang
            try:
                fixture(ctx)
            finally:
                if late:
                    raise SelfTestFail(late[0])
    except SelfTestFail as e:
        print('self-test FAIL: %s' % e, file=sys.stderr)
        return 1
    except Exception as e:
        # Any other death of a fixture is a failure of the self-test too, named on the last line
        # as every other failure is.
        traceback.print_exc()
        print('self-test FAIL: %s: %s' % (type(e).__name__, e), file=sys.stderr)
        return 1
    finally:
        subprocess.run = plain_run
        try:
            engine.rmtree(base)
        except OSError:
            print('self-test: could not remove %s' % base, file=sys.stderr)
    print('self-test OK')
    return 0
