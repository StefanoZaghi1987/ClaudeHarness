# ADR-014: Committed fleet state is verified against the sources, not trusted

## Status
Accepted

## Date
2026-12-20

## Amends
- ADR-006, one consequence: "an install needs no marketplace catalog, only the URL and the
  commit". An install now resolves each row's source first, so that it can check the locked
  commit.
- ADR-007, one consequence: "cache entries are keyed by repository and commit". The cache now
  holds one repository per source URL, with the history of its branches and tags.

## Context
A project commits its `fleet/` directory: the manifest, the marketplace table, the lock and the
patches. People read a change to the manifest in a pull request, because a person writes it. Few
people read a change to the lock, because the engine writes it.

A pull request can change only the lock: a row's URL, or its commit. The next install then copies
other third-party text, and that text becomes model instructions. A URL check alone is not
enough. On GitHub, a commit pushed to a fork can be fetched through the URL of the original
repository, so a lock line can keep the correct URL and name another person's commit. A commit
can also sit on an experimental branch, or on an old tag with a known defect, of the correct
repository.

A locked commit has three uses, with three levels of risk:

| Use | Example | Risk from a wrong commit |
|---|---|---|
| content | install at the locked commit | the engine writes that text into the target |
| trust proof | a project's engine is `identical` to its locked commit | the procedure then runs that code |
| comparison base | an update compares the live copy with the locked tree | low: the new content comes from the manifest's ref |

The skill procedure runs a target's own copy of `resync.py` (ADR-001), and that copy comes from
the same committed files.

## Decision
- **Content comes only from the resolved source.** The engine fetches content only from the
  repository URL that the manifest and the marketplace table resolve to, in canonical form. The
  URL in a lock line is a record, never a fetch address.
- **A commit that no branch or tag contains is BLOCKED.** The engine fetches the branches and tags
  of each source with their full history, and prunes the ones that the source deleted. A locked
  commit that none of them contains — so a commit that is missing from the cache — makes the row
  `unreachable-commit`. This is the sign of a fork commit or of a rewritten history.
- **A changed source.** When the source URL differs from the URL in the lock line, the engine looks
  for the locked commit in the source. When the source does not have it, the engine treats the
  commit as unknown, so an install takes the newest upstream.
- **An off-ref commit is never installed.** A locked commit is on-ref when it is in the history of
  the ref that the manifest resolves to. An install of a row whose locked commit is off-ref takes
  the newest commit of the ref instead, with the risk `off-ref`. An update uses an off-ref commit
  only as a comparison base, so a downgrade that you make in the manifest works.
- **The plan shows the source.** Every plan row shows its source and the commits from and to. An
  item whose source URL differs from the URL in its lock line has the risk `source-change`.
- **The engine checks a target's engine.** `--verify-engine --target <path>` reads the target and
  never runs its code. It exits `0` only when the target's `skills-resync` row is installed, its
  live copy equals its locked tree with no patch and with the declared regime, its locked commit is
  on-ref, and, when the user target also has a `skills-resync` row, both rows have the same
  repository URL. A pending update does not count against it. The skill procedure runs a target's engine only after exit `0`;
  otherwise it shows the reason and asks the user.
- **The trust boundary.** A project's own `.claude` content, its own procedure and its own engine
  are trusted like the project, because Claude Code loads the project's skills and runs its hooks
  anyway. These checks protect a user who has their own engine, and every install, from a lock
  that names other content than the manifest's sources.

## Alternatives Considered

### Check the lock URL against the manifest, and compare sources with the user target
- Cons: it does not detect a fork commit behind the correct URL. A risk based on the user
  target's manifest marks every row in a container, where the user target is empty.
- Rejected: weaker and less general.

### Any branch or tag of the source is enough
- Cons: a lock can pin an experimental branch, or an old tag with a known defect, and an install
  then writes it.
- Rejected.

### Install an off-ref commit, and show a risk
- Cons: when the lock and the manifest disagree, the manifest is the record of what you want; the
  lock is either stale or changed by someone else. In both cases the correct content is the
  manifest's ref.
- Rejected.

### Block every off-ref row
- Cons: a downgrade in the manifest blocks its rows until a manual step.
- Rejected.

### The check of a target's engine as steps in the skill procedure
- Cons: the agent judges a sequence of outputs; the check does not run when only the project's
  copy of the skill is loaded.
- Rejected: the engine owns the check and gives one exit code.

### Show the source, and check nothing
- Rejected: the approval would depend on a person reading every URL and commit.

## Consequences
- Every source repository in the cache holds the history of its branches and tags, not a shallow
  copy of one commit. The engine never fetches a commit by its id.
- An install needs `--refresh` first, because the checks need the resolved sources.
- When an upstream rewrites its history, a locked row becomes `unreachable-commit`.
  `--drop-commit <name>` keeps the lock line with the commit `-`, and the next plan updates the
  row to the newest upstream.
- When a project's engine fails the check, running the skill in that project asks the user first.
  This also happens when a person edited the project's engine on purpose.
