# ADR-020: No spec is kept in this repository

## Status
Accepted

## Date
2026-12-29

## Context
`docs/SPEC-fleet-targets.md` holds the specification of the engine, in eighteen numbered sections.
The engine and its fixtures cite those sections by number in 266 lines of comments, and
`CHANGELOG.md`, `CONTRIBUTING.md`, `docs/ENGINE.md`, `docs/GLOSSARY.md`, `docs/README.md`,
`starters/author/RULINGS.md` and `build_release.py` name the file. A spec that stays becomes a
second description of the system. It drifts from the code, and a reader cannot tell which of the
two holds.

## Decision
- **When the work that a spec describes is done, its body passes into the document that describes
  the system, and the spec file is deleted.** The body keeps its section numbers, so every `§`
  citation stays valid. The section `## To be confirmed` passes with the body: the open questions
  live where the body lives.
- **The first use: `docs/SPEC-fleet-targets.md` passes into `docs/ENGINE.md`.** The engine document
  takes the whole body, §1 to §18 and `## To be confirmed`, with the changes of this release. The
  files that named the spec change their link to it.

## Alternatives Considered

### Keep the spec as an archive
- Pros: the history of the engine is one file.
- Cons: an archive describes a system that no longer exists, and no test breaks when it lies.
- Rejected: history lives in `CHANGELOG.md` and in the decision records; the pages describe what
  ships.

### Delete the spec and move nothing
- Pros: one file fewer, no merge work.
- Cons: the citations `§1` to `§18` dangle, and the states, the plan fields and the apply steps
  lose their only full description.
- Rejected: the body moves first, and the links are cut after.

### Split the body: decisions into records, the rest into the pages
- Pros: each sentence lands in the document of its kind.
- Cons: most of the spec is mechanics — the states, the plan fields, the apply steps, the
  portability rules — which no decision holds. The split rewrites eighteen sections at once and
  invents decisions that were never taken.
- Rejected: the body moves as it is, with its numbers.

## Consequences
- The section numbers of `docs/ENGINE.md` are load-bearing: the comments of the engine and of its
  fixtures cite them. A change that renumbers those sections updates the citations in the same
  change.
- The open questions of the engine have one home in the repository: `## To be confirmed` of
  `docs/ENGINE.md`. A divergence is still flagged in `~/.claude/escalations.md` when it is found.
- A new spec, if one is ever written, follows the same rule: it is a working document, and the work
  it describes ends with its body in the document that describes the system.
- The index of the documents points at `docs/ENGINE.md` where it pointed at the spec.
