# Claude Harness

![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)
![Requires](https://img.shields.io/badge/Requires-Claude_Code-8A2BE2.svg)
![Platform](https://img.shields.io/badge/Platform-Windows_%7C_Linux_%7C_macOS-6E7781.svg)
![validate](https://github.com/StefanoZaghi1987/ClaudeHarness/actions/workflows/validate.yml/badge.svg)
![fleet-drift](https://github.com/StefanoZaghi1987/ClaudeHarness/actions/workflows/fleet-drift.yml/badge.svg)

Claude Harness is a curated [Claude Code](https://claude.com/claude-code) configuration for spec-driven development. It has four parts:

- a written **workflow** of five phases and three approval gates;
- **reviewer subagents** that run the automated half of each gate;
- **model routing** that gives each task the model tier that it needs;
- two **maintenance skills** that keep the setup aligned with its sources and with Claude Code.

An engine installs the configuration into your `~/.claude` or into a project, and keeps it up to date. It shows you a plan first, and it never overwrites your own files.

**It is for** people who already use Claude Code, and who want phases with a review at the end and deliberate model routing. It is a reference configuration, not an application: install what you need, and skip the rest.

[Quick start](#getting-started) · [Workflow](WORKFLOW.md) · [All documents](docs/README.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## The workflow

The workflow has five phases and three gates. The diagram shows phase names only, because the choice of a tool for each phase is a separate decision.

```mermaid
flowchart TD
    P1["Phase 1<br/>Brainstorm"] --> P2["Phase 2<br/>Specify"]
    P2 --> G1{{"Gate 1"}}
    G1 -- approved --> P3["Phase 3<br/>Plan"]
    G1 -. blocking finding .-> P2
    P3 --> G2{{"Gate 2"}}
    G2 -- approved --> P4["Phase 4<br/>Implement"]
    G2 -. blocking finding .-> P3
    P4 --> P5["Phase 5<br/>Review"]
    P5 --> G3{{"Gate 3"}}
    G3 -- approved --> DONE["Merge"]
    G3 -. blocking finding .-> P4
```

Every gate is two reviews in sequence: a reviewer subagent with a fresh context window, then your approval. A blocking finding sends the work back one phase, never forward.

**[WORKFLOW.md](WORKFLOW.md)** gives the goal, the exit criterion and the artifact of every phase, and six worked routes, from a one-line change to a multi-session map.

## The five ideas behind it

1. **Designed, not accumulated.** Many setups grow by one plugin install after another. This one comes from an explicit audit: an inventory, an evidence report for each skill, a weighted comparison, a conflict matrix and a migration plan. The method is a prompt that you can run yourself: [`prompts/5_AnalyzeSkills.md`](prompts/5_AnalyzeSkills.md).
2. **Thin skills, thick context.** Judge a skill by the value it gives for the context it loads. The description of every skill that the model may start is in the context window in *every* turn, also in every subagent. So install few skills and keep them small. The real knowledge grows in the documents that the workflow produces: the spec, the plan and the review reports.
3. **Phases are durable, tools are not.** The artifact and the exit criterion define a phase; the tool does not. A change of tool changes nothing in the workflow. An agent can tell you that a spec contradicts itself. It cannot tell you that the feature is not worth building, so each gate also needs you.
4. **Model routing on purpose.** Everyday work runs at the default tier. The strongest models do the work where judgement has the most value: architecture and the reviews. All model references are aliases (`fable`, `opus`, `sonnet`, `haiku`), never versioned IDs, so a model update does not break the configuration.
5. **The harness maintains itself.** `model-config-sync` checks the model routing against the current official docs. `skills-resync` updates the installed skills, agents and rules from their sources, and keeps your local edits.

## What's inside

```mermaid
flowchart LR
    subgraph installed["Installed into a target"]
        A["agents/<br/>4 subagents"]
        R["rules/<br/>1 rule"]
        S["skills/<br/>2 maintenance skills"]
    end
    subgraph tooling["How it gets there"]
        ST["starters/<br/>the lists of rows"]
        E["the engine<br/>in skills/skills-resync"]
    end
    subgraph reading["What you read"]
        W["WORKFLOW.md<br/>and workflow/"]
        D["docs/"]
        P["prompts/"]
    end
    ST --> E --> installed
    W -. "the gates run on" .-> A
    P -. "designed" .-> installed
```

| Path | What it holds |
|---|---|
| [`WORKFLOW.md`](WORKFLOW.md), [`workflow/`](workflow/) | the phases, the gates and the routes; the catalogue of tools, a playbook for writing and reviewing, and one runbook |
| [`agents/`](agents/README.md) | the four subagents |
| [`rules/`](rules/effort-escalation.md) | one rule: Claude may suggest a higher reasoning effort, and only you set it |
| [`skills/`](skills/README.md) | the two maintenance skills, with the engine in `skills-resync/scripts/` |
| [`starters/`](starters/harness/manifest.tsv) | `harness/`, the rows to install; `author/`, the fleet of the author, with 14 local edits as patches; the [third-party notices](starters/THIRD-PARTY-NOTICES.md) |
| [`prompts/`](prompts/) | the five meta-prompts that designed and audited this configuration |
| [`docs/`](docs/README.md) | the guides, the glossary, the specification of the engine and its decision records |
| `tests/`, `build_release.py`, `licenses.tsv`, `licenses/` | the build of a release and its checks: see [CONTRIBUTING.md](CONTRIBUTING.md) |

### Subagents

| Agent | Model | Runs | What it does |
|---|---|---|---|
| `architect` | `fable` | — | Designs the architecture before any plan is written, and names the alternatives that it rejected. |
| `spec-reviewer` | `opus` | Gate 1 | Reviews the spec for correctness, architecture, security and maintainability. |
| `implementation-plan-reviewer` | `opus` | Gate 2 | Reviews the plan against the real codebase: it opens the files that the plan names. |
| `code-reviewer` | `opus` | Gate 3 | Reviews the diff, the most severe findings first, each with a `file:line`. |

Only `code-reviewer` has `Bash`, to collect its own `git diff`. The other three are read-only. [agents/README.md](agents/README.md) has the full detail.

### Skills

| Skill | What it does |
|---|---|
| [`skills-resync`](skills/skills-resync/SKILL.md) | Installs and updates the skills, agents and rules of one target, and replays your local edits onto each new copy. |
| [`model-config-sync`](skills/model-config-sync/SKILL.md) | Checks your model routing against the current official docs, then proposes changes. |

You start both by name; the model never does.

These two skills maintain the setup. The skills that **do the work**, such as `interview-me` or `writing-plans`, come from other repositories and do not ship here. [skills/README.md](skills/README.md) lists them with their sources, and explains how to get them and what was left out.

### Prompts

The prompts record the design **as it was requested**, not the result, so nobody edits them to match later decisions. Run them against your own `~/.claude` to get a setup that fits your workflow. [`2_ImproveClaudeCodeConfiguration.md`](prompts/2_ImproveClaudeCodeConfiguration.md) holds the requirements behind the model routing, and prompts 1 and 3 are the requests that started the chain. Start with [`4_ImproveClaudeCodeHarness.md`](prompts/4_ImproveClaudeCodeHarness.md), which audits a whole harness, or [`5_AnalyzeSkills.md`](prompts/5_AnalyzeSkills.md), which redesigns one.

## Getting started

You need Claude Code, Python 3.8+ and git 2.30+, on Windows, Linux or macOS. These commands install the harness into `~/.claude`, for every session.

Choose a starter:

| Starter | What it installs | It is for |
|---|---|---|
| [`starters/harness`](starters/harness/manifest.tsv) | 7 rows: the four subagents, the rule and the two maintenance skills | you want the harness, and you pick your own skills |
| [`starters/author`](starters/author/manifest.tsv) | 52 rows: the 45 third-party rows of the fleet of the author, 14 of them with a local edit as a patch, and the harness rows | you want the fleet of the author, with the fixes that keep its skills aligned |

If you have an install of v1.x, read [Upgrade from v1.x](docs/UPGRADE-FROM-V1.md) instead.

POSIX shell:

```bash
git clone https://github.com/StefanoZaghi1987/ClaudeHarness.git ~/claude-harness
engine=~/claude-harness/skills/skills-resync/scripts/resync.sh
starter=~/claude-harness/starters/harness   # or starters/author
sh "$engine" --init --target user --from "$starter"
sh "$engine" --refresh --target user
sh "$engine" --plan --install --target user
```

PowerShell:

```powershell
git clone https://github.com/StefanoZaghi1987/ClaudeHarness.git "$HOME\claude-harness"
$engine = "$HOME\claude-harness\skills\skills-resync\scripts\resync.cmd"
$starter = "$HOME\claude-harness\starters\harness"   # or starters\author
& $engine --init --target user --from $starter
& $engine --refresh --target user
& $engine --plan --install --target user
```

Until here, the engine wrote only `~/.claude/fleet/` and its cache outside `~/.claude`. Read the plan. A file of yours at the place of a row reads `conflict`, and the engine does not touch it. Then apply the plan with the id that it ends with:

```bash
sh "$engine" --apply --install --plan-id <id> --target user
```

```powershell
& $engine --apply --install --plan-id <id> --target user
```

An install gives the commits that the starter was tested with; upstream may have moved since. One more plan, in update mode, takes the newest commit of every row. It is a choice: the harness works at the tested commits too, and `/skills-resync` offers this plan after an install.

```bash
sh "$engine" --refresh --target user
sh "$engine" --plan --target user
sh "$engine" --apply --plan-id <id> --target user
```

Start a new Claude Code session. The four subagents are available by name, and `/skills-resync` updates the harness from then on.

[docs/INSTALL.md](docs/INSTALL.md) has the rest: the release zip with its checksum, the install into a project or a container, the model routing in `settings.json`, a new release, a new computer, the removal, and the common problems.

## Questions

**Does it change my existing files?** No. A file of yours at the place of a row is a `conflict`, and the plan holds that row. The engine never writes `settings.json` or `CLAUDE.md`.

**Can I install only a part?** Yes. Delete the rows that you do not want from `~/.claude/fleet/manifest.tsv`, then run `--refresh` and `--plan --install` again.

**Can I edit what I installed?** Yes. `--snapshot <name>` saves your edit as a patch, and each update replays it. See [Local edits](docs/ENGINE.md#local-edits).

**What if my patch no longer fits?** The plan holds the row as `patch-rejects` and names the files. `--diff <name> --incoming` shows the merge with its markers. `--plan --no-patch <name>` and `--apply --plan-id <id> --no-patch <name>` take the row without the edit; edit the new copy, then `--snapshot <name>`.

**Is it a Claude Code plugin?** No. The engine installs plain files, so you can read, edit and version them. [ADR-011](docs/decisions/ADR-011-packaging-and-distribution.md) gives the reasons.

**Does it work on claude.ai?** No. Both skills manage local files of Claude Code, which claude.ai cannot reach. For skills that also run there, see [ClaudeSkills](https://github.com/StefanoZaghi1987/ClaudeSkills).

**Can I trust it?** A skill is a prompt that the model obeys, so read [SECURITY.md](SECURITY.md) before you install this or any other one.

## Contributing

Issues and pull requests are welcome: [CONTRIBUTING.md](CONTRIBUTING.md) says how. Report a security problem in private, as [SECURITY.md](SECURITY.md#reporting-a-vulnerability) says.

## License

[Apache License 2.0](LICENSE). The starters name third-party repositories and carry patches with parts of their text: [the notices](starters/THIRD-PARTY-NOTICES.md) list each one with its license.
