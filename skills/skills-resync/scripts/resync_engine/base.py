"""Startup, paths, git, directories, processes and text: what every other module stands on."""
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Mapping, Optional, Sequence


# --- startup --------------------------------------------------------------------------------------
class Interrupted(BaseException):
    """A signal turned into an exception, so every finally block runs before the exit."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


STOP_SIGNALS = tuple(getattr(signal, name) for name in ('SIGINT', 'SIGTERM', 'SIGBREAK') if hasattr(signal, name))


def install_signal_handlers() -> None:
    def handler(signum, _frame):
        raise Interrupted(128 + signum)
    for sig in STOP_SIGNALS:
        signal.signal(sig, handler)


def run_to_the_end(cmd: Sequence[str], env: Mapping[str, str]) -> int:
    """The exit code of cmd. A signal does not end the wait: cmd gets it once, cleans up, and then
    Interrupted is raised here. subprocess.run would kill cmd, whose finally blocks then never run
    (§13 rule 13). On POSIX cmd has its own session, so a Ctrl-C reaches it through this process
    alone: a second signal would stop its cleanup. On Windows the console gives it to both."""
    got: List[int] = []
    before = {sig: signal.signal(sig, lambda signum, _frame: got.append(signum)) for sig in STOP_SIGNALS}
    try:
        p = subprocess.Popen(cmd, env=dict(env), start_new_session=os.name != 'nt')
        told = os.name == 'nt'
        while True:
            try:
                code = p.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if got and not told:
                    told = True
                    p.send_signal(got[0])
    finally:
        for sig, handler in before.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
    if got:
        raise Interrupted(128 + got[0])
    return code


def setup_stdio() -> None:
    # Without newline='\n' a Windows console or pipe gets CRLF, and the output is no longer the same
    # bytes on every platform.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding='utf-8', errors='surrogateescape', newline='\n')


# --- paths ----------------------------------------------------------------------------------------
# The engine prints and compares paths in one form. On Windows that form is C:/..., made at every
# boundary; on POSIX a path is never changed, since a backslash is a legal file name character.
def slash(p: str) -> str:
    return p.replace('\\', '/') if os.name == 'nt' else p


# The extended-length form lifts the 260-character limit on Windows. It is only for the file
# operation itself: it is never printed, passed to git, or used as a cwd.
def fs(p: str) -> str:
    if os.name != 'nt':
        return p
    a = os.path.abspath(p)
    if a.startswith('\\\\?\\'):
        return a
    if a.startswith('\\\\'):
        return '\\\\?\\UNC\\' + a[2:]
    return '\\\\?\\' + a


def posix_dirname(p: str) -> str:
    """GNU dirname: C:/skills gives C:, which keeps every path built under it in C:/... form."""
    s = p.rstrip('/')
    if not s:
        return '/' if p else '.'
    if '/' not in s:
        return '.'
    return s[:s.rindex('/')].rstrip('/') or '/'


def temp_root(env: Mapping[str, str]) -> str:
    # On Windows this follows tempfile.gettempdir(), but reads the given environment, so a
    # self-test engine with TMPDIR under its scratch root never sweeps the real temp directory.
    if os.name == 'nt':
        for var in ('TMPDIR', 'TEMP', 'TMP'):
            v = env.get(var)
            if v and os.path.isdir(fs(v)):
                return slash(os.path.abspath(v))
        return slash(tempfile.gettempdir())
    return env.get('TMPDIR') or '/tmp'


def _make_writable_and_retry(func, path, exc):
    if func not in (os.unlink, os.remove, os.rmdir):
        raise exc[1] if isinstance(exc, tuple) else exc
    st = os.lstat(path)
    if not stat.S_ISLNK(st.st_mode):
        os.chmod(path, st.st_mode | stat.S_IWRITE)
    func(path)


def _stat_is_link(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    # A Windows junction is not a symlink to os.path.islink, and rmtree refuses to enter it.
    tag = getattr(st, 'st_reparse_tag', 0)
    return tag != 0 and tag == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', None)


def _is_link_like(p: str) -> bool:
    return _stat_is_link(os.lstat(p))


def rmtree(p: str) -> None:
    """rm -rf: an absent path is fine; raises OSError when anything stays."""
    f = fs(p)
    if not os.path.lexists(f):
        return
    if _is_link_like(f) or not os.path.isdir(f):
        try:
            os.unlink(f)
        except OSError:
            if os.name != 'nt':
                raise
            if os.path.isdir(f):
                os.rmdir(f)
            else:
                os.chmod(f, stat.S_IWRITE)
                os.unlink(f)
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(f, onexc=_make_writable_and_retry)
    else:
        shutil.rmtree(f, onerror=_make_writable_and_retry)
    if os.path.lexists(f):
        raise OSError('could not remove %s' % p)


def rm_f(p: str) -> None:
    """rm -f: an absent path is fine; raises OSError on a directory, as rm -f fails under set -e."""
    if os.path.lexists(fs(p)):
        os.unlink(fs(p))


def copytree(src: str, dst: str, ignore=None) -> None:
    # A file source is copied as the file itself, as cp -r does: a file row whose live path is a
    # directory fails the patch verification. On Windows to make a symbolic link needs a
    # privilege, so a link there becomes what it names. ignore is shutil.copytree's: the names it
    # lists in a directory are not copied.
    if not os.path.isdir(fs(src)):
        shutil.copy2(fs(src), fs(dst))
        return
    shutil.copytree(fs(src), fs(dst), symlinks=(os.name != 'nt'), copy_function=shutil.copy2, ignore=ignore)


def rename_dir(src: str, dst: str) -> Optional[str]:
    # os.rename replaces an empty directory on POSIX and refuses on Windows; testing first gives
    # the same refusal everywhere.
    if os.path.lexists(fs(dst)):
        return 'rename %s -> %s: File exists' % (src, dst)
    try:
        os.rename(fs(src), fs(dst))
    except OSError as e:
        return 'rename %s -> %s: %s' % (src, dst, e.strerror)
    return None


def reason_of(e: Exception) -> str:
    """The reason of an I/O failure: shutil.Error, an OSError of many files, has no strerror."""
    return getattr(e, 'strerror', None) or str(e)


RENAME_RETRIES = 5
RENAME_WAIT = 0.4
# ERROR_ACCESS_DENIED and ERROR_SHARING_VIOLATION: a handle on something inside the directory
# (an antivirus scan, the search indexer) refuses the rename until it closes.
RENAME_RETRY_ERRORS = (5, 32)


def _refused_for_now(e: OSError, attempt: int) -> bool:
    return os.name == 'nt' and getattr(e, 'winerror', None) in RENAME_RETRY_ERRORS and attempt < RENAME_RETRIES


def rename_retry(src: str, dst: str) -> Optional[str]:
    """rename_dir with the retries of §9: on Windows an access or sharing error is tried again
    RENAME_RETRIES times, RENAME_WAIT seconds apart, before it is reported."""
    for attempt in range(RENAME_RETRIES + 1):
        if os.path.lexists(fs(dst)):
            return 'rename %s -> %s: File exists' % (src, dst)
        try:
            os.rename(fs(src), fs(dst))
            return None
        except OSError as e:
            if not _refused_for_now(e, attempt):
                return 'rename %s -> %s: %s' % (src, dst, e.strerror)
            time.sleep(RENAME_WAIT)


def make_scratch(tmp_root: str, label: str = '') -> str:
    """P9: a scratch directory <temp root>/skills-resync-scratch-<pid>-<label><random>, outside
    every target, in slash() form."""
    name = os.path.basename(tempfile.mkdtemp(prefix='skills-resync-scratch-%d-%s' % (os.getpid(), label),
                                             dir=fs(tmp_root)))
    return slash(tmp_root) + '/' + name


# --- git ------------------------------------------------------------------------------------------
GIT_CONFIG = ('-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false', '-c', 'core.longpaths=true',
              '-c', 'color.ui=false', '-c', 'protocol.allow=never',
              '-c', 'protocol.https.allow=always', '-c', 'protocol.ssh.allow=always',
              '-c', 'protocol.file.allow=always')

# The variables that name a repository, from `git rev-parse --local-env-vars`, and GIT_NAMESPACE. A
# hook or a shell can export them, and they win over -C: git would then work on that repository.
GIT_REPOSITORY_VARS = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_IMPLICIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
                       'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_GRAFT_FILE',
                       'GIT_SHALLOW_FILE', 'GIT_REPLACE_REF_BASE', 'GIT_PREFIX', 'GIT_NAMESPACE')

_ssh_command_configured = None  # type: Optional[bool]


def _git_env(env: Optional[Mapping[str, str]]) -> Dict[str, str]:
    return {k: v for k, v in (os.environ if env is None else env).items() if k not in GIT_REPOSITORY_VARS}


def _git_cwd(env: Optional[Mapping[str, str]]) -> str:
    # §13 rule 7: git never runs in the process working directory, which can be inside a target.
    # It runs in the temp root of the given environment, or in the system temp when that root does
    # not exist (on POSIX temp_root returns TMPDIR without a check). Never in fs() form.
    d = temp_root(os.environ if env is None else env)
    return d if os.path.isdir(fs(d)) else tempfile.gettempdir()


def _user_ssh_command_configured(env: Mapping[str, str], cwd: str) -> bool:
    global _ssh_command_configured
    if _ssh_command_configured is None:
        p = subprocess.run(['git'] + list(GIT_CONFIG) + ['config', '--get', 'core.sshCommand'],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_git_env(env), cwd=cwd)
        _ssh_command_configured = bool(p.stdout.strip())
    return _ssh_command_configured


def git(args: Sequence[str], *, stdin: Optional[bytes] = None, capture: bool = False,
        merge_stderr: bool = False, env: Optional[Mapping[str, str]] = None,
        cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    e = _git_env(env)
    e['GIT_TERMINAL_PROMPT'] = '0'
    e['GCM_INTERACTIVE'] = 'never'
    if cwd is None:
        cwd = _git_cwd(env)
    # A prompt would hang a run nobody watches; the user's own ssh setup still wins.
    if 'GIT_SSH_COMMAND' not in e and 'GIT_SSH' not in e and not _user_ssh_command_configured(e, cwd):
        e['GIT_SSH_COMMAND'] = 'ssh -o BatchMode=yes'
    # git writes straight to the inherited descriptors; flushing first keeps our lines and
    # git's in the order of the calls.
    sys.stdout.flush()
    sys.stderr.flush()
    return subprocess.run(['git'] + list(GIT_CONFIG) + list(args), input=stdin,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.STDOUT if merge_stderr else None, env=e, cwd=cwd)


def git_version_ok() -> bool:
    try:
        p = git(['--version'], capture=True)
    except OSError:
        return False
    fields = p.stdout.decode('utf-8', 'replace').split()
    m = re.match(r'(\d+)\.(\d+)', fields[2]) if len(fields) > 2 else None
    if p.returncode != 0 or not m:
        return False
    major, minor = int(m.group(1)), int(m.group(2))
    return major > 2 or (major == 2 and minor >= 30)


# --- directories ----------------------------------------------------------------------------------
def _has_entries(p: str) -> bool:
    """The directory holds at least one entry, or it cannot be listed: a backup/ that is there and
    cannot be read is never taken for an empty one."""
    try:
        with os.scandir(fs(p)) as it:
            return next(it, None) is not None
    except FileNotFoundError:
        return False
    except OSError:
        return True


# --- processes ------------------------------------------------------------------------------------
def _pid_alive_windows(pid: int) -> bool:
    """OpenProcess and GetExitCodeProcess; any failure reads as dead (V5)."""
    import ctypes
    from ctypes import wintypes
    if pid > 0xFFFFFFFF:
        return False
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)    # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def pid_exists(pid: int) -> bool:
    """Whether a process exists on this host. POSIX: os.kill(pid, 0), where EPERM means the
    process exists and belongs to another user (D2). Windows: _pid_alive_windows, never os.kill."""
    if os.name == 'nt':
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


# --- padding --------------------------------------------------------------------------------------
def pad(s: str, width: int) -> str:
    """printf '%-Ns' in the C locale, where the width counts UTF-8 bytes, not characters."""
    return s + ' ' * max(0, width - len(s.encode('utf-8')))


# --- printable text -------------------------------------------------------------------------------
# A control character or a lone surrogate: no file, argument or terminal takes it as it is.
_UNUSABLE_RE = re.compile('[\x00-\x1f\x7f\ud800-\udfff]')


def printable(s: str) -> str:
    """s with every unusable character escaped, for a message or a file."""
    return _UNUSABLE_RE.sub(lambda m: ascii(m.group())[1:-1], s)


# --- canonical paths ------------------------------------------------------------------------------
# A target is named by its canonical real path: links resolved, and on a case-insensitive
# filesystem every segment in the case the filesystem stores, so two spellings of one directory
# compare equal (§13 rule 15).
def _stored_case(parent: str, seg: str) -> str:
    """seg as the parent lists it: itself, else the listed name equal under casefold, else seg
    (an absent name, or a parent that cannot be listed)."""
    try:
        names = os.listdir(fs(parent))
    except OSError:
        return seg
    if seg in names:
        return seg
    low = seg.casefold()
    return next((n for n in names if n.casefold() == low), seg)


def canonical_path(p: str) -> str:
    """The real path of p in slash() form, each segment in the case the filesystem stores."""
    real = slash(os.path.realpath(p))
    drive, rest = os.path.splitdrive(real)
    segs = [s for s in rest.split('/') if s]
    if not segs:
        return real
    cur = drive or '/'
    for seg in segs:
        cur = cur if cur.endswith('/') else cur + '/'
        cur += _stored_case(cur, seg)
    return cur


def case_insensitive(path: str) -> bool:
    """True when the filesystem of path ignores case: the same path with its last segment that
    has a case in swapped case is the same file (os.path.samefile, when both exist)."""
    segs = path.split('/')
    i = len(segs) - 1
    while i >= 0 and segs[i].swapcase() == segs[i]:
        i -= 1
    if i < 0:
        return False
    probe = segs[:i] + [segs[i].swapcase()] + segs[i + 1:]
    try:
        return os.path.samefile(fs(path), fs('/'.join(probe)))
    except OSError:
        return False


def home_dir(env: Mapping[str, str]) -> Optional[str]:
    """The home directory the environment names: USERPROFILE on Windows, HOME elsewhere; None
    when it is unset or empty. os.environ and expanduser are never read (S2 deferred minor)."""
    return env.get('USERPROFILE' if os.name == 'nt' else 'HOME') or None
