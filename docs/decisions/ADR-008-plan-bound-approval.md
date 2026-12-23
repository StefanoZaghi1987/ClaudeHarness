# ADR-008: The engine writes only a plan the user has seen, identified by its hash

## Status
Accepted

## Date
2026-12-20

## Context
The bash engine's procedure asks once for the whole `APPLIABLE` set, by name. The agent composes
that preview from `--check` output, so its quality depends on the agent in each run. Nothing ties
the approval to what was shown: if the set changes between the preview and `--apply`, nothing
detects it. Issue #5 asks for a preview that does not depend on the agent "improvising it
correctly each run", and for an approval bound to the previewed set.

## Decision
Three layers, each with one owner:

1. **Plan (engine).** `--plan` computes the exact change set for one target, as data with stable
   keys: what changes in each row, the source and the commits, which local edits replay, the
   regime before and after, and what stays untouched.
2. **Table (engine).** The engine also renders the plan as one markdown table whose headers and
   cells are codes, names and paths. It prints the table in its text output and puts it in the
   JSON plan as the field `table`.
3. **Explanation (skill procedure).** The agent shows the table as the engine rendered it. It then
   explains in plain language only the rows that need judgement, in the language of ADR-010. A
   diagram only when it helps, never in place of the table.
4. **Approval (user).** One question for the whole plan of one target; a subset by name is
   allowed. `--apply --plan-id <id>` computes the plan again and refuses to write if the id is
   different.

**What the plan id binds.** The id is a hash of the mode, the inputs (manifest, marketplace
table, lock, stored resolution), the items and the held rows, and the target's absolute real path.
Each item carries the hash of its patch file and the tree hash of its live copy. So the id changes
when anything changes that `--apply` would read: a new patch, a local edit after the preview, or
another target. The field `table` is not part of the id, because the engine derives it from the
other fields.

One plan per target and one approval per target. A view across several targets is only a
presentation of their separate plans.

## Alternatives Considered

### Prose preview
- Rejected: it depends on the agent, and nothing can verify it.

### A table the agent builds from the JSON plan
- Pros: the procedure can adapt the table to the conversation.
- Cons: each run can build a different table; CI cannot test it; it fails the issue's criterion
  that the preview must not depend on the agent.
- Rejected.

### A full HTML or visual preview
- Rejected: heavy, and it risks becoming the product. A diagram can supplement the table.

### One combined plan for several targets
- Rejected: one approval would cover writes to several places, and a change in one target would
  invalidate the approval of all of them.

### A random target id committed in `fleet/`, instead of the path
- Pros: the host and a container that mounts the project give the same plan id.
- Cons: a new state file; a project made from a template repository copies the id, so two
  projects share it. No workflow needs the same id in two places: one session plans and applies
  in the same environment.
- Rejected: an approval is an approval for one place.

### Content only, no target identity in the id
- Rejected: two targets with the same content would accept the same approval.

## Consequences
- The plan format and the table are part of the engine's contract, and the self-test covers both.
- A subset approval keeps the full plan id: the engine checks that nothing changed, then applies
  only the named rows.
- The host and a container compute different plan ids for the same project. Each one previews and
  applies its own plan.
- `--snapshot` takes the apply lock, so a patch cannot change while an apply runs.
- A `regime-drift` row becomes a plan item with the risk `regime`. Approving the plan is the
  review that ADR-006 asks for, so a regime never changes without approval.
- The same contract serves harness updates (ADR-001).
