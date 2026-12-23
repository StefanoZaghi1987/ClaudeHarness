# Tools: what can implement each phase, and what fits beside what

This page is the **reference** half of the workflow. [`WORKFLOW.md`](../WORKFLOW.md) is normative:
read it once, from top to bottom. Open this page when you need one fact, and read only that section.

It owns two things, and no other page of the repository repeats them:

- **the catalogue**: every tool, once, under the phase that it mainly serves;
- **the four rules** that decide whether two tools compose.

Three other pages hold the related facts:

- [`skills/README.md`](../skills/README.md) says where each tool comes from and how to get it.
- The [artifact ledger](../WORKFLOW.md#the-artifact-ledger) says where each artifact is on disk.
- [`WRITE-AND-REVIEW.md`](WRITE-AND-REVIEW.md) says which helper to use each time you write or
  review.

## Contents

- [How to read this page](#how-to-read-this-page)
- [Start here: what am I holding?](#start-here-what-am-i-holding)
- [The catalogue](#the-catalogue)
- [Composing tools: four rules](#composing-tools-four-rules)
- [The orderings still worth naming](#the-orderings-still-worth-naming)
- [Getting the tools](#getting-the-tools)

---

## How to read this page

Every catalogue row has the same six columns.

| Column | What it tells you |
|---|---|
| **Tool** | The name that you invoke. |
| **Kind** | `skill`, `subagent`, `rule`, or `mode`. Only a skill has a regime. |
| **Source** | The plugin or repository that the tool comes from. **This column never decides whether two tools compose**: see [Not a rule](#not-a-rule-where-the-tool-comes-from). |
| **Regime** | `auto`: the model may start the skill by itself, **and another skill can dispatch it**. `manual`: the skill has `disable-model-invocation: true`. You call it by name, and no skill can reach it. |
| **Writes** | The key of the artifact that the tool leaves behind, or `—`. The [artifact ledger](../WORKFLOW.md#the-artifact-ledger) defines the keys. |
| **What it does** | What the tool does, and when to use it. |

Two properties of this page are important:

> **Every tool has exactly one primary row**, in the phase that it mainly serves. When a tool also
> serves a second phase, that phase has only a short pointer row with a link to the primary row.
> Two full rows for the same tool are a bug in this page.

> **Regime is local state, not upstream.** The manifest of a target declares the regime of a skill
> row, and `skills-resync` writes it on every copy
> ([ADR-006](../docs/decisions/ADR-006-declared-regime-and-per-target-lock.md)). So the regime of a
> skill here can differ from what its plugin ships. The rule is: *demote a skill as soon as a
> second skill claims the same opening move*.

## Start here: what am I holding?

Find your situation in this table.

| When you… | Use | Your part |
|---|---|---|
| have a vague idea | `interview-me` | answer honestly, also with "I don't know" |
| have an idea that needs options | `idea-refine` | pick the direction |
| still have doubts after the interview | `grilling` | defend the idea, or change it |
| have work that is too big for one session | `idea-refine`, then `wayfinder` | resolve the decision tickets, one per session |
| need a fact that a decision waits for | `research` | say where to save the note |
| need something concrete to react to | `prototype` | react to it; do not keep it |
| are not sure what the words in this project mean | `domain-modeling` | rule on the terms that it challenges |
| have a `wayfinder` map with every ticket closed | [the decision ledger](MAP-TO-SPEC.md) | approve the capability map before anyone writes a spec |
| have a ledger and an approved capability map | `writing-prds` above, `to-spec` per capability | check that the testing seams match what you expected |
| have an open structural question | `architect` subagent | choose between the alternatives that it names |
| are ready to write down what "done" means | `spec-driven-development` | read the spec as if you had not written it |
| have a finished spec or PRD, and want to go through it step by step | `plan-walkthrough` | answer the closed-menu questions, triage the findings |
| have a finished spec | `spec-reviewer` subagent | **approve it, or send it back** |
| have an approved spec | `writing-plans` | check that the plan matches the scope of the spec |
| cannot say what the first step is | `planning-and-task-breakdown` | confirm the dependency order |
| have a finished plan, and want to go through it step by step | `plan-walkthrough` | answer the closed-menu questions, triage the findings |
| review a plan-shaped document that is not yours | `plan-walkthrough` (QUESTIONS mode) | turn the findings into questions for the author |
| have a finished plan | `implementation-plan-reviewer` subagent | **approve it, or send it back** |
| have an approved plan to cut into tickets | `/to-tickets` | answer the questions about the size of the tickets; choose the tracker or local files |
| are about to write code in several files | `incremental-implementation` | keep the steps small |
| are about to write code that invites over-building | `/ponytail` | say "stop ponytail" as soon as it gets in the way |
| execute a long plan | `executing-plans` | review at each checkpoint |
| are about to make an irreversible decision | `doubt-driven-development` | read the disproof honestly |
| touch authentication, storage, or untrusted input | `security-and-hardening` | do not leave it for the review |
| have a finished diff | `code-reviewer` subagent | **approve the merge, or send it back** |
| have a diff that is too big to judge by reading | `pr-walkthrough` | judge the impact map before the lines |
| have a change that is merge-bound or risky | `/adversarial-code-review` | read the verified verdict, then merge explicitly |
| have a correct diff that looks too large | `/ponytail-review` | decide which cuts you accept |
| have correct but unclear code | `code-simplification` | confirm that the behaviour did not change |
| have code that is correct and has the wrong shape | `/improve-codebase-architecture` | pick one opportunity from the report |
| finish a feature or an epic | `consolidate-specs`, `consolidate-comments`, `documentation-and-adrs` | answer the "to be confirmed" questions |
| close a session that taught you about the setup | `/retro` | triage the candidates by severity |
| have a bug report | `diagnosing-bugs` or `systematic-debugging` | do not accept a symptom fix |
| do not understand the last message of the agent | `wait-what` | say what you did not understand |
| have a session that is almost full | `handoff` | check the handoff before you close the session |
| are new to a project | `/drink-from-the-firehose` | pick a role; answer the calibration questions |
| come back after days away | `/catch-me-up` | say how many days back |
| cannot follow the current topic | `/show-me` | say which part is unclear |
| must present the work | `slides` | rehearse from the speaker notes |
| think that the repository is heavier than its work | `/ponytail-audit` | read the ranked list, and check each item before you delete it |
| last updated your skills a month ago | `skills-resync` | read the plan, then approve it once |

---

## The catalogue

### Phase 1 — Brainstorm

| Tool | Kind | Source | Regime | Writes | What it does, and when to use it |
|---|---|---|---|---|---|
| `interview-me` | skill | `agent-skills` | auto | intent | Asks you one question at a time, until it is about 95% confident that it understands the *underlying* intent: the problem behind the feature that you asked for. Use it when a request is underspecified, or when you notice that you fill in requirements silently. If the confirmed intent still needs options, it tells you to run `/idea-refine`. If the intent is already concrete, it hands over to `spec-driven-development`. When you plan both from the start, [the orderings](#the-orderings-still-worth-naming) put `idea-refine` first. |
| `idea-refine` | skill | `agent-skills` | manual | idea | Widens the set of options, then narrows it. It leaves a one-pager with a recommended direction and a *not doing* list. Use it when the idea has no clear shape, or when you want alternatives before you commit to one. On Route D it runs **before** `wayfinder`: the one-pager names the destination of the map. |
| `grilling` | skill | `mattpocock-skills` | auto | — | Questions a plan, a decision, or an idea as an adversary. It builds a design tree and works on the open branches until none is left. It dispatches subagents to find facts, and does not ask you to look them up. It is uncomfortable on purpose. Use it when the interview is finished and something still feels unresolved. |
| `brainstorming` | skill | `superpowers` | manual | design doc | The all-in-one path. It first decides how much process the request needs, then works through dialogue to a design. Use it when you want one skill to take you from idea to draft design in one conversation. It also covers a part of Phase 2: see the pointer row under [Phase 2](#phase-2--specify). |
| `wayfinder` | skill | `mattpocock-skills` | manual | map | For work that is too large for one agent session. It charts the route as decision tickets on the issue tracker, then resolves them one at a time. **It dispatches `research`, `prototype`, `grilling` and `domain-modeling` itself** (Rule 2). Use it when the destination is clear and the way there is not. A closed map is not a spec: see [MAP-TO-SPEC.md](MAP-TO-SPEC.md). |
| `research` | skill | `mattpocock-skills` | auto | research note | Investigates a question against high-trust primary sources and writes the findings as Markdown, with a citation for every claim. It requires no path, and it must tell you where it saved the note. **A `wayfinder` research ticket dispatches it**, so you rarely call it yourself. |
| `prototype` | skill | `mattpocock-skills` | auto | prototype | Builds a throwaway artifact (an outline, a stub, rough UI or logic code), so a design question has something concrete to react to. **A `wayfinder` prototype ticket dispatches it.** Call it directly only when "how should it look" or "how should it behave" is the question that blocks you. |
| `architect` | subagent | **this repo** (`fable`) | — | — | Catalogued under [Phase 2](#phase-2--specify), because the spec is written from its design. In Phase 1, run it **last, never first**: it designs whatever you give it, also when the intent is unclear. |

### Phase 2 — Specify

| Tool | Kind | Source | Regime | Writes | What it does, and when to use it |
|---|---|---|---|---|---|
| `spec-driven-development` | skill | `agent-skills` | auto | capability map, spec, task list | Writes the specification before any code. When one requirement covers several capabilities that you can test independently, its gated Phase 0 splits them into a capability map of modules. Use it for any new feature or significant change. For the mechanics of the breakdown, its Plan and Tasks steps refer to `planning-and-task-breakdown`. |
| `architect` | subagent | **this repo** (`fable`) | — | — | Reads the real codebase. Then it proposes component boundaries, data flow, failure modes, the place for new code, and a build order that keeps the tests green. It must name one or two rejected alternatives with their trade-offs. If the task is too small to need architecture, it says so in one line. Use it before the spec when the shape of the solution is open. |
| `writing-prds` | skill | `RisorseArtificiali/skills` | manual | PRD | Writes a phased PRD: problem, goal, non-goals, success criteria, decisions, phases with acceptance criteria, open questions. It refuses a raw idea. It needs a validated understanding of the problem and a set of `grilling` decisions. Use it when the work has several phases and its decisions are already settled. |
| `to-spec` | skill | `mattpocock-skills` | manual | spec | Writes a spec from what is already settled, with no interview: problem, solution, a long numbered list of user stories, implementation decisions, testing seams, out of scope. Use it once per capability, when the decisions of that capability are closed. |
| `domain-modeling` | skill | `mattpocock-skills` | auto | domain model | Builds and sharpens the domain model of the project. It challenges terms, invents edge cases, and writes down the glossary and the decisions as they become clear. **`wayfinder` dispatches it on every grilling ticket, and `improve-codebase-architecture` dispatches it too.** Call it directly when a word in the project has more than one meaning. |
| `documentation-and-adrs` | skill | `agent-skills` | auto | ADR | Records a decision as an ADR. Use it when the spec contains a choice that future readers will question. The *why* belongs in an ADR, not in the spec. It also serves [Closing out](#closing-out). |
| `brainstorming` | skill | `superpowers` | manual | design doc | Pointer row: catalogued under [Phase 1](#phase-1--brainstorm). Its later phases write the design document directly, so one pass can cover Phase 1 and Phase 2. That is the cheapest option, and the weakest. The intent and the spec arrive together, so there is no separate stated intent to check the spec against. Its last step names `writing-plans` as the next skill, so you do not choose the next tool. |

### Phase 3 — Plan

| Tool | Kind | Source | Regime | Writes | What it does, and when to use it |
|---|---|---|---|---|---|
| `writing-plans` | skill | `superpowers` | auto | plan | Turns a spec or clear requirements into a written plan, before anyone touches the code. It assumes that the engineer who executes the plan has no context. So the plan says which files each task touches, how to test it, and what to read first. Use it for any task with several steps. Its plans name the executor that they require: `subagent-driven-development` (recommended) or `executing-plans`. |
| `planning-and-task-breakdown` | skill | `agent-skills` | auto | task list | Breaks work into ordered tasks, estimates the scope, and finds the parts that can run in parallel. It owns the target of the task list. Use it when you cannot say what the first step is. That is the signal, not the size of the change. |
| `to-tickets` | skill | `mattpocock-skills` | manual | — | Turns a plan, a spec, an issue, or the current conversation into tracer-bullet tickets. Each ticket is a vertical slice: it cuts a complete path, declares what blocks it, and can be shown on its own. The skill publishes the tickets to the configured tracker or as local files. Use it when a plan is approved and you must cut the work into ordered slices. `planning-and-task-breakdown` owns the breakdown inside planning; `to-tickets` publishes the tickets. |
| `plan-walkthrough` | skill | `RisorseArtificiali/skills` | auto | plan review | Reviews the logic of a plan-shaped document with you: a spec, a PRD, an implementation plan, a design doc, or a GitHub issue. It builds a visual dossier: a phase graph, a `REQ-1…n` traceability matrix, an assumption map, and a check against the codebase. Then it goes through the dossier step by step, with closed-menu questions and a triage of the findings. You can resume it. Use it on a finished spec or PRD in Phase 2, on a plan in Phase 3, and as the ledger audit on Route D: see [Who reviews what](../WORKFLOW.md#who-reviews-what). Its graphs show the structure of the document, not the architecture of the system. At setup it asks for one of two modes. **EDIT**: the document is yours. The skill shows each fix as a before/after pair and applies the ones that you approve. A *ready to commit* verdict leads to the task decomposition of `writing-prds`. **QUESTIONS**: the document belongs to someone else. The findings become questions for the author, and optionally a drafted GitHub comment. |
| `dispatching-parallel-agents` | skill | `superpowers` | manual | — | Prepares two or more independent tasks for parallel agents, and gives each agent exactly the context that it needs. Use it only when the tasks share no state and have no order between them, and only **after** a breakdown. |

### Phase 4 — Implement

| Tool | Kind | Source | Regime | Writes | What it does, and when to use it |
|---|---|---|---|---|---|
| `incremental-implementation` | skill | `agent-skills` | auto | — | Delivers the change in small, verifiable slices, not in one large edit. Use it when the change touches more than one file, or when a task feels too big for one step. |
| `executing-plans` | skill | `superpowers` | auto | — | Executes a written plan in a **separate session**, in an isolated worktree. It has review checkpoints between steps, and it runs the full test suite before completion. Use it for a long plan, when the planning conversation would fill the context window of the implementation. When subagents are available, the skill itself points to `subagent-driven-development`. |
| `subagent-driven-development` | skill | `superpowers` | auto | progress | Executes independent plan tasks in the **current** session, through subagents. It keeps its own ledger, so a fresh session can continue the work. Use it when the plan has parallel branches and you want to stay in one conversation. |
| `doubt-driven-development` | skill | `agent-skills` | manual | — | Brings in a reviewer with a fresh context that tries to **disprove** a non-trivial decision before it stands. Use it for one decision at a time: in unfamiliar code, in security-sensitive logic, or before an irreversible step. If you use it everywhere, it doubles the cost of everything, also of the parts that nobody doubted. |
| `security-and-hardening` | skill | `agent-skills` | auto | — | Hardens code that accepts untrusted input, manages sessions, stores data, or talks to third parties. It also covers dependency and privacy risk. Use it **while you write that code**, and again in Phase 5 as a separate pass over the sensitive parts of the diff. |
| `effort-escalation` | rule | **this repo** | — | — | Keeps the reasoning effort at the default level. The agent may only *recommend* a higher level, and then it must wait for you to set it. It may do so for deep multi-file debugging, an architecture decision with real trade-offs, a security-critical review, or a final verification pass. |
| `ponytail` | mode | `ponytail` | — | — | Makes the agent work like a lazy senior developer. It asks whether the code needs to exist at all, uses the standard library before it writes new code, and refuses an abstraction with a single implementation. Start it with `/ponytail` when the change invites speculative structure. It is **off by default on purpose**. If it is always on, it contradicts Phases 1 to 3, where "shortest diff wins" is the wrong rule. |

### Phase 5 — Review

| Tool | Kind | Source | Regime | Writes | What it does, and when to use it |
|---|---|---|---|---|---|
| `code-reviewer` | subagent | **this repo** (`opus`) | — | — | The default gate. It is the only agent in this repository with `Bash`, for one reason: it runs `git diff` and collects the diff itself. It reports only the findings that it is confident about, the most severe first, each with a `file:line` and a concrete fix. It skips style points that a formatter would catch. |
| `code-review-and-quality` | skill | `agent-skills` | auto | — | A review pass on several axes before the merge. Use it when you want a broader review than the subagent gives on the diff, also for code that another agent or another person wrote. For the security verdict, it refers to `security-and-hardening`. |
| `pr-walkthrough` | skill | `RisorseArtificiali/skills` | auto | PR review | The pass above the code. It draws architecture diagrams of the change, before and after, and a Mermaid map of the impacts, UX, operations, docs and tests. Then it goes through them with you and triages the findings. Use it when the diff is too large or too unfamiliar to judge by reading, or when the PR belongs to someone else. It feeds your Gate 3 decision. It is not a line-level review. |
| `adversarial-code-review` | skill | `RisorseArtificiali/skills` | manual | — | The heavy pass before a merge. Reviewers with a fresh context attack the change from different angles. Then skeptic subagents must reproduce every finding in an isolated worktree before it counts. Invoke `/adversarial-code-review` when the change is merge-bound and risky, or when a clean review surprised you. It is not the everyday review. It complements `doubt-driven-development`, which questions the decisions while you work; this skill examines the finished change. |
| `code-simplification` | skill | `agent-skills` | auto | — | Refactors for clarity and does not change the behaviour. Use it **after** the code is correct, never in place of correctness. |
| `ponytail-review` | skill | `ponytail` | auto | — | A review pass that looks **only** for over-engineering: a reinvented standard library, a dependency for something that the platform already ships, an abstraction with one implementation, flexibility that nobody uses. Correctness, security and performance are out of its scope. It writes one line per finding and ends with `net: -N lines possible.` Use it when a correct diff still looks larger than the change that it makes. |
| `codebase-design` | skill | `mattpocock-skills` | auto | — | The shared vocabulary for deep modules (depth, seam, adapter, leverage), with the deletion test and the design-it-twice pattern. It is a reference for other skills, not a pass that you run. Keep it `auto`: if you demote it, you break every skill that dispatches it. |
| `improve-codebase-architecture` | skill | `mattpocock-skills` | manual | architecture report | Scans a codebase for modules that can become deeper, and shows them in a visual HTML report. Then it grills you on the one that you pick. **It dispatches `codebase-design` and `domain-modeling` itself.** Invoke `/improve-codebase-architecture` when the code is correct and has the wrong shape. It is the entry point of [Route F](../WORKFLOW.md#route-f--architecture-debt). |

### Closing out

Run these at the end of a feature or an epic, never in the middle of an implementation.

| Tool | Kind | Source | Regime | Writes | What it does |
|---|---|---|---|---|---|
| `consolidate-specs` | skill | [ClaudeSkills](https://github.com/StefanoZaghi1987/ClaudeSkills) | auto | — | Aligns the spec with the code that it describes, and moves historical reasons into an ADR. It gives anything that it cannot resolve to a person, through a `## To be confirmed` section. |
| `consolidate-comments` | skill | [ClaudeSkills](https://github.com/StefanoZaghi1987/ClaudeSkills) | auto | — | Deletes the comments that only repeat the code, and keeps what the code cannot say about itself. A comment is the one artifact that can lie, and no test breaks. |
| `documentation-and-adrs` | skill | `agent-skills` | auto | ADR | Catalogued under [Phase 2](#phase-2--specify). Here it records the decision behind the work, so the next reader does not have to guess it from the diff. |
| `retro` | skill | `mattpocock-skills` | manual | — | A retrospective on a coding session. It scans the session and proposes improvements to the environment itself: navigation, automated checks, coding standards, global AGENTS.md, tool economy, no-ops, information access. The proposals are in order of severity. Use it when a session taught you something about the setup, not about the code. |
| `handoff` | skill | `mattpocock-skills` | manual | handoff | Catalogued under [Any moment](#any-moment-the-cross-cutting-tools). |

### The bug-fixing lane

| Tool | Kind | Source | Regime | Writes | What it does, and when to use it |
|---|---|---|---|---|---|
| `diagnosing-bugs` | skill | `mattpocock-skills` | auto | — | A diagnosis loop for hard bugs and performance regressions. Use it when something is broken, fails, or is slow, and you do not know why yet. |
| `systematic-debugging` | skill | `superpowers` | manual | — | Applies one rule above all others: find the root cause before you propose any fix. Use it on any bug, test failure, or unexpected behaviour. |

### Any moment: the cross-cutting tools

These tools belong to no phase. Use them when the situation appears.

| Tool | Kind | Source | Regime | Writes | When to use it |
|---|---|---|---|---|---|
| `wait-what` | skill | `mattpocock-skills` | manual | — | You did not understand the last message of the agent. The skill makes the agent explain it again in plain language. |
| `handoff` | skill | `mattpocock-skills` | manual | handoff | The work continues in another session, or with another agent. The skill writes outside the workspace on purpose, names a suggested next skill, and removes secrets. |
| `context-engineering` | skill | `agent-skills` | manual | — | The quality of the output gets worse, or you have just changed to a different task. The skill selects what the agent sees. |
| `writing-for-agents` | skill | `mattpocock-skills` | manual | — | You write or edit a skill, a `CLAUDE.md`, an `AGENTS.md`, or any other document for an agent. |
| `slides` | skill | `RisorseArtificiali/skills` | auto | deck | You must present or explain the work to an audience. The skill builds a slides markdown and a fully local reveal.js deck, with speaker notes and no CDN. |
| `drink-from-the-firehose` | skill | `RisorseArtificiali/skills` | manual | — | You enter a codebase that you do not know. The skill guides you through the project: a manifest scan, a first exchange that sets your role, then chapters with a quiz. Every claim has a `file:line` receipt. |
| `catch-me-up` | skill | `RisorseArtificiali/skills` | manual | — | You are in the first session after an absence. The skill reports everything that happened while you were away: PRs, issues, commits, releases, decisions, and your personal triage. It ranks them by significance, in a short chat summary and a self-contained HTML timeline. It needs an authenticated `gh`. |
| `show-me` | skill | `humanlayer/skills` | manual | — | A long text does not explain the current topic well. The skill explains it visually, with the smallest view that makes the point: pseudocode, call trees, component trees, shallow file trees, Mermaid, diffs, or one focused HTML artifact. |
| `ponytail-audit` | skill | `ponytail` | auto | — | The repository feels heavier than its work. The skill scans the whole tree for over-engineering and ranks the results, the biggest cut first. It runs once and applies nothing. |
| `skills-resync` | skill | **this repo** | manual | — | Once a month, or when a skill behaves unexpectedly: update your vendored skills from their sources. It shows one plan and asks for one approval. |
| `model-config-sync` | skill | **this repo** | manual | — | After a Claude Code release: check the model routing again against the current official documentation. |
| `dispatching-parallel-agents` | skill | `superpowers` | manual | — | Catalogued under [Phase 3](#phase-3--plan), because you decide what is parallel when you plan. |

### Building the tooling itself

These tools are outside the feature workflow.

| Tool | Kind | Source | Regime | Writes | When to use it |
|---|---|---|---|---|---|
| `skill-creator` | skill | `skill-creator` | manual | — | You build a new skill from nothing, or measure an existing one. |
| `claude-automation-recommender` | skill | `claude-code-setup` | manual | — | You want to know which parts of your setup you can automate with hooks or commands. |
| `build-mcp-server`, `build-mcp-app`, `build-mcpb` | skills | `mcp-server-dev` | manual | — | You build an MCP server, an MCP app, or an MCP bundle. The three skills are **one unit**: they refer to each other through sibling-relative paths. |

---

## Composing tools: four rules

A table of tool pairs answers only the questions that somebody wrote down. It grows with the
fleet, and it is never complete. These four rules replace it. With them you can decide **any**
pair, also one that nobody has tried.

### Rule 1 — the invocation regime decides what can be reached

A `manual` skill in the catalogue has `disable-model-invocation: true`. That flag does two things,
and people often do not expect the second one:

1. The model never starts the skill by itself. You call it by name.
2. **No other skill can dispatch it either.**

So the regime does more than save context. It decides what other skills can reach.

> **Every skill that is a dispatch target must stay `auto`.**

If you demote `grilling`, `domain-modeling`, `research`, `prototype` or `codebase-design`, you break
`wayfinder` and `improve-codebase-architecture`, and no message tells you.

### Rule 2 — a dispatcher already contains its targets

Do not *combine* a dispatcher with a skill that it dispatches. The second skill is already inside the
first. If you pair them by hand, the inner skill runs twice: once with the context that the
dispatcher builds, and once without it.

The fleet has exactly two dispatchers.

| Dispatcher | Trigger | What it calls |
|---|---|---|
| `wayfinder` | a `research` ticket | `research` |
| | a `prototype` ticket | `prototype` |
| | a `grilling` ticket, **its default type** | `grilling` **and** `domain-modeling`, together |
| | a `task` ticket | nothing; the work is manual |
| | the destination gets its name, and the frontier is mapped | `grilling` **and** `domain-modeling` |
| `improve-codebase-architecture` | throughout | `codebase-design`, `domain-modeling` |

Two consequences follow:

- **`interview-me` is not a `wayfinder` ticket type.** There is no `wayfinder` → `interview-me`
  pair. A ticket asks for a decision, and an interview finds an intent. When a map exists, the
  intent is already settled.
- **The output of `wayfinder` is already grilled.** `grilling` is its default ticket type, so a
  closed map holds grilling decisions. For this reason `writing-prds` accepts the map, and its own
  prerequisite still holds: see [MAP-TO-SPEC.md](MAP-TO-SPEC.md).

### Rule 3 — overlapping triggers fire the wrong tool

Two `auto` skills collide when their descriptions claim the same opening move. You cannot predict
which one wins. There are two remedies: **narrow one description, so the move has a single owner,
or leave one skill `auto` and call the other by name.** Rule 1 decides which remedy you can use,
because you cannot demote a dispatch target.

| Pair | What they both claim | Resolved by |
|---|---|---|
| `idea-refine`, `brainstorming` | A raw idea. Each one also collides with `auto` skills (`grilling`, `interview-me`, `spec-driven-development`). If you run both in one pass, the second opens again what the first closed. | both `manual` |
| `interview-me`, `grilling` | "grill me", "stress-test my thinking". In *sequence* they complement each other. In parallel they compete, because one tries to understand you and the other tries to break your idea. | narrowing: the words belong to `grilling`, a dispatch target; `interview-me` stays `auto` to catch unstated requirements |
| `writing-prds`, `spec-driven-development` | *drafting a PRD or requirements document*. | `writing-prds` `manual` |
| `planning-and-task-breakdown`, `to-tickets` | *breaking work into implementable units*: the task list inside planning, or tracer-bullet tickets for the frontier. | `to-tickets` `manual`; upstream ships the line |

The [regime ledger](../starters/author/RULINGS.md#the-regime-ledger-l6) lists every regime in the
fleet, with the three tests that decide it.

### Rule 4 — a sequence composes when the artifact types match

Tool A hands over to tool B when B **accepts** what A **writes**.

- `writing-prds` accepts "a design doc, an evaluated issue, or an equivalent written source". So
  `brainstorming` → `writing-prds` composes, and *a raw idea* → `writing-prds` does not.
- `writing-plans` accepts a spec. So `to-spec` → `writing-plans` composes.
- `executing-plans` accepts a plan file. So `writing-plans` → `executing-plans` composes, and
  nothing else does.
- `plan-walkthrough` accepts any plan-shaped document: a spec, a PRD, a plan, or an issue.
- `to-tickets` accepts a plan, a spec, an issue, or the conversation itself. So
  `writing-plans` → `to-tickets` and `to-spec` → `to-tickets` compose.
- `consolidate-specs` accepts a spec **and the code that it describes**. So it cannot run in
  Phase 2, when that code does not exist yet.

You can check this rule with the `Writes` column and the
[artifact ledger](../WORKFLOW.md#the-artifact-ledger). If a sequence has a gap in the middle, an
artifact is missing, not a skill.

### Not a rule: where the tool comes from

**Two tools from different plugins compose exactly as well as two from the same one.** A skill is
an instruction file. At runtime, its only relation to other skills is the dispatches of Rule 2, and
a dispatch uses the name of a skill, not its vendor.

The `Source` column helps you find a tool upstream, vendor it again, or decide whether to install
its plugin. It is a supply-chain fact, not a compatibility fact. If you read it as a compatibility
fact, you avoid good combinations and trust bad ones.

---

## The orderings still worth naming

You cannot derive these ten orderings from the four rules, because they come from judgement. This is
the whole list.

| Ordering | Why this order |
|---|---|
| `idea-refine` → `interview-me` | Refining widens the set of options, and the interview converges on the one that you chose. In the other order, the interview asks you about an idea that you have not formed yet. |
| `interview-me` → `grilling` | The interview *extracts* what you mean, and the grilling *attacks* it. The attack needs something solid, so it comes second. |
| anything → `architect`, never `architect` first | It designs whatever you give it. From an unclear intent, it produces a good design for the wrong thing. |
| `architect` → `spec-driven-development` | You then write the spec *from* a design that already names its rejected alternatives. `spec-reviewer` looks for "simpler alternatives that meet the same requirements". If the spec already names the ones that you considered, you save a whole review round. |
| `planning-and-task-breakdown` → `dispatching-parallel-agents` | Decide what is parallel *after* you know the dependencies. If you decide it before you know the tasks, two branches can edit the same file. |
| `writing-plans` → `architect`, **backwards** | When you cannot put a plan in a clean sequence, the design below it is usually wrong. Go back to Phase 2. Do not try harder at Phase 3. |
| `code-reviewer` → `code-simplification` | If you simplify code that is still wrong, you get elegant wrong code. The next reviewer also reads a diff that no longer matches the plan. **Correctness first, clarity second, security wherever it applies.** |
| `code-reviewer` → `ponytail-review` → `code-simplification` | The same ordering with one more step: correctness, then what to cut, then the cut itself. `ponytail-review` names findings and applies nothing, so an open-ended refactor becomes a checklist with a line count. Without the middle step, `code-simplification` must decide both what to change and whether to change it. |
| `code-review-and-quality` → `code-reviewer` | The broad pass finds themes. Then the gate agent confirms the specific defects with line references. If the broad pass runs second, it is wasted, because the gate has already narrowed the field. |
| `pr-walkthrough` → the code-level pass | The logical pass does not discuss code-level findings: it puts them in a list in its dossier. The code-level reviewers and the gate then use that list, before the merge. |

Two mistakes also come from judgement, not from the rules:

- **`executing-plans` and `subagent-driven-development` are two answers to the same question**: a
  separate session, or subagents in this one. If you run both, the plan is executed in two places,
  and nothing shows the whole progress. Choose one per plan.
- **No extra review pass replaces your approval.** None of these tools is a gate. They only
  feed one.

---

## Getting the tools

Only a few of the tools above ship in this repository: the four subagents in
[`agents/`](../agents/README.md), one rule in [`rules/`](../rules/), and two maintenance skills in
[`skills/`](../skills/README.md). Every other tool comes from a plugin or a tracked repository.

[`skills/README.md`](../skills/README.md) is the supply-chain document. It groups the fleet by
source, and explains the three ways to get a skill: install the plugin, vendor the skill, or install
the plugin and keep it idle. It also records what was left out on purpose, and why.
