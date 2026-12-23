# WORKFLOW: how work moves through this harness

This document describes the shape of the development work, for new features and for bug fixing.
It also describes the tools that implement each part of it.

It is a method, not a standard, and there are other ways to use the pieces in this repository.
The method is written down, apart from the tools that implement it, so that you can judge it,
copy it, or argue with it.

**This page is normative.** The phases, the gates and the artifacts are the parts that do not
move. Three companion documents hold the parts that do:

| Document | What it is | Read it |
|---|---|---|
| [`workflow/TOOLS.md`](workflow/TOOLS.md) | a reference: every tool once, and the four rules that decide whether two of them compose | one section at a time, when you need it |
| [`workflow/MAP-TO-SPEC.md`](workflow/MAP-TO-SPEC.md) | a runbook for one route: it turns a closed `wayfinder` map into specs | only if you are on that route |
| [`workflow/WRITE-AND-REVIEW.md`](workflow/WRITE-AND-REVIEW.md) | a playbook for the five moments where you choose between a skill, a gate agent and your own reading: you write and review the spec and the plan, and you review the diff | inside one of those moments |

The [README](README.md) tells you what is in the repository. This document tells you what
the repository is *for*.

## Contents

- [Four words: phase, artifact, route, tool](#four-words-phase-artifact-route-tool)
- [The pipeline](#the-pipeline)
- [The three gates](#the-three-gates)
- [Who reviews what](#who-reviews-what)
- [The artifact ledger](#the-artifact-ledger)
- [Choosing a route](#choosing-a-route)
- [Phase 1 — Brainstorm](#phase-1--brainstorm)
- [The transition: intent to spec](#the-transition-intent-to-spec)
- [Phase 2 — Specify](#phase-2--specify)
- [The transition: spec to plan](#the-transition-spec-to-plan)
- [Phase 3 — Plan](#phase-3--plan)
- [Phase 4 — Implement](#phase-4--implement)
- [Phase 5 — Review](#phase-5--review)
- [Where to go next](#where-to-go-next)

---

## Four words: phase, artifact, route, tool

The whole document uses four words, so they come first.

A **phase** is a durable step in the work. It has a goal, it produces an artifact, and it ends
at a stated exit criterion.

An **artifact** is what crosses the boundary between two phases. It is a file, at a known
path, that the next phase reads. Everything that is not in an artifact is dropped at the
boundary, also when somebody said it in the conversation.

A **route** is one worked path through all five phases. It has one choice of tools for each
phase. You choose the route once, at the start, from the shape of the job. A route is advice.
"What can implement Phase 3?" and "What does this whole job look like?" are different
questions, and a route answers the second one.

A **tool** is one way to reach the exit criterion of a phase. In Claude Code, a tool is a
skill, a subagent, a rule, or a mode that a plugin installs through a hook. Tools change often.
You can replace a tool, and the phase that it serves stays the same.

Two consequences follow:

> **Swapping a tool does not change the workflow. Skipping a phase does.**
>
> **A phase is identified by the artifact it produces, not by the tool that produces it.**

Do not draw the pipeline with tool names inside the boxes. Such a diagram describes one
implementation and calls it the workflow. A reader cannot tell which boxes are durable and
which are replaceable. The human approvals also disappear, because no tool represents them,
and they are the part that matters most.

So the diagram has phase names only, and every tool is in
[`workflow/TOOLS.md`](workflow/TOOLS.md). The routes below name tools **as an example of
one good choice**, never as a requirement.

## The pipeline

```mermaid
flowchart TD
    P1["Phase 1<br/>Brainstorm"] --> P2["Phase 2<br/>Specify"]
    P2 --> G1{{"Gate 1<br/>agent review, then your approval"}}
    G1 -- approved --> P3["Phase 3<br/>Plan"]
    G1 -. blocking finding .-> P2
    P3 --> G2{{"Gate 2<br/>agent review, then your approval"}}
    G2 -- approved --> P4["Phase 4<br/>Implement"]
    G2 -. blocking finding .-> P3
    P4 --> P5["Phase 5<br/>Review"]
    P5 --> G3{{"Gate 3<br/>agent review, then your approval"}}
    G3 -- approved --> DONE["Merge"]
    G3 -. blocking finding .-> P4
```

The pipeline has five phases and three gates. Work moves forward only through a gate. A blocking
finding sends the work back one phase, never forward into the next one.

The same pipeline, drawn as artifacts, shows what each phase gives to the next:

```mermaid
flowchart LR
    P1["Phase 1<br/>Brainstorm"] -->|"intent · idea<br/>design doc · map"| P2["Phase 2<br/>Specify"]
    P2 -->|"spec + capability map<br/>or PRD + specs"| G1{{"Gate 1<br/>reads the spec"}}
    G1 -->|approved| P3["Phase 3<br/>Plan"]
    P3 -->|"plan + task list"| G2{{"Gate 2<br/>reads the plan"}}
    G2 -->|approved| P4["Phase 4<br/>Implement"]
    P4 -->|"the diff"| P5["Phase 5<br/>Review"]
    P5 --> G3{{"Gate 3<br/>reads the diff"}}
    G3 -->|approved| M["Merge"]
```

Only the artifact crosses a boundary. At the boundary from intent to spec, the conversation is
dropped. At the boundary from spec to plan, the reasoning is dropped on purpose: the *why*
stays in the spec and in the ADRs. If a reason matters, put it in an artifact.

## The three gates

A gate is not one review. It is **two reviews in sequence**, and neither one replaces the
other:

1. **The agent review.** A reviewer subagent with a fresh context window reads the artifact.
   It reports blocking findings first, each with a concrete fix. The fresh context matters: a
   long session slowly turns its own assumptions into facts. The agent that wrote the spec is
   the worst agent to check it.
2. **The human approval.** You read the artifact and the findings, and you decide. An agent
   can tell you that a spec contradicts itself. It cannot tell you that the feature is not
   worth building.

| Gate | After phase | Automated check | Your decision |
|---|---|---|---|
| **Gate 1** | Specify | `spec-reviewer` reads the spec against the real codebase | Approve the spec, or send it back and say what you disagree with |
| **Gate 2** | Plan | `implementation-plan-reviewer` opens every file and step that the plan names | Approve the plan, or send it back |
| **Gate 3** | Review | `code-reviewer` reads the diff | Approve the merge, or send the code back |

**No route removes either half.** Some tools stop and ask for your approval themselves. For
example, `writing-prds` does so before it breaks a PRD into tasks. That stop is the *human*
half only. The agent that asks for it has just written the document, in the same session, so
the stop is not the gate. Run the reviewer first, read its findings, and then answer the stop.
You still approve once, but you read the review before you approve.

[`agents/README.md`](agents/README.md) describes the subagents that run these checks. They
implement the gates. They are not the gates.

## Who reviews what

Several tools review, and you cannot use one in place of another. Each one tests a different
object. Most of them are not gates: they feed one.

| Object under review | Skill that feeds the gate | Gate agent | You |
|---|---|---|---|
| the decisions, while you think | `grilling`, `interview-me` | — | answer, defend, or change the decision |
| the spec or PRD | `plan-walkthrough` (Phase 2 use, EDIT mode) | `spec-reviewer` (Gate 1) | approve the document, or send it back |
| the plan | `plan-walkthrough` (Phase 3 use) | `implementation-plan-reviewer` (Gate 2) | approve the plan, or send it back |
| the traceability between ledger and document, on Route D | `plan-walkthrough`, with the decision ledger as its reference set | feeds Gate 1 | read the matrix in both directions |
| the code, decision by decision, while it is written | `doubt-driven-development`, `security-and-hardening` | — | — |
| the diff or PR | `code-review-and-quality` (broad pass), `pr-walkthrough` (logical pass), `adversarial-code-review` (heavy, optional) | `code-reviewer` (Gate 3) | approve the merge |

**Skill, agent, or both?** A skill reviews *with* you. It is interactive: it shows you its
findings one by one, asks you to triage each one, and writes a dossier. A gate agent reviews
with fresh eyes. It has a clean context window, it reads the real codebase, and it returns
blocking findings with concrete fixes. When you use both, the order is: **skill first, agent
second, you last.** The skill finds and fixes problems while an edit is cheap. Then the agent
checks the corrected document against the codebase. Then you decide. In the other order, the
agent reads a document that the skill is about to change, and its review is wasted.

**What `plan-walkthrough` shows, and what it does not show.** It works on any plan-shaped
document: a spec, a PRD, a plan, or an issue. First it asks one question. Can you edit this
document (EDIT mode), or does it belong to someone else (QUESTIONS mode)?
[`workflow/WRITE-AND-REVIEW.md`](workflow/WRITE-AND-REVIEW.md) says when to use each mode, and
[`workflow/TOOLS.md`](workflow/TOOLS.md#phase-3--plan) says what each mode does. The dossier
shows the *document*: a graph of phases and dependencies, a traceability matrix, and a map of
the assumptions, checked against the real codebase. Its diagrams do not show the architecture
of the system. For an architecture picture before the code exists, use `architect` or a
`prototype`. After the code exists, `pr-walkthrough` draws architecture diagrams of the change,
before and after.

```mermaid
flowchart LR
    subgraph skills["Skills — they feed the gates"]
        direction TB
        GR["grilling · interview-me<br/>test the thinking"]
        PW["plan-walkthrough<br/>tests the document:<br/>spec, PRD, or plan"]
        DDD["doubt-driven-development<br/>security-and-hardening<br/>test decisions in flight"]
        PRW["code-review-and-quality<br/>pr-walkthrough<br/>adversarial-code-review<br/>test the diff"]
    end
    subgraph agents["Gate agents — the review half of each gate"]
        direction TB
        SR["spec-reviewer<br/>Gate 1"]
        IPR["implementation-plan-reviewer<br/>Gate 2"]
        CR["code-reviewer<br/>Gate 3"]
    end
    YOU["You — the approval half<br/>of every gate"]
    PW --> SR
    PW --> IPR
    PRW --> CR
    SR --> YOU
    IPR --> YOU
    CR --> YOU
```

`grilling` and `interview-me` come before every document. `doubt-driven-development` and
`security-and-hardening` work inside Phase 4. All four feed the artifacts that the gates then
read.

## The artifact ledger

This table defines every path that the workflow writes to, once. No other document in this
repository repeats a path. The others name the **key** of the artifact and link to this table.

| Artifact | Path | Phase | Written by | Read by | Lifetime |
|---|---|---|---|---|---|
| intent | `docs/intent/[topic].md` | 1 | `interview-me` (the file is optional) | Phase 2 | canonical |
| idea | `docs/ideas/[idea-name].md` | 1 | `idea-refine` | Phase 2 | canonical |
| design doc | `docs/superpowers/specs/YYYY-MM-DD-<topic>-design.md` | 1–2 | `brainstorming` | Gate 1, `writing-prds` | canonical |
| map | the issue tracker, label `wayfinder:map` | 1 | `wayfinder` | the map-to-spec runbook | canonical |
| research note | wherever the repo already keeps notes — **the skill must tell you where** | 1 | `research` | the ticket that waits on it | canonical |
| prototype | throwaway code, linked from its ticket | 1 | `prototype` | the ticket | ephemeral |
| domain model | `GLOSSARY.md`, an ADR | 1–2 | `domain-modeling` | everyone, afterwards | canonical |
| decision ledger | `.reviews/maps/<slug>-ledger.md` | 2 | the [map-to-spec runbook](workflow/MAP-TO-SPEC.md) | `writing-prds`, `to-spec`, the audit | **ephemeral** |
| PRD | `docs/prd/YYYY-MM-DD-<topic>.md`, or the project's feature tree (`docs/features/<topic>/spec/`) where it keeps one | 2 | `writing-prds` | Gate 1, Phase 3 | canonical |
| capability map | at the project root, beside the specs it indexes | 2 | `spec-driven-development` Phase 0 | Gate 1, Phase 3 | canonical |
| spec | `SPEC-<module-id>.md`, beside the capability map | 2 | `spec-driven-development`, `to-spec` | Gate 1, Phase 3 | canonical |
| ADR | as `documentation-and-adrs` defines | 2, 5 | `documentation-and-adrs` | forever | canonical, **append-only** |
| plan | `docs/superpowers/plans/YYYY-MM-DD-<feature>.md` | 3 | `writing-plans` | Gate 2, Phase 4 | canonical |
| task list | `tasks/plan.md` and `tasks/todo.md`, or the project's tracker | 3 | `spec-driven-development`, `planning-and-task-breakdown` | Phase 4 | ephemeral |
| plan review | `.reviews/plans/<slug>.md` | 2–3 | `plan-walkthrough` | you | ephemeral |
| progress | `<workspace>/progress.md` | 4 | `subagent-driven-development` | you, and the next session | ephemeral |
| PR review | `.reviews/prs/PR-<n>.md` | 5 | `pr-walkthrough` | Gate 3 | ephemeral |
| architecture report | an HTML report | 5 | `improve-codebase-architecture` | you | ephemeral |
| handoff | the OS temp directory — **never the workspace** | any | `handoff` | the next session | ephemeral |
| deck | a slides markdown plus a fully-local reveal.js build | any | `slides` | your audience | canonical |

Three rules apply to everything in the table.

**Canonical or ephemeral, and never both.** A canonical artifact is the source of truth for
what it states, and you edit it in place. An ephemeral artifact is a build product. You can
make it again from the canonical ones, and it must never become a second source of truth. The
decision ledger is the clearest example. You can make it again from the tickets of the map. If
you treat it as durable, there are two records of the same decisions.

**A spec describes the system now.** When the system changes, edit the sentence. Never append a
revision note. History belongs in version control and in ADRs, because a spec with its own
changelog is hard to read as a description. An ADR is the opposite: it holds one decision, and
it is append-only. One file cannot do both jobs.

**The review directories are not committed.** Put `.reviews/` in `.git/info/exclude`, not in
`.gitignore`. It is a local working directory, and a tracked ignore file forces it on everyone
who clones the repository.

## Choosing a route

A route names a choice of tools for each phase. It is a worked example, not a rule. Any tool in
[`workflow/TOOLS.md`](workflow/TOOLS.md) can replace the one that a route names, and the
workflow does not change.

A path becomes a named route only if it **changes the tool at two or more phases**. This rule
keeps the list short.

| If… | Take |
|---|---|
| you can name the file before you start | [Route A — the one-line change](#route-a--the-one-line-change) |
| the scope is clear and the shape of the solution is obvious | [Route B — the standard feature](#route-b--the-standard-feature) |
| the structural question is open | [Route C — open shape](#route-c--open-shape) |
| the work is bigger than one agent session | [Route D — the multi-session map](#route-d--the-multi-session-map) |
| you have a symptom and no cause | [Route E — the bug](#route-e--the-bug) |
| the code is correct and has the wrong shape | [Route F — architecture debt](#route-f--architecture-debt) |

### Route A — the one-line change

A one-line change does not need a five-page spec. It still needs a stated intent, a named
exit criterion, and a review. **The phase stays; only its size changes.**

| Phase | Tool | Artifact left behind | Your part |
|---|---|---|---|
| 1 Brainstorm | you, one sentence | *"I want X, because Y"* | write the sentence, not just think it |
| 2 Specify | you, three lines | what will be true afterwards | read them once as if someone else wrote them |
| 3 Plan | you | the list of files you are about to touch | — |
| 4 Implement | the edit | the diff | — |
| 5 Review | `code-reviewer` | — | **approve the merge, or send it back** |

You can scale every route in the same way. This is the full range:

| Phase | Full size | Smallest legal version |
|---|---|---|
| Brainstorm | An interview, then a stress test | One sentence from you: "I want X, because Y" |
| Specify | A spec document with a capability map | Three lines that say what will be true afterwards |
| Plan | An ordered, file-level plan | A list of the files that you are about to touch |
| Implement | Incremental delivery with checkpoints | The edit |
| Review | A full multi-axis review | `code-reviewer` on the diff, and you read it |

The table does not guard against "too much process". It guards against a small task that turns
out to be large when you are halfway through it, after you skipped the process.

### Route B — the standard feature

**The default.** Take this route unless another one fits better.

| Phase | Tool | Artifact left behind | Your part |
|---|---|---|---|
| 1 Brainstorm | `interview-me`, then `grilling` | intent | answer honestly, then defend the idea or change it |
| 2 Specify | `spec-driven-development` | capability map, spec | **Gate 1 — approve, or send it back** |
| 3 Plan | `writing-plans` | plan | **Gate 2 — approve, or send it back** |
| 4 Implement | `incremental-implementation` | — | keep the steps small |
| 5 Review | `code-reviewer` | — | **Gate 3 — approve the merge** |

In Phase 1, `interview-me` and then `grilling` give the most value for each minute, because the
two tools work against each other by design. The interview extracts what you mean, and then the
grilling attacks it.

**Cost:** one conversation and one document for each phase. **When it is wrong:** you cannot
answer "what do you want?" honestly. Then take Route C.

### Route C — open shape

The structural question has no answer yet. You know the problem, but you do not know where the
code belongs.

| Phase | Tool | Artifact left behind | Your part |
|---|---|---|---|
| 1 Brainstorm | `idea-refine`, then `interview-me`, then `architect` **last** | idea, intent | pick the direction, then choose between the alternatives `architect` names |
| 2 Specify | `architect` → `spec-driven-development` | capability map, spec | **Gate 1** |
| 3 Plan | `planning-and-task-breakdown` → `writing-plans` | task list, plan | **Gate 2** |
| 4 Implement | `executing-plans` | — | review at each checkpoint |
| 5 Review | `pr-walkthrough` first if the diff is large, then `code-reviewer` | PR review | **Gate 3** |

This route saves work at Gate 1. `spec-reviewer` looks for "simpler alternatives that meet the
same requirements". A spec that comes from a design with named, rejected alternatives saves a
whole review round.

**Cost:** two extra passes before you write a line. **When it is wrong:** for routine work.
If the task is too small to need architecture, `architect` tells you so in one line. Accept
that answer and go back to Route B.

### Route D — the multi-session map

The work does not fit in one agent session. So you build the plan step by step, and the plan
must survive between sessions.

Start this route with a direction, not with a blank page. Run `idea-refine` first (or
`interview-me`). Then `wayfinder` charts the map toward that direction. The one-pager names the
destination, and the map finds the way there.

| Phase | Tool | Artifact left behind | Your part |
|---|---|---|---|
| 1 Brainstorm | `idea-refine`, then `wayfinder`, which dispatches `research`, `prototype`, and `grilling` + `domain-modeling` itself | idea, map, research notes, prototypes, domain model | resolve **one ticket per session**; no agent answers a grilling ticket in your place |
| 2 Specify | [the map-to-spec runbook](workflow/MAP-TO-SPEC.md): decision ledger → `spec-driven-development` Phase 0 → `writing-prds` above, `to-spec` per capability | decision ledger *(ephemeral)*, PRD, spec | approve the capability map **before** anyone writes a spec, then **Gate 1** on each document |
| 3 Plan | `writing-plans` once per task, with **no breakdown pass** | plan | **Gate 2** |
| 4 Implement | `subagent-driven-development` | progress | watch the progress ledger; a fresh session resumes from it |
| 5 Review | `/adversarial-code-review` first when the change is merge-bound and risky, then `code-reviewer` | — | **Gate 3**: read the verified verdict, then merge explicitly |

Two points on this route are easy to get wrong, and the runbook covers both. First, a closed map
is **not** a spec. Second, the phases of the PRD **are** the task breakdown. If you run
`planning-and-task-breakdown` on them, you derive again a dependency graph that is already
settled.

**Cost:** the highest of any route, over many sessions. **When it is wrong:** the work fits in
one session.

### Route E — the bug

A bug fix uses the same five phases. Only the entry changes.

```mermaid
flowchart TD
    B["Bug report<br/>a symptom"] --> D["Diagnose<br/>replaces Phase 1"]
    D --> R["Root-cause statement<br/>plays the role of the spec"]
    R --> G1{{"Gate 1"}}
    G1 --> P["Plan and Implement<br/>often collapsed, still gated"]
    P --> G2{{"Gate 2"}}
    G2 --> I["The fix"]
    I --> G3{{"Gate 3"}}
    G3 --> DONE["Merge"]
```

| Phase | Tool | Artifact left behind | Your part |
|---|---|---|---|
| 1 Diagnose | `diagnosing-bugs`, or `systematic-debugging` | — | **do not accept a symptom fix** |
| 2 Specify | you: the cause, in one sentence | the root-cause statement | **Gate 1**, however short |
| 3 Plan | usually one paragraph, collapsed into Phase 2 | — | **Gate 2**, however short |
| 4 Implement | the fix | the diff | — |
| 5 Review | `code-reviewer` | — | **Gate 3** |

Two rules always apply on this route:

- **A symptom fix is a failure.** A bug report names a symptom. The phase ends only when you
  can state the cause in one sentence. That sentence is the spec.
- **The gates still apply.** A small fix can put Specify and Plan in one short paragraph. Each
  of them still gets an agent review and your approval before the merge.

### Route F — architecture debt

The code is correct and has the wrong shape. There is no feature to build, so Phase 1 is not an
interview. It is a survey of the code itself.

| Phase | Tool | Artifact left behind | Your part |
|---|---|---|---|
| 1 Brainstorm | `/improve-codebase-architecture`, which dispatches `codebase-design` and `domain-modeling` itself | architecture report, domain model | pick **one** opportunity from the report |
| 2 Specify | `documentation-and-adrs`: the target shape, and why this shape and not another | ADR | **Gate 1** on the ADR |
| 3 Plan | `writing-plans` | plan | **Gate 2** |
| 4 Implement | `incremental-implementation` | — | the behaviour must not change |
| 5 Review | `code-reviewer`, then `ponytail-review`, then `code-simplification` | — | **Gate 3** |

**Cost:** low for one opportunity, and without a limit if you take more than one at a time. For
this reason, you pick one opportunity at the end of Phase 1. **When it is wrong:** the shape is
wrong *because* a new feature needs another one. Then take Route B or C, and make the new shape
a part of the feature.

### Switching route mid-flight

Three signals tell you that you are on the wrong route. None of them means "try harder".

- **You cannot put the plan in a clean sequence.** The design below it is wrong. Go back to
  Phase 2 and take Route C.
- **A phase opens again a question that you thought was closed.** Something is not written
  down. The artifact of the previous phase does not exist, or it does not say what you
  remember.
- **Your session is full and the map is not finished.** You are on Route D, also if you did not
  choose it. Write the `handoff`, then start the map.

---

## Phase 1 — Brainstorm

**Goal.** Turn a vague request into a stated intent, with agreed scope.

**Artifact.** An intent, an idea, a design doc, or a map. The route decides which one. One of
them must exist as a file.

**Done when.** You and the agent agree on what you build and why, and the open questions have
answers. Nothing is written as a spec yet.

**Why this phase exists.** The expensive failure is not a bug. It is a well-built feature that
nobody needed, because the first conversation skipped the question "what are you actually trying
to do?". This phase is cheap. Every later phase costs more.

**How it runs.**

1. Write the request down as one sentence: *what you want, and why*.
2. Pick the tool that fits the shape of the work. The [routes](#choosing-a-route) and
   [`workflow/TOOLS.md` → Phase 1](workflow/TOOLS.md#phase-1--brainstorm) are the menu. The
   default is `interview-me`, then `grilling`.
3. Work with the tool until you and the agent agree on what you build and why, and the open
   questions have answers.
4. Check that the artifact exists as a file before you move on.

## The transition: intent to spec

The workflow loses information most often at this boundary, and nobody notices the loss.

**What must cross.** Four things, and you must write each one down:

- the problem, stated as a problem and not as a feature request;
- the scope that you agreed on;
- the decisions that are already closed, and what each one rules;
- the **non-goals**: the work that you ruled out on purpose.

**What gets dropped.** Everything else. The conversation does not cross the boundary; only
the artifact does. If the reason for a decision is only in the chat log, the spec states the
decision without its reason. Then the first person who questions the decision opens it again.

**Three ways it happens.**

| From | To | What you trade |
|---|---|---|
| a conversation only: `brainstorming` takes you across and leaves a design doc | Gate 1 | The cheapest way, and the weakest. The intent and the spec arrive together, so there is no separate stated intent to check the spec against. |
| an intent or idea document → `spec-driven-development` | a capability map and one spec per capability | The normal way. The intent exists as a file, so you can measure the spec against it. |
| a closed `wayfinder` map → [the map-to-spec runbook](workflow/MAP-TO-SPEC.md) | a PRD and one spec per capability | The most expensive way, and the only one where every decision is settled before you write the document. |

**The failure mode.** The spec states the feature request again, and not the problem. The agent
half of Gate 1 cannot find this: `spec-reviewer` reads the spec against the *codebase*, not
against an earlier artifact. If no intent is written, nothing in the pipeline can tell you that
the spec answers the wrong question. This is the reason to write Phase 1 down, also when it is
one sentence.

## Phase 2 — Specify

**Goal.** Produce a document that states what will be true when the work is done.

**Artifact.** A spec or a PRD. Write one spec per capability, and a capability map as their index
when there is more than one. See the [ledger](#the-artifact-ledger).

**Done when.** The spec exists and has passed **Gate 1**.

**Why this phase exists.** The rest of the pipeline depends on the spec. You derive the plan from
it, you check the implementation against it, and you measure the diff against it. Without a
spec, "done" is an opinion.

**How it runs.**

1. Start from the Phase 1 artifact. A closed `wayfinder` map is a different job, with its own
   runbook: [`workflow/MAP-TO-SPEC.md`](workflow/MAP-TO-SPEC.md).
2. Write the document with the Phase 2 tool. The default is `spec-driven-development`. Run
   `architect` before it when the shape is open. The full menu is
   [`workflow/TOOLS.md` → Phase 2](workflow/TOOLS.md#phase-2--specify).
   [`workflow/WRITE-AND-REVIEW.md`](workflow/WRITE-AND-REVIEW.md) helps you choose the shape of
   the document, the tool and the review pass.
3. Run `plan-walkthrough` on the finished document, in EDIT mode, when it is long or when
   you want a structured check before the gate. It tests the structure of the document, tests
   its claims against the real codebase, and applies the fixes that you accept.
4. Run **Gate 1**: `spec-reviewer` first, then you approve.

### Gate 1

`spec-reviewer` (subagent, `opus`) reads the spec on four axes:

- **correctness:** internal consistency, unstated assumptions, and requirements that contradict
  each other or the codebase;
- **architecture:** boundaries, failure modes, and whether a **simpler** design meets the same
  requirements;
- **security:** trust boundaries, authorisation gaps, data exposure;
- **maintainability:** coupling, migration, rollback, operational burden.

It returns a ranked list, blocking findings first, each with a concrete fix. If the spec is
sound, it says so in one paragraph. It does not repeat the spec to you.

Then you approve the spec, or you send it back.

## The transition: spec to plan

**What must cross.** The acceptance criteria, the module boundaries, the build order that the spec
implies, and the decisions that limit the sequence. A plan that names a file which the spec
never mentioned has widened the scope.

**What gets dropped.** The reasoning. A plan gives instructions to someone with no context, so
the *why* stays in the spec and in the ADRs. This is on purpose, and for this reason the plan
must name the spec that it comes from.

**Four ways it happens.**

| From | Route | How |
|---|---|---|
| a spec, and you can already say what step one is | B | Run `writing-plans` directly. A separate breakdown pass adds a document and no information. |
| a spec, and you **cannot** say what step one is | C | Run `planning-and-task-breakdown` first, then `writing-plans`. The signal is that you cannot name step one, not the size of the change. |
| a PRD written by `writing-prds` | D | Its phases already **are** the breakdown: one task per phase. Run `writing-plans` once per task, with **no** breakdown pass. |
| a capability map from `spec-driven-development` | B or C | Its task list already exists. Run `writing-plans` once per task, in the approved build order. |

**The failure mode.** Somebody derives again a dependency graph that Phase 2 already settled, and
then follows the second one where the two disagree. Two derivations of the same thing differ,
also when both are careful, and nothing tells you which one the spec meant.

## Phase 3 — Plan

**Goal.** Turn the approved spec into an ordered list of steps that you can implement and that
name real files.

**Artifact.** A plan, and sometimes a task list.

**Done when.** The plan exists and has passed **Gate 2**.

**Why this phase exists.** A spec says what must be true. It does not say in what order to make it
true, and many implementations go wrong on the order. A step that leaves the build broken for the
next three steps can cost more than the feature saves.

**How it runs.**

1. Choose the breakdown path from [the transition above](#the-transition-spec-to-plan).
2. Write the plan with `writing-plans`, or pick another tool from
   [`workflow/TOOLS.md` → Phase 3](workflow/TOOLS.md#phase-3--plan).
   [`workflow/WRITE-AND-REVIEW.md`](workflow/WRITE-AND-REVIEW.md) helps you choose between them.
3. Run `plan-walkthrough` on the plan when it is long, or when it comes from outside this
   pipeline.
4. Run **Gate 2**: `implementation-plan-reviewer` first, then you approve.

**One plan or many.** The default is one plan per spec. On Route D, the phases of the PRD are the
task breakdown, and the default is one plan per task. Split a plan only when `writing-plans`
says that the spec covers several subsystems. Never derive the breakdown again to make the
plans agree. Phase 2 settled the dependency graph, and a second graph will disagree with the
first.

### Gate 2

`implementation-plan-reviewer` (subagent, `opus`) does a check that the other reviewers do not
do: it **opens the files that the plan names**. A plan that uses a function which does not exist
is a common and expensive planning failure. Without this check, you see it only when the
execution starts.

It also checks three other things:

- **the order:** the build and the tests stay green after each step;
- **what is missing:** migrations, configuration, tests, documentation, rollout and rollback;
- **the risk:** irreversible steps, security-sensitive changes, hidden coupling between steps.

Then you approve the plan, or you send it back.

## Phase 4 — Implement

**Goal.** Make the change in small, verifiable steps.

**Artifact.** The diff, and `progress` when subagents do the work.

**Done when.** The change is complete, and the build and the tests are green.

**Why this phase has no gate of its own.** Gate 2 is before it and Gate 3 is after it. Another
checkpoint inside it makes the work slower, in the one phase where speed is useful.

**How it runs.**

1. Pick **one** execution context: `incremental-implementation` in this session,
   `executing-plans` in a separate one, or `subagent-driven-development` with subagents in
   this one. `executing-plans` is the strongest base for long work, for the same reason that
   the gates use fresh reviewers.
2. Add extra checks only where they are worth the cost: `doubt-driven-development` at specific
   decisions, and `security-and-hardening` wherever the code touches untrusted input,
   authentication, storage, or a third party. The menu is
   [`workflow/TOOLS.md` → Phase 4](workflow/TOOLS.md#phase-4--implement).
3. Make the change in small, verifiable steps. Keep the build and the tests green after each one.

## Phase 5 — Review

**Goal.** Make sure that nothing merges without a review.

**Artifact.** The review itself, and a PR review when `pr-walkthrough` ran.

**Done when.** Each finding is fixed or explicitly accepted, and you approve the merge.

**Why this phase exists.** Every earlier gate judges a *document*. Only this one judges the code
that ships, and the user gets the code, not the documents.

**How it runs.**

1. Decide how much review the diff needs. **For most work, `code-reviewer` alone is
   enough.** The wish to stack reviewers is usually a sign that Gate 1 or Gate 2 was too thin.
   Fix the earlier gate instead.
2. When you add a skill pass, run it **before** the gate agent, in the fixed order:
   [skill first, agent second, you last](#who-reviews-what). Use `code-review-and-quality` for a
   broad pass, `pr-walkthrough` for a logical review above the code, and
   `/adversarial-code-review` for heavy, merge-bound changes. Within the code level, keep
   one order: **correctness first, clarity second, security wherever it applies.** The menu
   is [`workflow/TOOLS.md` → Phase 5](workflow/TOOLS.md#phase-5--review). The step sequences
   are in [`workflow/WRITE-AND-REVIEW.md`](workflow/WRITE-AND-REVIEW.md).
3. Run **Gate 3**: read the findings, fix or explicitly accept each one, then approve the
   merge.
4. Close out, as [Closing out](#closing-out) says.

### Gate 3

`code-reviewer` (subagent, `opus`) reads the diff for logic errors, security problems and needless
complexity. It reports only the findings that it is confident about. The most severe come
first, each with a `file:line` and a concrete fix. It is the only agent in this repository with
`Bash`, for one reason: it runs `git diff` and collects the diff itself.

Then you approve the merge, or you send the code back.

No other review tool is the gate. The others only feed it. [Who reviews what](#who-reviews-what)
shows which tool reviews which object.

### Closing out

The phase does not end when the code merges. Four short steps keep the written record in
agreement with the code:

- `documentation-and-adrs` records the decision behind the work;
- `consolidate-specs` aligns the spec with the code that it describes;
- `consolidate-comments` deletes the comments that only repeat the code;
- `handoff` compacts the session, if the work continues elsewhere.

Run these at the end of a feature or an epic, **never in the middle of an implementation**.
See [`workflow/TOOLS.md` → Closing out](workflow/TOOLS.md#closing-out).

---

## Where to go next

| If you want… | Read |
|---|---|
| the tool for a phase, and whether two tools compose | [`workflow/TOOLS.md`](workflow/TOOLS.md) |
| help to choose between a skill, an agent, or both, when you write or review | [`workflow/WRITE-AND-REVIEW.md`](workflow/WRITE-AND-REVIEW.md) |
| the table that finds the tool for your situation | [`workflow/TOOLS.md` → Start here](workflow/TOOLS.md#start-here-what-am-i-holding) |
| the runbook for a closed `wayfinder` map | [`workflow/MAP-TO-SPEC.md`](workflow/MAP-TO-SPEC.md) |
| what each reviewer subagent checks | [`agents/README.md`](agents/README.md) |
| where every skill comes from, and how to get it | [`skills/README.md`](skills/README.md) |
| what is in this repository, and how to install it | [`README.md`](README.md) |
