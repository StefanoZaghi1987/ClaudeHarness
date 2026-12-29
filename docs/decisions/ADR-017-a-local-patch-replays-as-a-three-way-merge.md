# ADR-017: A local patch replays as a three-way merge

## Status
Accepted

## Date
2026-12-29

## Amends
- ADR-008, one consequence: "Each item carries the hash of its patch file and the tree hash of its
  live copy." An item whose patch merges carries one hash more: the hash of the patch the apply
  writes.

## Context
A local edit is a patch, and the engine replays it with `git apply`. `git apply` is all or nothing:
it refuses the whole patch when the new version changed a line the patch reads, an edited line or a
line of context. A change of one context line, or of the line under an edited one, therefore held a
row whose edit was still in place. Three patches of the fleet of the author rejected on the newest
upstream, and all three are true conflicts: upstream rewrote the lines they edit, moved them into
other files, or deleted a section one of them edits.

A target that held such a row had no way to move it. `--diff` refused the row, because it was not
an item of the plan, and `--snapshot` wrote the same patch again against the locked tree. The
procedure named no command for the state.

## Decision
- **The patch is replayed as a three-way merge** when the newest tree differs from the locked
  tree. The three sides are the locked tree (base), the locked tree with the patch replayed (ours),
  and the newest tree (theirs). The merge is per file. One side's change alone wins, an addition or
  a deletion included, and so does the same change on both sides. Three different contents go to
  `git merge-file -p --diff3`: changes apart merge; changes that touch are a conflict — the same
  line edited on both sides, the line under it edited, a line added next to it. A file both sides
  add with another content, a binary file changed on both sides and a file deleted on one side
  changed on the other are conflicts; the executable bit takes the side that changed it. The
  result is the best effort: the conflict markers of git where lines meet, and the patched file
  where no merge is possible or where `git merge-file` fails.
- **The sides are folded to LF before the merge.** Under `core.autocrlf=true`, `git apply` writes
  CRLF, and an unfolded side conflicts over the whole file. Text is folded, binaries are not.
- **The merge needs a base.** It runs when the locked tree is known and is another tree than the
  one of the item: an update, and an install at newest whose locked commit is off-ref. With the
  commit `-` there is no locked tree, and the replay alone counts.
- **`patch-rejects` only when both fail.** The row is held as `patch-rejects` when the patch
  neither replays onto the newest tree nor merges against the locked one. The detail names the
  commit that refuses the patch, and the files that conflict when the merge came that far.
- **`git apply` stays where the trees are the same.** Where the base and the target are one tree —
  `--snapshot`, the check of the live copy, adoption — the patch is applied with `git apply` as
  before.
- **The apply writes the patch again.** The apply of an item whose patch merges ends as
  `--snapshot` does. After the lock line, it writes the patch of the new copy against the new
  locked tree, and removes the patch when no edit is left, because upstream made the same edit. The
  order of the writes is copy, lock, patch. The bytes are computed in the scratch area before
  anything is written and compared with the hash the item carries; another patch fails the item and
  nothing changes (ADR-008). The row then reads `local-only` with its patch written again, or
  `identical` with no patch.
- **A repair path for a row held as `patch-rejects`.** `--diff <name> --incoming` shows the best
  effort of the merge against the live copy, conflict markers included, so both sides of each line
  in conflict are seen; without a merge to show, it names the reason of the held row. Then
  `--plan --no-patch <name>…` and `--apply` with the same names move the row without its edit: the
  patch file is renamed `<name>.patch.rejected`, and the row is updated as upstream holds it. The
  option repeats, one name each. It operates on each row that has a patch and whose item is an
  install or an update, also when the patch replays or merges; it is refused for a row without a
  patch, or whose item is neither an install nor an update. The apply refuses the item while
  `<name>.patch.rejected` exists, and `--check` lists the rejected patches in one line. The edit is
  made again by hand, and `--snapshot <name>` writes the patch and removes the `.rejected` file.
- **A plan with `--no-patch` is another plan.** The named items change, and so does the plan id
  (ADR-008). A dropped item carries the risk `patch-drop`. When the plan holds the engine's own
  row, the apply hands the names to the temporary copy of the engine that applies it (ADR-013).

## Alternatives Considered

### A tree merge with `git merge-tree --write-tree`
- Pros: it detects renames, which a merge per file does not.
- Cons: it needs git 2.38 or later. The engine runs with git 2.30 or later and refuses an older one
  on PATH, and the documents promise the same.
- Rejected: the merge stays per file. A file that only the newest tree has still wins under it; an
  edit that follows a rename is a conflict, and `--diff --incoming` shows it.

### Keep `git apply` only
- Pros: one code path, and a refusal is the truth of a conflict.
- Cons: a change beside an edit refuses a patch whose edit is still good, and the rejects then need
  a rework by hand each time.
- Rejected: the merge holds only what truly conflicts; the rest of the patch is saved.

### Rework a rejecting patch outside the engine
- Pros: no new command, and no new state.
- Cons: the rework then lives in the starter alone. A target that held the row had no command for
  it, and the state had no way out.
- Rejected: the repair path is in the engine, which knows the state and the three sides.

## Consequences
- The field `patch` of an item carries `replays`, `merges`, `dropped` or `none`. An item that
  merges also carries the risk `patch` and the hash of the patch it writes; a dropped item carries
  `patch-drop`.
- An edit that upstream made identically stops being a patch: the apply removes the patch, and the
  row reads `identical`.
- Nothing rescues a true conflict. A patch whose lines upstream edited or deleted still holds the
  row, and the repair path moves it once, by decision of the person who read the diff.
- A conflict is readable: the best effort keeps the patched file where no merge is possible, and
  `--diff --incoming` shows both sides of each line that conflicts.
