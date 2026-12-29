# ADR-019: A starter cannot grow old in silence

## Status
Accepted

## Date
2026-12-29

## Context
A starter pins its third-party rows to the commits the release was tested with, and upstream moves
on. Nothing in the repository watched. Between the lock of v2.0.0 and December 2026, 17 third-party
rows of the fleet of the author moved, three patches rejected on the newest upstream, and no
command, test or job said so. The drift came out when a user asked why an install gave old
versions.

## Decision
- **The verdict is one command: `python build_release.py --check-starters`.** For each starter it
  makes a scratch target (`--init`), fetches and resolves (`--refresh`), installs every row
  (`--plan --install`, then `--apply --install`), and runs `--check` and `--status` there. A
  third-party row is behind upstream when its state is `update-available`, and its patch rejects
  when it is `patch-rejects`. Exit 1 names those rows. A row in any other state but `identical` or
  `local-only` fails the check too, so a check that cannot read a row fails instead of passing. The
  rows of this repository are left out: before the release tag is on the remote, they do not
  resolve.
- **The verdict lives in the release tool, not in the workflow.** The workflow and the maintainer
  run one tested command. The refusals are code with tests beside them, not steps of a YAML file.
- **A workflow runs it weekly, and by hand.** `.github/workflows/fleet-drift.yml` runs it on a
  schedule and on `workflow_dispatch`, with `permissions: contents: read`. It is its own workflow:
  the check needs the network, and the build and test workflow uses none.
- **The procedure of the skill asks the same question of a fresh install.** An install gives the
  tested commits; when `--check` shows rows in UPDATE, the procedure offers the update plan in the
  same run, with its own approval.

## Alternatives Considered

### The verdict in the workflow
- Pros: no change to the release tool.
- Cons: two implementations of the verdict, one of them in YAML, where no test reaches it; the
  maintainer then runs something else from what CI runs.
- Rejected: the release tool owns the verdict, and the workflow calls it.

### Fold the check into `validate`
- Pros: one workflow fewer.
- Cons: the check needs the network, and `validate` uses none; a network failure would fail builds
  that need no network.
- Rejected: its own workflow, with its own schedule.

### Document the refresh, and rely on the maintainer
- Pros: no new command, no workflow.
- Cons: nothing tells anyone that a starter is old. The drift of v2.0.0 stayed unnoticed until a
  user asked.
- Rejected: silence is the failure this record removes.

## Consequences
- A drift becomes a task for a maintainer within a week of the upstream change, not a surprise for
  a user of a release.
- A failing check is repaired the way a release is refreshed: a kit, a scratch target outside the
  repository; the rows are reworked there, and the lock, the patches and the parts of `RULINGS.md`
  that changed are copied into the starter. `CONTRIBUTING.md` describes it.
- The tests cover the verdict without the network. The run itself needs the network and takes
  minutes, so it is never part of the unit tests.
- While the tag of a release is not on the remote, the check reports how many rows of this
  repository it left out, and judges the third-party rows alone.
