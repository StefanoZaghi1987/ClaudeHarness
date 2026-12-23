# ADR-004: The engine updates itself from a temporary copy

## Status
Superseded by ADR-013

## Date
2026-12-20

## Context
With ADR-001, `skills-resync` is a row of its own target. A plan can therefore include the
directory that holds the running engine. Windows refuses to rename a directory while a process
has a file open in it, or has its working directory in it. On every platform, a run that swaps
its own code must not mix old and new code.

## Decision
Before it applies a plan that includes its own row, the engine:

1. copies `resync.py` (and `resync_selftest.py`) to a new temporary directory;
2. changes its working directory to a neutral folder (the target's state directory);
3. starts that copy with the same arguments and exits with its exit code.

The copy then applies the plan. The engine's own row is applied last, with the same
stage, verify, swap and rollback as any other row. The copy removes its temporary directory at the
end.

## Alternatives Considered

### Apply the engine's own row last, from the running engine
- Pros: no second process.
- Cons: the old engine still renames its own directory; on Windows this fails whenever the
  launcher or the working directory sits inside it.
- Rejected: it depends on luck about open handles.

### Never update the engine through the engine
- Pros: simplest.
- Cons: the engine is the one row that needs the zip; it breaks the one-engine model of ADR-001.
- Rejected.

## Consequences
- ADR-003's one-file shape makes the copy trivial.
- The self-test covers a plan that includes the engine's own row on all three platforms.
- A failed self-update rolls back like any other row, and the old engine stays in place.
