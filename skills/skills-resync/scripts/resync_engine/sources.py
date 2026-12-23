"""The cache of the fetched repositories and the resolution file."""
import hashlib
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from .base import _UNUSABLE_RE, canonical_path, fs, git, home_dir, posix_dirname, printable, reason_of, rm_f, slash
from .address import GITHUB_URL, _SHA_RE, _is_local, canonical_url, fetch_address
from .tree import hash_entries, is_ignored, without_flag
from .target import (
    FORMAT_LINE, Fleet, FleetError, LockLine, ManifestRow, Target, is_reserved, path_ok, read_fleet_file, read_lock,
    write_fleet_file)


# --- sources, the cache ------------------------------------------------------------------------------
FETCH_LOCK_WAIT = 60
NO_CACHE = 'no cache directory: set SKILLS_RESYNC_CACHE'
_BLOB_MODES = ('100644', '100755')
_KEY_RE = re.compile(r'[0-9a-f]{12}')    # key12()


def cache_root(env: Mapping[str, str]) -> str:
    """§5.3 Location, in canonical form: SKILLS_RESYNC_CACHE, else the platform's cache directory.
    A FleetError when none of them can be found."""
    v = env.get('SKILLS_RESYNC_CACHE')
    if v:
        return canonical_path(slash(v))
    home = home_dir(env)
    if os.name == 'nt':
        base = env.get('LOCALAPPDATA')
        if not base:
            raise FleetError(NO_CACHE)
        return canonical_path(slash(os.path.join(base, 'skills-resync')))
    if sys.platform == 'darwin':
        if not home:
            raise FleetError(NO_CACHE)
        return canonical_path(slash(os.path.join(home, 'Library', 'Caches', 'skills-resync')))
    base = env.get('XDG_CACHE_HOME') or (os.path.join(home, '.cache') if home else None)
    if not base:
        raise FleetError(NO_CACHE)
    return canonical_path(slash(os.path.join(base, 'skills-resync')))


def key12(s: str) -> str:
    """The first 12 hex digits of the SHA-256 of s in UTF-8: a key of the cache. A target path that
    is not UTF-8 gives its own bytes."""
    return hashlib.sha256(s.encode('utf-8', 'surrogateescape')).hexdigest()[:12]


def targets_path(cache: str) -> str:
    return slash(cache) + '/targets.tsv'


def known_targets(cache: str) -> List[str]:
    """The canonical roots of targets.tsv (§11, P3), in the order of the file."""
    path = targets_path(cache)
    if not os.path.lexists(fs(path)):
        return []
    try:
        return ['\t'.join(f) for _, f in read_fleet_file(path, True)]
    except OSError as e:
        raise FleetError('%s: cannot be read - %s' % (path, reason_of(e)))


def _write_targets(cache: str, roots: Iterable[str]) -> None:
    os.makedirs(fs(slash(cache)), exist_ok=True)
    write_fleet_file(targets_path(cache), [FORMAT_LINE] + sorted(roots))


def remember_target(cache: str, root: str) -> None:
    roots = known_targets(cache)
    if root not in roots:
        _write_targets(cache, roots + [root])


def used_repositories(cache: str, t: Target) -> Set[str]:
    """The keys of the repositories that the lock or the stored resolution of t names. The repo
    lines count when the resolution no longer serves too (§5.3 Pruning). A file that exists and
    cannot be read raises, so that nothing is pruned on a part of the truth."""
    urls: Set[str] = set()
    if os.path.lexists(fs(t.lock_path)):
        if os.path.isdir(fs(t.lock_path)):
            raise FleetError('%s: a directory, not a lock' % t.lock_path)
        urls.update(l.url for l in read_lock(t.lock_path).values())
    path = resolution_path(cache, t)
    if os.path.lexists(fs(path)):
        urls.update(f[1] for _, f in read_fleet_file(path, True) if f[0] == 'repo' and len(f) == 2)
    return {key12(u) for u in urls}


def content_hash(entries: Iterable[Tuple[str, bytes, bool]]) -> str:
    """§3.7: the tree hash without the regime line, the one every content comparison uses."""
    return hash_entries(without_flag(list(entries)))


@dataclass
class Tree:
    """A tree read from git objects: kind is dir or file; the entries are (relative path, bytes,
    executable) relative to the tree, a file tree's one entry named by its base name."""
    kind: str
    entries: List[Tuple[str, bytes, bool]]

    def hash(self) -> str:
        return hash_entries(self.entries)

    def content_hash(self) -> str:
        return content_hash(self.entries)


class UnsafeTree(Exception):
    """§5.2: a tree the engine must not read or write; the text is the reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _path_reason(full: str) -> Optional[str]:
    """§5.2: the rule a path segment breaks, or None."""
    for seg in full.split('/'):
        if seg in ('.', '..'):
            return 'path segment %s in %s' % (seg, full)
        if seg.lower() == '.git':
            return 'path segment .git in %s' % full
        if '\\' in seg or ':' in seg:
            return 'path segment %s in %s holds a backslash or a colon' % (seg, full)
        if seg.endswith('.') or seg.endswith(' '):
            return 'path segment %s in %s ends with . or a space' % (seg, full)
        if is_reserved(seg):
            return 'path segment %s in %s is a Windows reserved name' % (seg, full)
    return None


def _lock_path_reason(path: str) -> Optional[str]:
    """Why the path of a lock line cannot be used, or None. Its last segment becomes a file name also
    when the commit is - and no tree checks the path. The segments before it are not tested here: a
    line of --migrate can hold ./ (P19)."""
    if _UNUSABLE_RE.search(path):
        return 'the lock line: ' + _bad_path(path)
    if _path_reason(path.rpartition('/')[2]) is not None:
        return 'the lock line: path %s ends in a name that is not safe' % path
    return None


def _entry_ok(rel: str) -> bool:
    """Whether an entry of a tree can be written under a directory and stay in it, on every system."""
    return '\0' not in rel and '' not in rel.split('/') and _path_reason(rel) is None


def _posix_names(system: str = os.name, platform: str = sys.platform) -> bool:
    """Whether a colon, a backslash, a final dot or space and a Windows device name are plain in a file
    name. The Python of Cygwin and MSYS reports posix, but there a backslash and a drive path leave
    the directory that they are joined to."""
    return system != 'nt' and platform not in ('cygwin', 'msys')


def _entry_stays(rel: str) -> bool:
    """Whether replay can write an entry under its scratch directory on this system: it stays in it, and
    git, which runs there, reads no .git from it."""
    if not _posix_names():
        return _entry_ok(rel)
    return '\0' not in rel and all(seg.lower() not in ('', '.', '..', '.git') for seg in rel.split('/'))


def _tree_reason(full: str, mode: str) -> Optional[str]:
    """§5.2: why the entry at full, in git's mode, makes its tree unsafe, or None."""
    if mode == '120000':
        return 'a symbolic link at %s' % full
    if mode == '160000':
        return 'a submodule at %s' % full
    if mode not in _BLOB_MODES:
        return 'mode %s at %s' % (mode, full)
    return _path_reason(full)


def _is_repository(p: str) -> bool:
    """Whether p is a git repository: a work tree, a submodule or a bare one."""
    dot = fs(p + '/.git')
    return os.path.isdir(dot) or os.path.isfile(dot) \
        or (os.path.isdir(fs(p + '/objects')) and os.path.isfile(fs(p + '/HEAD')))


def _git_failure(p: subprocess.CompletedProcess) -> str:
    """The reason of a failed git call, from its captured output: P5's text for a repository that
    is not found, else git's first fatal line."""
    text = p.stdout.decode('utf-8', 'replace') if p.stdout else ''
    if re.search(r"Repository not found|repository '.*' not found", text):
        return 'repository not found or no access'
    m = re.search(r'^(?:fatal|error): (.*)$', text, re.M)
    return m.group(1).strip() if m else 'git exited %d' % p.returncode


def _write_file(path: str, data: bytes, executable: bool) -> None:
    with open(fs(path), 'wb') as fh:
        fh.write(data)
    if executable and os.name != 'nt':
        os.chmod(fs(path), 0o755)


def materialize(tree: Tree, dest: str) -> None:
    """Write a tree: a file tree as the file dest, a directory tree under dest/. The entries
    is_ignored matches are not written; the executable bit is set on POSIX."""
    if tree.kind == 'file':
        os.makedirs(fs(posix_dirname(dest)), exist_ok=True)
        _write_file(dest, tree.entries[0][1], tree.entries[0][2])
        return
    os.makedirs(fs(dest), exist_ok=True)
    for rel, data, executable in tree.entries:
        if not is_ignored(rel):
            os.makedirs(fs(posix_dirname(dest + '/' + rel)), exist_ok=True)
            _write_file(dest + '/' + rel, data, executable)


class Cache:
    """§5.3: the engine's own sources. <root>/repos/<key12(url)> is a bare repository per source
    that holds every branch and tag with the full history; <root>/resolved/ holds the resolution
    files. env is the environment of every git call (an Engine hands it its own)."""

    def __init__(self, root: str, env: Optional[Mapping[str, str]] = None):
        self.root = slash(root)
        self.env = env
        self._trees: Dict[Tuple[str, str, str], Optional[Tree]] = {}

    def _git(self, url: str, args: Sequence[str], **kw) -> subprocess.CompletedProcess:
        return git(['-C', self.repo_dir(url)] + list(args), env=self.env, **kw)

    def repo_dir(self, url: str) -> str:
        return self.root + '/repos/' + key12(url)

    def usable(self, url: str) -> bool:
        """The repository exists and holds at least one ref: a repository with no refs counts as
        absent."""
        if not os.path.isdir(fs(self.repo_dir(url))):
            return False
        p = self._git(url, ['for-each-ref', '--count=1'], capture=True, merge_stderr=True)
        return p.returncode == 0 and bool(p.stdout.strip())

    def fetch(self, url: str, address: str) -> Tuple[str, str]:
        """('ok', ''), ('missing', reason) when a local address is no repository (P5), or
        ('failed', reason) for any other failure, a held fetch lock included. The whole fetch runs
        under repos/<key>.lock, made with exclusive create and removed here."""
        lock = self.repo_dir(url) + '.lock'
        try:
            os.makedirs(fs(self.root + '/repos'), exist_ok=True)
        except OSError as e:
            return ('failed', 'could not make %s: %s' % (self.root + '/repos', e.strerror))
        if not self._wait_for_lock(lock):
            return ('failed', 'fetch lock held: %s' % lock)
        try:
            return self._fetch(url, address)
        except OSError as e:
            return ('failed', 'could not prepare %s: %s' % (self.repo_dir(url), e.strerror))
        finally:
            try:
                rm_f(lock)
            except OSError as e:
                print('refresh: could not remove %s: %s - the next fetch waits for it'
                      % (lock, e.strerror), file=sys.stderr)

    def _wait_for_lock(self, lock: str) -> bool:
        """The exclusive create of the lock, tried again until FETCH_LOCK_WAIT seconds are over."""
        deadline = time.monotonic() + FETCH_LOCK_WAIT
        while True:
            try:
                os.close(os.open(fs(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
                return True
            except FileExistsError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)

    def _fetch(self, url: str, address: str) -> Tuple[str, str]:
        d = self.repo_dir(url)
        if not self.usable(url):
            # A repository with no refs counts as absent, so an interrupted first fetch starts again.
            os.makedirs(fs(d), exist_ok=True)
            if self._git(url, ['init', '-q', '--bare'], capture=True, merge_stderr=True).returncode != 0:
                return ('failed', 'could not make a repository at %s' % d)
        p = self._git(url, ['-c', 'transfer.fsckObjects=true', 'fetch', '-q', '--prune', '--prune-tags',
                            '--', address, '+refs/heads/*:refs/heads/*', '+refs/tags/*:refs/tags/*'],
                      capture=True, merge_stderr=True)
        if p.returncode != 0:
            if _is_local(address) and not _is_repository(address):
                return ('missing', 'no git repository at %s' % address)
            return ('failed', _git_failure(p))
        p = self._git(url, ['ls-remote', '--symref', '--', address, 'HEAD'], capture=True, merge_stderr=True)
        if p.returncode != 0:
            return ('failed', _git_failure(p))
        m = re.search(r'^ref: (\S+)\s+HEAD$', p.stdout.decode('utf-8', 'replace'), re.M)
        if m is not None:
            # The repository's HEAD follows the default branch of the source.
            self._git(url, ['symbolic-ref', 'HEAD', m.group(1)], capture=True, merge_stderr=True)
        return ('ok', '')

    def _commit(self, url: str, name: str) -> Optional[str]:
        p = self._git(url, ['rev-parse', '--verify', '-q', name + '^{commit}'], capture=True)
        return p.stdout.decode('ascii', 'replace').strip() if p.returncode == 0 else None

    def resolve(self, url: str, ref: str) -> Optional[str]:
        """The commit a ref names: '' is the default branch (HEAD); else a branch, then a tag
        peeled to its commit, then a hex id of 7 to 40 digits that a ref contains. None when the
        source holds no such commit."""
        if _UNUSABLE_RE.search(ref):
            return None
        if ref == '':
            p = self._git(url, ['symbolic-ref', '-q', 'HEAD'], capture=True)
            if p.returncode != 0:
                return None
            return self._commit(url, p.stdout.decode('ascii', 'replace').strip())
        commit = self._commit(url, 'refs/heads/' + ref)
        if commit is None:
            commit = self._commit(url, 'refs/tags/' + ref)
        if commit is None and _SHA_RE.fullmatch(ref):
            commit = self._commit(url, ref)
            if commit is not None and not self.reachable(url, commit):
                commit = None
        return commit

    def reachable(self, url: str, commit: str) -> bool:
        """ADR-014: the commit is in the repository and a branch or a tag contains it. Objects
        survive fetch --prune, so existence alone proves nothing."""
        if _SHA_RE.fullmatch(commit) is None:
            return False
        if self._git(url, ['cat-file', '-e', commit + '^{commit}'], capture=True,
                     merge_stderr=True).returncode != 0:
            return False
        p = self._git(url, ['for-each-ref', '--count=1', '--contains', commit], capture=True,
                      merge_stderr=True)
        return p.returncode == 0 and bool(p.stdout.strip())

    def on_ref(self, url: str, commit: str, tip: str) -> bool:
        """Whether commit is in the history of tip (merge-base --is-ancestor)."""
        return self._git(url, ['merge-base', '--is-ancestor', commit, tip], capture=True,
                         merge_stderr=True).returncode == 0

    def history(self, url: str, tip: str, path: str) -> Iterator[str]:
        """The commits under tip that changed path, newest first. --full-history keeps a version
        that only a merged side branch held."""
        p = self._git(url, ['rev-list', '--full-history', tip, '--', path], capture=True,
                      merge_stderr=True)
        for line in p.stdout.decode('ascii', 'replace').split():
            yield line

    def object_id(self, url: str, commit: str, path: str) -> Optional[str]:
        """The object id of <commit>:<path>; None when the path is not at that commit. No path is
        read as a pathspec, so a name with a glob character stays a name."""
        p = self._git(url, ['rev-parse', '--verify', '-q', commit + ':' + path], capture=True)
        return p.stdout.decode('ascii', 'replace').strip() if p.returncode == 0 else None

    def read_tree(self, url: str, commit: str, path: str) -> Optional[Tree]:
        """The tree at path in commit: kind dir with its entries relative to path, or kind file
        with one entry named by its base name. None when the path is absent. UnsafeTree for every
        case of section 5.2, the segments of path included. Read once per (url, commit, path)."""
        key = (url, commit, path)
        if key not in self._trees:
            self._trees[key] = self._read_tree(url, commit, path)
        return self._trees[key]

    def _read_tree(self, url: str, commit: str, path: str) -> Optional[Tree]:
        reason = _bad_path(path) if _UNUSABLE_RE.search(path) else _path_reason(path)
        if reason is not None:
            raise UnsafeTree(reason)
        parent, _, base = path.rpartition('/')
        # The listing of the parent tells the kind and the mode of path; no path is read as a
        # pathspec, so a name with a glob character stays a name.
        p = self._git(url, ['ls-tree', '-z', commit + ':' + parent], capture=True, merge_stderr=True)
        if p.returncode != 0:
            return None
        for entry in p.stdout.split(b'\0'):
            head, tab, name = entry.partition(b'\t')
            if tab and name.decode('utf-8', 'surrogateescape') == base:
                break
        else:
            return None
        mode, kind, sha = head.decode('ascii', 'replace').split()
        # A directory has mode 040000 and no content of its own: only its path is checked.
        reason = _path_reason(path) if kind == 'tree' else _tree_reason(path, mode)
        if reason is not None:
            raise UnsafeTree(reason)
        if kind == 'blob':
            return Tree(kind='file', entries=[(base, self._blobs(url, [sha])[0], mode == '100755')])
        p = self._git(url, ['ls-tree', '-r', '-z', commit + ':' + path], capture=True, merge_stderr=True)
        if p.returncode != 0:
            raise FleetError('cache: could not list %s at %s in %s' % (path, commit, self.repo_dir(url)))
        listed, seen = [], {}
        for entry in p.stdout.split(b'\0'):
            if not entry:
                continue
            head, _, name = entry.partition(b'\t')
            mode, _kind, sha = head.decode('ascii', 'replace').split()
            rel = name.decode('utf-8', 'surrogateescape')
            full = path + '/' + rel
            reason = _tree_reason(full, mode)
            if reason is not None:
                raise UnsafeTree(reason)
            # Each directory of the path too: Dir/a and dir/b share one directory where case is ignored.
            segs = rel.split('/')
            for i in range(1, len(segs) + 1):
                one = path + '/' + '/'.join(segs[:i])
                other = seen.setdefault(one.casefold(), one)
                if other != one:
                    raise UnsafeTree('two paths differ only in case: %s and %s' % (other, one))
            listed.append((rel, sha, mode == '100755'))
        blobs = self._blobs(url, [sha for _, sha, _ in listed])
        return Tree(kind='dir', entries=[(rel, data, ex) for (rel, _, ex), data in zip(listed, blobs)])

    def _blobs(self, url: str, shas: List[str]) -> List[bytes]:
        """The contents of blobs, in order, through one cat-file --batch."""
        if not shas:
            return []
        p = self._git(url, ['cat-file', '--batch'], stdin=('\n'.join(shas) + '\n').encode('ascii'),
                      capture=True, merge_stderr=True)
        out, data, pos = [], p.stdout, 0
        try:
            for sha in shas:
                end = data.index(b'\n', pos)
                header = data[pos:end].decode('ascii', 'replace').split()
                if len(header) != 3 or header[1] != 'blob':
                    raise FleetError('cache: object %s is not in %s' % (sha, self.repo_dir(url)))
                size = int(header[2])
                out.append(data[end + 1:end + 1 + size])
                pos = end + 1 + size + 1
        except (ValueError, IndexError) as e:
            raise FleetError('cache: could not read objects from %s (%s)' % (self.repo_dir(url), e))
        return out


# --- the resolution file -----------------------------------------------------------------------------
CATALOG_PATH = '.claude-plugin/marketplace.json'
RESOLUTION_STATUSES = ('ok', 'upstream-missing', 'unsupported-source', 'unsafe-upstream')


@dataclass
class Resolution:
    """The newest upstream of one row as --refresh resolved it (§5.3). status is ok,
    upstream-missing, unsupported-source or unsafe-upstream; a field that did not resolve is
    empty, and is written as '-'."""
    name: str
    status: str
    url: str
    ref: str
    commit: str
    path: str
    tree: str
    kind: str
    detail: str


def resolution_path(cache: str, t: Target) -> str:
    """resolved/<key12(target root)>.tsv (P3)."""
    return slash(cache) + '/resolved/' + key12(t.root) + '.tsv'


def _field(s: str) -> str:
    """A field of the resolution file: no tab, no line break, '-' when empty, and always UTF-8."""
    return printable(' '.join(s.split())) or '-'


def write_resolution(cache: str, t: Target, fleet: Fleet, rows: Iterable[Resolution],
                     repos: Iterable[str]) -> str:
    """The resolution file of t: the format line, the hashes of manifest.tsv and marketplaces.tsv,
    a repo line per repository sorted by URL, a row line per row sorted by name. Returns the path."""
    lines = [FORMAT_LINE, 'manifest\t' + _field(fleet.inputs['manifest'] or ''),
             'marketplaces\t' + _field(fleet.inputs['marketplaces'] or '')]
    lines += ['repo\t' + _field(u) for u in sorted(set(repos))]
    lines += ['row\t' + '\t'.join(_field(v) for v in (r.name, r.status, r.url, r.ref, r.commit,
                                                       r.path, r.tree, r.kind, r.detail))
              for r in sorted(rows, key=lambda r: r.name)]
    path = resolution_path(cache, t)
    os.makedirs(fs(posix_dirname(path)), exist_ok=True)
    write_fleet_file(path, lines)
    return path


def read_resolution(cache: str, t: Target, fleet: Fleet) -> Optional[Tuple[Dict[str, Resolution], List[str]]]:
    """The rows by name and the repository URLs of the stored resolution of t; None when the file
    is absent, malformed, or computed from other fleet files than these (§5.3 Resolutions)."""
    path = resolution_path(cache, t)
    if not os.path.isfile(fs(path)):
        return None
    try:
        recs = read_fleet_file(path, True)
    except FleetError:
        return None
    rows: Dict[str, Resolution] = {}
    repos: List[str] = []
    hashes: Dict[str, str] = {}
    for _, f in recs:
        if f[0] in ('manifest', 'marketplaces') and len(f) == 2 and f[0] not in hashes:
            hashes[f[0]] = f[1]
        elif f[0] == 'repo' and len(f) == 2:
            repos.append(f[1])
        elif f[0] == 'row' and len(f) == 10 and f[2] in RESOLUTION_STATUSES and f[1] not in rows:
            rows[f[1]] = Resolution(*[('' if v == '-' else v) for v in f[1:]])
        else:
            return None
    inputs = {'manifest': fleet.inputs['manifest'], 'marketplaces': fleet.inputs['marketplaces'] or '-'}
    if hashes != inputs:
        return None
    return rows, sorted(set(repos))


def read_locked_tree(cache: Cache, resolution: Optional[Tuple[Dict[str, Resolution], List[str]]],
                     name: str, lock: LockLine) -> Tuple[Optional[Tree], Optional[str]]:
    """The locked tree of a row, with the refusal reason when it cannot be read: the stored
    resolution must count and name a source URL (§5.4: the tree is read at the resolution's URL,
    never at the lock's), at the lock's commit and path; a tree that §5.2 refuses gives its
    reason, a tree the cache lacks gives the cache refusal. (tree, None) when it is read."""
    res = resolution[0].get(name) if resolution is not None else None
    if res is None or not res.url:
        return None, 'the locked tree is not in the cache - run --refresh'
    try:
        tree = cache.read_tree(res.url, lock.commit, lock.path)
    except UnsafeTree as e:
        return None, e.reason
    if tree is None:
        return None, 'the locked tree is not in the cache - run --refresh'
    return tree, None


@dataclass
class _Catalog:
    """A marketplace as --refresh read it: the canonical URL, the ref and the address as written,
    the catalog commit and the plugin entries by name. state is '' once read; else missing, failed,
    unsupported or unsafe, with the detail that settles every row of the marketplace."""
    url: str
    ref: str
    address: str
    commit: str = ''
    entries: Optional[Dict[str, object]] = None
    state: str = ''
    detail: str = ''


@dataclass
class _Source:
    """What a row's source names before any fetch (§5.1): the canonical URL (empty when none), the
    address as written, the ref and the content root in the repository; or the status that settles
    the row, with the URL of the content repository when an unsafe path is what settles it (P19).
    raw is the repository as written, for the transport of an unsupported one."""
    url: str = ''
    address: str = ''
    ref: str = ''
    root: str = ''
    status: str = ''
    detail: str = ''
    raw: str = ''


@dataclass
class Resolved:
    """What a fetch of every source gave (§5.3): the resolutions, without the rows whose fetch
    failed; the repositories fetched; each problem as (row name, status or 'fetch failed', detail);
    and the source of each row that names one, by row name."""
    rows: List[Resolution] = field(default_factory=list)
    repos: List[str] = field(default_factory=list)
    problems: List[Tuple[str, str, str]] = field(default_factory=list)
    sources: Dict[str, _Source] = field(default_factory=dict)


def _entry_ref(entry: Mapping) -> str:
    """The ref a catalog entry names: sha, else ref, else the default branch."""
    for key in ('sha', 'ref'):
        v = entry.get(key)
        if isinstance(v, str) and v:
            return v
    return ''


def _bad_path(p: str) -> str:
    if _UNUSABLE_RE.search(p):
        return 'path %s holds a control character or is not Unicode' % printable(p)
    return 'path %s is not relative, or a segment is empty, "." or ".."' % p


def _row_source(row: ManifestRow, catalog: Optional[_Catalog], entry) -> _Source:
    """The source of a row: git+ names it; a plugin follows its catalog entry. catalog is the
    marketplace the row names, read; entry is the catalog's source of the plugin."""
    if row.source.startswith('git+'):
        repo, _, ref = row.source[4:].rpartition('@')
        return _Source(url=canonical_url(repo) or '', address=fetch_address(repo), ref=ref, raw=repo)
    if isinstance(entry, str):
        if not path_ok(entry):
            return _Source(url=catalog.url, status='unsafe-upstream', detail=_bad_path(entry))
        return _Source(url=catalog.url, address=catalog.address, ref=catalog.ref, root=entry)
    if not isinstance(entry, dict):
        return _Source(status='unsupported-source', detail='source %s' % type(entry).__name__)
    kind = entry.get('source')
    if kind == 'github':
        raw = GITHUB_URL % entry['repo'] if isinstance(entry.get('repo'), str) and entry['repo'] else ''
    elif kind in ('url', 'git-subdir'):
        raw = entry['url'] if isinstance(entry.get('url'), str) and entry['url'] else ''
    else:
        return _Source(status='unsupported-source', detail='source %s' % printable(str(kind)))
    if not raw:
        return _Source(status='unsupported-source',
                       detail='%s entry without %s' % (kind, 'repo' if kind == 'github' else 'url'))
    root = ''
    if kind == 'git-subdir':
        root = entry.get('path') if isinstance(entry.get('path'), str) else ''
        if not path_ok(root):
            return _Source(url=canonical_url(raw) or '', status='unsafe-upstream', detail=_bad_path(root))
    return _Source(url=canonical_url(raw) or '', address=fetch_address(raw), ref=_entry_ref(entry),
                   root=root, raw=raw)
