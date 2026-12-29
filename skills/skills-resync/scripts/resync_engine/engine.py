"""The command line, and the Engine that runs one command."""
import contextlib
import copy
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from typing import ContextManager, Dict, List, Mapping, Optional, Set, Tuple

from .base import (
    _has_entries, _is_link_like, canonical_path, copytree, fs, make_scratch, pad, pid_exists, posix_dirname,
    printable, reason_of, rename_retry, rm_f, rmtree, run_to_the_end, slash, temp_root)
from .address import _unsupported, canonical_url, fetch_address
from .tree import LINK_MARK, link_in, read_disk, tree_hash, without_flag
from .target import (
    Fleet, FleetError, LockLine, ManifestRow, Target, load_fleet, manifest_row, parse_manifest, select_target,
    user_target_path, write_fleet_bytes, write_lock)
from .lock import ApplyLock, _matching_dirs, kept_copies, write_fleet_git_files
from .sources import (
    CATALOG_PATH, Cache, Resolution, Resolved, UnsafeTree, _Catalog, _KEY_RE, _row_source, _write_targets,
    cache_root, content_hash, known_targets, read_locked_tree, read_resolution, remember_target, targets_path,
    used_repositories, write_resolution)
from .state import BUCKETS, BUCKET_ORDER, Checker, RowState, REJECTED, SCRATCH_RE, _flag_at, make_patch, replay
from .plan import Planner
from .apply import Applier, PLAN_CHANGED, apply_items
from .lint import Linter, shadow_report
from .migrate import Migration, _io_reason

USAGE = """\
Usage: resync --hash <path>                   print the tree hash of a directory or file
       resync --self-test                     run the fixtures in a scratch directory
       resync --refresh                        fetch every source, resolve every row
       resync --status                        print each row's source, locked commit and state
       resync --check                         give each row its state, the blockers and the buckets
       resync --lint                          report paths that do not resolve and dispatches that cannot run
       resync --plan [--install] [--no-patch <name>…] [--format text|json]  compute the plan, its table and its id
       resync --apply --plan-id <id> [--install] [--no-patch <name>…] [<name>…]
                                              compute the plan again and apply it, or only the named items
       resync --diff <name> [--incoming]      show the live copy of a row against its locked tree, or with --incoming what the plan
                                              would write for the row, a held patch-rejects row included
       resync --snapshot <name>…              write the patch of each named row
       resync --adopt <name> --at <commit>    write the lock line of a row at an on-ref commit
       resync --drop-commit <name>…           set the locked commit of each named row to -
       resync --verify-engine                 check the target's own engine without running it
       resync --clean [--dry-run]             remove the engine's temporary entries, list the kept copies,
                                              prune the cache
       resync --init --from <dir>             make a directory a target from a starter
       resync --migrate --from <dir> --marketplace <name>=<url>… [--inventory <file>] [--patches <dir>]
                                              convert an installation of the inventory engine into a target
       resync --targets                       list the known targets
       resync --forget <path>                 remove a target from the known targets
       resync --refresh|--check|--status|--plan --all  run once for each known target
       resync --help                          print this usage
       resync <command> --target <path>|user  name the target: a directory, or the user target"""

# What --init copies from a starter into fleet/.
STARTER_ENTRIES = ('manifest.tsv', 'marketplaces.tsv', 'lock.tsv', 'patches', 'RULINGS.md')


# --- command line ----------------------------------------------------------------------------------
@dataclass
class Args:
    """The parsed command line (§7): one command, the target it names, its positional names and
    its options, empty or false when absent."""
    command: str = ''
    target: Optional[str] = None
    names: List[str] = field(default_factory=list)
    all: bool = False
    install: bool = False
    format: str = 'text'
    plan_id: str = ''
    incoming: bool = False
    at: str = ''
    from_: str = ''
    marketplace: List[str] = field(default_factory=list)
    no_patch: List[str] = field(default_factory=list)
    inventory: str = ''
    patches: str = ''
    dry_run: bool = False
    self_copy_of: str = ''


FLAG_OPTIONS = {'--all': 'all', '--install': 'install', '--incoming': 'incoming', '--dry-run': 'dry_run'}
VALUE_OPTIONS = {'--target': 'target', '--plan-id': 'plan_id', '--format': 'format', '--at': 'at',
                 '--from': 'from_', '--self-copy-of': 'self_copy_of', '--marketplace': 'marketplace',
                 '--no-patch': 'no_patch', '--inventory': 'inventory', '--patches': 'patches'}
# The options that repeat, one value each.
REPEAT_OPTIONS = frozenset(('--marketplace', '--no-patch'))
# §7: --all runs --refresh, --check, --status and --plan once for each known target.
ALL_COMMANDS = frozenset(('--refresh', '--check', '--status', '--plan'))

# command -> (fewest names, most names or None, options without a value, options with a value).
# --target is on every command and is not listed. A command that is not here is wrong usage;
# --migrate's options are section 17's.
COMMANDS = {
    '--status': (0, 0, (), ()),
    '--refresh': (0, 0, (), ()),
    '--check': (0, 0, (), ()),
    '--plan': (0, 0, ('--install',), ('--format', '--no-patch')),
    '--apply': (0, None, ('--install',), ('--plan-id', '--self-copy-of', '--no-patch')),
    '--diff': (1, 1, ('--incoming',), ()),
    '--snapshot': (1, None, (), ()),
    '--adopt': (1, 1, (), ('--at',)),
    '--drop-commit': (1, None, (), ()),
    '--verify-engine': (0, 0, (), ()),
    '--lint': (0, 0, (), ()),
    '--clean': (0, 0, ('--dry-run',), ()),
    '--init': (0, 0, (), ('--from',)),
    '--migrate': (0, 0, (), ('--from', '--marketplace', '--inventory', '--patches')),
    '--targets': (0, 0, (), ()),
    '--forget': (1, 1, (), ()),
    '--hash': (1, 1, (), ()),
    '--self-test': (0, 0, (), ()),
    '--help': (0, 0, (), ()),
}
# The options of §7 a command cannot run without.
REQUIRED_OPTIONS = {'--apply': ('--plan-id',), '--adopt': ('--at',), '--init': ('--from',),
                    '--migrate': ('--from',)}


def parse_args(argv: List[str]) -> Optional[Args]:
    """§7: the command is the first argument and the only one (no argument, '' or a help form is
    --help); options come in any order after it; None is a usage error. --self-copy-of is
    --apply's alone (Task 10) and is not in USAGE."""
    if not argv or argv == ['']:
        argv = ['--help']
    cmd = '--help' if argv[0] in ('-h', '--help') else argv[0]
    spec = COMMANDS.get(cmd)
    if spec is None:
        return None
    lo, hi, flags, valued = spec
    allowed_flags = set(flags) | ({'--all'} if cmd in ALL_COMMANDS else set())
    allowed_values = set(valued) | {'--target'}
    args = Args(command=cmd)
    names = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in allowed_flags:
            setattr(args, FLAG_OPTIONS[a], True)
        elif a in allowed_values:
            if i + 1 == len(argv):
                return None
            if a in REPEAT_OPTIONS:
                getattr(args, VALUE_OPTIONS[a]).append(argv[i + 1])
            else:
                setattr(args, VALUE_OPTIONS[a], argv[i + 1])
            i += 1
        elif a.startswith('-'):
            return None
        else:
            names.append(a)
        i += 1
    if len(names) < lo or (hi is not None and len(names) > hi):
        return None
    if any(not getattr(args, VALUE_OPTIONS[opt]) for opt in REQUIRED_OPTIONS.get(cmd, ())):
        return None
    if args.format not in ('text', 'json'):
        return None
    # Several JSON documents on one stdout cannot be parsed.
    if args.all and (args.target is not None or args.format == 'json'):
        return None
    args.names = names
    return args


class Engine:
    def __init__(self, env: Mapping[str, str], script_dir: str):
        self.env = env
        self.script_dir = slash(script_dir)
        self.engine_dir = canonical_path(posix_dirname(self.script_dir))
        # Set by cli() with --self-copy-of, the marker of the temporary copy that applies the
        # engine's own row: the directory of the engine being updated, so the copy marks the same
        # row self (the same plan id) and locks with that engine's hash (ADR-013).
        self.self_copy_of = ''
        # Canonical: every path the engine prints is built from a canonical_path() result, and the
        # temp root often holds an 8.3 short name on Windows.
        self.tmp_root = canonical_path(temp_root(env))
        self.target: Optional[Target] = None    # set by cli() when the command chooses one

    def target_line(self, t: Target, json_mode: bool) -> None:
        # P16: with --format json the line goes to stderr, so stdout is exactly the JSON.
        print('target: %s (%s)' % (t.root, t.kind), file=sys.stderr if json_mode else sys.stdout)

    @contextlib.contextmanager
    def hold_lock(self, target: Target) -> ContextManager[None]:
        # §7: the writers hold the apply lock from start to end. A held lock is a FleetError, so
        # the message of §9 reaches the user through cli() and the command writes nothing.
        lock = ApplyLock(target.root, tree_hash(self.engine_dir))
        msg = lock.acquire()
        if msg is not None:
            raise FleetError(msg)
        try:
            yield
        finally:
            lock.release()
            self.record_target(target)

    def record_target(self, t: Target) -> None:
        # P21: a command that held the lock records its target, whatever its end. The record never
        # changes that end: no cache directory, or a list that cannot be read or written, skips it.
        if not t.is_target:
            return
        try:
            remember_target(cache_root(self.env), t.root)
        except (FleetError, OSError, UnicodeError):
            pass

    def cmd_targets(self) -> int:
        for root in known_targets(cache_root(self.env)):
            print(root if os.path.isdir(fs(root)) else root + ' missing')
        return 0

    def cmd_forget(self, path: str) -> int:
        cache = cache_root(self.env)
        roots = known_targets(cache)
        line = canonical_path(os.path.abspath(path))
        if line not in roots:
            line = slash(path)    # a path that no longer exists is named as the list holds it
        if line not in roots:
            print('forget: %s is not a known target' % path, file=sys.stderr)
            return 1
        try:
            _write_targets(cache, [r for r in roots if r != line])
        except OSError as e:
            print('forget: could not write %s - %s' % (targets_path(cache), e.strerror), file=sys.stderr)
            return 1
        return 0

    def each_target(self, run, args: 'Args') -> int:
        # §7 --all: one run per known target, each as --target <root> would do it. A refused run
        # does not stop the others.
        rc = 0
        for i, root in enumerate(known_targets(cache_root(self.env))):
            if i:
                print()
            if not os.path.isdir(fs(root)):
                print('target: %s (missing) - skipped' % root)
                continue
            if not Target(root, '').is_target:
                print('target: %s (not a target) - skipped' % root)
                continue
            try:
                one = copy.copy(args)
                one.target = root
                self.target = select_target(one, self.env, self.script_dir)
                self.target_line(self.target, False)
                rc = max(rc, run(one, self))
            except FleetError as e:
                print('resync: %s' % e, file=sys.stderr)
                rc = 1
            except (OSError, ValueError) as e:
                print('resync: %s' % _io_reason(e), file=sys.stderr)
                rc = 1
        return rc

    def prune_cache(self, t: Target, dry_run: bool) -> int:
        """§5.3 Pruning: removes every repository of the cache that no lock and no stored
        resolution of a known target names. 1 when it could not do all of it."""
        try:
            cache = cache_root(self.env)
        except FleetError:
            return 0    # P21: with no cache directory there is nothing to prune
        try:
            roots = set(known_targets(cache))
            if t.is_target:
                roots.add(t.root)    # recorded only when the lock is released
            used: Set[str] = set()
            for root in sorted(roots):
                if os.path.isdir(fs(root)):
                    used |= used_repositories(cache, Target(root, ''))
        except FleetError as e:
            print('clean: cache not pruned - %s' % e, file=sys.stderr)
            return 1
        except OSError as e:
            print('clean: cache not pruned - %s: %s' % (e.filename, e.strerror), file=sys.stderr)
            return 1
        repos = cache + '/repos'
        removed = failed = 0
        for key in _matching_dirs(repos, '*'):
            # Only a name that is a key: the cache directory is the user's choice.
            if not _KEY_RE.fullmatch(key) or key in used:
                continue
            repo = repos + '/' + key
            lock = repo + '.lock'
            if dry_run:
                removed += not os.path.lexists(fs(lock))
                continue
            try:
                # The fetch lock is held while the repository goes, so no fetch starts inside it.
                os.close(os.open(fs(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
            except FileExistsError:
                continue
            except OSError as e:
                failed += 1
                print('clean: could not remove %s - %s' % (repo, e.strerror), file=sys.stderr)
                continue
            try:
                rmtree(repo)
                removed += 1
            except OSError:
                failed += 1
                print('clean: could not remove %s' % repo, file=sys.stderr)
            finally:
                try:
                    rm_f(lock)
                except OSError as e:
                    print('clean: could not remove %s - %s' % (lock, e.strerror), file=sys.stderr)
        print('clean: %d cache repositories %s' % (removed, 'would remove' if dry_run else 'removed'))
        return 1 if failed else 0

    def cmd_clean(self, t: Target, dry_run: bool) -> int:
        # §7 and §12: under the lock, every kept copy and legacy/ are listed and never deleted; a
        # work directory with an empty or absent backup/ (P20), a fleet.new-* without legacy/ and
        # the scratch directory of a process that is not alive (P9) go.
        root = t.root
        with self.hold_lock(t):
            for rel in kept_copies(root):
                print('clean: KEPT %s/%s - a kept copy, never removed' % (root, rel))
            legacy = t.fleet + '/legacy'
            if os.path.isdir(fs(legacy)):
                print('clean: legacy %s - delete it after you copy its rulings into fleet/RULINGS.md'
                      % legacy)
            targets = [t.fleet + '/' + n for n in _matching_dirs(t.fleet, '.work-*')
                       if not _has_entries(t.fleet + '/' + n + '/backup')]
            targets += [root + '/' + n for n in _matching_dirs(root, 'fleet.new-*')
                        if not os.path.isdir(fs(root + '/' + n + '/legacy'))]
            for n in _matching_dirs(self.tmp_root, 'skills-resync-scratch-*'):
                m = SCRATCH_RE.match(n)
                if m and not pid_exists(int(m.group(1))):
                    targets.append(self.tmp_root + '/' + n)
            removed = failed = 0
            for p in targets:
                print(('would remove %s' if dry_run else '%s') % p)
                if dry_run:
                    continue
                try:
                    rmtree(p)
                    removed += 1
                except OSError:
                    # rmtree's own text is not reproduced; the entry is named, and the sweep goes on.
                    failed += 1
                    print('clean: could not remove %s' % p, file=sys.stderr)
            if not targets:
                print('clean: nothing to remove')
            else:
                print('clean: %d %s' % (len(targets) if dry_run else removed,
                                        'to remove' if dry_run else 'removed'))
            return max(self.prune_cache(t, dry_run), 1 if failed else 0)

    def starter_link(self, starter: str) -> Optional[str]:
        """The first entry of a starter, among those that --init copies, that is a link; None without
        one. An ignored entry counts too, because the copy takes it."""
        for name in STARTER_ENTRIES:
            path = starter + '/' + name
            if not os.path.lexists(fs(path)):
                continue
            if _is_link_like(fs(path)):
                return name
            if os.path.isdir(fs(path)):
                for rel, data, _ in read_disk(path):
                    if data.startswith(LINK_MARK):
                        return name + '/' + rel
        return None

    def cmd_init(self, t: Target, starter: str) -> int:
        # §4 and P10: the refusals come first and touch nothing; then the missing root is made
        # and, under the lock, fleet.new-<random> is built, loaded whole, and renamed into place.
        # An I/O failure is a refusal like a defect in the data: no traceback, and fleet.new-* goes.
        starter = canonical_path(starter)
        manifest = starter + '/manifest.tsv'
        if os.path.lexists(fs(t.fleet)):
            print('init: %s exists' % t.fleet, file=sys.stderr)
            return 1
        link = self.starter_link(starter)
        if link is not None:
            print('init: %s/%s is a symbolic link or a junction' % (starter, link), file=sys.stderr)
            return 1
        if not os.path.isfile(fs(manifest)):
            print('init: %s has no manifest.tsv' % starter, file=sys.stderr)
            return 1
        parse_manifest(manifest)    # a refused manifest is a FleetError, printed by cli()
        if os.path.lexists(fs(t.root)) and not os.path.isdir(fs(t.root)):
            print('init: %s exists and is not a directory' % t.root, file=sys.stderr)
            return 1
        try:
            os.makedirs(fs(t.root), exist_ok=True)
        except OSError as e:
            print('init: could not make %s: %s' % (t.root, e.strerror), file=sys.stderr)
            return 1
        with self.hold_lock(t):
            new = t.root + '/fleet.new-' + os.urandom(4).hex()
            try:
                os.makedirs(fs(new))
                for name in STARTER_ENTRIES:
                    src = starter + '/' + name
                    if os.path.lexists(fs(src)):
                        # A patch a --no-patch apply set aside in the kit the starter came from
                        # stays there: a target made from it opens without one.
                        copytree(src, new + '/' + name,
                                 ignore=shutil.ignore_patterns('*' + REJECTED) if name == 'patches' else None)
                write_fleet_git_files(new)
                load_fleet(t, new)
            except FleetError:
                self.discard_new(new)
                raise
            except OSError as e:
                self.discard_new(new)
                print('init: could not copy %s: %s' % (starter, reason_of(e)), file=sys.stderr)
                return 1
            msg = rename_retry(new, t.fleet)
            if msg is not None:
                self.discard_new(new)
                print('init: %s' % msg, file=sys.stderr)
                return 1
        print('init: %s created from %s' % (t.fleet, starter))
        return 0

    def cmd_migrate(self, t: Target, args: Args) -> int:
        return Migration(self, t, args).run()

    def discard_new(self, new: str, command: str = 'init') -> None:
        # The refusal goes on whatever the removal does; what stays is named for the person.
        try:
            rmtree(new)
        except OSError:
            print('%s: could not remove %s - remove it by hand' % (command, new), file=sys.stderr)

    def cmd_refresh(self, t: Target) -> int:
        # §5.3: the resolution file holds what resolved: a failed fetch leaves its row out, so the
        # row is refresh-needed. Every row with a problem is named with its reason; the exit is 1
        # unless every row resolved.
        fleet = load_fleet(t)
        cache = Cache(cache_root(self.env), self.env)
        got = self.resolve_rows(cache, fleet.rows, fleet.marketplaces)
        n = sum(1 for r in got.rows if r.status == 'ok')
        for name, status, detail in got.problems:
            print('refresh: %s: %s - %s' % (name, status, detail), file=sys.stderr)
        print('refresh: done - %d of %d rows resolved' % (n, len(fleet.rows)))
        try:
            write_resolution(cache.root, t, fleet, got.rows, got.repos)
        except OSError as e:
            print('refresh: could not write the resolution file under %s: %s'
                  % (cache.root, e.strerror), file=sys.stderr)
            return 1
        return 0 if n == len(fleet.rows) else 1

    def resolve_rows(self, cache: Cache, manifest: List[ManifestRow],
                     marketplaces: Mapping[str, Tuple[str, str]]) -> Resolved:
        """§5.1 and §5.3: every catalog is fetched first, then every content repository once; each
        row resolves to a commit and its newest tree, or to the answer its source gave."""
        fetched: Dict[str, Tuple[str, str]] = {}
        out = Resolved()
        rows, repos, problems = out.rows, out.repos, out.problems

        def ensure(url: str, address: str) -> Tuple[str, str]:
            if url not in fetched:
                repos.append(url)
                fetched[url] = cache.fetch(url, address)
            return fetched[url]

        def read_catalogs() -> Dict[str, _Catalog]:
            read: Dict[str, _Catalog] = {}
            used = sorted({row.source.partition('@')[2] for row in manifest
                           if not row.source.startswith('git+')})
            for market in used:
                raw, ref = marketplaces[market]
                c = _Catalog(url=canonical_url(raw) or '', ref=ref, address=fetch_address(raw))
                if not c.url:
                    c.state, c.detail = 'unsupported', _unsupported(raw)
                    read[market] = c
                    continue
                state, reason = ensure(c.url, c.address)
                if state in ('failed', 'missing'):
                    c.state, c.detail = state, ('catalog repository: ' if state == 'missing' else '') + reason
                else:
                    self._read_catalog(cache, c)
                read[market] = c
            return read

        cats = read_catalogs()
        settled = {'missing': 'upstream-missing', 'unsupported': 'unsupported-source', 'unsafe': 'unsafe-upstream'}
        for row in manifest:
            if row.source.startswith('git+'):
                src = _row_source(row, None, None)
            else:
                plugin, _, market = row.source.partition('@')
                c = cats[market]
                if c.state == 'failed':
                    problems.append((row.name, 'fetch failed', c.detail))
                    continue
                if c.state:
                    rows.append(Resolution(row.name, settled[c.state], '', '', '', '', '', '', c.detail))
                    problems.append((row.name, settled[c.state], c.detail))
                    continue
                entries = c.entries or {}
                if plugin not in entries:
                    detail = 'no entry %s in the catalog' % plugin
                    rows.append(Resolution(row.name, 'upstream-missing', c.url, c.ref, c.commit, '', '', '', detail))
                    problems.append((row.name, 'upstream-missing', detail))
                    continue
                src = _row_source(row, c, entries[plugin])
            out.sources[row.name] = src
            if src.status:
                res = Resolution(row.name, src.status, '', '', '', '', '', '', src.detail)
            elif not src.url:
                res = Resolution(row.name, 'unsupported-source', '', '', '', '', '', '',
                                 _unsupported(src.raw))
            else:
                state, reason = ensure(src.url, src.address)
                if state == 'failed':
                    problems.append((row.name, 'fetch failed', reason))
                    continue
                res = Resolution(row.name, 'upstream-missing', src.url, src.ref, '', '', '', '',
                                 reason if state == 'missing' else '')
                if state == 'ok':
                    res.commit = cache.resolve(src.url, src.ref) or ''
                    if not res.commit:
                        res.detail = 'ref %s not found' % (printable(src.ref) or 'HEAD')
                    else:
                        res.path = src.root + '/' + row.path if src.root else row.path
                        try:
                            tree = cache.read_tree(src.url, res.commit, res.path)
                        except UnsafeTree as e:
                            res.status, res.detail = 'unsafe-upstream', e.reason
                        else:
                            if tree is None:
                                res.detail = 'path %s not found at %s' % (res.path, res.commit[:12])
                            else:
                                res.status, res.tree, res.kind = 'ok', tree.content_hash(), tree.kind
            rows.append(res)
            if res.status != 'ok':
                problems.append((row.name, res.status, res.detail))
        return out

    @staticmethod
    def _read_catalog(cache: Cache, c: _Catalog) -> bool:
        """Read the catalog of a fetched marketplace into c (commit and entries, with a
        metadata.pluginRoot joined to a bare source name); False with the state and the detail set
        when the source answered that something is missing or unsafe."""
        c.commit = cache.resolve(c.url, c.ref) or ''
        if not c.commit:
            c.state, c.detail = 'missing', 'catalog ref %s not found' % (printable(c.ref) or 'HEAD')
            return False
        try:
            tree = cache.read_tree(c.url, c.commit, CATALOG_PATH)
        except UnsafeTree as e:
            c.state, c.detail = 'unsafe', e.reason
            return False
        if tree is None:
            c.state, c.detail = 'missing', 'no catalog file %s at %s' % (CATALOG_PATH, c.commit[:12])
            return False
        if tree.kind != 'file':
            c.state, c.detail = 'missing', 'catalog file %s is not a file' % CATALOG_PATH
            return False
        try:
            doc = json.loads(tree.entries[0][1].decode('utf-8'))
        except ValueError:
            c.state, c.detail = 'missing', 'catalog is not valid JSON'
            return False
        plugins = doc.get('plugins') if isinstance(doc, dict) else doc
        if not isinstance(plugins, list):
            c.state, c.detail = 'missing', 'catalog has no plugin list'
            return False
        c.entries = {e.get('name'): e.get('source') for e in plugins
                     if isinstance(e, dict) and isinstance(e.get('name'), str)}
        meta = doc.get('metadata') if isinstance(doc, dict) else None
        plugin_root = meta.get('pluginRoot') if isinstance(meta, dict) else None
        if isinstance(plugin_root, str) and plugin_root:
            base = plugin_root.rstrip('/') + '/'
            c.entries = {name: (base + src if isinstance(src, str) and '/' not in src and src != '.'
                                else src) for name, src in c.entries.items()}
        return True

    def cmd_check(self, t: Target) -> int:
        # §6 and §7: a report, never a verdict - the exit is 0 whatever the states are, 1 on a
        # refusal (a FleetError, printed by cli()). The blockers come first (§14 step 4). §11: the
        # user target's fleet is read before anything is printed, so a defect in it refuses the
        # whole report.
        checker = Checker(self, t, load_fleet(t))
        user = self.user_fleet() if t.kind == 'project' else None
        for path in checker.blockers():
            print('blocker: %s - a kept copy; resolve it first (see --clean)' % path)
        states = checker.states()
        for s in states:
            print(pad(s.name, 32) + ' ' + pad(s.state, 18) + ' ' + s.detail)
        print()
        for bucket in BUCKET_ORDER:
            print('%s: %s' % (bucket, ' '.join(s.name for s in states if BUCKETS[s.state] == bucket) or 'none'))
        print('UNMAPPED: %s' % (' '.join(checker.unmapped()) or 'none'))
        print('orphaned patches: %s' % (' '.join(checker.orphaned_patches()) or 'none'))
        rejected = checker.rejected_patches()
        if rejected:
            print('rejected patches: %s' % ' '.join(rejected))
        declared = [sum(1 for r in checker.fleet.rows if r.regime == k) for k in ('slash', 'auto', 'upstream')]
        drift = sum(1 for s in states if s.state == 'regime-drift')
        print('regime: %d slash, %d auto, %d upstream declared; %d regime-drift' % tuple(declared + [drift]))
        for line in shadow_report(t, checker.fleet, user):
            print(line)
        return 0

    def user_fleet(self) -> Optional[Tuple[Target, Fleet]]:
        """§11: the user target of the session and its fleet files, when the user target is a
        target; None when there is no user target or it holds no manifest."""
        user = user_target_path(self.env)
        if not user:
            return None
        ut = Target(canonical_path(user), 'user')
        if not ut.is_target:
            return None
        return (ut, load_fleet(ut))

    def cmd_lint(self, t: Target) -> int:
        # §11: the sweep reads the skills a session loads - the target's skills, plus the user's
        # for a project target, where the user copy wins a shared name.
        skills = t.root + '/skills'
        if not os.path.isdir(fs(skills)):
            print('lint: no skills directory at %s' % skills, file=sys.stderr)
            return 1
        roots = [skills]
        if t.kind == 'project':
            user = user_target_path(self.env)
            if user:
                user_skills = canonical_path(user) + '/skills'
                if os.path.isdir(fs(user_skills)):
                    roots.append(user_skills)
        findings = Linter(roots).run()
        for name, where, cls, detail in findings:
            print('%-30s %-32s %-6s %s' % (name, where, cls, detail))
        print('LINT: %d finding(s) in %d skill(s) - candidates only, prose-vs-instruction is '
              'ruled in fleet/RULINGS.md' % (len(findings), len(set(f[0] for f in findings))))
        return 0

    def cmd_status(self, t: Target) -> int:
        # §7: the source as the manifest writes it, the first 7 digits of the locked commit or -,
        # and the state; an orphaned lock line has no source.
        for s in Checker(self, t, load_fleet(t)).states():
            source = s.row.source if s.row is not None else '-'
            commit = s.lock.commit[:7] if s.lock is not None and s.lock.commit != '-' else '-'
            print('\t'.join((s.name, source, commit, s.state)))
        return 0

    def cmd_plan(self, t: Target, install: bool, fmt: str, no_patch: Optional[List[str]] = None) -> int:
        # §7 and §8: the plan is computed and nothing is written. JSON is the whole of stdout
        # (P16: the target line went to stderr). Text prints the table, the blockers, the
        # untouched summary and the id; an empty plan prints nothing to do. The exit is 0
        # whatever the plan holds: --apply is the command that refuses.
        plan = Planner(self, t, load_fleet(t), 'install' if install else 'update', no_patch).plan()
        if fmt == 'json':
            print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if not plan['items'] and not plan['held'] and not plan['blockers']:
            print('nothing to do')
        else:
            sys.stdout.write(plan['table'])
            print('blockers: %s' % (' '.join(plan['blockers']) or 'none'))
            print('untouched: identical %d, local-only %d; unmapped: %s; orphaned patches: %s'
                  % (plan['untouched']['identical'], plan['untouched']['local-only'],
                     ' '.join(plan['untouched']['unmapped']) or 'none',
                     ' '.join(plan['untouched']['orphaned_patches']) or 'none'))
        print('plan id: %s' % plan['plan_id'])
        return 0

    def cmd_diff(self, t: Target, name: str, incoming: bool = False) -> int:
        if incoming:
            return self._diff_incoming(t, name)
        # §7: the live copy against the locked tree, the raw diff bytes on stdout; the regime line
        # is not a difference (§3.7).
        fleet = load_fleet(t)
        row = manifest_row(fleet, name)
        if row is None:
            print('diff: %s: no row with this name in the manifest' % name, file=sys.stderr)
            return 1
        lock = fleet.lock.get(row.name)
        if lock is None:
            print('diff: %s: no lock line' % row.name, file=sys.stderr)
            return 1
        if lock.commit == '-':
            print('diff: %s: the locked commit is unknown (-)' % row.name, file=sys.stderr)
            return 1
        cache = Cache(cache_root(self.env), self.env)
        resolution = read_resolution(cache.root, t, fleet)
        locked, reason = read_locked_tree(cache, resolution, row.name, lock)
        if reason is not None:
            print('diff: %s: %s' % (row.name, reason), file=sys.stderr)
            return 1
        live_path = t.root + '/' + row.dest
        if not os.path.lexists(fs(live_path)):
            print('diff: %s: not installed' % row.name, file=sys.stderr)
            return 1
        live = read_disk(live_path, locked.entries[0][0] if locked.kind == 'file' else None)
        # git() flushes stdout inside make_patch, so the target line goes out before these bytes.
        sys.stdout.buffer.write(make_patch(locked.entries, live, self.tmp_root))
        return 0

    def _diff_incoming(self, t: Target, name: str) -> int:
        # §7 --incoming: what the plan would write for a row, against what is there now (an
        # install against an empty tree), the raw diff bytes on stdout. The plan is install mode's,
        # whose items hold every item of update mode, so an INSTALL row diffs here too. An item
        # that writes no copy is named on stderr. A row held as patch-rejects has no item: the best
        # effort of its merge (§3.6) shows, the conflict markers of git included.
        fleet = load_fleet(t)
        if manifest_row(fleet, name) is None and not any(n.lower() == name.lower() for n in fleet.lock):
            print('diff: %s: no row with this name in the manifest' % name, file=sys.stderr)
            return 1
        planner = Planner(self, t, fleet, 'install')
        plan = planner.plan()
        item = next((i for i in plan['items'] if i['name'].lower() == name.lower()), None)
        s = next((s for s in planner.checker.states() if s.name.lower() == name.lower()), None)
        if s is None:
            # A name the lock holds and a renamed row claims: no row and no state carries it.
            print('diff: %s: no row with this name in the manifest' % name, file=sys.stderr)
            return 1
        if item is not None:
            copy = planner.new_copy(s)
            if copy is None:
                print('diff: %s: %s writes no copy' % (s.name, item['action']), file=sys.stderr)
                return 0
        else:
            copy = planner.merged_copy(s) if s.state == 'patch-rejects' else None
            if copy is None:
                if s.state == 'patch-rejects':
                    print('diff: %s: %s' % (s.name, next(
                        (h['reason'] for h in plan['held'] if h['name'] == s.name), '')), file=sys.stderr)
                else:
                    print('diff: %s is not an item of the plan' % name, file=sys.stderr)
                return 1
        sys.stdout.buffer.write(make_patch(planner.live_entries(s), copy.entries, self.tmp_root))
        return 0

    def cmd_snapshot(self, t: Target, names: List[str]) -> int:
        # §3.6 and §7: under the lock, the patch of each named row against its locked tree, kept
        # only after a replay onto that tree gives the live copy; a row with no edit loses its
        # patch. A refused row is named on stderr and the run goes on; the exit is 1 when any row
        # failed.
        failed = 0
        with self.hold_lock(t):
            fleet = load_fleet(t)
            cache = Cache(cache_root(self.env), self.env)
            resolution = read_resolution(cache.root, t, fleet)
            for given in names:
                row = manifest_row(fleet, given)
                if row is None:
                    failed += 1
                    print('snapshot: %s: no row with this name in the manifest' % given, file=sys.stderr)
                    continue
                lock = fleet.lock.get(row.name)
                live_path = t.root + '/' + row.dest
                if lock is None or not os.path.lexists(fs(live_path)):
                    failed += 1
                    print('snapshot: %s: not installed' % row.name, file=sys.stderr)
                    continue
                if lock.commit == '-':
                    failed += 1
                    print('snapshot: %s: the locked commit is unknown (-)' % row.name, file=sys.stderr)
                    continue
                locked, reason = read_locked_tree(cache, resolution, row.name, lock)
                if reason is not None:
                    failed += 1
                    print('snapshot: %s: %s' % (row.name, reason), file=sys.stderr)
                    continue
                live = read_disk(live_path, locked.entries[0][0] if locked.kind == 'file' else None)
                link = link_in(live)
                if link is not None:
                    failed += 1
                    print('snapshot: %s: a link at %s - no patch can hold it' % (row.name, link), file=sys.stderr)
                    continue
                patch = make_patch(locked.entries, live, self.tmp_root)
                patch_path = t.patches_dir + '/' + row.name + '.patch'
                if not patch:
                    try:
                        rm_f(patch_path)
                    except OSError as e:
                        failed += 1
                        print('snapshot: could not remove %s: %s' % (patch_path, e.strerror), file=sys.stderr)
                        continue
                    print('  %s: no local edits, patch removed' % row.name)
                    continue
                replayed = replay(without_flag(locked.entries), patch, self.tmp_root)
                if replayed is None or content_hash(replayed) != content_hash(live):
                    failed += 1
                    print('  %s: patch did not replay, discarded' % row.name)
                    continue
                try:
                    os.makedirs(fs(t.patches_dir), exist_ok=True)
                    write_fleet_bytes(patch_path, patch)
                except OSError as e:
                    failed += 1
                    print('snapshot: could not write %s: %s' % (patch_path, e.strerror), file=sys.stderr)
                    continue
                # The patch a --no-patch apply set aside: this one replaces it.
                try:
                    rm_f(patch_path + REJECTED)
                except OSError as e:
                    failed += 1
                    print('snapshot: could not remove %s%s: %s; the patch is written - remove the '
                          'file by hand' % (patch_path, REJECTED, e.strerror), file=sys.stderr)
                    continue
                print('  %s: patch written (%d lines), replay verified' % (row.name, len(patch.splitlines())))
        return 1 if failed else 0

    def cmd_adopt(self, t: Target, name: str, at: str) -> int:
        # §7: under the lock, the row's lock line is written at an on-ref commit that is named:
        # the manifest's dest, the source URL, the full commit, the resolved path and the §3.5
        # hash of the tree there. The content stays; the next plan shows any update.
        with self.hold_lock(t):
            fleet = load_fleet(t)
            row = manifest_row(fleet, name)
            if row is None:
                print('adopt: %s: no row with this name in the manifest' % name, file=sys.stderr)
                return 1
            cache = Cache(cache_root(self.env), self.env)
            resolution = read_resolution(cache.root, t, fleet)
            if resolution is None:
                print('adopt: %s: the stored resolution does not count - run --refresh' % row.name,
                      file=sys.stderr)
                return 1
            res = resolution[0].get(row.name)
            if res is None:
                print('adopt: %s: not resolved by the last --refresh - run --refresh' % row.name,
                      file=sys.stderr)
                return 1
            if not res.url:
                print('adopt: %s: the stored resolution does not count - run --refresh' % row.name,
                      file=sys.stderr)
                return 1
            commit = cache.resolve(res.url, at)
            if commit is None or not cache.on_ref(res.url, commit, res.commit):
                print('adopt: %s is not in the history of %s of %s'
                      % (commit or at, res.ref or 'HEAD', res.url), file=sys.stderr)
                return 1
            try:
                tree = cache.read_tree(res.url, commit, res.path)
            except UnsafeTree as e:
                print('adopt: %s: %s' % (row.name, e.reason), file=sys.stderr)
                return 1
            if tree is None:
                print('adopt: %s: path %s is not at commit %s' % (row.name, res.path, commit[:12]),
                      file=sys.stderr)
                return 1
            lines = dict(fleet.lock)
            lines[row.name] = LockLine(name=row.name, dest=row.dest, url=res.url, commit=commit,
                                       path=res.path, tree=tree.hash())
            write_lock(t.lock_path, lines.values())
            print('adopt: %s: locked at %s' % (row.name, commit[:12]))
            return 0

    def cmd_drop_commit(self, t: Target, names: List[str]) -> int:
        # §7 and §3.5: under the lock, the named rows' locked commit becomes - and the rest of
        # each line stays, so the next check compares the live copy's hash (§6). A name with no
        # lock line is refused; the run goes on, and the exit is 1 when any name failed.
        failed = changed = 0
        with self.hold_lock(t):
            fleet = load_fleet(t)
            lines = dict(fleet.lock)
            for given in names:
                lock = next((l for n, l in lines.items() if n.lower() == given.lower()), None)
                if lock is None:
                    failed += 1
                    print('drop-commit: %s: no lock line' % given, file=sys.stderr)
                    continue
                lines[lock.name] = LockLine(name=lock.name, dest=lock.dest, url=lock.url, commit='-',
                                            path=lock.path, tree=lock.tree)
                changed += 1
                print('drop-commit: %s: commit dropped' % lock.name)
            if changed:
                write_lock(t.lock_path, lines.values())
        return 1 if failed else 0

    def cmd_verify_engine(self, t: Target) -> int:
        # §7 and §5.4: the target's own engine is checked before a procedure runs it. One reason on
        # stderr and exit 1 for the first check that fails; a pending update is not one.
        reason = self._verify_reason(t)
        if reason:
            print('verify-engine: %s' % reason, file=sys.stderr)
            return 1
        print('verify-engine: ok')
        return 0

    def _verify_reason(self, t: Target) -> str:
        """'' when the target's skills-resync row is trusted; else the first reason of §7 that
        fails, in the order of its sentence. A row without a lock line, or with nothing at its
        dest, is not installed, whatever sits elsewhere (§6 Presence). A copy that equals another
        commit's tree than the locked one (adoptable) differs from the locked tree. The user
        target's row (P11) is compared by repository URL, and not with itself."""
        fleet = load_fleet(t)
        row = manifest_row(fleet, 'skills-resync')
        if row is None:
            return 'no skills-resync row'
        checker = Checker(self, t, fleet)
        s = next(s for s in checker.states() if s.name == row.name)
        if s.live is None or s.lock is None:
            return 'not installed'
        if BUCKETS[s.state] in ('BLOCKED', 'REFRESH'):
            return 'state %s' % s.state
        if s.state in ('unsnapshotted', 'patch-stale', 'adoptable'):
            return 'the live copy differs from the locked tree'
        if checker._patch(row.name) is not None:
            return 'the row has a patch'
        if s.state == 'regime-drift' or (s.state == 'update-available' and not self._declared_flag(checker, s)):
            return 'the regime differs from the declared regime'
        if s.off_ref:
            return 'the locked commit is off-ref'
        user = self.user_fleet()
        if user is not None and user[0].root != t.root:
            urow = manifest_row(user[1], 'skills-resync')
            if urow is not None:
                ulock = user[1].lock.get(urow.name)
                if ulock is None:
                    return "the user target's skills-resync row has no lock line"
                if ulock.url != s.res.url:
                    return "the repository differs from the user target's: %s vs %s" % (s.res.url, ulock.url)
        return ''

    @staticmethod
    def _declared_flag(checker: Checker, s: RowState) -> bool:
        """Whether the live copy of a row with an update pending has the declared regime, which the
        state does not say. For an upstream row it is the locked tree's, or the newest tree's when a
        regime item set it (P6). An unknown commit is refused later, as off-ref."""
        if s.row.regime != 'upstream':
            return s.flag_live == s.flag_want
        if s.lock.commit == '-':
            return True
        locked = checker.cache.read_tree(s.res.url, s.lock.commit, s.lock.path)
        return s.flag_live in (s.flag_want, _flag_at(locked))

    def self_update(self, t: Target, plan_id: str, install: bool, names: List[str],
                    no_patch: List[str]) -> int:
        """§9 step 4 and ADR-013: the engine's own row is applied by a copy of the engine, made in
        a scratch directory outside every target (P9). The copy gets absolute arguments and the
        marker --self-copy-of, runs with its working directory in fleet/ (§13 rule 10) and takes
        the lock itself; this run waits without the lock, also after a signal, removes the copy, and
        returns the exit code of the copy.
        The names of --no-patch go to the copy, which then computes the plan that was shown."""
        self_dir = make_scratch(self.tmp_root, 'self-')
        try:
            try:
                os.makedirs(fs(self_dir + '/scripts'))
                for name in ('resync.py', 'resync_selftest.py', 'resync_engine'):
                    copytree(self.script_dir + '/' + name, self_dir + '/scripts/' + name)
            except OSError as e:
                print('apply: could not copy the engine to %s - %s' % (self_dir, reason_of(e)), file=sys.stderr)
                return 1
            cmd = [sys.executable, '-I', '-B', '-X', 'utf8', self_dir + '/scripts/resync.py',
                   '--apply', '--target', t.root, '--plan-id', plan_id] + (['--install'] if install else []) \
                + [bit for given in no_patch for bit in ('--no-patch', given)] \
                + list(names) + ['--self-copy-of', self.engine_dir]
            # The copy writes to the same streams: ours go out first, in order.
            sys.stdout.flush()
            sys.stderr.flush()
            old = os.getcwd()
            os.chdir(t.fleet)
            try:
                return run_to_the_end(cmd, self.env)
            except OSError as e:
                print('apply: could not start the copy of the engine - %s' % e.strerror, file=sys.stderr)
                return 1
            finally:
                os.chdir(old)
        finally:
            try:
                rmtree(self_dir)
            except OSError:
                print('apply: could not remove %s - a later --clean removes it' % self_dir, file=sys.stderr)

    def cmd_apply(self, t: Target, plan_id: str, install: bool, names: List[str],
                  no_patch: Optional[List[str]] = None) -> int:
        # §9 steps 1 to 8. The plan is computed and its id compared before the lock; a name that
        # is not an item and a kept copy refuse. An item that is the engine's own row hands the
        # run to a temporary copy before the lock (step 4, self_update), unless this run is that
        # copy. Under the lock the plan is computed again and compared, and an Applier writes the
        # items in a work directory. Then --check and --lint run on the target, and the exit is 0
        # only when no item failed and every applied row is in the OK bucket.
        mode = 'install' if install else 'update'
        plan = Planner(self, t, load_fleet(t), mode, no_patch).plan()
        if plan['plan_id'] != plan_id:
            raise FleetError(PLAN_CHANGED)
        items = apply_items(plan, names)
        if items is None:
            return 1
        if plan['blockers']:
            print('apply: the plan has blockers:', file=sys.stderr)
            for path in plan['blockers']:
                print('  %s' % path, file=sys.stderr)
            return 1
        if not self.self_copy_of and any(i['self'] for i in items):
            return self.self_update(t, plan_id, install, names, no_patch or [])
        with self.hold_lock(t):
            planner = Planner(self, t, load_fleet(t), mode, no_patch)
            plan = planner.plan()
            if plan['plan_id'] != plan_id:
                raise FleetError(PLAN_CHANGED)
            applier = Applier(self, t, plan, planner)
            if not applier.run(apply_items(plan, names) or []):
                return 1
        self.cmd_check(t)
        self.cmd_lint(t)
        after = {s.name: s.state for s in Checker(self, t, load_fleet(t)).states()}
        not_ok = [n for n in applier.applied if n in after and BUCKETS[after[n]] != 'OK']
        for name in not_ok:
            print('apply: %s is %s after the apply' % (name, after[name]), file=sys.stderr)
        if not not_ok and applier.applied:
            print('apply: every applied row is OK')
        return 1 if applier.failed or not_ok else 0
