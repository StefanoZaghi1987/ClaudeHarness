"""The one-time conversion of an installation of the inventory engine."""
import os
import re
import sys
from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from .base import canonical_path, fs, posix_dirname, reason_of, rename_retry, slash
from .tree import hash_entries, read_disk, regime_flag, without_flag
from .target import (
    FORMAT_LINE, FleetError, LockLine, ManifestRow, Target, _link_rule, load_fleet, manifest_rows, parse_manifest,
    parse_marketplaces, read_fleet_file, write_fleet_bytes, write_fleet_file, write_lock)
from .lock import kept_copies, write_fleet_git_files
from .sources import Cache, Resolution, Resolved, Tree, UnsafeTree, _Source, _field, cache_root, write_resolution
from .state import _flag_at, _skill_of, replay, with_flag


# --- the migration from the inventory layout (§17) ------------------------------------------------
# Where the old engine's directory is inside fleet/ and inside fleet.new-*.
LEGACY = '/legacy/skills-resync'


class Refused(Exception):
    """A refusal of --migrate: the text that follows 'migrate: '."""


def _same_dest(a: str, b: str) -> bool:
    """§3.3: two dest values that one manifest cannot hold: equal, or one contains the other."""
    a, b = a.lower(), b.lower()
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def _io_reason(e: Exception) -> str:
    """The file and the reason of an I/O failure, without the fs() prefix."""
    name = getattr(e, 'filename', None)
    text = reason_of(e)
    if not isinstance(name, str):
        return text
    name = slash(name)
    return '%s: %s' % (name[4:] if name.startswith('//?/') else name, text)


class Migration:
    """§17 and ADR-015: the one-time conversion of an installation of the inventory engine.
    read_inputs() reads the inventory, the starter and the marketplaces; decide() fetches every
    source and decides the manifest rows, the lock lines and the regimes. Neither writes in the
    target; run() is the whole command. notes are the lines of the report that name a row and a reason."""

    def __init__(self, engine: 'Engine', t: Target, args: 'Args'):
        self.engine = engine
        self.t = t
        self.args = args
        self.old = t.root + '/skills/skills-resync'
        env = engine.env
        self.inventory = canonical_path(args.inventory or env.get('INVENTORY')
                                        or self.old + '/scripts/inventory.tsv')
        self.patches = canonical_path(args.patches or env.get('PATCHES') or self.old + '/scripts/patches')
        self.starter = canonical_path(args.from_)
        self.cache = Cache(cache_root(env), env)
        self.rows: List[ManifestRow] = []
        self.baselines: Dict[str, str] = {}    # of the inventory rows only
        self.marketplaces: Dict[str, Tuple[str, str]] = {}
        self.left_out: List[str] = []
        self.resolved = Resolved()
        self.lock: List[LockLine] = []
        self.notes: List[str] = []

    def run(self) -> int:
        """§17 under the apply lock, then the report."""
        try:
            with self.engine.hold_lock(self.t):
                self._preconditions()
                self.read_inputs()
                self.decide()
                self._build()
        except Refused as e:
            print('migrate: %s' % e, file=sys.stderr)
            return 1
        except (OSError, ValueError) as e:
            # ValueError: a value that no file and no argument can hold.
            print('migrate: %s' % _io_reason(e), file=sys.stderr)
            return 1
        commits = {l.name: l.commit[:7] for l in self.lock}
        for row in self.rows:
            print('migrate: %s %s %s' % (row.name, commits.get(row.name, '-'), row.regime))
        for note in self.notes:
            print('migrate: %s' % note)
        for name in self.left_out:
            print('migrate: %s left out - the inventory has a row with this name or dest' % name)
        legacy = self.t.fleet + LEGACY
        if os.path.lexists(fs(legacy)):
            print('migrate: copy the rulings from %s/RULINGS.md and the L-flag index of %s/SKILL.md into '
                  'fleet/RULINGS.md by hand' % (legacy, legacy))
        return 0

    def _preconditions(self) -> None:
        """§17 step 1 and P15."""
        root = self.t.root
        if os.path.lexists(fs(self.t.fleet)):
            raise Refused('%s exists' % self.t.fleet)
        found = [root + '/' + rel for rel in kept_copies(root)]
        if os.path.lexists(fs(root + '/.skills-resync.lock')):
            found.append(root + '/.skills-resync.lock')
        for path in found:
            if path.startswith(root + '/fleet.new-'):
                raise Refused('an earlier migration stopped after it moved the old engine - %s' % self._steps_back(path))
            raise Refused('%s exists - resolve it with the old engine first' % path)
        old = canonical_path(self.old)
        if self.engine.engine_dir == old or self.engine.engine_dir.startswith(old + '/'):
            raise Refused('run the new engine from outside %s' % self.old)

    def _steps_back(self, new: str) -> str:
        return 'move %s back to %s, delete %s, and run --migrate again' % (new + LEGACY, self.old, new)

    def _build(self) -> None:
        """§17 steps 3, 7 and 8: fleet.new-<random> is built and loaded whole, the old engine moves
        into it, and it becomes fleet/. Until that move a failure or a stop removes it; after it,
        it holds the only copy of the old engine and stays."""
        new = self.t.root + '/fleet.new-' + os.urandom(4).hex()
        try:
            self._write_files(new)
            fleet = load_fleet(self.t, new)
            # With the resolution stored, the next plan needs no --refresh.
            write_resolution(self.cache.root, self.t, fleet, self.resolved.rows, self.resolved.repos)
            if os.path.lexists(fs(self.old)):
                os.makedirs(fs(posix_dirname(new + LEGACY)))
                msg = rename_retry(self.old, new + LEGACY)
                if msg is not None:
                    raise Refused('could not move the old engine aside (in use?), nothing changed - %s' % msg)
            write_fleet_git_files(new)
            msg = rename_retry(new, self.t.fleet)
            if msg is not None:
                raise Refused(msg)
        except BaseException as e:
            # The disk decides, not a flag: a signal can arrive between the rename and the next line.
            if not os.path.lexists(fs(new + LEGACY)):
                self.engine.discard_new(new, 'migrate')
                raise
            if not isinstance(e, Exception):
                raise
            raise Refused('%s - the old engine is already moved: %s' % (_io_reason(e), self._steps_back(new)))

    def _write_files(self, new: str) -> None:
        """The manifest, the marketplace table, the lock and the patches."""
        os.makedirs(fs(new + '/patches'))
        lines = [FORMAT_LINE]
        for r in self.rows:
            dest = '-' if r.dest == 'skills/' + r.name else r.dest
            lines.append('\t'.join([r.name, r.source, r.path, dest] + ([] if r.regime == 'upstream' else [r.regime])))
        write_fleet_file(new + '/manifest.tsv', lines)
        write_fleet_file(new + '/marketplaces.tsv',
                         ['\t'.join([name, url] + ([ref] if ref else []))
                          for name, (url, ref) in sorted(self.marketplaces.items())])
        write_lock(new + '/lock.tsv', self.lock)
        if not os.path.isdir(fs(self.patches)):
            return
        with os.scandir(fs(self.patches)) as it:
            names = sorted(e.name for e in it if e.is_file() and e.name.endswith('.patch'))
        for name in names:
            with open(fs(self.patches + '/' + name), 'rb') as fh:
                data = fh.read()
            write_fleet_bytes(new + '/patches/' + name, data)

    def read_inputs(self) -> None:
        """§17 steps 1 and 4: the inventory rows, then the starter's rows whose name and dest no
        inventory row uses; the --marketplace entries, then the starter's others."""
        self.rows = self._inventory_rows()
        given = self._given_marketplaces()
        missing = sorted({r.source.partition('@')[2] for r in self.rows if not r.source.startswith('git+')}
                         - set(given))
        if missing:
            raise Refused('no --marketplace <name>=<url> for %s' % ', '.join(missing))
        if (self.args.patches or self.engine.env.get('PATCHES')) and not os.path.isdir(fs(self.patches)):
            raise Refused('no patches directory at %s' % self.patches)
        manifest = self.starter + '/manifest.tsv'
        if not os.path.isfile(fs(manifest)):
            raise Refused('%s has no manifest.tsv' % self.starter)
        starter = parse_manifest(manifest)
        self.marketplaces = dict(parse_marketplaces(self.starter + '/marketplaces.tsv'))
        self.marketplaces.update(given)
        used = list(self.rows)
        for row in starter:
            if any(r.name.lower() == row.name.lower() or _same_dest(r.dest, row.dest) for r in used):
                self.left_out.append(row.name)
                continue
            market = '' if row.source.startswith('git+') else row.source.partition('@')[2]
            if market and market not in self.marketplaces:
                raise FleetError('%s: line %d: marketplace %s is not in marketplaces.tsv'
                                 % (manifest, row.line, market))
            self.rows.append(row)
        # load_fleet() has this rule too; here, before the fetch, it names the file the row is from.
        for row in self.rows:
            rule = _link_rule(self.t, self.t.root, row.dest)
            if rule is not None:
                raise FleetError('%s: line %d: %s' % (self.inventory if row.name in self.baselines else manifest,
                                                      row.line, rule))

    def _inventory_rows(self) -> List[ManifestRow]:
        if not os.path.isfile(fs(self.inventory)):
            raise Refused('no inventory at %s' % self.inventory)
        recs = []
        for n, f in read_fleet_file(self.inventory, False):
            if len(f) not in (4, 5) or not f[3]:
                raise FleetError('%s: line %d: an inventory line holds a name, a source, a path, a baseline '
                                 'and an optional dest, separated by tabs' % (self.inventory, n))
            dest = f[4] if len(f) == 5 else ''
            # The inventory's dest is relative to the skills directory, the manifest's to the root.
            if dest.startswith('../'):
                dest = dest[3:]
            elif dest:
                dest = 'skills/' + dest
            recs.append((n, [f[0], f[1], f[2], dest or '-']))
            self.baselines[f[0]] = f[3]
        return manifest_rows(self.inventory, recs)

    def _given_marketplaces(self) -> Dict[str, Tuple[str, str]]:
        out: Dict[str, Tuple[str, str]] = {}
        for value in self.args.marketplace:
            name, _, url = value.partition('=')
            # A line of marketplaces.tsv must be able to hold both; an argument that is not UTF-8
            # arrives with surrogates.
            if not name or not url or name.startswith('#') or re.search('[\t\r\n\ud800-\udfff]', value):
                raise Refused('--marketplace takes <name>=<url>, not %r' % value)
            if name in out:
                raise Refused('--marketplace gives %s twice' % name)
            out[name] = (url, '')
        return out

    def decide(self) -> None:
        """§17 steps 2, 4, 5 and 6, in memory."""
        self.resolved = self.engine.resolve_rows(self.cache, self.rows, self.marketplaces)
        self.notes = ['%s: %s - %s' % p for p in self.resolved.problems]
        resolutions = {r.name: r for r in self.resolved.rows}
        for i, row in enumerate(self.rows):
            if row.name not in self.baselines:
                continue
            res = resolutions.get(row.name)
            baseline = self.baselines[row.name]
            live, why = self._live(row)
            commit, tree = '-', None
            if baseline != '-':
                commit, tree = self._find(res, baseline)
                self.lock.append(self._lock_line(row, res, commit, tree, live, baseline))
            if row.expect_kind == 'dir':
                if commit == '-':
                    tree = self._newest(res)
                self.rows[i] = replace(row, regime=self._regime(row, live, why, tree))

    def _live(self, row: ManifestRow) -> Tuple[Optional[List[Tuple[str, bytes, bool]]], str]:
        """The entries of the live copy, or None with the reason."""
        path = self.t.root + '/' + row.dest
        if not os.path.lexists(fs(path)):
            return None, 'the live copy is absent'
        if not os.path.isdir(fs(path)):
            return None, 'the live copy is not a directory'
        try:
            return read_disk(path), ''
        except OSError as e:
            return None, 'the live copy cannot be read: %s' % e.strerror

    def _find(self, res: Optional[Resolution], baseline: str) -> Tuple[str, Optional[Tree]]:
        """The newest commit of the source's ref whose tree has the baseline under the inventory
        hash rule, with that tree; ('-', None) without one. A path that is gone from the newest
        commit still has a history."""
        if res is not None and res.url and res.commit and res.path:
            for commit in self.cache.history(res.url, res.commit, res.path):
                try:
                    tree = self.cache.read_tree(res.url, commit, res.path)
                except UnsafeTree:
                    continue
                if tree is not None and tree.kind == 'dir' and hash_entries(tree.entries, ignore=False) == baseline:
                    return commit, tree
        return '-', None

    def _newest(self, res: Optional[Resolution]) -> Optional[Tree]:
        if res is None or res.status != 'ok':
            return None
        try:
            return self.cache.read_tree(res.url, res.commit, res.path)
        except UnsafeTree:
            return None

    def _lock_line(self, row: ManifestRow, res: Optional[Resolution], commit: str, tree: Optional[Tree],
                   live: Optional[List[Tuple[str, bytes, bool]]], baseline: str) -> LockLine:
        """§17 step 5. Without a commit, the line of P19: the URL of the content repository, - when
        the engine has none, and the hash of the rebuilt baseline."""
        src = self.resolved.sources.get(row.name, _Source())
        # A catalog is third-party data: _field keeps a tab or a line break out of the lock.
        return LockLine(name=row.name, dest=row.dest, url=_field(src.url), commit=commit,
                        path=_field(src.root + '/' + row.path if src.root else row.path),
                        tree=tree.hash() if tree is not None else self._rebuilt(row, live, baseline))

    def _rebuilt(self, row: ManifestRow, live: Optional[List[Tuple[str, bytes, bool]]], baseline: str) -> str:
        """The §3.5 hash of the baseline rebuilt from the live copy: the patch reversed, the regime
        line as it is, absent and present. The baseline as it is when no rebuild has it."""
        if live is None:
            return baseline
        bases = [live]
        patch = self.patches + '/' + row.name + '.patch'
        if os.path.isfile(fs(patch)):
            with open(fs(patch), 'rb') as fh:
                data = fh.read()
            # The regime line can sit inside the context of a hunk, so the patch is reversed on the
            # copy with the line and on the copy without it.
            bases = [replay(b, data, self.engine.tmp_root, reverse=True) for b in (live, without_flag(live))]
        for base in bases:
            for variant in () if base is None else (base, without_flag(base), with_flag(base)):
                if hash_entries(variant, ignore=False) == baseline:
                    return hash_entries(variant)
        return baseline

    def _regime(self, row: ManifestRow, live: Optional[List[Tuple[str, bytes, bool]]], why: str,
                upstream: Optional[Tree]) -> str:
        """§17 step 6: the regime that keeps what the live copy has."""
        skill = _skill_of(live) if live is not None else None
        up = _flag_at(upstream)
        if skill is None or up is None:
            if skill is None:
                why = why or 'the live SKILL.md cannot be read'
            else:
                why = 'the upstream SKILL.md cannot be read'
            self.notes.append('%s: regime not compared - %s' % (row.name, why))
            return 'upstream'
        flag = regime_flag(skill)
        return 'upstream' if flag == up else ('slash' if flag else 'auto')
