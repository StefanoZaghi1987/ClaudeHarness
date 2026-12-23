# ADR-015: A one-time migration converts an inventory installation and brings the harness under management

## Status
Accepted

## Date
2026-12-20

## Amends
ADR-007, one consequence: "the engine needs network access for `--refresh`, and only there".
`--migrate` uses the network too, once.

## Context
Installations of v1.x hold their state in the bash engine's directory, `skills/skills-resync/`:
`inventory.tsv` with a tree hash per row, `patches/`, `RULINGS.md` and the L-flag index in
`SKILL.md`. Many users expanded the v1.x zip into `~/.claude`, so they also have the harness's
agents, rule and `model-config-sync`, which the inventory does not list. The new engine row uses
the same path as the old engine directory.

Three facts decide the migration:

- The regime of a row can be read only by comparing the live copy with the upstream, so the
  migration needs the upstream before it decides.
- An inventory baseline is a tree hash, not a commit. A lock line without a commit cannot be
  installed again, and its tree cannot be read.
- The old engine directory must leave its path before the new engine can be installed there, and
  it holds the prose that the user copies by hand into `fleet/RULINGS.md`.

## Decision
`--migrate --target <root> --from <starter> --marketplace <name>=<url>…` converts the installation
once:

- It takes the marketplace URLs as arguments and fetches every source first, so it decides each
  regime against real upstream content.
- It reads `INVENTORY` and `PATCHES` as the defaults of `--inventory` and `--patches`. This is the
  only command that reads them (ADR-009).
- It adds the starter's harness rows to the manifest, so the harness comes under management in the
  same step.
- For each baseline, it searches the history of the source's ref for the commit whose tree has
  that hash, and records the commit. Only a baseline that no commit matches keeps the commit `-`.
- It keeps a lock line for every row with a baseline, also when the live copy is absent, so that
  copy comes back at its locked version and never as a new row.
- It moves the old engine directory, complete, to `fleet/legacy/`. It is never deleted and never
  blocks a plan. The next install plan installs the new engine.
- It builds `fleet/` in a temporary directory and renames it at the end.

## Alternatives Considered

### Write the marketplace URLs as `?` and let the user fill them in
- Cons: the regime cannot be decided before a fetch, and a fetch needs the URLs.
- Rejected.

### Keep the commit `-` for every migrated row
- Cons: a `-` line cannot be installed again or snapshotted; it stays until the upstream moves.
- Rejected: the cache holds the full history, so the commit can be found.

### The user moves the old engine directory by hand
- Cons: one more manual step in the upgrade, and a refusal until it is done.
- Rejected.

### Leave the harness files out of the migration
- Cons: the agents, the rule and `model-config-sync` stay unmanaged, and the user must add their
  rows by hand.
- Rejected.

## Consequences
- The upgrade from v1.x is: get the engine, `--migrate … --from <starter>`, then an install plan.
  Files from a v1.x zip are adopted at the commit they match. This needs the release history of
  ADR-011: each release on top of the previous one.
- `fleet/legacy/` is git-ignored and listed by `--clean`. The user deletes it after copying the
  rulings.
- A migration interrupted after the move of the old engine leaves a `fleet.new-*` directory that
  holds it; the next `--migrate` refuses and gives the steps to put it back.
