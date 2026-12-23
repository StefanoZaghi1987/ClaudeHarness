"""The apply lock of a target, and the copies that a stopped run keeps."""
import fnmatch
import json
import os
import re
import socket
import subprocess
import sys
import time
from typing import List, Optional

from .base import _has_entries, fs, pid_exists, rmtree
from .target import write_fleet_file


# --- apply lock ------------------------------------------------------------------------------------
# The lock tells a running owner from a stopped run by the owner's identity (§12): host, machine
# and PID namespace decide whether the process can be tested at all, then the process start time
# tells a live owner from a reused pid.
def machine_id() -> Optional[str]:
    """The stable id of this machine: /etc/machine-id on Linux, MachineGuid on Windows, the
    hardware UUID on macOS; None where none can be read."""
    if os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography') as key:
                guid = winreg.QueryValueEx(key, 'MachineGuid')[0]
        except OSError:
            return None
        return str(guid).strip() or None
    if sys.platform == 'darwin':
        try:
            p = subprocess.run(['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return None
        m = re.search(r'"IOPlatformUUID" = "([^"]+)"', p.stdout.decode('utf-8', 'replace'))
        return m.group(1) if m else None
    try:
        with open('/etc/machine-id', 'rb') as fh:
            return fh.read().decode('utf-8', 'replace').strip() or None
    except OSError:
        return None


def pid_namespace() -> Optional[int]:
    """The inode of this process's PID namespace where /proc/<pid>/ns exists; None elsewhere."""
    try:
        return os.stat('/proc/self/ns/pid').st_ino
    except OSError:
        return None


def process_start(pid: int) -> Optional[str]:
    """The start time of a process as a string, or None when it cannot be read: field 22 of
    /proc/<pid>/stat on Linux, the creation time from GetProcessTimes on Windows, `ps -o lstart`
    on macOS. One value for one run of a process, so a reused pid reads as another process."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        if pid > 0xFFFFFFFF:
            return None
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)    # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]    # creation, exit, kernel, user
            if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return None
            return '%d' % ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform == 'darwin':
        try:
            p = subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
        except OSError:
            return None
        return p.stdout.decode('utf-8', 'replace').strip() or None
    try:
        with open('/proc/%d/stat' % pid, 'rb') as fh:
            data = fh.read()
        # Field 2 (comm) sits in parentheses and may hold spaces and parentheses: the fields are
        # counted from its closing one, so field 3 is the first after it and field 22 the 20th.
        return data[data.rindex(b')') + 2:].split()[19].decode('ascii')
    except (OSError, ValueError, IndexError, UnicodeDecodeError):
        return None


HELD_MESSAGE = ('apply lock is held - %s\n'
                '  check %s/fleet/.work-* and %s/fleet/.kept-*, then remove %s when no run holds it')


class ApplyLock:
    """The apply lock of §12: <root>/.fleet-lock/ holds owner.json while a command runs. The lock
    is never broken: acquire() reports a holder, and release() removes only a lock this instance
    made."""

    def __init__(self, root: str, engine_hash: str):
        self.root = root
        self.engine_hash = engine_hash
        self.path = root + '/.fleet-lock'
        self.owner_path = self.path + '/owner.json'
        self.owned = False

    def acquire(self) -> Optional[str]:
        """None when the lock is this instance's; else the message: a held lock (§9), a root that
        does not exist (D12), or a lock that could not be made or written."""
        if not os.path.isdir(fs(self.root)):
            return '%s does not exist' % self.root
        try:
            os.mkdir(fs(self.path))
        except FileExistsError:
            return HELD_MESSAGE % (self.describe_holder(), self.root, self.root, self.path)
        except OSError as e:
            return 'could not make the apply lock at %s: %s' % (self.path, e.strerror)
        owner = {'host': socket.gethostname(), 'machine': machine_id(), 'pidns': pid_namespace(),
                 'pid': os.getpid(), 'start': process_start(os.getpid()),
                 'started': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                 'engine': self.engine_hash}
        try:
            # Through a temporary file and a rename, so a reader never sees a half-written owner.
            write_fleet_file(self.owner_path, json.dumps(owner, indent=2).splitlines())
        except OSError as e:
            rmtree(self.path)
            return 'could not write %s: %s' % (self.owner_path, e.strerror)
        except BaseException:
            # A signal during the write: nobody owns this lock yet, so nobody else removes it.
            rmtree(self.path)
            raise
        self.owned = True
        return None

    def release(self) -> None:
        if not self.owned:
            return
        try:
            rmtree(self.path)
        except OSError:
            pass
        self.owned = False

    def describe_holder(self) -> str:
        """running (pid <n>), left by a stopped run, or cannot tell: held by <host> since <time>
        (§12)."""
        try:
            with open(fs(self.owner_path), 'rb') as fh:
                owner = json.loads(fh.read().decode('utf-8'))
            host, started = owner['host'], owner['started']
        except (OSError, ValueError, KeyError, TypeError):
            return 'cannot tell: held by an unknown host since an unknown time'
        # §12: the process is tested only when host, machine and PID namespace are all this
        # process's own. A host or machine the engine cannot read (None), on the owner's side or
        # on this one, is not own; pidns is None where no /proc/<pid>/ns exists (its value there,
        # "where it exists"), so it is compared as it is.
        mine = (socket.gethostname(), machine_id(), pid_namespace())
        theirs = (host, owner.get('machine'), owner.get('pidns'))
        if None in mine[:2] or None in theirs[:2] or theirs != mine:
            return 'cannot tell: held by %s since %s' % (host or 'an unknown host',
                                                         started or 'an unknown time')
        pid, start = owner.get('pid'), owner.get('start')
        if not isinstance(pid, int) or not pid_exists(pid):
            return 'left by a stopped run'
        live = process_start(pid)
        if start is None or live is None:
            return 'cannot tell: held by %s since %s' % (host, started)
        return ('running (pid %d)' % pid) if live == start else 'left by a stopped run'


def _matching_dirs(directory: str, pattern: str) -> List[str]:
    """The names in directory that match the glob pattern, case-sensitively and in code point
    order, directories only (a link is not one); nothing when it cannot be listed."""
    try:
        with os.scandir(fs(directory)) as it:
            return sorted(e.name for e in it if fnmatch.fnmatchcase(e.name, pattern)
                          and e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def kept_copies(root: str) -> List[str]:
    """The kept copies of §12 under a target root, as paths relative to the root, sorted:
    fleet/.kept-*, a fleet/.work-* whose backup/ is not empty, a fleet.new-* that holds legacy/,
    and the inventory engine's .skills-resync-kept-* and .skills-resync-work-*."""
    fleet = root + '/fleet'
    out = ['fleet/' + n for n in _matching_dirs(fleet, '.kept-*')]
    out += ['fleet/' + n for n in _matching_dirs(fleet, '.work-*') if _has_entries(fleet + '/' + n + '/backup')]
    out += [n for n in _matching_dirs(root, 'fleet.new-*') if os.path.isdir(fs(root + '/' + n + '/legacy'))]
    for pattern in ('.skills-resync-kept-*', '.skills-resync-work-*'):
        out += _matching_dirs(root, pattern)
    return sorted(out)


# fleet/.gitignore and fleet/.gitattributes (§12), as write_fleet_file lines.
GIT_FILES = (('.gitignore', ['.work-*', '.kept-*', 'legacy/']), ('.gitattributes', ['* -text']))


def _same_content(path: str, data: bytes) -> bool:
    try:
        with open(fs(path), 'rb') as fh:
            return fh.read() == data
    except OSError:
        return False


def write_fleet_git_files(fleet: str) -> None:
    """The two git files of fleet/, each rewritten only when its content differs."""
    for name, lines in GIT_FILES:
        path = fleet + '/' + name
        if not _same_content(path, ''.join(line + '\n' for line in lines).encode('utf-8')):
            write_fleet_file(path, lines)
