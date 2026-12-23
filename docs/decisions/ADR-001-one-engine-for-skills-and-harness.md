# ADR-001: One engine for vendored skills and for the harness itself

## Status
Accepted

## Date
2026-12-20

## Context
Issue #4 asks for an update channel for people who consume this repository: an installed-version
stamp, a preview of what an update changes, backup and rollback, and user state that survives an
upgrade. Issue #6 asks for a project-level "door": one call inside a project that previews,
confirms and updates that project's environment.

`skills-resync` already does most of this for vendored skills. It resolves an upstream, shows the
drift, keeps local edits as patches that it replays, and swaps a directory with verification and
rollback. The harness files (agents, rules, the two maintenance skills) are plain files in a git
repository, which is exactly what `skills-resync` vendors.

## Decision
ClaudeHarness becomes one more upstream source of `skills-resync`. Its agents, its rule and its
skills — `skills-resync` included — are rows of a target, like any vendored skill.

- The **lock** of a target is its installed-version stamp.
- The **plan** is the update preview, with one approval contract for skills and harness files.
- A local edit to a harness file becomes a protected **patch**, so it survives an update.
- `skills-resync` installed in a project's `.claude/skills/` manages that project's target. That
  is the door of #6. No second skill is needed.
- The release zip stays, but only for the first install of the engine.
- `settings.json` is not a row. It is merged, not replaced, so it stays a manual step, helped by
  `model-config-sync`.

## Alternatives Considered

### A separate installer for the harness
- Pros: each tool is smaller; the skills engine does not need to handle single files.
- Cons: a second preview, backup and rollback implementation, which issue #5 requires to follow
  the same contract; two places where a version stamp lives.
- Rejected: two mechanisms for the same job — copy a git tree, keep local edits, verify, roll back.

### Analysis only, build later
- Pros: no work now on #4 and #6.
- Cons: the parts that #3 and #5 make cheap would wait without a reason.
- Rejected: the owner chose to build it.

## Consequences
- The engine must support rows that are single files (an agent, a rule), not only directories.
- The engine updates its own directory, so it needs a safe self-update (ADR-004).
- The repository ships starter manifests: one for the harness alone, one with the author's fleet
  as an example.
- The README describes one install flow: get the engine once, then let it install the rest.
