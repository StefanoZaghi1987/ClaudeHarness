# Skills

A **skill** is a folder with a `SKILL.md` file that teaches Claude Code one specific job.

This directory ships **two** skills. Forty-six more are in the author's `~/.claude/skills/`, and
they do the rest of the work: forty-four rows of the author's fleet, vendored from plugins and
tracked repositories, and two originals from ClaudeSkills that have no row (`--check` lists them
as `UNMAPPED`). This repository does not ship them:

> The two skills here **maintain the setup**. The skills that **do the work** come from plugins and
> tracked repositories. They are *vendored*, which means copied, into `~/.claude/skills/`. This
> repository ships the engine that keeps those copies current, and the starter that records where
> each one comes from.

**This page is the supply chain.** It answers two questions: *where does this skill come from, and
how do I get it?* [`workflow/TOOLS.md`](../workflow/TOOLS.md) says what each skill does, which phase
it serves, and whether two of them compose.

## Contents

- [Shipped here: the two maintenance skills](#shipped-here-the-two-maintenance-skills)
- [The vendored fleet, by source](#the-vendored-fleet-by-source)
- [How to get them: plugin, vendored, or idle](#how-to-get-them-plugin-vendored-or-idle)
- [What was deliberately left out, and why](#what-was-deliberately-left-out-and-why)

---

## Shipped here: the two maintenance skills

| Skill | What it does |
|---|---|
| [`skills-resync`](skills-resync/SKILL.md) | Updates your vendored skills from their sources, and replays or merges your protected local edits onto each new copy. |
| [`model-config-sync`](model-config-sync/SKILL.md) | Checks your model routing (aliases, fallback chain, advisor, subagent frontmatter) against the current official Claude Code documentation, then proposes changes. |

Both are **manual only**. Their frontmatter has `disable-model-invocation: true`, so the model
never starts them by itself. You call them by name.

The flag has a purpose. When the model can invoke a skill, the description of the skill stays in the
context window in every turn, so that the model can decide whether to start it. The description
of a manual skill does not. A maintenance task that runs once a month is not worth that cost in
every turn. Also, two skills whose trigger descriptions overlap can collide.

The flag has a second effect, which matters when you set it yourself: **no other skill can dispatch
a manual skill.** That is Rule 1 in
[`workflow/TOOLS.md`](../workflow/TOOLS.md#rule-1--the-invocation-regime-decides-what-can-be-reached).
For this reason, some skills below must stay model-invocable, also when you rarely call them.

### `skills-resync` in one paragraph

A vendored skill gets no updates from its plugin. `skills-resync` updates it. A **target**, for example
`~/.claude`, holds a manifest that names the source of each row, and a lock that records the commit
each row was installed from. The engine reads the sources from git into its own cache, detects when
a source has changed, saves your local edits as patches, shows one plan, and writes the plan
after your approval. When a patch no longer applies to the new copy, the engine merges it as a
**three-way merge** (the copy the patch was written against, that copy with the patch, and the new
copy). A conflict holds the row as `patch-rejects`. Each row is compared byte for byte, and rolls
back when a step fails. The
engine never reads the plugin state of Claude Code, so a disabled plugin changes nothing for it.
A plugin row names its marketplace (`plugin@marketplace`), and the catalog of that marketplace
names the repository; a row from a git repository names the repository and a ref
(`git+<repo>@<ref>`).

```bash
engine=~/.claude/skills/skills-resync/scripts/resync.sh

sh "$engine" --self-test              # run this first, on a new machine
sh "$engine" --refresh                # fetch every source
sh "$engine" --check                  # report the state of every row
sh "$engine" --diff <name>            # show your edits
sh "$engine" --diff <name> --incoming # show what the plan would write, a held row included
sh "$engine" --snapshot <name>        # save your edits as a patch
sh "$engine" --plan                   # compute the plan and its id
sh "$engine" --plan --no-patch <name> # compute a plan that leaves one local edit out
sh "$engine" --apply --plan-id <id>   # write that plan
sh "$engine" --lint                   # report dangling paths and unreachable dispatches
sh "$engine" --hash <path>            # print the tree hash of a directory or a file
sh "$engine" --clean --dry-run        # list what --clean removes
```

A row held as `patch-rejects` has a repair path. `--diff <name> --incoming` shows the best merge,
markers included. `--plan --no-patch <name>` takes the row without its edit: the apply renames the
patch `<name>.patch.rejected`, you edit the new copy by hand, and `--snapshot <name>` writes the
patch again. A plan that drops an edit carries the risk `patch-drop`, so the plan names it before
you approve.

[The engine](../docs/ENGINE.md) describes the model and every command, and
[Install](../docs/INSTALL.md) has the installs. The procedure of the skill is in [`skills-resync/SKILL.md`](skills-resync/SKILL.md). The rulings behind
each protected edit and each rejection are in the `fleet/RULINGS.md` of a target; the author's are
in [`starters/author/RULINGS.md`](../starters/author/RULINGS.md).

### `model-config-sync` in one paragraph

Model names and documented settings change. This skill fetches the current official Claude Code
documentation. It reads your `~/.claude/settings.json`, your `~/.claude/agents/*.md` and your
effort rule. Then it reports a table: *item / what you have now / what the docs say / what to do*.
It stops there and waits. It never applies an edit without your approval.

---

## The vendored fleet, by source

**Except for the two skills of this directory, none of the skills below ship in this repository.**
The list is here because [`WORKFLOW.md`](../WORKFLOW.md) and
[`workflow/TOOLS.md`](../workflow/TOOLS.md) name these skills, and you need them to follow the
workflow.

The full machine-readable record is [`starters/author/manifest.tsv`](../starters/author/manifest.tsv):
the name, the source and the path of each row. The `lock.tsv` beside it records the repository and
the commit of each third-party row. `starters/author` is the fleet the author installs and uses:
take it as it is, and remove the rows you do not want.
[`starters/harness`](../starters/harness/manifest.tsv) has only the rows of this repository.

The forty-four vendored skills come from six plugins and two tracked repositories. The groups below
follow the source, because you choose *plugin, vendored, or idle* per source, not per skill.
The `Catalogued under` column links to the section of
[`workflow/TOOLS.md`](../workflow/TOOLS.md) that says what the skill does.

### `agent-skills`

This plugin belongs to the marketplace `addy-agent-skills`, and one repository holds both. The skills
are vendored, because the fleet uses a minority of the plugin and several skills have protected
local edits. One row of the manifest is **not a skill**. `agent-skills` keeps its checklists in
two places. Eight sit in a `references/` directory at the root of its repository, and six of the
skills below carry a copy of each checklist they cite inside the skill, at
`references/shared/<file>.md`. Every citation therefore resolves inside its own skill, with no
patch. The root directory
is the `references` row, and the engine installs it at `references/` of the target root; no skill
cites it. The fleet keeps it because the whole upstream directory is vendored, and a subset would
need tracking that the tree hash gives for free.

| Skill | Catalogued under |
|---|---|
| `interview-me` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm) |
| `idea-refine` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm) |
| `spec-driven-development` | [Phase 2](../workflow/TOOLS.md#phase-2--specify) |
| `documentation-and-adrs` | [Phase 2](../workflow/TOOLS.md#phase-2--specify) |
| `planning-and-task-breakdown` | [Phase 3](../workflow/TOOLS.md#phase-3--plan) |
| `incremental-implementation` | [Phase 4](../workflow/TOOLS.md#phase-4--implement) |
| `doubt-driven-development` | [Phase 4](../workflow/TOOLS.md#phase-4--implement) |
| `security-and-hardening` | [Phase 4](../workflow/TOOLS.md#phase-4--implement) |
| `code-review-and-quality` | [Phase 5](../workflow/TOOLS.md#phase-5--review) |
| `code-simplification` | [Phase 5](../workflow/TOOLS.md#phase-5--review) |
| `context-engineering` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `references` | *not a skill*: the shared checklist tree |

### `mattpocock-skills`

The catalog entry of this plugin names a repository address and a `sha`. This is the largest group,
and its skills depend on each other. `wayfinder` and `improve-codebase-architecture` dispatch five
other skills of the group by name. So those five must stay model-invocable, also when you rarely
call them directly.

| Skill | Catalogued under |
|---|---|
| `wayfinder` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm) |
| `grilling` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm) |
| `research` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm), dispatched by `wayfinder` |
| `prototype` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm), dispatched by `wayfinder` |
| `to-spec` | [Phase 2](../workflow/TOOLS.md#phase-2--specify) |
| `domain-modeling` | [Phase 2](../workflow/TOOLS.md#phase-2--specify), dispatched by both |
| `to-tickets` | [Phase 3](../workflow/TOOLS.md#phase-3--plan) |
| `codebase-design` | [Phase 5](../workflow/TOOLS.md#phase-5--review), dispatched by `improve-codebase-architecture` |
| `improve-codebase-architecture` | [Phase 5](../workflow/TOOLS.md#phase-5--review) |
| `retro` | [Closing out](../workflow/TOOLS.md#closing-out) |
| `diagnosing-bugs` | [The bug-fixing lane](../workflow/TOOLS.md#the-bug-fixing-lane) |
| `handoff` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `wait-what` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `writing-for-agents` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |

### `superpowers`

The catalog entry of this plugin names a repository address and a `sha`. **The fleet keeps six of its
fourteen skills.** This is the clearest reason in the fleet to vendor and not to install, because
most of the plugin is not wanted. See [what was left out](#what-was-deliberately-left-out-and-why).

| Skill | Catalogued under |
|---|---|
| `brainstorming` | [Phase 1](../workflow/TOOLS.md#phase-1--brainstorm) |
| `writing-plans` | [Phase 3](../workflow/TOOLS.md#phase-3--plan) |
| `dispatching-parallel-agents` | [Phase 3](../workflow/TOOLS.md#phase-3--plan) |
| `executing-plans` | [Phase 4](../workflow/TOOLS.md#phase-4--implement) |
| `subagent-driven-development` | [Phase 4](../workflow/TOOLS.md#phase-4--implement) |
| `systematic-debugging` | [The bug-fixing lane](../workflow/TOOLS.md#the-bug-fixing-lane) |

### `RisorseArtificiali/skills`

This is a tracked repository. It has no marketplace, so each of its skills is a
`git+<repo>@<branch>` row. The source is therefore **mutable**: it is a branch, not a pinned commit.
By design, this group changes more often than the others. The lock keeps the installed commit until
you apply a plan.

| Skill | Catalogued under |
|---|---|
| `writing-prds` | [Phase 2](../workflow/TOOLS.md#phase-2--specify) |
| `plan-walkthrough` | [Phase 3](../workflow/TOOLS.md#phase-3--plan) |
| `pr-walkthrough` | [Phase 5](../workflow/TOOLS.md#phase-5--review) |
| `adversarial-code-review` | [Phase 5](../workflow/TOOLS.md#phase-5--review) |
| `slides` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `drink-from-the-firehose` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `catch-me-up` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |

### `humanlayer/skills`

This is the second tracked repository. It is a marketplace of six plugins, but the fleet wants only
one skill from it. So that skill is a `git+<repo>@<branch>` row, like the RisorseArtificiali group:
no plugin is installed, there is no marketplace entry, and the source is mutable by design.

| Skill | Catalogued under |
|---|---|
| `show-me` | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |

### `mcp-server-dev`, `skill-creator`, `claude-code-setup`

These are three small plugins of `anthropics/claude-plugins-official`. Their rows are `git+` rows on
the branch `main`, because their catalog entries start with `./`, which the engine refuses. All
their skills are manual, and all are outside the feature workflow.

| Skill | From | Catalogued under |
|---|---|---|
| `build-mcp-server` | `mcp-server-dev` | [Building the tooling itself](../workflow/TOOLS.md#building-the-tooling-itself) |
| `build-mcp-app` | `mcp-server-dev` | [Building the tooling itself](../workflow/TOOLS.md#building-the-tooling-itself) |
| `build-mcpb` | `mcp-server-dev` | [Building the tooling itself](../workflow/TOOLS.md#building-the-tooling-itself) |
| `skill-creator` | `skill-creator` | [Building the tooling itself](../workflow/TOOLS.md#building-the-tooling-itself) |
| `claude-automation-recommender` | `claude-code-setup` | [Building the tooling itself](../workflow/TOOLS.md#building-the-tooling-itself) |

> The three `build-mcp-*` skills are **one unit**. They refer to each other through sibling-relative
> paths, which resolve only when all three are together under `~/.claude/skills/`. Never vendor or
> update only a part of them.

### `ponytail` — installed, not vendored

This is the one source with **no manifest rows, on purpose**. Its skills come from the live plugin,
and the plugin keeps them current. A setting turns its hooks off, so no copy is necessary.
[What was left out](#what-was-deliberately-left-out-and-why) gives the reason.
[Phase 4](../workflow/TOOLS.md#phase-4--implement) and
[Phase 5](../workflow/TOOLS.md#phase-5--review) describe `ponytail` and `ponytail-review`.

### Written from scratch

Four skills in `~/.claude/skills/` are written from scratch, so no third party is their upstream.
Two are in this repository: they are rows of the harness starter, so the engine installs and updates
them from its releases. Two are in
[ClaudeSkills](https://github.com/StefanoZaghi1987/ClaudeSkills).

| Skill | Home | Catalogued under |
|---|---|---|
| `skills-resync` | **this repository** | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `model-config-sync` | **this repository** | [Any moment](../workflow/TOOLS.md#any-moment-the-cross-cutting-tools) |
| `consolidate-specs` | ClaudeSkills | [Closing out](../workflow/TOOLS.md#closing-out) |
| `consolidate-comments` | ClaudeSkills | [Closing out](../workflow/TOOLS.md#closing-out) |

---

## How to get them: plugin, vendored, or idle

```mermaid
flowchart TD
    Q1{"Do you want most of the skills<br/>of the plugin, unchanged?"}
    Q1 -- "yes" --> Q2{"Do its hooks add rules<br/>that you do not want?"}
    Q1 -- "no" --> V["Vendor the skills you want<br/>skills-resync updates them"]
    Q2 -- "no" --> P["Install the plugin<br/>the marketplace updates it"]
    Q2 -- "yes, and a setting stops them" --> I["Install it, keep it idle<br/>the marketplace updates it"]
```

**Install the plugin.** This is the simple way. The marketplace keeps the skills updated for you.
The cost is that you install every skill in that plugin, and **the description of every skill that
the model may start is in the context window in every turn**. This includes the skills that you
never use. It also applies
inside every subagent, which inherits the same weight.

That cost is the reason for this repository. The six plugins and two tracked repositories hold
far more than forty-four skills. The fleet takes forty-four of them and leaves the rest on purpose.

**Vendor the skill.** Copy the one skill that you want into `~/.claude/skills/`, and disable the
plugin. You pay context only for what you chose. Your copy stays when the plugin is disabled,
updated, or removed. The cost is that the plugin no longer updates your copy, and `skills-resync`
does that instead.

**Install the plugin, and keep it idle.** Use this way when the weight of a plugin is not in its
skills but in its hooks, which run on every session, every subagent and every prompt. `ponytail` is
the example here. It has six skills that are useful on demand. It also has a `SessionStart` hook that
injects a set of behaviour rules, also when the turn is not about code. Its config file accepts
`defaultMode: off`, which silences the hooks and leaves every skill invocable. You pay only for the
skill descriptions, and the skills stay current with no manifest row.

No way is right in every case. The general rule is:

- **Install the plugin when you use most of it.**
- **Vendor when you use a few skills out of many, or when your local edits must survive.**
- **Keep the plugin idle when you want its skills, and its cost is in its hooks.**

---

## What was deliberately left out, and why

Every setup has a list of what it selected. A list of what it **rejected** shows that somebody made a
choice. [`starters/author/RULINGS.md`](../starters/author/RULINGS.md) records these decisions, so
nobody reverses them by accident.

**`ponytail` is not vendored, and its plugin stays enabled but idle.** This tool has two parts:

- **The mode is wiring:** a SessionStart hook, an intensity tracker, a statusline, propagation into
  subagents, and six slash commands. A copy of a `SKILL.md` keeps none of that.
- **`ponytail-review` and `ponytail-audit` are self-contained texts.** You can copy them, but the
  fleet does not.

The only cost to remove was the set of rules that the hooks injected into every session and every
subagent. These rules also applied in Phases 1 to 3, where "shortest diff wins" contradicts
`spec-driven-development`. The setting `defaultMode: off` removes that cost. The plugin already keeps
the two skills current. To vendor them adds two manifest rows and a second copy of each, and gives
only drift tracking.

**Eight of the fourteen `superpowers` skills are not in the fleet**, among them
`using-git-worktrees`, `test-driven-development`, `verification-before-completion` and
`requesting-code-review`. The other six are. This is an example of "designed, not accumulated": the
author read the plugin and declined most of it.

**`grill-me` and `grill-with-docs` were evaluated and rejected, because they are routers, not
skills.** The entire body of `grill-me` is an instruction to call `grilling`, which is already
vendored. So it adds context weight and no capability. `grill-with-docs` adds only a dispatch to
`domain-modeling`, which is vendored too. You can invoke the two skills directly, so neither
router gets a row.

**`setup-matt-pocock-skills` is not vendored.** `to-tickets` names it only in its no-tracker branch,
as something to tell the user. `to-spec` does the same, and such a pointer does not dangle. The
local-file mode needs no tracker. A person configures the tracker once, so no recurring skill is
necessary.

**The other five `humanlayer/skills` plugins are not vendored.** The repository is a marketplace of
six plugins, and the fleet wants one skill from one of them. So the row is a `git+` row with a path
inside the repository, not a plugin install.

**`code-review` is a command, not a skill.** Its plugin ships no skill at all. A copy of its
command lived in `~/.claude/commands/` once; it is gone, because Claude Code now ships its own
`/code-review`. The `code-reviewer` subagent covers the same ground for a working diff.

---

## Installing the two skills from here

Both skills are rows of the harness starter. [Install](../docs/INSTALL.md) has the commands.
