"""The state of a row: its live copy against its locked tree and the upstream."""
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Set, Tuple

from .base import case_insensitive, fs, git, make_scratch, posix_dirname, rmtree
from .tree import (
    frontmatter, hash_entries, is_ignored, is_text, link_in, read_disk, regime_flag, set_flag, without_flag)
from .target import Fleet, FleetError, LockLine, ManifestRow, Target, _link_rule
from .lock import kept_copies
from .sources import (
    Cache, Resolution, Tree, UnsafeTree, _entry_stays, _git_failure, _lock_path_reason, _write_file, cache_root,
    content_hash, read_resolution)


# --- row states -------------------------------------------------------------------------------------
# §6: every state with its bucket. A state is a stable code (ADR-010).
BUCKETS = {
    'identical': 'OK', 'local-only': 'OK',
    'unsnapshotted': 'REVIEW', 'patch-stale': 'REVIEW', 'patch-rejects': 'REVIEW',
    'update-available': 'UPDATE', 'regime-drift': 'UPDATE', 'adoptable': 'UPDATE', 'moved': 'UPDATE',
    'renamed': 'UPDATE', 'orphaned': 'UPDATE',
    'not-installed': 'INSTALL', 'missing': 'INSTALL',
    'conflict': 'BLOCKED', 'unreachable-commit': 'BLOCKED', 'lock-mismatch': 'BLOCKED',
    'unsafe-upstream': 'BLOCKED', 'kind-mismatch': 'BLOCKED', 'regime-invalid': 'BLOCKED',
    'upstream-missing': 'BLOCKED', 'unsupported-source': 'BLOCKED',
    'refresh-needed': 'REFRESH',
}
BUCKET_ORDER = ('OK', 'REVIEW', 'UPDATE', 'INSTALL', 'BLOCKED', 'REFRESH')


def make_patch(base: List[Tuple[str, bytes, bool]], live: List[Tuple[str, bytes, bool]],
               tmp_root: str) -> bytes:
    """The patch of the live copy against base (§3.6): both sides without the regime line, the
    ignored files left out, text LF folded, as `git diff --no-index` of the directories a/ and
    b/ in a scratch directory outside every target (§13 rule 7), so the paths are a/<file> and
    b/<file>. Empty when there is no difference."""
    scratch = make_scratch(tmp_root, 'patch')
    try:
        for side, entries in (('a', without_flag(base)), ('b', without_flag(live))):
            os.makedirs(fs(scratch + '/' + side), exist_ok=True)
            for rel, data, executable in entries:
                if is_ignored(rel):
                    continue
                if is_text(data):
                    data = data.replace(b'\r\n', b'\n')
                path = scratch + '/' + side + '/' + rel
                os.makedirs(fs(posix_dirname(path)), exist_ok=True)
                _write_file(path, data, executable)
        e = dict(os.environ)
        # Inside a repository git reads the diff paths against it and diffs nothing, so the
        # discovery stops at the scratch directory's parent, whatever encloses that.
        e['GIT_CEILING_DIRECTORIES'] = posix_dirname(scratch)
        p = git(['-C', scratch, 'diff', '--no-index', '--no-color', '--no-ext-diff', '--no-textconv',
                 '--no-prefix', '--', 'a', 'b'], capture=True, merge_stderr=True, env=e)
        if p.returncode not in (0, 1):
            raise FleetError('patch: git diff failed: %s' % _git_failure(p))
        return p.stdout
    finally:
        rmtree(scratch)


_PATCH_LINK_RE = re.compile(rb'^new (?:file )?mode 1[26]0000\r?$', re.M)
# The suffix the apply gives the patch of a --no-patch item.
REJECTED = '.rejected'


def replay(entries: List[Tuple[str, bytes, bool]], patch: bytes, tmp_root: str,
           reverse: bool = False) -> Optional[List[Tuple[str, bytes, bool]]]:
    """A patch applied to entries in a scratch directory outside every target (§13 rule 7): the
    entries are written LF-folded, git apply -p1 [-R] --whitespace=nowarn runs with every CRLF of
    the patch folded (a lone CR is content), and the result is read back. None when git refuses
    the patch, when the patch makes a link or a submodule (a committed patch could point a link at a
    private file, which the new copy would then hold), and when the entries hold a link or a path
    that _entry_stays refuses: one that can leave the scratch directory, one with a .git segment,
    which git would read there, and on Windows each name that is not safe on every system. Nothing
    is written then. A file row's one entry carries the upstream base name, which is also the patch
    path."""
    if link_in(entries) is not None or _PATCH_LINK_RE.search(patch) or not all(_entry_stays(rel) for rel, _, _ in entries):
        return None
    scratch = make_scratch(tmp_root, 'replay')
    try:
        for rel, data, executable in entries:
            if is_text(data):
                data = data.replace(b'\r\n', b'\n')
            path = scratch + '/' + rel
            os.makedirs(fs(posix_dirname(path)), exist_ok=True)
            _write_file(path, data, executable)
        e = dict(os.environ)
        # Inside a repository git reads the patch paths against it and patches nothing, so the
        # discovery stops at the scratch directory's parent, whatever encloses that.
        e['GIT_CEILING_DIRECTORIES'] = posix_dirname(scratch)
        p = git(['-C', scratch, 'apply', '-p1'] + (['-R'] if reverse else []) + ['--whitespace=nowarn'],
                stdin=patch.replace(b'\r\n', b'\n'), capture=True, merge_stderr=True, env=e)
        out = read_disk(scratch) if p.returncode == 0 else None
        return None if out is None or link_in(out) is not None else out
    finally:
        rmtree(scratch)


def _lf(entry: Tuple[str, bytes, bool]) -> Tuple[str, bytes, bool]:
    return (entry[0], entry[1].replace(b'\r\n', b'\n') if is_text(entry[1]) else entry[1], entry[2])


def _merge_file(base: Optional[Tuple[str, bytes, bool]], patched: Optional[Tuple[str, bytes, bool]],
                newest: Optional[Tuple[str, bytes, bool]], room: str, env: Mapping[str, str],
                index: int) -> Tuple[Optional[Tuple[str, bytes, bool]], bool]:
    """One file of the three-way merge, its three sides LF-folded: (the file, None when it is
    gone, and whether it is a conflict). One side's change alone wins, an addition or a deletion
    included, and so does the same change on both sides. Three different contents merge with git
    merge-file --diff3 when the changes are apart. The executable bit takes the side that changed
    it: it has two values, so both sides that change it set it alike."""
    if patched == newest:
        return patched, False
    if patched == base:
        return newest, False
    if newest == base:
        return patched, False
    if base is None:
        return patched, True    # both sides add the file, with another content
    if patched is None or newest is None:
        return patched, True    # deleted on one side, changed on the other
    if not all(is_text(e[1]) for e in (base, patched, newest)):
        return patched, True    # a binary file changed on both sides
    work = room + '/' + str(index)
    os.makedirs(fs(work))
    for name, entry in (('ours', patched), ('base', base), ('theirs', newest)):
        _write_file(work + '/' + name, entry[1], False)
    # §13 rule 7: the discovery of a repository stops at the scratch directory's parent, whatever
    # encloses that.
    env['GIT_CEILING_DIRECTORIES'] = posix_dirname(room)
    p = git(['-C', work, 'merge-file', '-p', '--diff3', 'ours', 'base', 'theirs'], capture=True, merge_stderr=True, env=env)
    # The exit value of git merge-file is the number of conflicts, 127 at most; an error is
    # negative, 255 as the process reports it. What it prints is the merge, with markers after a
    # conflict; its error text rides in stdout with merge_stderr, and the patched file stays then.
    best = p.stdout if p.stdout and 0 <= p.returncode < 128 else patched[1]
    executable = patched[2] if newest[2] == base[2] else newest[2]
    return (patched[0], best, executable), p.returncode != 0


def merge(base: List[Tuple[str, bytes, bool]], patched: List[Tuple[str, bytes, bool]],
          newest: List[Tuple[str, bytes, bool]],
          tmp_root: str) -> Tuple[Optional[List[Tuple[str, bytes, bool]]], List[str]]:
    """The three-way merge of §3.6, per file: base is the tree the patch was written against,
    patched the same tree with the patch replayed, newest the tree an item would write, all three
    without the regime line. The sides are LF-folded, and git merge-file runs in a scratch
    directory outside every target (§13 rule 7). The result is (the entries, the files that
    conflict): the entries are the best effort, with the conflict markers of git where lines meet
    and the patched file where no merge is possible, so a caller that refuses a conflict reads the
    second element alone. (None, no file) when a side holds a link or a path that _entry_stays
    refuses: the refusals of replay."""
    sides = (base, patched, newest)
    if any(link_in(side) is not None for side in sides) \
            or not all(_entry_stays(rel) for side in sides for rel, _, _ in side):
        return None, []
    at: Dict[str, List[Optional[Tuple[str, bytes, bool]]]] = {}
    for i, side in enumerate(sides):
        for entry in side:
            at.setdefault(entry[0], [None, None, None])[i] = _lf(entry)
    out, conflicts = [], []
    scratch = make_scratch(tmp_root, 'merge')
    try:
        env = dict(os.environ)
        for index, rel in enumerate(sorted(at)):
            merged, conflict = _merge_file(*at[rel], scratch, env, index)
            if conflict:
                conflicts.append(rel)
            if merged is not None:
                out.append(merged)
    finally:
        rmtree(scratch)
    return out, conflicts


def patched(target: List[Tuple[str, bytes, bool]], patch: bytes,
            base: Optional[List[Tuple[str, bytes, bool]]],
            tmp_root: str) -> Tuple[Optional[List[Tuple[str, bytes, bool]]], str, List[str]]:
    """The tree of an item with the patch on it, without the regime line: replayed when git apply
    takes the patch; else merged three-way (§3.6) against base, the tree the patch was written
    against, when that is given and is another tree. (the entries, replays or merges, the files
    that conflict); no entries when the patch is refused on both trees. The entries are the best
    effort of the merge when files conflict."""
    want = without_flag(target)
    entries = replay(want, patch, tmp_root)
    if entries is not None:
        return entries, 'replays', []
    if base is None or content_hash(base) == content_hash(want):
        return None, '', []
    ours = replay(base, patch, tmp_root)
    if ours is None:
        return None, '', []
    merged, conflicts = merge(base, ours, want, tmp_root)
    return merged, 'merges' if merged is not None else '', conflicts


def reject_reason(commit: str, conflicts: List[str]) -> str:
    """The detail of a row held as patch-rejects: the commit whose tree refuses the patch, and the
    files that conflict when the merge came that far."""
    if conflicts:
        return 'the patch conflicts with %s in %s' % (commit[:12], ', '.join(conflicts))
    return 'the patch does not replay onto %s' % commit[:12]


@dataclass
class RowState:
    """One row with its state of §6. row is None for an orphaned lock line. commit is the adoption
    commit of an adoptable row and the install commit of an INSTALL row, the one at names (§8);
    live is the §3.5 hash of the live copy, None when dest is absent; flag_live and flag_want are
    the regime of the live copy and the declared one (P6), None where no SKILL.md decides them;
    unknown is a locked commit that is -, or that a new source does not have (§5.4)."""
    name: str
    state: str
    detail: str
    row: Optional[ManifestRow]
    lock: Optional[LockLine]
    res: Optional[Resolution]
    commit: str = ''
    at: str = ''
    source_change: bool = False
    off_ref: bool = False
    unknown: bool = False
    live: Optional[str] = None
    flag_live: Optional[bool] = None
    flag_want: Optional[bool] = None


def _skill_of(entries: List[Tuple[str, bytes, bool]]) -> Optional[bytes]:
    """The top-level SKILL.md of a directory tree's entries, None without one."""
    return next((data for rel, data, _ in entries if rel == 'SKILL.md'), None)


def _flag_at(tree: Optional[Tree]) -> Optional[bool]:
    """The regime a copy of tree carries by the §3.7 test: None for a file tree or a tree with no
    SKILL.md; False for a SKILL.md without frontmatter."""
    if tree is None or tree.kind != 'dir':
        return None
    data = _skill_of(tree.entries)
    return None if data is None else regime_flag(data)


def _skill_frontmatter(tree: Optional[Tree]) -> bool:
    """§3.7 Frontmatter required: tree is a directory whose SKILL.md has frontmatter."""
    data = _skill_of(tree.entries) if tree is not None and tree.kind == 'dir' else None
    return data is not None and frontmatter(data) is not None


def with_flag(entries: List[Tuple[str, bytes, bool]]) -> List[Tuple[str, bytes, bool]]:
    """entries with the regime line set on the top-level SKILL.md (the §3.7 write)."""
    out = []
    for rel, data, executable in entries:
        if rel == 'SKILL.md':
            flagged = set_flag(data, True)
            if flagged is not None:
                data = flagged
        out.append((rel, data, executable))
    return out


class Checker:
    """§6: the state of every row of a target, read from the fleet files, the live copies and the
    cache; nothing is written. The stored resolution of the target (§5.3) is read once: when it
    does not count, every row is refresh-needed. states() is computed once."""

    def __init__(self, engine: 'Engine', t: Target, fleet: Fleet):
        self.engine = engine
        self.t = t
        self.fleet = fleet
        self.cache = Cache(cache_root(engine.env), engine.env)
        self.resolution = read_resolution(self.cache.root, t, fleet)
        self._states: Optional[List[RowState]] = None
        self._content: Dict[Tuple[str, str], str] = {}    # (url, object id of <commit>:<path>) -> content hash

    def states(self) -> List[RowState]:
        """The manifest rows in manifest order, then the orphaned lock lines by name."""
        if self._states is None:
            rows = {r.name for r in self.fleet.rows}
            orphans = {n: line for n, line in self.fleet.lock.items() if n not in rows}
            claimed: Set[str] = set()
            out = [self._state(row, orphans, claimed) for row in self.fleet.rows]
            out += [RowState(n, 'orphaned', 'lock line for %s at %s - no row claims it' % (line.dest, line.commit[:12]),
                             None, line, None)
                    for n, line in sorted(orphans.items()) if n not in claimed]
            self._states = out
        return self._states

    def unmapped(self) -> List[str]:
        """§6 Unmanaged files, as paths relative to the root, sorted: every directory under skills/
        that holds a SKILL.md and every .md file under agents/ and rules/ that no dest covers. A
        dest covers a path when it equals or contains it, compared without regard to case where
        the filesystem ignores case (§13 rule 15)."""
        root = self.t.root
        fold = (lambda s: s.lower()) if case_insensitive(root) else (lambda s: s)
        dests = [fold(r.dest) for r in self.fleet.rows]
        found = []

        def scan(container: str, want_skill: bool) -> None:
            directory = root + '/' + container
            if not os.path.isdir(fs(directory)):
                return
            with os.scandir(fs(directory)) as it:
                if want_skill:
                    names = [e.name for e in it if e.is_dir()]
                else:
                    names = [e.name for e in it if e.is_file() and e.name.lower().endswith('.md')]
            for name in names:
                path = container + '/' + name
                if want_skill and not os.path.isfile(fs(directory + '/' + name + '/SKILL.md')):
                    continue
                covered = fold(path)
                if not any(covered == d or covered.startswith(d + '/') for d in dests):
                    found.append(path)

        scan('skills', True)
        for container in ('agents', 'rules'):
            scan(container, False)
        return sorted(found)

    def orphaned_patches(self) -> List[str]:
        """The names of fleet/patches/*.patch that no row names, sorted."""
        names = {r.name for r in self.fleet.rows}
        if not os.path.isdir(fs(self.t.patches_dir)):
            return []
        with os.scandir(fs(self.t.patches_dir)) as it:
            found = [e.name[:-6] for e in it if e.is_file() and e.name.endswith('.patch') and len(e.name) > 6]
        return sorted(n for n in found if n not in names)

    def rejected_patches(self) -> List[str]:
        """The names of fleet/patches/*.patch.rejected, sorted: the patches a --no-patch apply set
        aside."""
        if not os.path.isdir(fs(self.t.patches_dir)):
            return []
        with os.scandir(fs(self.t.patches_dir)) as it:
            found = [e.name[:-len('.patch' + REJECTED)] for e in it
                     if e.is_file() and e.name.endswith('.patch' + REJECTED)
                     and len(e.name) > len('.patch' + REJECTED)]
        return sorted(found)

    def blockers(self) -> List[str]:
        """The kept copies of the target (§12) as full paths, sorted."""
        return [self.t.root + '/' + rel for rel in kept_copies(self.t.root)]

    def _patch(self, name: str) -> Optional[bytes]:
        """The patch of a row, None without one."""
        path = self.t.patches_dir + '/' + name + '.patch'
        if not os.path.isfile(fs(path)):
            return None
        with open(fs(path), 'rb') as fh:
            return fh.read()

    def _state(self, row: ManifestRow, orphans: Dict[str, LockLine], claimed: Set[str]) -> RowState:
        """§6 Order of evaluation, steps 1 to 8, with the trust rules of §5.4."""
        cache, t = self.cache, self.t
        lock = self.fleet.lock.get(row.name)
        res = self.resolution[0].get(row.name) if self.resolution is not None else None
        live_path = t.root + '/' + row.dest
        # A file row's entry carries the upstream base name, which is the patch path (§3.6).
        base = (res.path if res is not None and res.path else row.path).rpartition('/')[2]
        live = read_disk(live_path, base) if os.path.lexists(fs(live_path)) else None
        st = RowState(row.name, '', '', row, lock, res)
        st.live = hash_entries(live) if live is not None else None
        skill = _skill_of(live) if live is not None and os.path.isdir(fs(live_path)) else None
        st.flag_live = None if skill is None else regime_flag(skill)

        def done(state: str, detail: str = '') -> RowState:
            st.state, st.detail = state, detail
            return st

        # 1. The stored resolution, then the objects the check reads.
        if self.resolution is None:
            return done('refresh-needed', 'the stored resolution does not count - run --refresh')
        if res is None:
            return done('refresh-needed', 'not resolved by the last --refresh - run --refresh')
        # 2. What the source answered, then the trees the check reads.
        if res.status in ('unsupported-source', 'unsafe-upstream'):
            return done(res.status, res.detail)
        newest = None
        if res.status == 'ok':
            try:
                newest = cache.read_tree(res.url, res.commit, res.path)
            except UnsafeTree as e:
                return done('unsafe-upstream', e.reason)
            if newest is None:
                return done('refresh-needed', 'the newest tree is not in the cache - run --refresh')
        st.flag_want = (row.regime == 'slash') if row.regime in ('slash', 'auto') else _flag_at(newest)
        dash = lock is not None and lock.commit == '-'
        locked = None
        reason = _lock_path_reason(lock.path) if lock is not None else None
        if reason is not None:
            return done('unsafe-upstream', reason)
        if lock is not None and not dash and res.url:
            try:
                locked = cache.read_tree(res.url, lock.commit, lock.path)
            except UnsafeTree as e:
                return done('unsafe-upstream', e.reason)
        for tree, which in ((newest, 'newest'), (locked, 'locked')):
            if tree is not None and row.expect_kind != 'any' and tree.kind != row.expect_kind:
                return done('kind-mismatch', 'dest %s but the %s tree is %s'
                            % (row.dest, which, 'a directory' if tree.kind == 'dir' else 'a file'))
        if res.status == 'upstream-missing':
            return done(res.status, res.detail)
        if row.regime in ('slash', 'auto') and not _skill_frontmatter(newest):
            return done('regime-invalid', 'regime %s but the upstream is not a directory with a SKILL.md '
                        'that has frontmatter' % row.regime)
        # 3. Trust in the lock line.
        st.source_change = lock is not None and lock.url != res.url
        on_ref = False
        if lock is not None and not dash:
            has_it = bool(res.url) and cache.reachable(res.url, lock.commit)
            if not has_it:
                if not st.source_change:
                    return done('unreachable-commit', 'commit %s is in no branch or tag of the source'
                                % lock.commit[:12])
                # §5.4: a commit the new source lacks is unknown.
                dash, locked = True, None
            elif locked is None:
                return done('lock-mismatch', 'path %s is not at commit %s' % (lock.path, lock.commit[:12]))
            elif locked.hash() != lock.tree:
                return done('lock-mismatch', 'the lock says %s, commit %s has %s'
                            % (lock.tree, lock.commit[:12], locked.hash()))
            else:
                on_ref = cache.on_ref(res.url, lock.commit, res.commit)
        st.off_ref = lock is not None and not on_ref
        st.unknown = dash
        if on_ref and live is None and row.regime == 'upstream':
            st.flag_want = _flag_at(locked)    # P6: an absent copy comes back as the locked tree
        # A file row: the tree of the lock line has the base name of its own path, which the
        # upstream can have changed since.
        pinned = live
        if lock is not None and live is not None and not os.path.isdir(fs(live_path)):
            pinned = [(lock.path.rpartition('/')[2],) + live[0][1:]]
        # 4. Presence.
        if lock is None:
            if live is None:
                st.commit, st.at = res.commit, 'newest'
                return done('not-installed')
            claim = next((l for l in orphans.values() if l.dest.lower() == row.dest.lower()), None)
            if claim is not None:
                claimed.add(claim.name)
                st.commit = claim.commit
                return done('renamed', 'the lock line %s has this dest' % claim.name)
            adopted = self._adopt(st, res, live, self._patch(row.name), None, done)
            if adopted is not None:
                return adopted
            return done('conflict', 'content at %s matches no commit of the source' % row.dest)
        if lock.dest.lower() != row.dest.lower():
            return self._moved(st, res, pinned, locked, on_ref, done)
        if live is None:
            st.commit, st.at = (lock.commit, 'locked') if on_ref else (res.commit, 'newest')
            if on_ref:
                return done('missing')
            return done('missing', 'locked commit %s is off-ref - installs at newest %s'
                        % (lock.commit[:12], res.commit[:12]))
        # 5. The live copy against the locked tree.
        patch = self._patch(row.name)
        matched, locked_content = self._matches(pinned, locked, lock.tree, patch)
        if not matched:
            adopted = self._adopt(st, res, live, patch, None if dash else lock.commit, done)
            if adopted is not None:
                return adopted
            link = link_in(live)
            if link is not None:
                return done('unsnapshotted' if patch is None else 'patch-stale',
                            'a link at %s - no patch can hold it, so replace or remove it' % link)
            if patch is not None and content_hash(pinned) == locked_content:
                return done('patch-stale', 'the live copy has none of the edits of the patch - to put them back, '
                            'delete %s and install the row again; --snapshot %s deletes the patch' % (row.dest, row.name))
            # --snapshot refuses a commit that is unknown.
            steps = 'the locked commit is unknown: run --adopt %s --at <commit>, then --snapshot %s' \
                % (row.name, row.name) if dash else 'run --snapshot %s' % row.name
            if patch is not None:
                return done('patch-stale', 'the patch does not give the live copy - ' + steps)
            return done('unsnapshotted', 'a local edit with no patch - ' + steps)
        # 6. The newest tree against the locked tree. A patch that git apply refuses on the new
        # tree merges against the locked one (§3.6); patch-rejects when both fail.
        if newest.content_hash() != locked_content:
            if patch is not None:
                _entries, _how, conflicts = patched(newest.entries, patch,
                                                    without_flag(locked.entries) if locked is not None else None,
                                                    self.engine.tmp_root)
                if _entries is None or conflicts:
                    return done('patch-rejects', reject_reason(res.commit, conflicts))
            return done('update-available', '%s -> %s' % (lock.commit[:12], res.commit[:12]))
        # 7. The regime (P6: the declared flag of an upstream row is the newest tree's).
        if st.flag_live is not None and st.flag_want is not None and st.flag_live != st.flag_want:
            return done('regime-drift', 'live %s, declared %s'
                        % ('slash' if st.flag_live else 'auto', 'slash' if st.flag_want else 'auto'))
        # 8.
        return done('local-only' if patch is not None else 'identical')

    def _adopt(self, st: RowState, res: Resolution, live: List[Tuple[str, bytes, bool]],
               patch: Optional[bytes], exclude: Optional[str], done) -> Optional[RowState]:
        """adoptable at the matching commit; unsafe-upstream when a candidate tree, which §5.2
        counts among the trees read for the row, is refused; None when no commit matches."""
        try:
            hit = self._adoptable(res, live, patch, exclude)
        except UnsafeTree as e:
            return done('unsafe-upstream', e.reason)
        if hit is None:
            return None
        st.commit = hit
        return done('adoptable', 'the live copy matches %s' % hit[:12])

    def _adoptable(self, res: Resolution, live: List[Tuple[str, bytes, bool]], patch: Optional[bytes],
                   exclude: Optional[str]) -> Optional[str]:
        """§6 Adoptable: the newest commit of the source's history whose tree equals the live copy,
        the regime line dropped and the patch reversed; None when the patch does not reverse or no
        commit matches. exclude is the commit the row's own lock line names. The content hash of
        a tree is read once per object id."""
        base = without_flag(live)
        if patch is not None:
            base = replay(base, patch, self.engine.tmp_root, reverse=True)
            if base is None:
                return None
        want = content_hash(base)
        for commit in self.cache.history(res.url, res.commit, res.path):
            if commit == exclude:
                continue
            oid = self.cache.object_id(res.url, commit, res.path)
            if oid is None:
                continue
            key = (res.url, oid)
            if key not in self._content:
                tree = self.cache.read_tree(res.url, commit, res.path)
                self._content[key] = '' if tree is None else tree.content_hash()
            if self._content[key] == want:
                return commit
        return None

    def _matches(self, live: List[Tuple[str, bytes, bool]], locked: Optional[Tree], lock_tree: str,
                 patch: Optional[bytes]) -> Tuple[bool, Optional[str]]:
        """Step 5: whether the live copy equals the locked tree plus the patch (§3.7: the regime
        line ignored, CRLF folded), and the content hash of the locked tree. With commit - the
        locked tree cannot be read: the live copy, the patch reversed, is hashed three ways
        against the lock's hash, and the content hash is the one the patch-reversed copy settles
        to (None when nothing matches)."""
        tmp = self.engine.tmp_root
        if locked is not None:
            if patch is not None:
                want = replay(without_flag(locked.entries), patch, tmp)
                if want is None:
                    return False, locked.content_hash()
                return content_hash(live) == content_hash(want), locked.content_hash()
            return content_hash(live) == content_hash(locked.entries), locked.content_hash()
        base = live
        if patch is not None:
            base = replay(live, patch, tmp, reverse=True)
            if base is None:
                return False, None
        for variant in (base, without_flag(base), with_flag(base)):
            if hash_entries(variant) == lock_tree:
                return True, content_hash(without_flag(base))
        return False, None

    def _moved(self, st: RowState, res: Resolution, live: Optional[List[Tuple[str, bytes, bool]]],
               locked: Optional[Tree], on_ref: bool, done) -> RowState:
        """The moved table of §6: the lock line's dest differs from the manifest's."""
        row, lock = st.row, st.lock
        old = os.path.lexists(fs(self.t.root + '/' + lock.dest))
        if live is None and old:
            rule = _link_rule(self.t, self.t.fleet, lock.dest)
            if rule is not None:
                return done('conflict', 'the lock line cannot move: %s' % rule)
        if live is None:
            if not old:
                st.commit, st.at = (lock.commit, 'locked') if on_ref else (res.commit, 'newest')
                return done('missing', 'the lock names %s; installs at %s %s'
                            % (lock.dest, 'the locked commit' if on_ref else 'newest', st.commit[:12]))
            return done('moved', 'renames %s to %s' % (lock.dest, row.dest))
        patch = self._patch(row.name)
        ok, _ = self._matches(live, locked, lock.tree, patch)
        # The copy must carry the regime too: the declared one, else the locked tree's.
        want = (row.regime == 'slash') if row.regime in ('slash', 'auto') else _flag_at(locked)
        if ok and (want is None or st.flag_live is None or st.flag_live == want):
            return done('moved', 'the lock line moves to %s%s' % (row.dest, '; %s is unmanaged' % lock.dest if old else ''))
        return done('conflict', 'content at %s is not the locked tree' % row.dest)


SCRATCH_RE = re.compile(r'skills-resync-scratch-([0-9]+)-')
