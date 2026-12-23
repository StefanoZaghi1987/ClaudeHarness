# Writing and reviewing: which helper, at which moment

This page is a **playbook** for five moments. In each one, you choose between a skill, a gate agent
and your own reading:

- you write the Phase 2 document, and you review it;
- you write the Phase 3 plan, and you review it;
- you review the diff.

At any other moment, you do not need this page.

Four documents share the work:

- [`WORKFLOW.md`](../WORKFLOW.md) is normative: the phases, the gates, the artifacts.
- [`TOOLS.md`](TOOLS.md) is the reference: every tool once, and the rules that decide whether two of
  them compose.
- [`MAP-TO-SPEC.md`](MAP-TO-SPEC.md) is a runbook for one route.
- This page is the playbook. It owns the **decision procedures and the step sequences** of its five
  moments, and nothing else. Every fact that it uses has its home on another page, and the
  sections link to that home.

## Contents

- [The pattern: skill, agent, or both](#the-pattern-skill-agent-or-both)
- [The four shapes a Phase 2 document can take](#the-four-shapes-a-phase-2-document-can-take)
- [Moment 1 — writing the Phase 2 document](#moment-1--writing-the-phase-2-document)
- [Moment 2 — reviewing the Phase 2 document](#moment-2--reviewing-the-phase-2-document)
- [Moment 3 — writing the Phase 3 plan](#moment-3--writing-the-phase-3-plan)
- [Moment 4 — reviewing the plan](#moment-4--reviewing-the-plan)
- [Moment 5 — reviewing the diff](#moment-5--reviewing-the-diff)
- [Which picture, from which tool](#which-picture-from-which-tool)
- [What this page does not cover](#what-this-page-does-not-cover)

---

## The pattern: skill, agent, or both

Three kinds of helper can look at your work, and you cannot use one in place of another:

| Kind | How it works | What it is for |
|---|---|---|
| a **skill** | It reviews *with* you. It shows you its findings one by one, asks you to triage each one, and writes a dossier. In EDIT mode it applies the fixes that you accept. | to find and fix problems while an edit is still cheap |
| a **gate agent** | It reviews with fresh eyes. It has a clean context window, reads the real codebase, and reports blocking findings first, each with a concrete fix. | to check the corrected document against the codebase |
| **you** | You read, judge and decide. | to say whether the work was worth doing; nobody else can |

The order is fixed when you combine them: **skill first, agent second, you last.** Its home is
[Who reviews what](../WORKFLOW.md#who-reviews-what), which also gives the reason.

> **A skill makes the document cheaper to fix. An agent tells you whether it stands.
> Only you can decide whether it was worth writing.**

`grilling` and `interview-me` are not a subject of this page. They test the *thinking* before any
document exists. Their row is in [Who reviews what](../WORKFLOW.md#who-reviews-what), and their
catalogue rows are in [TOOLS.md → Phase 1](TOOLS.md#phase-1--brainstorm).

This diagram shows the whole choice:

```mermaid
flowchart TD
    KIND{"A document or a diff<br/>in front of you?"}
    KIND -- "a diff" --> M5["Moment 5 below"]
    KIND -- "a document" --> OWN{"Yours to change?"}
    OWN -- "no" --> QW["plan-walkthrough,<br/>QUESTIONS mode<br/>Moment 2 or Moment 4"]
    OWN -- "yes" --> SIZE{"How much does it matter?"}
    SIZE -- "small" --> GA["Gate agent,<br/>then you"]
    SIZE -- "large or risky" --> FULL["Skill pass,<br/>gate agent,<br/>you"]
```

---

## The four shapes a Phase 2 document can take

Four tools can write the Phase 2 document, and each one writes a different shape.
[TOOLS.md → Phase 2](TOOLS.md#phase-2--specify) says what each tool does. This table says
which *document* fits which job:

| Shape | Written by | It fits when | It does not fit when |
|---|---|---|---|
| **design doc** | `brainstorming` | one conversation must take you from idea to draft design | you need a separate stated intent to check the spec against |
| **project-setup spec**: objective, commands, structure, code style, testing, boundaries | `spec-driven-development` | there is one capability, and the requirements still need an interview | the decisions behind it are already settled |
| **user-story spec**: problem, solution, numbered stories, decisions, testing seams | `to-spec` | there is one capability, its decisions are closed, and you want no interview | something is still open, because the skill cannot settle an open question |
| **phased PRD**: problem, goal, non-goals, phases with acceptance criteria | `writing-prds` | there are several phases, the decisions are settled, and the work spans sessions | the input is a raw idea, because the skill refuses it |
| **three lines** | you | the change is small: [Route A](../WORKFLOW.md#route-a--the-one-line-change) | everywhere else |

[Route A](../WORKFLOW.md#route-a--the-one-line-change) defines the smallest legal version of every
phase.

> **Pick the shape before you pick the tool. Two tools write a spec; only one of them asks
> you anything.**

This diagram shows how to choose the tool:

```mermaid
flowchart TD
    A["Phase 1 artifact in hand"] --> B{"How many capabilities?"}
    B -- "several" --> C["spec-driven-development Phase 0:<br/>approve the capability map first"]
    B -- "one" --> D{"Are the decisions settled?"}
    C --> D
    D -- "no" --> E{"Is the structural shape open?"}
    E -- "yes" --> F["architect first,<br/>then spec-driven-development"]
    E -- "no" --> G["spec-driven-development<br/>the default"]
    D -- "yes, and the work spans phases" --> H["writing-prds,<br/>plus to-spec per capability"]
    D -- "yes, one capability" --> I["to-spec"]
```

A closed `wayfinder` map is a different job with its own runbook:
[MAP-TO-SPEC.md](MAP-TO-SPEC.md).

---

## Moment 1 — writing the Phase 2 document

**The menu.**

| The situation | Write with | Your part | The cost |
|---|---|---|---|
| a clear intent, one capability | `spec-driven-development`, the default | answer the interview; name each assumption when it appears | one conversation and one document |
| a clear intent, several capabilities | `spec-driven-development` Phase 0 first | approve the capability map before anyone writes a spec | one extra short document, with its own approval |
| an open structural question | `architect`, then `spec-driven-development` | choose between the alternatives that `architect` names | one extra pass; Gate 1 then costs less, because the design already has its rejected alternatives |
| settled decisions, work that spans phases or sessions | `writing-prds`, plus `to-spec` per capability | bring the settled decisions; the skill refuses a raw idea | the highest writing cost of the four |
| settled decisions, one capability | `to-spec` | check that the testing seams match what you expected | no interview, so an open question stays open |
| a small change | you, three lines | read them once as if someone else wrote them | almost nothing |

**The steps.**

1. Start from the Phase 1 artifact. [The transition: intent to spec](../WORKFLOW.md#the-transition-intent-to-spec)
   says what must cross the boundary, and what gets dropped.
2. Pick the shape from [the table above](#the-four-shapes-a-phase-2-document-can-take). Then pick
   the tool from this menu.
3. Write the document with the tool. Answer its questions from the artifacts, not from your
   memory of the conversation.
4. Go to [Moment 2](#moment-2--reviewing-the-phase-2-document).

**The wrong turns.**

- **`writing-prds` from a raw idea.** The skill refuses it by design. The signal: you cannot name
  the decisions that the PRD must hold.
- **`to-spec` with an open decision.** The skill cannot settle an open question. The signal: you
  argue with yourself while you read the draft.
- **`brainstorming` when Gate 1 needs a measure.** The spec and the intent arrive together, so there
  is nothing to check the spec against. See the
  [three ways the transition happens](../WORKFLOW.md#the-transition-intent-to-spec).

---

## Moment 2 — reviewing the Phase 2 document

**The menu.**

| The situation | Review with | Your part | The cost |
|---|---|---|---|
| the document is short and routine | no skill pass: you read it, then the gate | read it as if someone else wrote it | minutes |
| the document is long, or you want a structured check before the gate | `plan-walkthrough`, EDIT mode | answer the closed questions; triage each finding | a walkthrough session; the dossier records every fix |
| the document is not yours: an external spec, an issue, a document from the web | `plan-walkthrough`, QUESTIONS mode | turn the findings into questions for the author; approve the exact text of a comment before anyone posts it | a walkthrough session; the findings become questions, not fixes |
| always, when you wrote a real document | `spec-reviewer`, the agent half of [Gate 1](../WORKFLOW.md#gate-1) | read the findings, then approve or send back | one pass with a fresh context |

**EDIT or QUESTIONS?** The skill asks at setup, and you choose:

| | EDIT | QUESTIONS |
|---|---|---|
| the document is | yours to change | someone else's |
| findings become | applied corrections; you approve each one as a before/after | questions for the author, and optionally a drafted comment for the source |
| a clean run ends with | a verdict menu; *ready to commit* leads to the task decomposition of `writing-prds` | the list of questions |

The [`plan-walkthrough` row](TOOLS.md#phase-3--plan) says what each mode does.

**The steps** for the full path. A short, routine document starts at step 3, and a document that is
not yours stops after step 2.

1. Run `plan-walkthrough` on the finished document, and choose the mode.
2. Triage every finding. In EDIT mode, approve each fix as a before/after.
3. Run [Gate 1](../WORKFLOW.md#gate-1): `spec-reviewer` reads the corrected document against
   the real codebase.
4. Read the findings. Then approve the document, or send it back.

**The wrong turns.**

- **The agent before the skill.** You use fresh eyes on problems that a walkthrough fixes for less.
  The signal: the report of the agent is mostly typos and broken structure.
- **The skill instead of the gate.** A walkthrough is not a gate. Only `spec-reviewer` checks the
  corrected document with a fresh context. The signal: you approved the document because the
  dossier looks tidy.
- **QUESTIONS mode on your own document.** The findings become questions for an author, and you are
  the author. The signal: you draft a comment to yourself.

---

## Moment 3 — writing the Phase 3 plan

This section is short on purpose. The four ways to break work into a plan have their home in
[the transition: spec to plan](../WORKFLOW.md#the-transition-spec-to-plan).

**The menu.**

| The situation | Write with | Your part | The cost |
|---|---|---|---|
| a spec, and you can already name step one | `writing-plans` directly | check that the plan stays inside the scope of the spec | one document |
| a spec, and you cannot name step one | `planning-and-task-breakdown` first, then `writing-plans` | confirm the dependency order | one extra document, the breakdown |
| a PRD from `writing-prds` | `writing-plans` once per task, with **no breakdown pass** | keep one plan per task | the cheapest Phase 3 of any route |
| a small change | you: the list of the files that you are about to touch | keep the list honest | almost nothing |

**The steps.**

1. Take the breakdown path from
   [the transition table](../WORKFLOW.md#the-transition-spec-to-plan). The signal is whether
   you can name step one, not the size of the change.
2. Write the plan. `writing-plans` itself names the executor that the plan requires: see the
   [catalogue row](TOOLS.md#phase-3--plan).
3. Go to [Moment 4](#moment-4--reviewing-the-plan).

**The wrong turns.**

- **A second derivation of the dependency graph.** Phase 2 settled the graph. A second pass will
  disagree with the first, and nothing tells you which one counts. The signal: you run a
  breakdown "to be sure".
- **A plan that you split to make the plans agree.** Split a plan only when `writing-plans` says that
  the spec covers several subsystems.

---

## Moment 4 — reviewing the plan

**The menu.**

| The situation | Review with | Your part | The cost |
|---|---|---|---|
| the plan is short and routine | no skill pass: you read it, then the gate | read it as if you must execute it with no context | minutes |
| the plan is long, or it comes from outside this pipeline | `plan-walkthrough`; QUESTIONS mode when the plan is not yours | triage the findings | a walkthrough session |
| always, when you wrote a plan | `implementation-plan-reviewer`, the agent half of [Gate 2](../WORKFLOW.md#gate-2) | read the findings, then approve or send back | one pass with a fresh context |
| Route D: the ledger audit | `plan-walkthrough`, with the decision ledger as its reference set | read the traceability matrix in both directions | step 7 of the runbook, [MAP-TO-SPEC.md](MAP-TO-SPEC.md) |

**The steps.**

1. Run `plan-walkthrough` when the plan is long or external. Skip it for a short, routine plan.
2. Run [Gate 2](../WORKFLOW.md#gate-2): `implementation-plan-reviewer` opens every file that the
   plan names. No other reviewer makes this check.
3. Read the findings. Then approve the plan, or send it back.

**The wrong turns.**

- **No gate, because the walkthrough felt complete.** A walkthrough is not a gate. The signal: you
  approved a plan, and nobody checked it with a fresh context after the session that wrote it.
- **More work at Phase 3 when the plan has no clean sequence.** The design below it is wrong. Go
  back to Phase 2. The signal: every order that you try breaks something.

---

## Moment 5 — reviewing the diff

One rule sorts the whole menu:

> **A feeding skill runs before its gate. A cleanup skill runs after it.**

`code-review-and-quality`, `pr-walkthrough` and `/adversarial-code-review` are feeding
skills: they find problems, and the gate uses what they found. `ponytail-review` and
`code-simplification` are cleanup skills: they run on code that the gate has already accepted. If
you simplify code that is still wrong, you get elegant wrong code. The orderings are in
[TOOLS.md](TOOLS.md#the-orderings-still-worth-naming).

**The menu.**

| The situation | Review with | Your part | The cost |
|---|---|---|---|
| most work | `code-reviewer` alone, the gate | read the findings; fix or explicitly accept each one | one pass, the default |
| you want a broad look before the gate | `code-review-and-quality`, then `code-reviewer` | triage the themes that it finds | two passes |
| the diff is large, unfamiliar, or in someone else's PR | `pr-walkthrough` first, the logical pass above the code; then the code level | judge the impact map before the lines; use the list of code-level findings in the dossier | a walkthrough session, plus the code level |
| the change is merge-bound and risky | `/adversarial-code-review` | read the verified verdict, then merge explicitly | the heaviest option |
| the diff is correct but too large | `ponytail-review`, then `code-simplification`, after the gate | decide which cuts you accept | small, and it removes lines |

**The three step sequences.**

1. **The default run:** `code-reviewer` → you. For most work this is enough.
2. **The broad run:** `code-review-and-quality` → `code-reviewer` → you.
3. **The heavy run:** `pr-walkthrough` → `/adversarial-code-review` → `code-reviewer` →
   you.

Within the code level, keep one order: **correctness first, clarity second, security
wherever it applies.**

> **A stack of reviewers is a symptom, not a remedy.** The cure for a thin review is a better
> earlier gate, as [`WORKFLOW.md`](../WORKFLOW.md#phase-5--review) says.

**The wrong turns.**

- **A feeding skill after its gate.** The gate has already narrowed the field, so the broad pass
  finds what is left, not what matters. The signal: the report of the skill mostly repeats the
  findings of the gate.
- **Cleanup before correctness.** `code-simplification` on code that is still wrong gives elegant
  wrong code. The signal: you refactor while findings are still open.
- **Security for the first time at the review.** `security-and-hardening` belongs in Phase 4, while
  you write the sensitive code. Phase 5 adds only a separate pass over the sensitive parts. The
  signal: the code handles untrusted input, and no security pass ran.

---

## Which picture, from which tool

Each tool draws one kind of picture:

| You need a picture of… | The tool | The picture |
|---|---|---|
| the route to a distant destination | `wayfinder` | the map on the issue tracker |
| the design of a system that is not built yet | `architect`, or a `prototype` | a written design, or something concrete to react to |
| the structure of a document | `plan-walkthrough` | the dossier: phase graph, traceability matrix, assumption map. It shows the document, [not the architecture](../WORKFLOW.md#who-reviews-what) |
| the architecture that a change touches | `pr-walkthrough` | a before-and-after diagram of the touched part, and the impact map |
| the shape of the whole codebase | `/improve-codebase-architecture` | the HTML report |

## What this page does not cover

- Phase 1 tools and how they combine: [TOOLS.md → Phase 1](TOOLS.md#phase-1--brainstorm).
- Execution contexts: [`WORKFLOW.md` → Phase 4](../WORKFLOW.md#phase-4--implement).
- Route D from start to end: [MAP-TO-SPEC.md](MAP-TO-SPEC.md).
- What each gate agent checks, axis by axis: [agents/README.md](../agents/README.md#the-three-reviewers).
- Where each skill comes from: [skills/README.md](../skills/README.md).
