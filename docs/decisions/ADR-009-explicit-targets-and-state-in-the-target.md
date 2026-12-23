# ADR-009: Targets are explicit, and their state lives inside them

## Status
Accepted

## Date
2026-12-20

## Context
The bash engine finds its fleet through environment variables (`SKILLS_DIR`, `INVENTORY`,
`PATCHES`). When `SKILLS_DIR` is not set, it writes to `~/.claude/skills` without a warning, and a
relative value resolves against the caller's working directory. The inventory, the patches and the
rulings live inside the installed skill directory, so any install of the skill can overwrite them.
Issue #3 asks that an update be one operation directly on the named target — the global
`~/.claude`, a project's `.claude`, a kit folder, or a project mounted in a container.

## Decision
- A **target** is a root directory shaped like `.claude`. Its **state directory**, `fleet/`, sits
  inside the root and holds the manifest, the marketplace table, the lock, the patches and the
  rulings. In a project, `fleet/` is versioned with the project.
- A directory is a target when `fleet/manifest.tsv` exists in it.
- `--target <path>` or `--target user` names the target. Without the flag, the target is the root
  that holds the running engine (`<root>/skills/skills-resync/`), when that root is a target.
  Otherwise the engine refuses.
- Every command prints the target's absolute path before it does anything.
- The engine no longer reads `SKILLS_DIR`. It reads `INVENTORY` and `PATCHES` only as defaults of
  the one-time migration (ADR-015). For every other command, when one of the three is set, it
  stops and explains the change.
- The list of known targets, used by `--all`, is per machine. It sits in the engine's cache
  directory, not in any target, so recording a target never writes into another target.

## Alternatives Considered

### Keep the environment variables and add a warning
- Rejected: a variable set once in `settings.json` still redirects every later write.

### State in one central place, keyed by target path
- Rejected: the path is different on the host and in the container, the state would not travel
  with the project in git, and it would disappear with a container.

### A configuration file that lists all targets, with no default target
- Rejected as the only way: a project's own `skills-resync` should manage that project without
  extra configuration (the door of issue #6).

### The list of known targets in the user target's `fleet/`
- Rejected: in a container the user target often has no fleet, and recording a project would
  create `~/.claude/fleet/`, which then looks like a target.

## Consequences
- The skill directory holds only code and the generic procedure, so an update of the engine can
  never overwrite user state.
- A project carries its fleet's declaration and lock in git; a fresh container has them as soon as
  the project is mounted.
- Deleting the cache also forgets the known targets. `--all` then covers only the targets that a
  later command names again.
- Existing installations need a one-time migration of `inventory.tsv` and `patches/`.
