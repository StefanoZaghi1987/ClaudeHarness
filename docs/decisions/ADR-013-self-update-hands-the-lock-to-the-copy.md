# ADR-013: The engine updates itself from a temporary copy that takes the apply lock

## Status
Accepted

## Date
2026-12-20

## Supersedes
ADR-004. The decision to continue from a temporary copy is the same. The order of the steps
changed: the lock now belongs to the copy, and the copy receives absolute arguments.

## Context
With ADR-001, `skills-resync` is a row of its own target. A plan can therefore include the
directory that holds the running engine. Windows refuses to rename a directory while a process has
a file open in it, or has its working directory in it. On every platform, a run that swaps its own
code must not mix old and new code.

Gate 1 found three defects in the steps of ADR-004:

- The engine took the apply lock and then started the copy. The copy tried to take the same lock,
  found it held by a running process, and refused, because the engine never breaks a lock.
- The copy ran from a temporary directory. Without `--target`, the default-target rule looks for
  the target around the running engine, so the copy found no target.
- A relative `--target` resolved against a different working directory after the change of
  directory.

## Decision
When the plan that `--apply` computes contains the engine's own row, the engine:

1. finds the self item **before** it takes the apply lock. An item is the self item when the real
   path of its destination is the directory that holds the running engine;
2. copies `resync.py` and `resync_selftest.py` to a new temporary directory, outside every target;
3. changes its working directory to the target's state directory;
4. starts the copy with normalized arguments: `--target <absolute path>`, `--plan-id`, the names,
   the mode, and an internal marker that names the original engine directory;
5. waits without holding the lock, removes the temporary directory when the copy ends, and exits
   with the copy's exit code.

The copy takes the apply lock, computes the plan again, and checks the plan id. With the marker,
it marks the same item as the self item, so it computes the same id. It applies the engine's own
row last, with the same stage, verify, swap and rollback as any other row. The lock records the
copy's process.

## Alternatives Considered

### The parent takes the lock and the copy inherits it
- Pros: no window between the two processes.
- Cons: the lock must then name two processes, and the copy must trust a lock that it did not
  take; a dead parent leaves a lock that names a live copy.
- Rejected: one process, one lock.

### Apply the engine's own row last, from the running engine
- Rejected: the old engine still renames its own directory; on Windows this fails whenever the
  working directory or an open file sits inside it.

### Never update the engine through the engine
- Rejected: the engine is then the one row that needs the zip; it breaks the one-engine model of
  ADR-001.

## Consequences
- ADR-012's one-file shape makes the copy trivial. If the engine becomes a package, step 2 copies
  the package directory.
- Between step 1 and the copy taking the lock, another run can take the lock. The copy then
  refuses like any second run, and nothing is written.
- The self-test covers a plan that includes the engine's own row on all three platforms, and a
  run without `--target` that starts the engine by its path from another directory.
- A process outside the engine can still hold the engine's directory: on Windows, a shell whose
  working directory is inside it. The self item then fails like any row in use, with a hint to run
  from outside that directory, and the old engine stays in place.
- When an earlier item of the plan failed, the self item is not applied.
- A failed self-update rolls back like any other row, and the old engine stays in place.
