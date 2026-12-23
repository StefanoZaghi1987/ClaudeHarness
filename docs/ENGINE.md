# The engine: `skills-resync`

A vendored skill receives no updates from its plugin or marketplace. The engine of the skill [`skills-resync`](../skills/skills-resync/SKILL.md) updates it from its source, and keeps your local edits. It does the same for agents, rules and shared directories.

In Claude Code, start `/skills-resync`: the skill runs the engine, explains the plan, and asks once before the first write of the plan. You can also run each command yourself.

This page explains the model and lists the commands. [Install](INSTALL.md) has the step-by-step installs, and [the specification](SPEC-fleet-targets.md) has every rule.

## Contents

- [From a source to a target](#from-a-source-to-a-target)
- [The files of `fleet/`](#the-files-of-fleet)
- [States](#states)
- [Plan and apply](#plan-and-apply)
- [When an apply fails](#when-an-apply-fails)
- [Local edits](#local-edits)
- [Kinds of target](#kinds-of-target)
- [Commands](#commands)
- [Requirements](#requirements)

## From a source to a target

A **target** is a directory shaped like `.claude`. It holds a **fleet**: skills, agents, rules and shared directories. Each of them is one **row**.

```mermaid
flowchart LR
    SRC["Source repositories<br/>on git"] -->|"--refresh"| CACHE["Cache<br/>outside the target"]
    MAN["manifest.tsv<br/>the rows you want"] --> PLAN["--plan<br/>computes the writes"]
    LOCK["lock.tsv<br/>the installed commits"] --> PLAN
    PATCH["patches/<br/>your saved edits"] --> PLAN
    CACHE --> PLAN
    PLAN -->|"you approve the plan id"| APPLY["--apply"]
    APPLY --> ROWS["skills/ agents/ rules/<br/>what Claude Code loads"]
    APPLY -->|"records the commit"| LOCK
```

Only `--refresh` and `--migrate` use the network. Every other command reads the cache. The engine never reads or writes the plugin state of Claude Code.

`--target` names the target. Without it, an installed engine manages the target that it is installed in. Every other engine refuses a command that works on a target, unless you give `--target` or `--all`.

## The files of `fleet/`

Everything that the engine knows about a target is in the `fleet/` directory of that target:

| File | What it holds | Who writes it |
|---|---|---|
| `manifest.tsv` | the rows you want | you |
| `marketplaces.tsv` | the git URL of each marketplace that a row names | you |
| `lock.tsv` | the source, commit and tree hash of each row | the engine |
| `patches/<name>.patch` | your saved edits to a row | `--snapshot` |
| `RULINGS.md` | the reasons for your edits and regimes | you |

Claude Code does not read `fleet/`, so it takes nothing from the context window.

**A manifest row** has four columns and an optional fifth, separated by tabs:

| Column | Meaning | Example |
|---|---|---|
| name | the name of the row | `interview-me` |
| source | `plugin@marketplace`, or `git+<repository>@<ref>` | `git+github.com/humanlayer/skills@main` |
| path | the place of the row in the source | `skills/interview-me` |
| destination | the place in the target; `-` means `skills/<name>` | `agents/architect.md` |
| regime | `upstream` (the default), `slash` or `auto` | `slash` |

`slash` means that only you can start the skill, `auto` means that the model may start it, and `upstream` keeps what the source ships. [`starters/author/manifest.tsv`](../starters/author/manifest.tsv) is a full example.

The manifest says what you want, and the lock says what is installed. A source that moves changes nothing in the target until you apply a plan.

## States

`--check` compares each row with its locked commit and with the newest commit of its source, and gives it one state. Each state belongs to one group, and the group says what to do:

| Group | Meaning | States | What to do |
|---|---|---|---|
| OK | The copy is the locked version, with or without your saved edits. | `identical`, `local-only` | nothing |
| REVIEW | The copy has edits that no patch holds, or the patch does not fit. | `unsnapshotted`, `patch-stale`, `patch-rejects` | look at `--diff <name>`, then decide |
| UPDATE | A plan can bring the row up to date. | `update-available`, `regime-drift`, `adoptable`, `moved`, `renamed`, `orphaned` | `--plan`, then `--apply` |
| INSTALL | The row has no copy in the target. | `not-installed`, `missing` | the same, with `--install` |
| BLOCKED | The engine cannot continue safely with this row. | `conflict`, `unreachable-commit`, `lock-mismatch`, `unsafe-upstream`, `kind-mismatch`, `regime-invalid`, `upstream-missing`, `unsupported-source` | read the reason that `--check` prints |
| REFRESH | The cache lacks something. | `refresh-needed` | `--refresh` |

This diagram shows the usual life of a row:

```mermaid
stateDiagram-v2
    state "not-installed" as NI
    state "identical" as ID
    state "update-available" as UA
    state "unsnapshotted" as UN
    state "local-only" as LO
    state "patch-rejects" as PR
    [*] --> NI: you add the row
    NI --> ID: apply an install plan
    ID --> UA: the source has a new version
    UA --> ID: apply a plan
    ID --> UN: you edit the copy
    UN --> LO: --snapshot
    LO --> UA: the source has a new version
    UA --> LO: apply a plan, the patch is replayed
    LO --> PR: the new version does not take the patch
```

[Section 6 of the specification](SPEC-fleet-targets.md#6-row-states) defines each state.

`--check` also lists two things that no row covers: `UNMAPPED` names the skills, agents and rules that the manifest does not have, and the orphaned patches are patch files without a row. The engine never removes either.

## Plan and apply

`--plan` computes the exact writes and gives them a **plan id**. `--apply --plan-id <id>` computes the plan again, and writes only when the id is the same. So a change after your approval stops the run.

```mermaid
sequenceDiagram
    actor You
    participant Engine
    participant Target
    You->>Engine: --plan
    Engine->>Target: read the rows and fleet/
    Engine-->>You: the table and the plan id
    You->>Engine: --apply --plan-id ID
    Engine->>Target: read again, compute the plan again
    alt the id is different
        Engine-->>You: the plan changed, nothing is written
    else the id is the same
        loop each row
            Engine->>Engine: build the new copy, replay the patch, set the regime
            Engine->>Target: move the old copy aside, put the new copy in
            Engine->>Target: compare byte for byte, record the commit
        end
        Engine-->>You: the result of each row
    end
```

- **The mode is part of the plan.** Without `--install`, a plan changes only rows that have a copy. With `--install`, it also creates the missing ones. Give `--install` to both commands or to neither.
- **A part of the plan.** Row names after `--apply` select the rows to write.
- **Held rows.** The plan names each row that needs a person, with the reason, and never writes it.
- **The table names the risks.** `new`, `patch`, `regime`, `self` (the engine itself), `removes-files`, `source-change`, `off-ref`, `local-source` and `moves`. [Section 8 of the specification](SPEC-fleet-targets.md#8-the-plan) explains each one.
- **One place.** The id includes the path of the target. Make the plan and apply it in the same environment.

## When an apply fails

When a step of a row fails, the engine puts the previous copy back and goes on with the next row. `--apply` then exits with 1.

The engine never deletes a copy that it could not put back. It keeps the copy in `fleet/.kept-<random>/`, prints what to do with it, and blocks every plan of that target until you resolve it. `--clean` lists the kept copies and never removes them.

One target takes one writing command at a time. A second one stops with `apply lock is held`, and says what to check. The engine never breaks a lock by itself.

## Local edits

1. Edit the installed copy.
2. `--diff <name>` shows your edits.
3. `--snapshot <name>` saves them as `fleet/patches/<name>.patch`. The row is then `local-only`.
4. Write the reason into `fleet/RULINGS.md`, so you know later whether the edit is still necessary.

Each later plan replays the patch onto the new version. When the new version changed the same lines, the row is `patch-rejects` and the plan holds it. Then decide with `--diff <name>` whether you still want the edit.

The regime is not an edit. Set it in the fifth column of the manifest.

## Kinds of target

- **User target.** `~/.claude` holds the fleet that every session on the computer loads. Add your own rows to `fleet/manifest.tsv`.
- **Project target.** `<project>/.claude` holds the fleet of one project, and git versions it with the project. Without `--target`, the engine in the project writes only to that project.
- **Container.** A container that mounts a project uses the engine of that project. The durable state is in the project folder, and the container holds only a cache. [Install](INSTALL.md#run-the-engine-in-a-container) has the commands.
- **Kit.** Any folder can be a target, also one that no session loads. Its `fleet/` then serves as a starter: `--init --from <kit>/fleet` gives a project the same rows, commits, patches and rulings. `--init` refuses a starter whose files are symbolic links or junctions.

Two targets are separate and can hold the same row at different commits. For a project, `--check` reports each name that the user target has too, with both commits and with the copy that Claude Code uses: the user copy of a skill, the project copy of an agent, and both copies of a rule.

`--refresh`, `--status`, `--check` and `--plan` take `--all` to visit every known target. `--apply` always writes to one.

## Commands

```bash
engine=~/.claude/skills/skills-resync/scripts/resync.sh
```

In PowerShell, use the other launcher and `& $engine` in place of `sh "$engine"`:

```powershell
$engine = "$HOME\.claude\skills\skills-resync\scripts\resync.cmd"
```

The command comes first, and the options follow it. `--help` prints all of them.

```bash
# See
sh "$engine" --refresh                      # fetch every source, resolve every row
sh "$engine" --status                       # print the source, commit and state of each row
sh "$engine" --check                        # report the states, the blockers and the unmanaged files
sh "$engine" --diff <name>                  # show your edits (--incoming: what the plan writes)
sh "$engine" --lint                         # report dangling paths and unreachable dispatches

# Change
sh "$engine" --plan                         # compute the plan (--install: also the rows with no copy)
sh "$engine" --apply --plan-id <id>         # write the plan with this id
sh "$engine" --snapshot <name>              # save your edits of a row as its patch
sh "$engine" --adopt <name> --at <commit>   # record the commit that an existing copy comes from
sh "$engine" --drop-commit <name>           # mark the locked commit of a row as unknown

# Set up
sh "$engine" --init --target <target> --from <starter>   # make a directory a target
sh "$engine" --targets                      # list the known targets of this computer
sh "$engine" --forget <path>                # remove a target from that list

# Maintain
sh "$engine" --verify-engine                # check the engine of the target without running it
sh "$engine" --clean --dry-run              # list what --clean removes: leftovers and unused cache
sh "$engine" --hash <path>                  # print the tree hash of a directory or a file
sh "$engine" --self-test                    # run the fixtures in a scratch directory
```

`--migrate` converts an install of v1.x: see [Upgrade from v1.x](UPGRADE-FROM-V1.md).

A command exits with 0 on success, with 1 on a refusal or a failure, and with 2 on wrong usage. When `--refresh` exits with 1, it names each row that it could not resolve. The plan holds those rows and takes the others.

## Requirements

- Python 3.8 or later (`python3`, `python` or `py -3`) and git 2.30 or later on PATH, and nothing else. macOS needs no GNU tools.
- Windows, Linux or macOS. Two launchers find Python and start the same engine: `resync.sh` for a POSIX shell, `resync.cmd` for cmd and PowerShell.
- Network access to the sources for `--refresh`.

The cache is in `%LOCALAPPDATA%\skills-resync` on Windows, in `~/Library/Caches/skills-resync` on macOS, and in `$XDG_CACHE_HOME/skills-resync` or `~/.cache/skills-resync` on Linux. `SKILLS_RESYNC_CACHE` names another place.

Run `--self-test` once on a new machine. It works in a scratch directory and never touches your real setup. On Windows and macOS it can take many minutes.
