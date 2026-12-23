# ADR-016: The release history starts at v2.0.0

## Status
Accepted

## Date
2026-12-23

## Supersedes
The item "Release history" of ADR-011. The rest of ADR-011 stands.

## Context
ADR-011 starts the release history at the commit of v1.7.0, and release CI refuses a tag that does
not descend from the previous release tag.

The rule protects the commits that a lock names: a lock line, a starter and an adoption all need a
published commit that stays reachable. No release before v2.0.0 has a lock, so no target depends on
the commit of v1.7.0. The four agents, the rule and `model-config-sync` are the same files in v1.7.0
and in v2.0.0, so a copy that came from v1.7.0 is adopted at v2.0.0.

The commits between the two releases hold working documents of the development: implementation
plans and tasks. They are not part of what the repository ships.

## Decision
- **v2.0.0 is a root commit.** It has no parent, and `master` starts there. The release and the tag
  v1.7.0 are deleted.
- **From v2.0.0 on, the rule of ADR-011 applies.** Each release is one commit on top of the previous
  release. A release tag is never moved or deleted, and `master` is never force-pushed.
- **The release check knows the first release.** With no earlier release tag, `--check-tag` passes
  only when HEAD is the only commit of its history and the clone is not shallow. In every other case
  it asks for the tags. With an earlier tag, HEAD must descend from it.

## Alternatives Considered

### Keep v1.7.0 as the first commit
- Pros: the tag of the old release stays, and the release check needs no new case.
- Cons: the public history starts with a layout that the engine only reads to migrate it, and a v1.x
  zip stays on offer beside the current one.
- Rejected: no lock needs that commit.

### Remove the descent check
- Rejected: the check finds a release made from a rebuilt history, which makes every lock
  unreachable.

### Accept every history that has no earlier tag
- Rejected: a clone without its tags looks the same, so the check passes when it must ask for them.

## Consequences
- A link to a commit from before v2.0.0 can stop working.
- `--adopt <name> --at v1.7.0` has no commit to name. The upgrade uses `--at v2.0.0`.
- The history is restarted once. After v2.0.0, a second restart makes the locks of the users
  unreachable.
