"""The files of fleet/, the choice of the target and the loader of its fleet."""
import hashlib
import os
import re
import stat
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from .base import (
    RENAME_RETRIES, RENAME_WAIT, _UNUSABLE_RE, _is_link_like, _refused_for_now, canonical_path, fs, home_dir,
    posix_dirname, printable, slash)
from .address import _SHA_RE, canonical_url


# --- fleet files -----------------------------------------------------------------------------------
# Every file in fleet/ is read once as bytes, CRLF and LF alike, and written LF only through a
# temporary file and os.replace (§3.2). A defect in the data is a refusal that names the file and
# the line - never a traceback (D1).
class FleetError(Exception):
    """A fleet file is refused: the text is the whole user message."""


FORMAT_LINE = '# format 1'

_FORMAT_RE = re.compile(r'# format ([0-9]+)')
_NAME_RE = re.compile(r'[A-Za-z0-9._-]+')

_RESERVED = frozenset(('CON', 'PRN', 'AUX', 'NUL')
                      + tuple('COM%d' % n for n in range(1, 10))
                      + tuple('LPT%d' % n for n in range(1, 10)))


def read_fleet_file(path: str, need_format: bool) -> List[Tuple[int, List[str]]]:
    """(line number, tab fields) of every line that is neither a comment nor empty."""
    with open(fs(path), 'rb') as fh:
        data = fh.read()
    recs = data.split(b'\n')
    if recs and recs[-1] == b'':
        recs.pop()
    seen_format = not need_format
    out: List[Tuple[int, List[str]]] = []
    for n, rec in enumerate(recs, 1):
        try:
            line = rec.decode('utf-8')
        except UnicodeDecodeError:
            raise FleetError('%s: line %d: not UTF-8' % (path, n))
        if line.endswith('\r'):
            line = line[:-1]
        if not seen_format:
            # The format line is the file's first non-empty line: a comment above it is a file
            # that does not start with the format line.
            if not line.strip():
                continue
            m = _FORMAT_RE.fullmatch(line)
            if m is None:
                raise FleetError('%s: line 1 must be "%s"' % (path, FORMAT_LINE))
            if m.group(1) != '1':
                raise FleetError('%s: format %s is not known (this engine reads format 1)'
                                 % (path, m.group(1)))
            seen_format = True
        if not line.strip() or line.startswith('#'):
            continue
        out.append((n, line.split('\t')))
    return out


def write_fleet_file(path: str, lines: List[str]) -> None:
    write_fleet_bytes(path, b''.join(line.encode('utf-8') + b'\n' for line in lines))


def write_fleet_bytes(path: str, data: bytes) -> None:
    """Write a file through a temporary file and a rename, so a reader never sees a half-written
    file (§3.2). On Windows the rename has the retries of rename_retry."""
    # The temp sits in the file's own directory, so the replace stays on one filesystem. mkstemp
    # would give 0600: a file that root writes in a container is then closed to the host user.
    tmp = '%s.tmp-%s' % (path, os.urandom(4).hex())
    fd = os.open(fs(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o666)
    try:
        with os.fdopen(fd, 'wb') as fh:
            if os.name != 'nt' and os.path.exists(path):
                os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
            fh.write(data)
        for attempt in range(RENAME_RETRIES + 1):
            try:
                os.replace(fs(tmp), fs(path))
                break
            except OSError as e:
                if not _refused_for_now(e, attempt):
                    raise
                time.sleep(RENAME_WAIT)
    except BaseException:
        try:
            os.unlink(fs(tmp))
        except OSError:
            pass
        raise


def is_reserved(seg: str) -> bool:
    # Windows refuses the device names with or without an extension: the stem before the first
    # dot decides.
    return seg.split('.', 1)[0].upper() in _RESERVED


def segment_ok(seg: str) -> bool:
    return bool(seg) and seg not in ('.', '..') and '\\' not in seg and ':' not in seg \
        and not seg.endswith('.') and not seg.endswith(' ') and not is_reserved(seg) \
        and _UNUSABLE_RE.search(seg) is None


def path_ok(p: str) -> bool:
    if not p or p.startswith('/') or _UNUSABLE_RE.search(p):
        return False
    return all(seg not in ('', '.', '..') for seg in p.split('/'))


def name_rule(name: str) -> Optional[str]:
    """The rule of §3.3 that a row name breaks, or None."""
    if _NAME_RE.fullmatch(name) is None:
        return 'name holds characters other than [A-Za-z0-9._-]'
    if name.endswith('.'):
        return 'name ends with "."'
    if is_reserved(name):
        return 'name is a Windows reserved name'
    return None


def dest_rule(dest: str) -> Optional[str]:
    """The rule of §3.3 that an expanded dest breaks by itself, or None."""
    low = dest.lower()
    if low == 'fleet' or low.startswith('fleet/'):
        return 'dest is the state directory or under it'
    if low in ('skills', 'agents', 'rules', 'hooks'):
        return 'dest is a container directory or hooks'
    if low == 'settings.json':
        return 'dest is a settings file'
    segs = dest.split('/')
    head = segs[0].lower()
    if head == 'skills':
        if len(segs) != 2 or not segment_ok(segs[1]):
            return 'dest is not skills/<one segment>'
    elif head in ('agents', 'rules'):
        if len(segs) != 2 or not segs[1].lower().endswith('.md') or not segment_ok(segs[1]):
            return 'dest is not agents/<x>.md or rules/<x>.md'
    elif head == 'references':
        if not all(segment_ok(s) for s in segs[1:]):
            return 'a dest under references holds a segment that is not a usable name'
    else:
        return 'dest is not skills/<x>, agents/<x>.md, rules/<x>.md or references/...'
    return None


@dataclass(frozen=True)
class ManifestRow:
    """One row of fleet/manifest.tsv: dest is the expanded destination (- becomes skills/<name>),
    regime defaults to upstream, line is the 1-based line the row was read from."""
    name: str
    source: str
    path: str
    dest: str
    regime: str
    line: int

    @property
    def expect_kind(self) -> str:
        head = self.dest.split('/', 1)[0].lower()
        if head == 'skills':
            return 'dir'
        if head in ('agents', 'rules'):
            return 'file'
        return 'any'


def parse_manifest(path: str) -> List[ManifestRow]:
    """§3.3 without the link rules: the first failure raises FleetError and names the line."""
    return manifest_rows(path, read_fleet_file(path, True))


def manifest_rows(path: str, recs: Iterable[Tuple[int, List[str]]]) -> List[ManifestRow]:
    """The rows of (line number, manifest fields) records; path and the numbers name the file the
    records come from, which for --migrate is an inventory."""
    rows: List[ManifestRow] = []
    names: Dict[str, int] = {}
    dests: List[Tuple[str, int]] = []

    def refuse(n: int, rule: str) -> None:
        raise FleetError('%s: line %d: %s' % (path, n, rule))

    for n, f in recs:
        if len(f) not in (4, 5):
            refuse(n, 'a manifest line holds 4 or 5 tab-separated columns')
        name, source, up, dest = f[0], f[1], f[2], f[3]
        regime = f[4] if len(f) == 5 else ''
        rule = name_rule(name)
        if rule is not None:
            refuse(n, rule)
        if name.lower() in names:
            refuse(n, 'name is already in the manifest, up to case')
        names[name.lower()] = n
        if not path_ok(up):
            refuse(n, 'path is not relative, or a segment is empty, "." or ".."')
        if dest == '-':
            dest = 'skills/' + name
        rule = dest_rule(dest)
        if rule is not None:
            refuse(n, rule)
        low = dest.lower()
        for seen, _ln in dests:
            if low == seen or seen.startswith(low + '/') or low.startswith(seen + '/'):
                refuse(n, 'dest equals or contains another dest')
        dests.append((low, n))
        if regime == '':
            regime = 'upstream'
        if regime not in ('upstream', 'slash', 'auto'):
            refuse(n, 'regime is not upstream, slash or auto')
        if source.startswith('git+'):
            repo, _, ref = source[4:].rpartition('@')
            if not repo or not ref:
                refuse(n, 'source is not plugin@marketplace or git+<repo>@<ref>')
            if canonical_url(repo) is None:
                refuse(n, 'git+ repository %s is not https, ssh or an absolute local path' % printable(repo))
        else:
            pname, at, market = source.partition('@')
            if not at or not pname or not market or '@' in market:
                refuse(n, 'source is not plugin@marketplace or git+<repo>@<ref>')
        rows.append(ManifestRow(name=name, source=source, path=up, dest=dest, regime=regime,
                                line=n))
    return rows


def parse_marketplaces(path: str) -> Dict[str, Tuple[str, str]]:
    """§3.4: marketplace name -> (git URL, ref or ''). An absent file is no marketplaces."""
    if not os.path.isfile(fs(path)):
        return {}
    out: Dict[str, Tuple[str, str]] = {}
    for n, f in read_fleet_file(path, False):
        if len(f) not in (2, 3):
            raise FleetError('%s: line %d: a marketplaces line holds 2 or 3 tab-separated columns'
                             % (path, n))
        if f[0] in out:
            raise FleetError('%s: line %d: marketplace %s is already in the table' % (path, n, f[0]))
        out[f[0]] = (f[1], f[2] if len(f) == 3 else '')
    return out


@dataclass(frozen=True)
class LockLine:
    """One line of fleet/lock.tsv: the version a row is pinned to. url may be '-', when the
    content repository has no canonical URL (P19)."""
    name: str
    dest: str
    url: str
    commit: str
    path: str
    tree: str


def read_lock(path: str) -> Dict[str, LockLine]:
    """The lock lines by name. The file is committed and not trusted (ADR-014): the name, the dest
    and the commit follow the rules of what the engine writes, because the name is a patch file
    name, --apply can move what is at the dest, and git reads the commit."""
    if not os.path.isfile(fs(path)):
        return {}
    out: Dict[str, LockLine] = {}
    for n, f in read_fleet_file(path, True):
        if len(f) != 6:
            raise FleetError('%s: line %d: a lock line holds 6 tab-separated columns' % (path, n))
        if f[0] in out:
            raise FleetError('%s: line %d: name is already in the lock' % (path, n))
        rule = name_rule(f[0]) or dest_rule(f[1])
        if rule is None and f[3] != '-' and _SHA_RE.fullmatch(f[3]) is None:
            rule = 'commit is not - or a commit id'
        if rule is not None:
            raise FleetError('%s: line %d: %s' % (path, n, rule))
        out[f[0]] = LockLine(name=f[0], dest=f[1], url=f[2], commit=f[3], path=f[4], tree=f[5])
    return out


def write_lock(path: str, lines: Iterable[LockLine]) -> None:
    write_fleet_file(path, [FORMAT_LINE] + ['\t'.join((l.name, l.dest, l.url, l.commit, l.path,
                                                       l.tree))
                                            for l in sorted(lines, key=lambda l: l.name)])


# --- targets ---------------------------------------------------------------------------------------
def user_target_path(env: Mapping[str, str]) -> Optional[str]:
    """§1: CLAUDE_CONFIG_DIR when not empty, else <home>/.claude, else None."""
    cfg = env.get('CLAUDE_CONFIG_DIR')
    if cfg:
        return slash(cfg)
    home = home_dir(env)
    return slash(os.path.join(home, '.claude')) if home else None


@dataclass
class Target:
    """A target root in canonical form, with its kind of §4: user, project or folder."""
    root: str
    kind: str

    @property
    def fleet(self) -> str:
        return self.root + '/fleet'

    @property
    def manifest_path(self) -> str:
        return self.fleet + '/manifest.tsv'

    @property
    def lock_path(self) -> str:
        return self.fleet + '/lock.tsv'

    @property
    def patches_dir(self) -> str:
        return self.fleet + '/patches'

    @property
    def is_target(self) -> bool:
        return os.path.isfile(fs(self.manifest_path))


# P7: the commands that run with no target when no --target is given.
TARGETLESS = frozenset(('--hash', '--self-test', '--targets', '--forget'))

INSTALLED_SUFFIX = '/skills/skills-resync/scripts'
NO_TARGET = 'no target: pass --target <path> or --target user'


def select_target(args: 'Args', env: Mapping[str, str], script_dir: str) -> Optional[Target]:
    """§4 rules 1 to 4, then the refusals; None for a command that needs no target and was given
    none. The kind is user, project or folder. A refusal is a FleetError."""
    cmd = args.command
    if args.target is None and cmd in TARGETLESS:
        return None
    user = user_target_path(env)
    if args.target is None:
        # Rule 3: the root that holds the running engine, when that root is a target; else rule 4.
        sd = script_dir.rstrip('/')
        if not sd.endswith(INSTALLED_SUFFIX) \
                or not Target(canonical_path(sd[:-len(INSTALLED_SUFFIX)]), '').is_target:
            raise FleetError(NO_TARGET)
        root = sd[:-len(INSTALLED_SUFFIX)]
    elif args.target == 'user':
        if user is None:
            raise FleetError('no user target: set CLAUDE_CONFIG_DIR or %s'
                             % ('USERPROFILE' if os.name == 'nt' else 'HOME'))
        root = user
    else:
        root = os.path.abspath(args.target)    # rule 1: a relative path is against the working directory
    root = canonical_path(root)
    if cmd != '--init' and not os.path.isdir(fs(root)):
        raise FleetError('%s does not exist' % root)
    if cmd not in ('--init', '--migrate', '--clean', '--hash', '--self-test') \
            and not Target(root, '').is_target:
        raise FleetError('not a target: %s has no fleet/manifest.tsv' % root)
    if user is not None and canonical_path(user) == root:
        kind = 'user'
    elif root.rpartition('/')[2].lower() == '.claude':
        kind = 'project'
    else:
        kind = 'folder'
    return Target(root=root, kind=kind)


# V1, P8: what replaced each variable the engine no longer reads.
MOVED_VARIABLES = (
    ('SKILLS_DIR', 'SKILLS_DIR is set - the engine no longer reads it; name the target with '
                   '--target <path>, then unset SKILLS_DIR'),
    ('INVENTORY', 'INVENTORY is set - the manifest is fleet/manifest.tsv in the target, and only '
                  '--migrate reads INVENTORY; unset it'),
    ('PATCHES', 'PATCHES is set - patches are in fleet/patches/ in the target, and only --migrate '
                'reads PATCHES; unset it'),
)


def moved_variable(env: Mapping[str, str], command: str) -> Optional[str]:
    """The text of the first of SKILLS_DIR, INVENTORY and PATCHES that is set to a non-empty value;
    None for --migrate, which still reads the last two, and when none is set."""
    if command == '--migrate':
        return None
    return next((text for var, text in MOVED_VARIABLES if env.get(var)), None)


# --- fleet loader ----------------------------------------------------------------------------------
@dataclass
class Fleet:
    """The three fleet files of one target as the engine reads them, and the SHA-256 of each
    one's raw bytes (None when the file is absent): the inputs a plan was computed from."""
    rows: List[ManifestRow]
    marketplaces: Dict[str, Tuple[str, str]]
    lock: Dict[str, LockLine]
    inputs: Dict[str, Optional[str]]


CONTAINERS = ('skills', 'agents', 'rules')


def _is_link_at(path: str) -> bool:
    return os.path.lexists(fs(path)) and _is_link_like(fs(path))


def _link_rule(target: Target, fleet_dir: str, dest: str) -> Optional[str]:
    """The Links rule of §3.3 that dest breaks, or None. A dest is never a link. The real path of
    its parent stays inside the real path of the root, with one exception: in the user target a
    container directory may be a link, when its real path is on the device of fleet/."""
    if _is_link_at(target.root + '/' + dest):
        return 'dest %s is a symbolic link or a junction' % dest
    parent = posix_dirname(dest)
    if parent in CONTAINERS and _is_link_at(target.root + '/' + parent):
        same_device = os.stat(fs(target.root + '/' + parent)).st_dev == os.stat(fs(fleet_dir)).st_dev
        if target.kind == 'user' and same_device:
            return None
        return ('%s is a link: a container directory may be a link only in the user target, on the '
                'device of fleet/' % parent)
    real_root = canonical_path(target.root)
    real = canonical_path(target.root + '/' + parent)
    if real != real_root and not real.startswith(real_root + '/'):
        return 'dest %s leaves the target root through a link' % dest
    return None


def _file_sha(path: str) -> Optional[str]:
    if not os.path.isfile(fs(path)):
        return None
    with open(fs(path), 'rb') as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def load_fleet(target: Target, fleet_dir: Optional[str] = None) -> Fleet:
    """The fleet files of the target, parsed; a defect in any of them is a FleetError that names
    the file and the line (§3.3, §3.4, §3.5, P18). fleet_dir is <root>/fleet unless given."""
    fleet_dir = slash(fleet_dir) if fleet_dir else target.fleet
    manifest = fleet_dir + '/manifest.tsv'
    marketplaces = fleet_dir + '/marketplaces.tsv'
    lock = fleet_dir + '/lock.tsv'
    rows = parse_manifest(manifest)
    table = parse_marketplaces(marketplaces)
    lines = read_lock(lock)
    for row in rows:
        if not row.source.startswith('git+'):
            market = row.source.partition('@')[2]
            if market not in table:
                raise FleetError('%s: line %d: marketplace %s is not in marketplaces.tsv'
                                 % (manifest, row.line, market))
        rule = _link_rule(target, fleet_dir, row.dest)
        if rule is not None:
            raise FleetError('%s: line %d: %s' % (manifest, row.line, rule))
    return Fleet(rows=rows, marketplaces=table, lock=lines,
                 inputs={'manifest': _file_sha(manifest), 'marketplaces': _file_sha(marketplaces),
                         'lock': _file_sha(lock)})


def manifest_row(fleet: Fleet, name: str) -> Optional[ManifestRow]:
    """The manifest row a command-line name names, compared without regard to case (§13 rule 15);
    None when no row has it."""
    low = name.lower()
    return next((r for r in fleet.rows if r.name.lower() == low), None)
