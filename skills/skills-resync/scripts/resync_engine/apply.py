"""The apply of a plan, one item at a time."""
import hashlib
import json
import os
import sys
from typing import List, Mapping, Optional

from .base import _has_entries, copytree, fs, make_scratch, posix_dirname, reason_of, rename_retry, rm_f, rmtree
from .tree import read_disk, tree_hash
from .target import FleetError, LockLine, Target, read_lock, write_fleet_bytes, write_fleet_file, write_lock
from .sources import materialize
from .state import REJECTED, make_patch
from .plan import CONTENT_ACTIONS, Planner


# --- apply (§9) -----------------------------------------------------------------------------------------
PLAN_CHANGED = 'plan changed since it was shown — run --plan again'
IN_USE = 'could not move the live copy aside (in use?), nothing changed'
EDITED = 'the live copy changed since the plan, nothing changed - run --plan again'


class ItemFailed(Exception):
    """An item stops in steps 4 to 7 of §9 and is rolled back: the text is the reason."""


def apply_items(plan: Mapping, names: List[str]) -> Optional[List[dict]]:
    """§9 step 2: the items of the plan by name, the engine's own row last, kept to the names
    given (compared without regard to case, §13 rule 15); None when a name is not an item, which
    is printed."""
    items = sorted(plan['items'], key=lambda i: (i['self'], i['name']))
    if not names:
        return items
    by = {i['name'].lower() for i in items}
    missing = next((n for n in names if n.lower() not in by), None)
    if missing is not None:
        print('apply: %s is not an item of the plan' % missing, file=sys.stderr)
        return None
    keep = {n.lower() for n in names}
    return [i for i in items if i['name'].lower() in keep]


def _same_copy(a: str, b: str) -> bool:
    """Two copies byte for byte, content and executable bit (§9 step 6.2 and 6.6), as read_disk
    sees them; a file row's one entry is read under the same name on both sides."""
    return read_disk(a, 'entry') == read_disk(b, 'entry')


def read_state(work: str) -> Optional[dict]:
    """The state.json of a work directory, None without one."""
    path = work + '/state.json'
    if not os.path.isfile(fs(path)):
        return None
    with open(fs(path), 'rb') as fh:
        return json.loads(fh.read().decode('utf-8'))


def kept_advice(kept: str, state: Mapping, root: str) -> List[str]:
    """What to do with a kept copy, by the last finished step in its state.json (§9): the dest
    and backup/<row> are named in full. Step 3: the live copy was not moved yet, so dest is the
    copy from before the apply when it is there."""
    backup = kept + '/backup/' + state.get('row', '')
    dest = root + '/' + state.get('dest', '')
    step = state.get('step')
    if step == 3:
        if not os.path.lexists(fs(dest)):
            return ['move %s to %s' % (backup, dest)]
        return ['%s is the copy from before the apply - keep it and delete %s' % (dest, kept)]
    if step in (4, 5):
        return ['delete %s when it exists (it holds a new copy that was not compared), then move %s to %s'
                % (dest, backup, dest)]
    if step == 6:
        return ['%s holds the new, compared copy - keep it and delete %s' % (dest, kept),
                'the next plan shows the row as adoptable, since its lock line was not written']
    return ['%s holds the new, compared copy - keep it and delete %s' % (dest, kept),
            'the row is in the OK bucket']


class Applier:
    """§9 step 6 and its stop rules: the items of one plan, applied one at a time in a work
    directory fleet/.work-<random>/ inside the target, under the lock the caller holds. On the way
    out, a work directory whose backup/ is not empty is a kept copy: it is renamed
    fleet/.kept-<random>/ and named with its state.json and what to do (KEPT); any other is
    deleted (P20). applied holds the names of the items that succeeded and failed counts the ones
    that failed; the engine's own row, which comes last, is neither when an item failed before it:
    it is skipped and named (§9 step 7). kept is set when a kept copy stopped the run."""

    def __init__(self, engine: 'Engine', t: Target, plan: dict, planner: Planner):
        self.engine = engine
        self.t = t
        self.plan = plan
        self.planner = planner
        self.work = ''
        self.applied: List[str] = []
        self.failed = 0
        self.kept = False
        self.state: Optional[dict] = None
        self.state_text = ''

    def on_step(self, name: str, step: int) -> None:
        """Called after each sub-step of §9 step 6 that finished, with the item's name and the
        step (3 to 8). The engine does nothing here; a fixture replaces it to stop an apply at a
        chosen step."""

    def run(self, items: List[dict]) -> bool:
        """Apply the items in a work directory made here. False when the run was refused before
        any item (the device check of §12, the message printed); else True, the item failures
        counted in failed for the caller to report."""
        self.work = self.t.fleet + '/.work-' + os.urandom(4).hex()
        try:
            os.makedirs(fs(self.work + '/new'))
            os.makedirs(fs(self.work + '/backup'))
        except OSError as e:
            print('apply: could not make %s: %s' % (self.work, e.strerror), file=sys.stderr)
            return False
        try:
            if not self._same_device(items):
                return False
            for item in items:
                if item['self'] and self.failed:
                    self._note(item, 'skipped - an earlier item failed')
                    continue
                try:
                    self._apply(item)
                except OSError as e:
                    # An I/O failure the item did not see to: the state of its row is not known,
                    # so a backup that exists makes the work directory a kept copy.
                    self._fail(item, 'could not apply the item - %s' % reason_of(e),
                               kept=_has_entries(self.work + '/backup'))
                if self.kept:
                    print('apply: %s left a kept copy - the items after it are not applied'
                          % item['name'], file=sys.stderr)
                    break
        finally:
            self._finish()
        print('apply: %d applied, %d failed' % (len(self.applied), self.failed))
        return True

    def _same_device(self, items: List[dict]) -> bool:
        """§12: the parent of every destination is on the device of the work area, so each move
        is one rename; a missing container directory is made first. False, with the message,
        otherwise."""
        device = os.stat(fs(self.work)).st_dev
        for item in items:
            if item['action'] not in CONTENT_ACTIONS and item['action'] != 'move':
                continue
            parent = posix_dirname(self.t.root + '/' + item['dest'])
            try:
                os.makedirs(fs(parent), exist_ok=True)
                same = os.stat(fs(parent)).st_dev == device
            except OSError as e:
                print('apply: could not make %s: %s - refusing' % (parent, e.strerror), file=sys.stderr)
                return False
            if not same:
                print('apply: %s is on another device than %s - refusing' % (parent, self.work),
                      file=sys.stderr)
                return False
        return True

    def _finish(self) -> None:
        """The way out of run(): a work directory whose backup/ is not empty is renamed
        fleet/.kept-<random>/ (it keeps its work name when even that rename is refused; §12
        counts it either way) and named with its state.json and what to do; any other is deleted."""
        work = self.work
        if not os.path.lexists(fs(work)):
            return
        if not _has_entries(work + '/backup'):
            try:
                rmtree(work)
            except OSError:
                print('apply: could not remove %s - a later --clean removes it' % work, file=sys.stderr)
            return
        self.kept = True
        kept = posix_dirname(work) + '/.kept-' + os.urandom(4).hex()
        if rename_retry(work, kept) is not None:
            kept = work
        print('KEPT: %s' % kept, file=sys.stderr)
        if self.state_text:
            print('  %s' % self.state_text, file=sys.stderr)
            for line in kept_advice(kept, self.state or {}, self.t.root):
                print('  %s' % line, file=sys.stderr)

    def _note(self, item: Mapping, text: str) -> None:
        print('  %s: %s' % (item['name'], text), file=sys.stderr)

    def _fail(self, item: Mapping, text: str, kept: bool = False) -> None:
        self._note(item, text)
        self.failed += 1
        self.kept = self.kept or kept

    def _done(self, item: Mapping) -> None:
        print('  %s: %s done' % (item['name'], item['action']))
        self.applied.append(item['name'])

    def _apply(self, item: dict) -> None:
        action = item['action']
        if action in CONTENT_ACTIONS:
            self._write_copy(item)
        elif action == 'move':
            self._move(item)
        elif action == 'rename':
            self._rename(item)
        elif action == 'unlock':
            self._unlock(item)
        else:
            self._lock_only(item)

    def _state(self, item: Mapping, step: int) -> None:
        """Step 6.3 and every later step: state.json is written, then the hook runs."""
        self._write_state(item, step)
        self.on_step(item['name'], step)

    def _write_state(self, item: Mapping, step: int) -> None:
        """state.json holds the row, its dest, the commits from and to and the step that finished."""
        state = {'row': item['name'], 'dest': item['dest'],
                 'from': None if item['from'] is None else item['from']['commit'],
                 'to': item['to']['commit'], 'step': step}
        self.state, self.state_text = state, json.dumps(state, sort_keys=True, separators=(',', ':'))
        write_fleet_file(self.work + '/state.json', [self.state_text])

    def _state_after_lock(self, item: Mapping, step: int) -> None:
        # The lock line names the new copy, so the item is done: state.json only serves a kept copy.
        try:
            self._state(item, step)
        except OSError:
            pass

    def _back_to_step_4(self, item: Mapping) -> None:
        """The state of a rollback: from here on dest is not the new, compared copy of step 6, so a
        kept copy of a rollback that stops must not say so. A state.json that cannot be written goes."""
        try:
            self._write_state(item, 4)
        except OSError:
            try:
                rm_f(self.work + '/state.json')
            except OSError:
                pass

    def _rollback(self, item: Mapping, dest: str, backup: str, aside: bool, placed: bool) -> None:
        """§9: remove the new copy from dest and move the backup back. placed tells whether the
        new copy reached dest: at a refused step 5 whatever is at dest is not ours and stays. A
        rollback that cannot finish keeps the backup: a kept copy."""
        if aside:
            self._back_to_step_4(item)
        if placed:
            try:
                rmtree(dest)
            except OSError:
                pass
            if os.path.lexists(fs(dest)):
                self.kept = True
                self._note(item, 'ROLLBACK FAILED - could not remove the new copy at %s' % dest)
                return
        if aside:
            msg = rename_retry(backup, dest)
            if msg is not None:
                self.kept = True
                self._note(item, 'ROLLBACK FAILED - %s' % msg)

    def _write_copy(self, item: dict) -> None:
        """§9 step 6.1 to 6.8 for an install, update or regime item."""
        name = item['name']
        dest = self.t.root + '/' + item['dest']
        new, backup = self.work + '/new/' + name, self.work + '/backup/' + name
        s = next(s for s in self.planner.checker.states() if s.name == name)
        patch_path = self.t.patches_dir + '/' + name + '.patch'
        written: Optional[bytes] = None
        scratch = make_scratch(self.engine.tmp_root, 'apply')
        try:
            try:
                materialize(self.planner.new_copy(s), scratch + '/new')
                copytree(scratch + '/new', new)
            except OSError as e:
                self._fail(item, 'could not build the new copy - %s' % reason_of(e))
                return
            if not _same_copy(scratch + '/new', new):
                self._fail(item, 'the copy in the work area does not match the new copy, nothing changed')
                return
            # The patch file is written after the lock line (step 6.7). Its bytes are fixed here,
            # read from the copy that was built, and must be the planned ones (ADR-008). The patch
            # of a --no-patch item is set aside: an older .rejected file refuses the item.
            if item['patch']['state'] == 'merges':
                written = make_patch(self.planner._base_tree(s, item['action'])[0].entries,
                                     read_disk(scratch + '/new', self.planner.base_name(s)),
                                     self.engine.tmp_root) or None
                if (hashlib.sha256(written).hexdigest() if written is not None else None) != item['patch']['writes']:
                    self._fail(item, 'the patch the item would write is not the planned one, nothing changed'
                               ' - run --plan again')
                    return
            elif item['patch']['state'] == 'dropped' and os.path.lexists(fs(patch_path + REJECTED)):
                self._fail(item, '%s.patch.rejected exists - remove or rename it first, nothing changed' % name)
                return
            self._state(item, 3)
            if os.path.lexists(fs(dest)) != (item['live'] is not None):
                self._fail(item, EDITED)
                return
            aside = placed = False
            try:
                if item['live'] is not None:
                    os.makedirs(fs(posix_dirname(backup)), exist_ok=True)
                    if rename_retry(dest, backup) is not None:
                        # §9: the engine's own row says where to run from: a shell whose working
                        # directory sits inside it holds it too (ADR-013).
                        hint = ' - run from outside %s' % self.engine.engine_dir if item['self'] else ''
                        self._fail(item, IN_USE + hint)
                        return
                    aside = True
                    self._state(item, 4)
                    # The items before this one took their time: an edit that the plan does not know
                    # would go with the backup.
                    if tree_hash(backup, self.planner.base_name(s)) != item['live']:
                        raise ItemFailed(EDITED)
                msg = rename_retry(new, dest)
                if msg is not None:
                    raise ItemFailed('could not move the new copy into place - %s' % msg)
                placed = True
                self._state(item, 5)
                if not _same_copy(scratch + '/new', dest):
                    raise ItemFailed('the copy at %s does not match the new copy' % dest)
                self._state(item, 6)
                try:
                    self._write_lock(item)
                except (OSError, FleetError) as e:
                    raise ItemFailed('could not write the lock line - %s' % reason_of(e))
            except (ItemFailed, OSError) as e:
                self._fail(item, str(e) if isinstance(e, ItemFailed)
                           else 'could not apply the item - %s' % reason_of(e))
                self._rollback(item, dest, backup, aside, placed)
                return
            written_ok = self._write_patch(item, written)
            self._state_after_lock(item, 7)
            if aside:
                # backup/ goes whole: it holds this item's copy alone, the one before it went at
                # its own step 8. A refused rename leaves a kept copy; a discard/ that cannot be
                # removed does not (P20).
                msg = rename_retry(self.work + '/backup', self.work + '/discard')
                if msg is not None:
                    self._fail(item, 'could not discard the backup - %s' % msg, kept=True)
                    return
                try:
                    rmtree(self.work + '/discard')
                except OSError:
                    print('apply: could not remove %s/discard - a later --clean removes it'
                          % self.work, file=sys.stderr)
            self._state_after_lock(item, 8)
        finally:
            try:
                rmtree(scratch)
            except OSError:
                print('apply: could not remove %s - a later --clean removes it' % scratch, file=sys.stderr)
        if written_ok:
            self._done(item)

    def _write_patch(self, item: Mapping, written: Optional[bytes]) -> bool:
        """§9 step 6.7, after the lock line: a patch that merged is written again against the new
        tree, or removed when the merge leaves no edit; the patch of a --no-patch item is renamed
        .rejected. The copy and the lock line stay as they are, so a failure is named with what is
        left to do by hand, and the item is not done."""
        state = item['patch']['state']
        if state not in ('merges', 'dropped'):
            return True
        path = self.t.patches_dir + '/' + item['name'] + '.patch'
        try:
            if state == 'merges':
                if written is None:
                    rm_f(path)
                else:
                    os.makedirs(fs(self.t.patches_dir), exist_ok=True)
                    write_fleet_bytes(path, written)
            elif os.path.lexists(fs(path)):
                msg = rename_retry(path, path + REJECTED)
                if msg is not None:
                    raise OSError(msg)
        except OSError as e:
            left = 'run --snapshot %s' % item['name'] if state == 'merges' else 'rename it to %s%s' % (path, REJECTED)
            self._fail(item, 'could not %s the patch file - %s; the copy and the lock line are written: %s'
                       % ('write' if state == 'merges' else 'rename', reason_of(e), left))
            return False
        return True

    def _lock_line(self, item: Mapping) -> LockLine:
        to = item['to']
        return LockLine(name=item['name'], dest=item['dest'], url=to['url'], commit=to['commit'],
                        path=to['path'], tree=to['tree'])

    def _write_lock(self, item: Mapping, drop: str = '') -> None:
        """Step 6.7 and the lock-only actions: the item's line replaces or joins the lines of the
        lock; drop names the line that goes (the name a renamed row comes from)."""
        lines = dict(read_lock(self.t.lock_path))
        lines.pop(drop, None)
        lines[item['name']] = self._lock_line(item)
        write_lock(self.t.lock_path, lines.values())

    def _lock_only(self, item: dict, drop: str = '') -> None:
        try:
            self._write_lock(item, drop)
        except OSError as e:
            self._fail(item, 'could not write the lock line - %s' % reason_of(e))
            return
        self._done(item)

    def _move(self, item: dict) -> None:
        """The moved table of §6: the copy at the lock line's dest is renamed into the manifest's
        dest when it is there and the new dest is free; the other cases (the copy is already at
        the new dest) write the lock line only."""
        old = self.t.root + '/' + item['from_dest']
        new = self.t.root + '/' + item['dest']
        if os.path.lexists(fs(old)) and not os.path.lexists(fs(new)):
            before = read_disk(old, 'entry')
            msg = rename_retry(old, new)
            if msg is not None:
                self._fail(item, 'could not move the row to %s - %s' % (new, msg))
                return
            reason = ''
            try:
                if read_disk(new, 'entry') != before:
                    reason = 'does not match the copy that moved'
            except OSError as e:
                reason = 'cannot be read after the move (%s)' % reason_of(e)
            if reason:
                msg = rename_retry(new, old)
                end = 'moved back' if msg is None else 'could not move it back, the copy is at %s: %s' % (new, msg)
                self._fail(item, 'the row at %s %s - %s' % (new, reason, end))
                return
        self._lock_only(item)

    def _rename(self, item: dict) -> None:
        old = self.t.patches_dir + '/' + item['from_name'] + '.patch'
        if os.path.lexists(fs(old)):
            msg = rename_retry(old, self.t.patches_dir + '/' + item['name'] + '.patch')
            if msg is not None:
                self._fail(item, 'could not rename the patch file - %s' % msg)
                return
        self._lock_only(item, item['from_name'])

    def _unlock(self, item: dict) -> None:
        lines = dict(read_lock(self.t.lock_path))
        lines.pop(item['name'], None)
        try:
            write_lock(self.t.lock_path, lines.values())
        except OSError as e:
            self._fail(item, 'could not write the lock - %s' % reason_of(e))
            return
        self._done(item)
