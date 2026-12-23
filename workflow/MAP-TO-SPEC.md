# From a closed wayfinder map to a set of specs

This page is a **runbook** for one route only: [Route D](../WORKFLOW.md#route-d--the-multi-session-map).
Use it when you have a `wayfinder` map and all its tickets are closed. In every other case, you do
not need it.

The [artifact ledger](../WORKFLOW.md#the-artifact-ledger) defines every file path once. This page
names the artifacts and does not repeat their paths.

## Contents

- [When this applies](#when-this-applies)
- [How you arrive here](#how-you-arrive-here)
- [Why a closed map is not a spec](#why-a-closed-map-is-not-a-spec)
- [The decision ledger](#the-decision-ledger)
- [Building it: two passes, and only one parallelises](#building-it-two-passes-and-only-one-parallelises)
- [What each skill contributes, and what it does not](#what-each-skill-contributes-and-what-it-does-not)
- [The run order](#the-run-order)
- [What it does to Gate 1 and to Phase 3](#what-it-does-to-gate-1-and-to-phase-3)

---

## When this applies

**Entry condition.** Every ticket on the map is resolved. The *Not yet specified* section of the
map holds only questions that you decided not to follow.

**Exit condition.** There is one umbrella PRD and one spec per capability, and an audit ran in both
directions. Phase 3 then starts from the phases of the PRD, not from a new breakdown.

## How you arrive here

The runbook starts at the closed map. This section describes the steps before it.

**Start with a direction.** Run `idea-refine` first (or `interview-me`). It turns a raw idea into
a one-pager with a recommended direction and an explicit *not doing* list. Then `wayfinder`
charts the map toward that direction. The one-pager names the destination, and the map finds
the way there.

**The map and its tickets are on the issue tracker.** Use `Backlog.md` when its MCP is available,
and otherwise the tracker of the project. The Phase 3 tasks go to the same tracker later, so you
can read the whole route in one place.

**Each ticket dispatches its skill.**

- A `research` ticket dispatches `research`.
- A `prototype` ticket dispatches `prototype`.
- A `grilling` ticket, the default type, dispatches `grilling` and `domain-modeling` together.
- A `task` ticket dispatches nothing, because its work is manual.

**One ticket per session.** Resolve a ticket, record the resolution as a comment, close the ticket,
and update the index of the map. Repeat this in fresh sessions until the entry condition is true.

This diagram shows the whole route, and the part that this page covers:

```mermaid
flowchart TD
    IR["idea-refine<br/>one-pager: the direction"] --> WF["wayfinder<br/>charts the map"]
    WF --> TK["tickets on the tracker<br/>research · prototype · grilling · task"]
    TK -->|"one ticket per session"| TK
    TK --> CM["closed map<br/>every ticket resolved"]
    subgraph runbook["This runbook — Phase 2 on Route D"]
        L1["decision ledger<br/>read the tickets (parallel)"]
        L1 --> L2["resolve amendments<br/>(sequential)"]
        L2 --> CCM["capability map<br/>spec-driven-development Phase 0"]
        CCM -->|"you approve it first"| PRD["writing-prds<br/>umbrella PRD"]
        PRD --> SPEC["to-spec<br/>one spec per capability"]
        SPEC --> PW["plan-walkthrough audit<br/>ledger as the reference set"]
    end
    CM --> L1
    PW --> G1{{"Gate 1 on each document<br/>spec-reviewer, then you"}}
    G1 --> PL["writing-plans<br/>once per task"]
    PL --> G2{{"Gate 2"}}
    G2 --> IM["implement"]
    IM --> G3{{"Gate 3"}}
```

## Why a closed map is not a spec

`wayfinder` ends with a map whose tickets are all resolved. That is a set of decisions, not a
specification. The difference is large, because **you cannot read the current state of a decision
from the decision itself.**

The *Decisions so far* section of the map is an index: "one line per closed ticket, enough to judge
relevance, then zoom the link for the detail the ticket holds". Its entries are in closing order,
and `wayfinder` never rewrites them. When a later decision invalidates an earlier one, `wayfinder`
updates or deletes only the tickets that are still open. A decision that was closed and then
overturned has no mark. To learn what it rules now, you must read every later entry and look for
the amendment.

This behaviour is correct for a map, but it is a trap for the writer of the spec. The map catches
the same failure, a *stale premise*, during the exploration. A sentence still looks true after its
reason is gone, and then somebody copies it to a new place.

## The decision ledger

The ledger is one table with one row per decision. Build it once, from every resolution:

| Decision | What it rules **now** | Amended or superseded by | Owning capability | Section that houses it | Status |
|---|---|---|---|---|---|
| the closed ticket, by name | one sentence, rewritten only when a later decision changed it | the later decision, by name, or `—` | the module id it belongs to | the one section of the one document | `current`, `amended-by`, `superseded-by`, `out-of-scope`, `open` |

**Four sources feed the ledger, not one.**

- The closed tickets give the decisions.
- The *Out of scope* section of the map gives the non-goals. Without it, the document invents its
  own non-goals, and excluded work comes back in.
- The rest of *Not yet specified* gives the open questions.
- The *Destination* and *Notes* sections of the map give the problem and the goal.

The ledger is complete only when all four are in it.

**It does two jobs, and the second one matters more:**

- **Before you write**, it tells you exactly what each section must state, and nothing more.
- **After you write**, it is the reference of an audit. Every decision has exactly **one** home. A
  decision in two sections is the same failure again: the two copies become different, and the
  wrong one survives because it still reads as true.

**The ledger is ephemeral**, like a task list. The map stays canonical. You can make the
ledger again from the tickets, so it must never become a second source of truth. Only two things
remain of it: the *Decisions* section of the document, and the reference set of the audit.

## Building it: two passes, and only one parallelises

Keep the two passes apart.

**You can read the tickets in parallel.** Give batches of tickets to read-only subagents. Each
subagent reports what a ticket rules. It also quotes, word for word, any sentence that names or
contradicts an earlier ticket. It interprets nothing, because an interpretation needs the whole
set.

**You cannot resolve the amendments in parallel.** You can judge a late decision only against
everything before it. So do this pass in one session, and go through the rows in closing order.

## What each skill contributes, and what it does not

**The capability map comes from the ledger itself.** Group the live rows by area. The groups are the
modules, so this *is* the decomposition. Then Phase 0 of `spec-driven-development` makes the
result formal: stable kebab-case ids, one-way dependencies, a build order. Phase 0 is gated, so
you review ten lines before anyone writes a wrong document.

Do not use its Phase 1. Its interview would open settled questions again. Also, the sections of its
template are *Commands, Project Structure, Code Style, Boundaries*. They describe a toolchain, not
a decision. Write the documents with `writing-prds` above and `to-spec` per capability.

**The audit is already a skill.** `plan-walkthrough` extracts a list of requirements, `REQ-1…n`, and
a traceability matrix from the finished document. Run it with the ledger as the reference set, and
read the matrix in **both** directions:

- A live ledger row with no `REQ` is a **forgotten decision**.
- A `REQ` with no ledger row is an **invented requirement**: a decision that somebody took while
  writing, and did not announce.

Do not resolve either one on the spot. Each one becomes an entry in the `## To be confirmed` section
of the document.

**`writing-prds` needs two inputs, and a closed map gives both.**

- The first input is a validated understanding of the problem. The skill accepts "a design doc from
  `brainstorming`, an evaluated issue, or an equivalent written source".
- The second input is the decisions from `grilling`. Readers often think that a map does not have
  them, but it does. `wayfinder` **calls `grilling` itself**: once to name the destination, again to
  map the frontier, and always on a `grilling` ticket, its default ticket type. So the decisions of
  the map are grilling output by default.

The review checklist of `writing-prds` then asks "is every grilling decision reflected?". The audit
of the ledger answers the same question.

**Two skills stay out.**

- `interview-me` finds out what someone wants, and that is settled here. `wayfinder` does not
  dispatch it either: it dispatches only `research`, `prototype`, `grilling` and `domain-modeling`,
  and nothing for a `task` ticket.
- `consolidate-specs` makes a document agree with the code, and there is no code yet. Use it after
  Phase 4.

## The run order

There are seven steps, and only the first one runs in parallel. Each row names the one constraint
that the sections above do not make obvious.

| # | Step | The constraint |
|---|---|---|
| 1 | Read the closed tickets, in batches, with read-only subagents | The subagents interpret nothing. Step 2 interprets, and it needs the whole set. |
| 2 | Go through the rows in closing order, and fill in *what it rules now* and *amended or superseded by* | Work in sequence, in one session. You can judge a late decision only against everything before it. |
| 3 | Add the three sources that are not tickets | The ledger is complete only when all four sources are in it. |
| 4 | Group the live rows by area, then run `spec-driven-development` Phase 0 on the groups | Use Phase 0 only. The template of its Phase 1 describes a toolchain, not a decision. |
| 5 | Run `writing-prds` for the umbrella | When it asks a question that the ledger already answers, take the answer **from the ledger**, and do not decide it again. This keeps a settled decision settled. |
| 6 | Run `to-spec` once per capability, and name each spec by its module id | One ledger row goes to one section of one document. The number of tasks and the number of specs can differ: one spec can use several tasks, and a large capability can have several specs. |
| 7 | Run `plan-walkthrough` on each finished document, with the ledger as the reference set | Read the matrix in both directions. Do not resolve either kind of mismatch on the spot. |

## What it does to Gate 1 and to Phase 3

**Gate 1 still has two halves.** `writing-prds` stops and asks for approval before it breaks the
document into tasks. That stop is the **human** half only. The agent that asks has just written the
document, in the same session, so the stop is not the whole gate. Run `spec-reviewer` on the PRD
first, read its findings, and then answer the stop. You still approve once, but you read the review
before you approve.

The three checks on this route look similar, but each one tests a different thing:

- `grilling` tested the **decisions**, ticket by ticket, while the map was open.
- `spec-reviewer` tests the **document** against the real codebase.
- `plan-walkthrough` tests the **traceability** between the ledger and the `REQ` list of the
  document.

Each decision can be sound alone, and the document that they make can still contradict itself. The
ledger exists to catch this failure.

**Phase 3 becomes smaller.** The phases of the `writing-prds` document *are* the task breakdown: one
task per phase. The tasks go into `Backlog.md` when the MCP is there, and into a `## Task breakdown`
section of the PRD when it is not. So `planning-and-task-breakdown` has nothing left to find. The
phases already fixed the dependency graph and the vertical slices, and a second derivation can
disagree with the first. Phase 3 is then `writing-plans`, once per task.
