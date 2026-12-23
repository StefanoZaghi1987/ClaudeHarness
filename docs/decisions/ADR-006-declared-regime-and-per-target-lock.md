# ADR-006: The regime is declared, and each target has a lock with the upstream commit

## Status
Accepted. One consequence is amended by ADR-014.

## Date
2026-12-20

## Context
To install a fleet from nothing — a new computer, a fresh container — the engine needs two facts
that it does not record today:

1. **The invocation regime** of each skill (`disable-model-invocation: true`, or not). Today the
   live file is the only record (ruling L6 in `RULINGS.md`: "the live file is the state, the
   table is the ruling"). A first install has no live file, so a slash-only skill comes back
   model-invoked.
2. **The upstream version** of each row. Today the inventory records a tree hash. A tree hash can
   verify a version, but it cannot fetch one. On 2026-09-22 the owner declined a sidecar that
   recorded the upstream commit, as a rare need.

Issue #3 now requires reproducible installs and targets that stay on different versions on
purpose. Both need the commit.

## Decision
- Each manifest row declares its regime: `upstream` (keep what upstream ships, the default),
  `slash` (the engine makes sure the flag is set) or `auto` (the engine makes sure it is absent).
- Each target has a **lock**, written only by the engine. For each row it records the repository
  URL, the commit, the path inside the repository, and the tree hash.
- The table in `RULINGS.md` stays as the reason for each regime. The manifest is the state.
- A live copy whose regime differs from the declared one is reported for review. It is not
  changed silently.

This decision replaces ruling L6's "the live file is the state", and reverses the 2026-09-22
decision about the commit sidecar, for the new reason above.

## Alternatives Considered

### Declared regime only, no commit
- Pros: smaller lock.
- Cons: an install always takes the newest upstream; a target cannot be rebuilt at the version it
  had.
- Rejected.

### Neither
- Pros: no change to the current rulings.
- Cons: install from nothing stays partial, and slash-only skills are silently promoted.
- Rejected.

## Consequences
- The lock is self-describing: an install needs no marketplace catalog, only the URL and the
  commit.
- Two targets on different versions are two different locks, so skew is declared state, not
  drift.
- `RULINGS.md` loses the sentence that makes the live file the state; the regime ledger keeps its
  three tests.
