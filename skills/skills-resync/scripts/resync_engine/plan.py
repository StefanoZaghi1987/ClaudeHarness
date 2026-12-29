"""The plan: the action of each row, the plan id and the table."""
import hashlib
import json
import os
from typing import Dict, List, Mapping, Optional, Tuple

from .base import canonical_path, fs
from .address import _is_local
from .tree import is_ignored, is_text, read_disk, set_flag, tree_hash, without_flag
from .target import Fleet, FleetError, LockLine, Target, _file_sha, _link_rule
from .sources import Tree, UnsafeTree, resolution_path
from .state import BUCKETS, Checker, RowState, make_patch, patched, reject_reason


# --- the plan (§8) --------------------------------------------------------------------------------------
# §8 action per state; a state that is not here is never an item.
ACTIONS = {
    'not-installed': 'install', 'missing': 'install',
    'update-available': 'update',
    'regime-drift': 'regime',
    'adoptable': 'adopt',
    'moved': 'move',
    'renamed': 'rename',
    'orphaned': 'unlock',
}
# The actions that write a copy (§9 step 6); the others change the lock line and the patch
# file name only.
CONTENT_ACTIONS = frozenset(('install', 'update', 'regime'))
INSTALL_HELD = 'install mode creates this row (--install)'


def _regime(flag: Optional[bool]) -> Optional[str]:
    return None if flag is None else ('slash' if flag else 'auto')


def _fold(data: bytes) -> bytes:
    return data.replace(b'\r\n', b'\n') if is_text(data) else data


def _with_declared(entries: List[Tuple[str, bytes, bool]], flag: Optional[bool]) -> List[Tuple[str, bytes, bool]]:
    """entries with the regime line set on the top-level SKILL.md to the declared flag (the §3.7
    write); a SKILL.md without frontmatter, and a tree without one, stay as they are."""
    if flag is None:
        return entries
    out = []
    for rel, data, executable in entries:
        if rel == 'SKILL.md':
            written = set_flag(data, flag)
            if written is not None:
                data = written
        out.append((rel, data, executable))
    return out


def _commit7(link: Optional[Mapping]) -> str:
    """The first 7 digits of a lock line's commit: - without a line, or with an unknown commit."""
    return '-' if link is None or link['commit'] in ('', '-') else link['commit'][:7]


class Planner:
    """§8: the plan of one target in one mode, computed without writing anything: the items (the
    UPDATE rows, plus the INSTALL rows in install mode), the held rows, the blockers, the
    untouched summary, the table and the id. A patch that neither replays onto the tree an item
    would write nor merges with it (§3.6) sends the row to held as patch-rejects. --no-patch
    takes the rows it names without their patches. The states are computed once."""

    def __init__(self, engine: 'Engine', t: Target, fleet: Fleet, mode: str, no_patch: Optional[List[str]] = None):
        self.engine = engine
        self.t = t
        self.fleet = fleet
        self.mode = mode
        self.checker = Checker(engine, t, fleet)
        self._copies: Dict[str, Optional[Tree]] = {}
        self._patches: Dict[str, Optional[bytes]] = {}    # the patch an item whose patch merged writes
        self._tries: Dict[str, Tuple[str, List[str]]] = {}    # per row with a patch: replays or merges, its conflicts
        self._no_patch = list(no_patch or [])    # the names as typed, for the messages
        self._drop = {n.lower() for n in self._no_patch}    # --no-patch, a name in any case (§13 rule 15)

    def _dropped(self, s: RowState) -> bool:
        return s.name.lower() in self._drop

    def plan(self) -> dict:
        """The plan of §8. items and held are by name; table and plan_id are derived from the rest.
        A name of --no-patch that is not a row with a patch whose action is an install or an update
        refuses the plan (§7)."""
        blockers = self.checker.blockers()
        states = self.checker.states()
        self._refuse_no_patch(states)
        items: List[dict] = []
        held: List[dict] = []
        for s in states:
            bucket = BUCKETS[s.state]
            if bucket == 'OK':
                continue    # untouched, counted below
            if s.state == 'patch-rejects' and self._dropped(s):
                bucket = 'UPDATE'    # --no-patch: the row is an update without its patch
            if bucket in ('REVIEW', 'BLOCKED', 'REFRESH') or (bucket == 'INSTALL' and self.mode == 'update'):
                held.append(self._held(s, INSTALL_HELD if bucket == 'INSTALL' else s.detail))
            elif not blockers:
                item, held_row = self._plan_row(s)
                if item is not None:
                    items.append(item)
                else:
                    held.append(held_row)
        items.sort(key=lambda i: i['name'])
        held.sort(key=lambda h: h['name'])
        plan = {
            'format': 1,
            'target': {'root': self.t.root, 'kind': self.t.kind},
            'mode': self.mode,
            'inputs': dict(self.fleet.inputs,
                           resolved=_file_sha(resolution_path(self.checker.cache.root, self.t))),
            'blockers': blockers,
            'items': items,
            'held': held,
            'untouched': {
                'identical': sum(1 for s in states if s.state == 'identical'),
                'local-only': sum(1 for s in states if s.state == 'local-only'),
                'unmapped': self.checker.unmapped(),
                'orphaned_patches': self.checker.orphaned_patches(),
            },
            'table': '',
            'plan_id': '',
        }
        plan['table'] = render_table(plan)
        plan['plan_id'] = plan_id(plan)
        return plan

    def new_copy(self, s: RowState) -> Optional[Tree]:
        """The tree --apply writes for an install, update or regime item (§9 step 6.1): the base
        tree without the regime line, the patch replayed or merged (§3.6), the declared regime set
        on a top-level SKILL.md (P6). None for a lock-only action, when the patch neither replays
        nor merges, and without the patch under --no-patch."""
        action = self._action(s)
        if action not in CONTENT_ACTIONS:
            return None
        if s.name not in self._copies:
            self._copies[s.name] = self._build(s, action)
        return self._copies[s.name]

    def new_patch(self, s: RowState) -> Optional[bytes]:
        """The patch the apply writes for an item whose patch merged: the new copy against the tree
        of the item, the patch --snapshot writes after the apply; None when the merge leaves no edit."""
        if s.name not in self._patches:
            tree = self._base_tree(s, self._action(s))[0]
            self._patches[s.name] = make_patch(tree.entries, self.new_copy(s).entries, self.engine.tmp_root) or None
        return self._patches[s.name]

    def merged_copy(self, s: RowState) -> Optional[Tree]:
        """The best effort of §3.6 for a row held as patch-rejects, for --diff --incoming: the
        merged tree with the conflict markers of git where lines meet, and the patched file where
        no merge is possible. None without a merge to show."""
        tree, _reason = self._base_tree(s, 'update')
        patch = self._patch(s)
        if tree is None or patch is None:
            return None
        entries, how, _conflicts = patched(tree.entries, patch, self._base(s), self.engine.tmp_root)
        if how != 'merges':
            return None
        return Tree(kind=tree.kind, entries=_with_declared(entries, s.flag_want))

    def _action(self, s: RowState) -> Optional[str]:
        """§8 action of a row: update for a row held as patch-rejects that --no-patch names."""
        if s.state == 'patch-rejects':
            return 'update' if self._dropped(s) else None
        return ACTIONS.get(s.state)

    def _refuse_no_patch(self, states: List[RowState]) -> None:
        """§7 --no-patch: each name is a row with a patch whose action is an install or an update,
        a row held as patch-rejects included."""
        by = {s.name.lower(): s for s in states}
        for given in self._no_patch:
            s = by.get(given.lower())
            if s is None:
                raise FleetError('--no-patch: %s: no row with this name in the manifest' % given)
            if self._patch(s) is None:
                raise FleetError('--no-patch: %s has no patch' % s.name)
            if self._action(s) not in ('install', 'update'):
                raise FleetError('--no-patch: %s is %s, not an install or an update' % (s.name, s.state))

    def live_entries(self, s: RowState) -> List[Tuple[str, bytes, bool]]:
        """The live copy at the row's dest as read_disk gives it: empty when dest is absent."""
        path = self.t.root + '/' + (s.row.dest if s.row is not None else s.lock.dest)
        if not os.path.lexists(fs(path)):
            return []
        return read_disk(path, self.base_name(s))

    def _plan_row(self, s: RowState) -> Tuple[Optional[dict], Optional[dict]]:
        """(item, None) for a row the plan writes, (None, held) for a row it holds instead."""
        action = self._action(s)
        if action in CONTENT_ACTIONS:
            _tree, reason = self._base_tree(s, action)
            if reason is not None:
                return None, self._held(s, reason, 'unsafe-upstream')
            if self.new_copy(s) is None:
                _how, conflicts = self._tries.get(s.name, ('', []))
                return None, self._held(s, reject_reason(self._pin(s, action)[0], conflicts), 'patch-rejects')
        return self._item(s, action), None

    def _held(self, s: RowState, reason: str, state: str = '') -> dict:
        return {'name': s.name, 'state': state or s.state, 'reason': reason}

    def _pin(self, s: RowState, action: str) -> Tuple[str, str]:
        """The commit and the path of the upstream tree of an item (§9 step 6.1): the locked tree,
        at the path of the lock line, for regime and for an install at locked; the newest tree for
        update, and for regime when the locked commit is unknown (the state regime-drift says that
        both have one content); the commit of the state for the other installs and for adopt."""
        if (action == 'regime' and not s.unknown) or (action == 'install' and s.at == 'locked'):
            return s.lock.commit, s.lock.path
        return s.res.commit if action in ('update', 'regime') else s.commit, s.res.path

    def _base_tree(self, s: RowState, action: str) -> Tuple[Optional[Tree], Optional[str]]:
        """The upstream tree the new copy of an item is built from, with the reason when it cannot
        be read."""
        commit, path = self._pin(s, action)
        try:
            tree = self.checker.cache.read_tree(s.res.url, commit, path)
        except UnsafeTree as e:
            return None, e.reason
        return tree, None if tree is not None else 'the tree is not in the cache - run --refresh'

    def _base(self, s: RowState) -> Optional[List[Tuple[str, bytes, bool]]]:
        """The tree the patch of a row was written against: the locked tree's entries without the
        regime line. None when the locked commit is unknown, so that no merge is possible."""
        if s.lock is None or s.unknown:
            return None
        tree = self.checker.cache.read_tree(s.res.url, s.lock.commit, s.lock.path)
        return None if tree is None else without_flag(tree.entries)

    def _build(self, s: RowState, action: str) -> Optional[Tree]:
        tree, _reason = self._base_tree(s, action)
        if tree is None:
            return None
        patch = None if self._dropped(s) else self._patch(s)
        entries = without_flag(tree.entries)
        if patch is not None:
            entries, how, conflicts = patched(tree.entries, patch, self._base(s), self.engine.tmp_root)
            self._tries[s.name] = (how, conflicts)
            if entries is None or conflicts:
                return None
        return Tree(kind=tree.kind, entries=_with_declared(entries, s.flag_want))

    def _patch(self, s: RowState) -> Optional[bytes]:
        """The patch of the row; a renamed row's is under the name it comes from."""
        if s.state == 'renamed':
            claim = self._claim(s)
            patch = self.checker._patch(claim.name) if claim is not None else None
            if patch is not None:
                return patch
        return self.checker._patch(s.name)

    def _claim(self, s: RowState) -> Optional[LockLine]:
        """The orphaned lock line a renamed row claims (§6): the line under a name no row has
        whose dest is the row's, compared without regard to case."""
        rows = {r.name for r in self.fleet.rows}
        return next((l for n, l in self.fleet.lock.items()
                     if n not in rows and l.dest.lower() == s.row.dest.lower()), None)

    def base_name(self, s: RowState) -> str:
        """A file row's entry name: the upstream base name of its path."""
        path = s.res.path if s.res is not None and s.res.path else \
            (s.row.path if s.row is not None else s.lock.path)
        return path.rpartition('/')[2]

    def _item(self, s: RowState, action: str) -> dict:
        row, lock, res = s.row, s.lock, s.res
        claim = self._claim(s) if action == 'rename' else None
        base = claim if action == 'rename' else lock    # the lock line the item changes
        dest = row.dest if row is not None else lock.dest
        copy = self.new_copy(s)
        live = s.live
        if row is None and _link_rule(self.t, self.t.fleet, dest) is None:
            live = tree_hash(self.t.root + '/' + dest, self.base_name(s)) or None
        item: Dict[str, object] = {
            'name': s.name,
            'action': action,
            'dest': dest,
            'source': res.url if res is not None else None,
            'from': None if base is None else {'url': base.url, 'commit': base.commit, 'tree': base.tree},
            'to': self._to(s, action, claim),
            'live': live,
            'files': self._files(copy, self.live_entries(s)) if copy is not None
                    else {'added': [], 'changed': [], 'removed': []},
            'patch': self._patch_field(s, action),
            'regime': {'before': _regime(s.flag_live),
                       'after': _regime(s.flag_want if action in CONTENT_ACTIONS else s.flag_live)},
            'self': self._is_self(dest),
        }
        item['risk'] = self._risks(s, action, item)
        if action == 'install':
            item['at'] = s.at
        if action == 'move':
            item['from_dest'] = lock.dest
        if action == 'rename':
            item['from_name'] = claim.name
        return item

    def _to(self, s: RowState, action: str, claim: Optional[LockLine]) -> Optional[dict]:
        """The lock line the item goes to: the source's URL, the commit, the path and the tree
        hash there for the actions that take content from the source; the line's own values under
        the new name or dest for move and rename; None for unlock."""
        res, lock = s.res, s.lock
        if action == 'unlock':
            return None
        if action in ('move', 'rename'):
            line = claim if action == 'rename' else lock
            return {'url': line.url, 'commit': line.commit, 'path': line.path, 'tree': line.tree}
        commit, path = self._pin(s, action)
        # The check read this tree: the cache holds it.
        tree = self.checker.cache.read_tree(res.url, commit, path)
        return {'url': res.url, 'commit': commit, 'path': path, 'tree': tree.hash()}

    def _patch_field(self, s: RowState, action: str) -> dict:
        """§8 patch: state is replays or merges for a content item, by the way its copy was built,
        dropped under --no-patch, else none; hash is the SHA-256 of the patch file. An item that
        merges has writes too: the SHA-256 of the patch the apply writes, None when it removes the
        patch. new_copy ran before, so _tries knows the item."""
        patch = self._patch(s)
        if patch is None:
            return {'state': 'none', 'hash': None}
        field = {'state': 'none', 'hash': hashlib.sha256(patch).hexdigest()}
        if self._dropped(s):
            field['state'] = 'dropped'
        elif action in CONTENT_ACTIONS:
            field['state'] = self._tries.get(s.name, ('', []))[0]
            if field['state'] == 'merges':
                written = self.new_patch(s)
                field['writes'] = None if written is None else hashlib.sha256(written).hexdigest()
        return field

    @staticmethod
    def _files(copy: Tree, live: List[Tuple[str, bytes, bool]]) -> dict:
        """§8 files: the new copy against the live copy by path, the ignored files left out and
        text compared CRLF-folded (§13 rule 2)."""
        old = {rel: data for rel, data, _ in live if not is_ignored(rel)}
        new = {rel: data for rel, data, _ in copy.entries if not is_ignored(rel)}
        return {'added': sorted(r for r in new if r not in old),
                'changed': sorted(r for r in new if r in old and _fold(old[r]) != _fold(new[r])),
                'removed': sorted(r for r in old if r not in new)}

    def _risks(self, s: RowState, action: str, item: Mapping) -> List[str]:
        """The risk codes of §8, sorted."""
        before, after = item['regime']['before'], item['regime']['after']
        codes = set()
        if action == 'install':
            codes.add('new')
        if item['patch']['state'] in ('replays', 'merges'):
            codes.add('patch')
        if item['patch']['state'] == 'dropped':
            codes.add('patch-drop')
        if action in CONTENT_ACTIONS and before is not None and after is not None and before != after:
            codes.add('regime')
        if item['self']:
            codes.add('self')
        if item['files']['removed']:
            codes.add('removes-files')
        if s.source_change:
            codes.add('source-change')
        if action == 'install' and s.off_ref:
            codes.add('off-ref')
        if s.res is not None and _is_local(s.res.url):
            codes.add('local-source')
        if action == 'move':
            codes.add('moves')
        return sorted(codes)

    def _is_self(self, dest: str) -> bool:
        """§9 step 4: the real path of dest is, or holds, the directory of the running engine."""
        real = canonical_path(self.t.root + '/' + dest)
        engine_dir = self.engine.engine_dir
        return engine_dir == real or engine_dir.startswith(real + '/')


def plan_id(plan: Mapping) -> str:
    """§8 Identity: the first 16 hex digits of the SHA-256 of the canonical JSON (sorted keys, no
    spaces) of the mode, the inputs, the blockers, the items and the held rows (both by name) and
    the target's real path. table is derived from these and is not part of it."""
    core = {k: plan[k] for k in ('mode', 'inputs', 'blockers', 'items', 'held')}
    core['items'] = sorted(core['items'], key=lambda i: i['name'])
    core['held'] = sorted(core['held'], key=lambda h: h['name'])
    core['target'] = plan['target']['root']
    text = json.dumps(core, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8', 'surrogateescape')).hexdigest()[:16]


def render_table(plan: Mapping) -> str:
    """§8 table: the header, then one line per item and per held row by name. A held row has its
    state as the action and - in every other cell; a null regime or commit reads as -."""
    lines = ['| row | action | source | from → to | patch | regime | risk |', '|---|---|---|---|---|---|---|']
    rows = [(i['name'], i, True) for i in plan['items']] + [(h['name'], h, False) for h in plan['held']]
    for name, entry, is_item in sorted(rows, key=lambda r: r[0]):
        if not is_item:
            lines.append('| %s | %s | - | - | - | - | - |' % (name, entry['state']))
            continue
        origin, to = _commit7(entry['from']), _commit7(entry['to'])
        if entry.get('at'):
            to += ' ' + entry['at']
        if entry.get('from_dest'):
            origin, to = origin + ' ' + entry['from_dest'], to + ' ' + entry['dest']
        before, after = entry['regime']['before'], entry['regime']['after']
        regime = '%s → %s' % (before or '-', after or '-') if before != after else (after or '-')
        lines.append('| %s | %s | %s | %s → %s | %s | %s | %s |' % (
            name, entry['action'], entry['source'] or '-', origin, to,
            entry['patch']['state'], regime, ', '.join(entry['risk']) or '-'))
    return ''.join(line + '\n' for line in lines)
