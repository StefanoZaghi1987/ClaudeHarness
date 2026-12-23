# Subagents

A **subagent** is a helper agent with its own context window, its own model, and its own
tools. You start it by name, it does one job, and it reports back. Its context is separate
from yours, so it does not inherit the assumptions of your session.

This directory holds four of them. Three implement the gates of
[`WORKFLOW.md`](../WORKFLOW.md). The fourth produces the design from which you write the spec, and
the first gate checks that spec.

> **They implement the gates. They are not the gates.** A gate is an agent review, then a
> human approval. These agents do the first half. You do the second half, and it is not optional.

[Who reviews what](../WORKFLOW.md#who-reviews-what) in [`WORKFLOW.md`](../WORKFLOW.md) shows which
tool reviews which object: the gate agents, the review skills that feed them, and your approval.

## The four at a glance

| Agent | Model | Tools | Role in the workflow |
|---|---|---|---|
| [`architect`](architect.md) | `fable` | `Read, Grep, Glob` | Produces a design, in Phase 1 or Phase 2 |
| [`spec-reviewer`](spec-reviewer.md) | `opus` | `Read, Grep, Glob` | Runs **Gate 1**, after Specify |
| [`implementation-plan-reviewer`](implementation-plan-reviewer.md) | `opus` | `Read, Grep, Glob` | Runs **Gate 2**, after Plan |
| [`code-reviewer`](code-reviewer.md) | `opus` | `Read, Grep, Glob, Bash` | Runs **Gate 3**, after Implement |

The next two sections explain the model of `architect` and the tools of `code-reviewer`.

## Why `architect` is the odd one out

`architect` is the only agent here that **produces** something. The other three read something that
already exists and report on it. `architect` makes a design where none existed.

It is also the only one on `fable`, the highest tier. In design, a better model changes the
outcome most: tests do not catch a weak architectural choice, and the choice is expensive to
reverse. Review is a reading task with clear limits, and `opus` handles it well.

What it must do, in order:

1. **Read the code first.** It reads the real modules, conventions and existing patterns. Its
   instructions tell it not to invent a structure that ignores what is already there.
2. **Propose an architecture.** It names component boundaries and responsibilities, data flow, key
   interfaces, and the place for new code. It prefers to extend existing patterns, not to
   introduce new ones.
3. **Name one or two rejected alternatives**, each with its concrete trade-off: latency,
   complexity, coupling, cost. A design with no rejected alternatives is only the first idea,
   written down.
4. **Cover security and failure modes.** It covers trust boundaries, authentication and
   authorisation, error handling, the rollback path and the operational burden.
5. **Give a build order** that keeps the build and the tests green throughout.

It returns a design, not a step-by-step implementation plan. If the task is too small to need
architecture, it must say so in one line and not invent work.

## Why only `code-reviewer` has `Bash`

The other three are strictly read-only: `Read`, `Grep`, `Glob`. `code-reviewer` has `Bash` for one
reason. It runs `git diff` or `git diff --staged` and collects the diff itself, so you do not have
to paste one in.

It has no other use for `Bash`. A reviewer that also writes is not a reviewer.

## The three reviewers

Each reviewer works on four axes and returns a **ranked list, blocking findings first, each with a
concrete fix**. None of them repeats the artifact to you. If the artifact is sound, each one says
so briefly and stops.

### `spec-reviewer` — Gate 1

| Axis | What it looks for |
|---|---|
| Correctness | Internal consistency, unstated assumptions, requirements that contradict each other or the existing codebase |
| Architecture | Component boundaries, data flow, failure modes, scalability limits, and **simpler alternatives that meet the same requirements** |
| Security | Trust boundaries, authentication and authorisation gaps, data exposure, injection surfaces |
| Maintainability | Coupling, migration and rollback paths, operational burden |

It reads only what it needs to check the claims of the spec against the codebase. It does not read
the whole repository.

### `implementation-plan-reviewer` — Gate 2

This agent has a job that the others do not have: it **checks the claims of the plan and opens the
files that the plan names**. A plan that uses a function which does not exist is a common planning
failure, and nothing else in the pipeline catches it before the execution.

| Axis | What it looks for |
|---|---|
| Correctness | Do the files and APIs in each step exist? Does the order keep the build and the tests green throughout? |
| Completeness | Missing migrations, configuration, tests, documentation, rollout and rollback steps |
| Architecture | Does the plan respect the existing patterns and boundaries, or does it silently fork them? |
| Risk | Irreversible steps, security-sensitive changes, hidden coupling between steps |

### `code-reviewer` — Gate 3

| Axis | What it looks for |
|---|---|
| Correctness | Logic errors, unhandled edge cases, error handling, concurrency |
| Security | Input validation, injection, secrets in code, unsafe defaults |
| Architecture | Consistency with surrounding patterns, needless complexity or duplication |
| Maintainability | Naming, dead code, test coverage of the changed behaviour |

Two limits keep its output short enough to read. It reports **only the issues that it is confident
about**, each with a `file:line` and a concrete fix. It **skips the style points that a formatter
would catch**.

## The shared contract

- **A blocking finding sends work back one phase, never forward.** A spec with a blocking
  finding does not become a plan. A plan with a blocking finding does not become code.
- **Blocking findings come first, each with a fix.** A finding without a proposed fix is a
  complaint.
- **A clean artifact gets a short answer.** One line or one paragraph, then stop.
- **Models have an alias, never a version ID.** `fable`, `opus`, `sonnet` and `haiku`
  are tiers, not releases, so these files stay valid when the models behind them change.
  After a Claude Code release, the [`model-config-sync`](../skills/model-config-sync/SKILL.md)
  skill checks this against the official documentation.

## Installing them

The four agents are rows of the harness starter, so the engine of `skills-resync` installs and
updates them: see [Install](../docs/INSTALL.md).

Then restart Claude Code. The agents are available by name, to you and to the planner. Each one works
alone. The pipeline in [`WORKFLOW.md`](../WORKFLOW.md) shows how to use them together.
