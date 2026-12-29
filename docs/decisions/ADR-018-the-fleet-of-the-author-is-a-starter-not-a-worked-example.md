# ADR-018: The fleet of the author is a starter, not a worked example

## Status
Accepted

## Date
2026-12-29

## Supersedes
ADR-001, one consequence: "The repository ships starter manifests: one for the harness alone, one
with the author's fleet as an example." The rest of ADR-001 stands.

## Context
v2.0.0 shipped two starters. `starters/harness` declares the harness rows only. `starters/author`
declares the fleet of the author, and its manifest of v2.0.0 called it "a worked example, not a
configuration to adopt". An example may grow old, and this one did: between the lock of v2.0.0 and
December 2026, 17 of its 45 third-party rows moved upstream, three patches rejected on the newest
upstream, and nothing reported it.

The fleet is not an illustration. It is the configuration the author runs, and the second answer to
"what do I install". The repository keeps it current: the lock is refreshed before a release, the
patches are written in one format by `--snapshot`, and the drift check guards both (ADR-019).

## Decision
- **Two starters, the user chooses.** The quick start names both and says who each one is for.
  `starters/harness` is the seven rows of the harness — the four agents, the rule, and the two
  maintenance skills (`skills-resync` and `model-config-sync`); no third-party skill, no patch.
  `starters/author` is the fleet of the author — 52 rows, 45 of them third-party, and 14 local
  edits kept as patches, one per row.
- **The fleet of the author ships as a configuration.** Its manifest presents it as a fleet to
  install, its lock names the commits it was tested with, and its rulings (`RULINGS.md`) give the
  reason for every patch. A user who installs it adopts all of that.
- **The fourteenth patch is decided with this record.** A patch on `brainstorming` removes the
  prefix `superpowers:` from the two lines that name `writing-plans`, as the ruling L3 of
  `RULINGS.md` does for four other rows; L3 gains the name. The other thirteen are reworked on the
  newest upstream, and all fourteen are written by `--snapshot`, in one format.

## Alternatives Considered

### Keep the author's starter as an example
- Pros: no document changes, and an example is allowed to grow old, so the refresh could stay
  occasional.
- Cons: the quick start offers the starter beside the harness, the release tooling checks its lock
  and its patches, and the drift check fails when it grows old. What is offered is shipped; calling
  it an example only hides that.
- Rejected: a manifest that says "not a configuration to adopt" beside a table that offers it as
  one misleads the reader.

### Ship the harness starter only
- Pros: the smallest set to keep current — no third-party lock, no patches, no notices.
- Cons: a from-zero install brings no third-party skill, and the fleet the author runs day to day
  leaves the repository.
- Rejected: without it, every user starts from an empty manifest and rebuilds a fleet that already
  exists.

## Consequences
- The lock of `starters/author` is refreshed before each release, and `--check-starters` reports
  its drift weekly (ADR-019). Its manifest names the harness rows at the release tag, and its lock
  the third-party rows at the commits the release was tested with.
- An install gives the tested commits, not the newest. One more plan, in update mode, brings the
  newest upstream of every row.
- The v2.0.0 section of `CHANGELOG.md` keeps the sentence that calls the starter a worked example:
  it records what v2.0.0 shipped.
- The harness starter stays as it is: seven rows, no patch. It is the smaller of the two choices,
  and the fleet of the author is the fuller one.
