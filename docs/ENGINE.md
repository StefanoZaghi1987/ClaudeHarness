# The engine: `skills-resync`

A vendored skill receives no updates from its plugin or marketplace. The engine of the skill [`skills-resync`](../skills/skills-resync/SKILL.md) updates it from its source, and keeps your local edits. It does the same for agents, rules and shared directories.

In Claude Code, start `/skills-resync`: the skill runs the engine, explains the plan, and asks once before the first write of the plan. You can also run each command yourself.

This page has two parts: this guide, which explains the model and lists the commands, and [the specification](#the-specification), sections 1 to 18, which has every rule. [Install](INSTALL.md) has the step-by-step installs.

## Contents

The guide:

- [From a source to a target](#from-a-source-to-a-target)
- [The files of `fleet/`](#the-files-of-fleet)
- [States](#states)
- [Plan and apply](#plan-and-apply)
- [When an apply fails](#when-an-apply-fails)
- [Local edits](#local-edits)
- [Kinds of target](#kinds-of-target)
- [Commands](#commands)
- [Requirements](#requirements)

The specification:

1. [Terms](#1-terms)
2. [Overview](#2-overview)
3. [The target and its state directory](#3-the-target-and-its-state-directory)
4. [Choosing a target](#4-choosing-a-target)
5. [Upstream sources, the cache and trust](#5-upstream-sources-the-cache-and-trust)
6. [Row states](#6-row-states)
7. [Commands](#7-commands)
8. [The plan](#8-the-plan)
9. [Apply](#9-apply)
10. [Install from nothing](#10-install-from-nothing)
11. [Several targets](#11-several-targets)
12. [Concurrency and the work area](#12-concurrency-and-the-work-area)
13. [The engine and its portability rules](#13-the-engine-and-its-portability-rules)
14. [The skill procedure](#14-the-skill-procedure)
15. [Distribution of the harness](#15-distribution-of-the-harness)
16. [The project door](#16-the-project-door)
17. [Migration from the inventory layout](#17-migration-from-the-inventory-layout)
18. [Test matrix](#18-test-matrix)

[To be confirmed](#to-be-confirmed) holds the open questions of the specification.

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

`slash` means that only you can start the skill, `auto` means that the model may start it, and `upstream` keeps what the source ships. The repository ships two starters: [`starters/author/manifest.tsv`](../starters/author/manifest.tsv) is the fleet of the author, and `starters/harness/manifest.tsv` is the seven rows of the harness.

The manifest says what you want, and the lock says what is installed. A source that moves changes nothing in the target until you apply a plan.

## States

`--check` compares each row with its locked commit and with the newest commit of its source, and gives it one state. Each state belongs to one group, and the group says what to do:

| Group | Meaning | States | What to do |
|---|---|---|---|
| OK | The copy is the locked version, with or without your saved edits. | `identical`, `local-only` | nothing |
| REVIEW | The copy has edits that no patch holds, or the patch neither replays nor merges. | `unsnapshotted`, `patch-stale`, `patch-rejects` | look at `--diff <name>`, then decide |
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
    UA --> LO: apply a plan, the patch is replayed or merged
    LO --> PR: the patch neither replays nor merges
```

[Section 6](#6-row-states) defines each state.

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
- **The table names the risks.** `new`, `patch`, `patch-drop`, `regime`, `self` (the engine itself), `removes-files`, `source-change`, `off-ref`, `local-source` and `moves`. [Section 8](#8-the-plan) explains each one.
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

Each later plan replays the patch onto the new version. When the replay fails, the engine merges the patch as a three-way merge, per file. A row whose patch neither replays nor merges is `patch-rejects`, and the plan holds it. Then decide with `--diff <name>` whether you still want the edit.

### Rework a patch that rejects

Three steps take a held row further:

1. `--diff <name> --incoming` shows the best effort of the merge, conflict markers included.
2. `--plan [--no-patch <name>…]` and `--apply --plan-id <id> [--no-patch <name>…]` move the row without its edit, and set the patch aside as `fleet/patches/<name>.patch.rejected`.
3. Make the edit again by hand, by the ruling, and `--snapshot <name>` writes the patch again and removes that file.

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
sh "$engine" --diff <name>                  # show your edits (--incoming: what the plan writes, a held patch-rejects row included)
sh "$engine" --lint                         # report dangling paths and unreachable dispatches

# Change
sh "$engine" --plan [--no-patch <name>…]                  # compute the plan (--install: also the rows with no copy)
sh "$engine" --apply --plan-id <id> [--no-patch <name>…]  # write the plan with this id
sh "$engine" --snapshot <name>                            # save your edits of a row as its patch
sh "$engine" --adopt <name> --at <commit>                 # record the commit that an existing copy comes from
sh "$engine" --drop-commit <name>                         # mark the locked commit of a row as unknown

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

# The specification

This spec describes how `skills-resync` manages a fleet of vendored files in any place where
Claude Code reads them: the user's `~/.claude`, a project's `.claude`, a kit folder that other
projects copy, or a project that a container mounts. It covers issues #3 (targets and install from
nothing), #5 (a plan bound to the approval), #4 (update channel, version stamp, attribution) and
#6 (the project door). The decisions behind it are recorded in
[`docs/decisions/`](decisions/): ADR-001, ADR-002 and ADR-005 to ADR-020. ADR-012 supersedes
ADR-003, ADR-013 supersedes ADR-004, ADR-016 supersedes one item of ADR-011, and ADR-018
supersedes one consequence of ADR-001.

## Contents

1. [Terms](#1-terms)
2. [Overview](#2-overview)
3. [The target and its state directory](#3-the-target-and-its-state-directory)
4. [Choosing a target](#4-choosing-a-target)
5. [Upstream sources, the cache and trust](#5-upstream-sources-the-cache-and-trust)
6. [Row states](#6-row-states)
7. [Commands](#7-commands)
8. [The plan](#8-the-plan)
9. [Apply](#9-apply)
10. [Install from nothing](#10-install-from-nothing)
11. [Several targets](#11-several-targets)
12. [Concurrency and the work area](#12-concurrency-and-the-work-area)
13. [The engine and its portability rules](#13-the-engine-and-its-portability-rules)
14. [The skill procedure](#14-the-skill-procedure)
15. [Distribution of the harness](#15-distribution-of-the-harness)
16. [The project door](#16-the-project-door)
17. [Migration from the inventory layout](#17-migration-from-the-inventory-layout)
18. [Test matrix](#18-test-matrix)
19. [To be confirmed](#to-be-confirmed)

## 1. Terms

| Term | Meaning |
|---|---|
| **fleet** | The set of files that the engine keeps in step with their upstreams in one target: skills, shared trees such as `references/`, agents, rules. |
| **row** | One entry of a fleet: one directory or one file, copied from one place in one upstream repository. |
| **directory row**, **file row** | A row whose upstream path is a directory, or a single file. |
| **target** | A root directory shaped like `.claude` that holds a fleet. A directory is a target when `fleet/manifest.tsv` exists in it. Examples: `~/.claude`, `<project>/.claude`, a kit folder, `/project/.claude` in a container. |
| **container directory** | `skills/`, `agents/` or `rules/` in a target root: a directory that holds rows, and is never a row itself. |
| **user target** | `$CLAUDE_CONFIG_DIR`, or `~/.claude` when that is unset. |
| **state directory** | `fleet/`, inside the target root. It holds everything the engine needs to know about the target. |
| **manifest** | `fleet/manifest.tsv`: the rows you want. You write it. |
| **lock** | `fleet/lock.tsv`: the upstream version of each row of the target. Only the engine writes it. It is the version stamp of the target. |
| **upstream** | The repository, commit and path a row is copied from. |
| **source** | The repository that the manifest and the marketplace table resolve a row to (section 5.1), and the ref they name in it. |
| **newest upstream** | The commit of the source's ref that the last `--refresh` found, and the row's tree at that commit. |
| **locked commit**, **locked tree** | The commit in a row's lock line, and the tree at that commit and at the lock line's path. |
| **on-ref** | A commit is on-ref when it is in the history of the source's ref. |
| **regime** | Whether the model may start a skill by itself. `slash` means `disable-model-invocation: true` in the frontmatter; `auto` means the flag is absent. |
| **patch** | `fleet/patches/<row>.patch`: your local edits to a row, which the engine replays onto each new copy. |
| **plan** | The exact list of writes that `--apply` will make in one target, as data. |
| **plan id** | A short hash of the plan. `--apply` writes only when the plan it computes has the id you approved. |
| **install mode** | The plan mode that also creates rows that are not in the target. |
| **update mode** | The default plan mode. It changes only rows that exist. |
| **kept copy** | A directory of the kinds that section 12 lists. It can hold the only copy of something from before an engine run, so the engine never deletes it, and every plan lists it as a blocker. |
| **engine** | `skills-resync/scripts/resync.py`, started through a launcher. |
| **cache** | The engine's own store of source repositories, outside every target. You can delete it at any time. |

## 2. Overview

Each target holds its own fleet. The manifest declares the rows, their sources and their regimes.
The engine fetches every source into its cache, compares each row in the target with its locked
tree and its newest upstream, and gives each row a state. From those states it computes a plan:
the exact writes, with a hash that identifies them. The skill procedure shows the plan and asks
once. `--apply` computes the plan again and writes only when the hash is the one you approved.
After each row it writes, the engine records the row's commit in the lock.

The same engine installs a fleet into an empty target, updates an existing one, and updates
itself. ClaudeHarness is one of its sources (ADR-001), so the harness's agents, rule and skills are
rows too. The engine needs Python 3.8 or later and git 2.30 or later. It never reads or writes
Claude Code plugin state.

## 3. The target and its state directory

### 3.1 Layout

```
<target root>/                 for example ~/.claude, <project>/.claude, /project/.claude
├── skills/<row>/              directory rows (the default destination)
├── references/                a shared tree
├── agents/<row>.md            file rows
├── rules/<row>.md             file rows
├── .fleet-lock/               the apply lock, only while a command runs (section 12)
└── fleet/                     the state directory
    ├── manifest.tsv           the rows you want                         (you write it)
    ├── marketplaces.tsv       marketplace name -> git URL                (you write it)
    ├── lock.tsv               the upstream version of each row           (the engine writes it)
    ├── patches/<row>.patch    your protected local edits                 (--snapshot writes it)
    ├── RULINGS.md             why each protected edit and regime exists   (you write it)
    ├── legacy/                after a migration: the inventory engine's directory
    ├── .gitignore             the engine's temporary entries and legacy/  (the engine writes it)
    └── .gitattributes         `* -text`, so git never changes line ends   (the engine writes it)
```

Claude Code does not read `fleet/`, so nothing in it costs context. In a project, `fleet/` is
committed with the project. A container that mounts the project therefore has the manifest, the
lock and the patches as soon as it starts.

### 3.2 Rules for every file in `fleet/`

- The engine reads a file with LF or CRLF line ends, and writes LF only.
- Lines that start with `#` and empty lines are comments.
- `manifest.tsv` and `lock.tsv` start with the line `# format 1`. The engine refuses a file with a
  format number it does not know, and names the file.
- The engine rewrites a file through a temporary file and a rename.

### 3.3 `manifest.tsv`

Tab-separated:

| Column | Meaning | Example |
|---|---|---|
| `name` | Row name; unique in the manifest; also the patch file name | `interview-me` |
| `source` | `plugin@marketplace`, or `git+<repo>@<ref>` | `agent-skills@addy-agent-skills` |
| `path` | Path of the row inside the source's content root | `skills/interview-me` |
| `dest` | Destination relative to the target root. `-` means `skills/<name>`, and is allowed only for a directory row. | `-`, `references`, `agents/architect.md` |
| `regime` | Optional. `upstream` (keep what upstream ships, the default), `slash` or `auto` | `slash` |

The engine refuses the whole manifest when one of these rules fails, and names the line:

- `name` contains only `[A-Za-z0-9._-]`, does not end with `.`, and is not a Windows reserved name
  (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, with or without an extension). Two
  names that differ only in case are refused.
- `path` is relative. No segment is empty, `.` or `..`.
- `dest` is one of: `skills/<x>`, `agents/<x>.md`, `rules/<x>.md`, `references`, or
  `references/<x>…`. So `dest` is never the target root, never `fleet` or anything under it, never
  a container directory (`skills`, `agents`, `rules`), never a settings file, and never `hooks`.
- No segment of `dest` is empty, `.` or `..`, contains `\` or `:`, ends with `.` or a space, or is
  a Windows reserved name.
- The engine compares `dest` values without regard to case. No `dest` equals or contains another
  `dest`.

**Links.** A row's `dest` is never a symbolic link or a junction, in any target. The real path of
each `dest`'s parent must be inside the real path of the target root, with one exception: in the
user target, a container directory (`skills`, `agents`, `rules`) may be a link, when its real path
is on the same device as `fleet/`. In every other target, a container directory that is a link
makes the engine refuse the manifest. A committed link must not send writes out of a project.

Three rules depend on the upstream tree, so the engine checks them for each row and reports a
failure as a row state (section 6): the row kind against `dest` (`kind-mismatch`), the regime
(`regime-invalid`), and the safety of the upstream tree (`unsafe-upstream`).

### 3.4 `marketplaces.tsv`

`name <TAB> git URL [<TAB> ref]`. It maps each marketplace name used in the manifest to the
repository of its catalog. `ref` defaults to the repository's default branch.

### 3.5 `lock.tsv`

Written only by the engine:

`name <TAB> dest <TAB> repository URL <TAB> commit <TAB> path in the repository <TAB> tree hash`

- A line records the version that a row is pinned to. It does not mean that the row's content is
  present: a line whose `dest` is absent is the state `missing` (section 6). A starter's lock
  (section 15) gives lines to rows that are not installed yet.
- The URL in a lock line is a record in canonical form (section 5.1). The engine never fetches from
  it.
- `commit` is `-` only when the commit is unknown: after a migration that found no commit for a
  baseline (section 17), or after `--drop-commit`. The row's next update records the commit.
- The engine writes a row's lock line after it verifies the row, and before it discards the row's
  backup (section 9).

**The tree hash.** The engine walks the tree from its root. In each directory it takes the files
first, in the order of their names, then the subdirectories, in the order of their names, and walks
each subdirectory the same way. Names are ordered by Unicode code point. For each file it adds to
one SHA-256: the path relative to the root, with `/` as the separator, in UTF-8; one NUL byte; the
content; one NUL byte. A file is text when its first 8,000 bytes hold no NUL byte; each CRLF in a
text file becomes LF before it is added. The hash is the first 16 hex digits. Empty directories add
nothing. The ignored files of section 5.2 add nothing, except under the inventory hash rule of
section 17. For a file row, the hash is the hash of a tree with one entry, named by the upstream
file's base name.

### 3.6 Patches and rulings

- `fleet/patches/<name>.patch` is a unified diff with paths `a/<file>` and `b/<file>`, relative
  to the row. For a file row, `<file>` is the upstream file's base name.
- `--snapshot` writes a patch, and so does the apply of an item whose patch merges (step 6.7 of
  §9). `--snapshot` computes the patch against the locked tree, and keeps the patch only after a
  replay onto that tree gives the live copy. It refuses when the locked tree is
  not in the cache, or when the lock's commit is `-`.
- A patch never contains the regime line. The regime is the manifest's job (section 3.7).
- **The replay of a patch (ADR-017).** `--apply` first replays the patch onto the new copy with
  `git apply`. When that fails, the locked tree is known, and the tree the item would write is
  another tree than the locked one, the engine merges the patch as a three-way merge, per file:
  an update, or an install at the newest whose locked commit is off-ref. The three sides, folded
  to LF before the merge (`git apply` under `core.autocrlf=true` writes CRLF): the locked tree,
  the locked tree with the patch replayed, and the tree the item would write. Per file:
  - the patched file when only the patch changed it, the newest file when only upstream changed
    it, and the same file when both sides made the same change, an addition or a deletion
    included;
  - three different contents go to `git merge-file -p --diff3`. Changes that are apart merge. A
    change on a line next to an edited line is a conflict, and so is the same line edited on both
    sides;
  - a file that both sides add with another content, a binary file changed on both sides, and a
    file deleted on one side and changed on the other, are conflicts: no content merge runs for
    them;
  - after a content merge, the file takes the executable bit of upstream when upstream changed it,
    and the bit of the patch otherwise;
  - a conflict leaves the best effort: the file with the conflict markers of git where lines
    meet, and the patched file where no merge is possible.
  Where the tree under the patch is the one it was written against, `git apply` stays the tool:
  `--snapshot`, the check of the live copy, and adoption. ADR-017 records the tree merge
  (`git merge-tree`) as the rejected alternative: the merge is per file.
- `fleet/RULINGS.md` holds the rulings of this target: the protected edits (the L-flags) and the
  reason for each declared regime. The generic `SKILL.md` holds none of them.

### 3.7 The regime

- **Test.** A skill is `slash` when its frontmatter has the line `disable-model-invocation:`
  with the value `true` (any case, quotes allowed). Lines outside the frontmatter do not count.
- **Write.** To make a skill `slash`, the engine adds `disable-model-invocation: true` as the last
  line of the frontmatter. To make it `auto`, it removes every frontmatter line that the test
  matches.
- **Frontmatter required.** A row with regime `slash` or `auto` whose `SKILL.md` has no
  frontmatter is `regime-invalid`.
- **Comparisons.** Every content comparison and every patch ignores the regime line. The engine
  compares the regime separately.

## 4. Choosing a target

1. `--target <path>` names a target root. A relative path is made absolute against the working
   directory.
2. `--target user` names the user target.
3. Without `--target`, the target is the root that holds the running engine, when the engine is at
   `<root>/skills/skills-resync/scripts/` and the root is a target.
4. Otherwise the engine refuses: `no target: pass --target <path> or --target user`.

The engine uses the canonical real path of the target: links resolved and, on a case-insensitive
filesystem, each segment in the case that the filesystem stores. When there is no home directory
and `CLAUDE_CONFIG_DIR` is unset, `--target user` is refused.

Every command first prints one line: `target: <real path> (<kind>)`. The kind is `user` when the
real path is the user target's real path, `project` when the root is named `.claude`, and `folder`
otherwise.

`--init`, `--migrate`, `--clean`, `--hash` and `--self-test` accept a directory that is not a target
yet. Every other command refuses it.

The engine does not read `SKILLS_DIR`. It reads `INVENTORY` and `PATCHES` only as defaults of
`--migrate` (section 17). When one of the three is set, every other command stops and prints what
replaced it. A value left in `settings.json` therefore cannot redirect a write.

`--init --from <starter directory>` makes a directory a target. It builds `fleet.new-<random>/`
with the starter's manifest, marketplace table, lock, patches and rulings, plus `.gitignore` and
`.gitattributes`, then renames it to `fleet/`. It refuses when `fleet/` exists. `--clean` removes a
`fleet.new-*` directory that an interrupted `--init` left.

## 5. Upstream sources, the cache and trust

### 5.1 Resolution

The engine resolves each row to three facts: a repository URL, a ref and a path.

- **`git+<repo>@<ref>`.** `<repo>` is a URL, a `host/path`, or an absolute local path. `<ref>` is
  a branch, a tag or a commit. The content root is the repository root.
- **`plugin@marketplace`.** The engine takes the marketplace URL from `marketplaces.tsv`, fetches
  the catalog repository, resolves its ref, and reads `.claude-plugin/marketplace.json` at that
  commit. It finds the entry for `plugin` and follows its `source`:

  | Catalog `source` | Content repository | Ref | Content root |
  |---|---|---|---|
  | a relative path string | the marketplace repository | the catalog commit | that path |
  | `{source: github, repo, ref?, sha?}` | `https://github.com/<repo>` | `sha`, else `ref`, else the default branch | repository root |
  | `{source: url, url, ref?, sha?}` | `url` | as above | repository root |
  | `{source: git-subdir, url, path, ref?, sha?}` | `url` | as above | `path` |
  | `npm`, `archive`, `command`, anything else | — | — | the row is `unsupported-source` |

  A `github` entry resolves to the repository it names, also when that is not the marketplace
  repository.

The row's path in the repository is the content root plus the manifest's `path`. Every path that
comes from a catalog (a relative source string, a `git-subdir` path) follows the rules for `path`
in section 3.3. A path that fails them makes the row `unsafe-upstream`.

**Canonical URL.** The engine compares, records and keys every repository URL in one form:

- `host/path` becomes `https://host/path`;
- `user@host:path` becomes `ssh://user@host/path`;
- the scheme and the host are in lower case;
- a trailing `/` and a trailing `.git` are removed;
- a local path becomes its canonical real path, with `/` as the separator.

**Transports.** The engine accepts `https`, `ssh`, and absolute local paths. It runs git with
`protocol.allow=never` and allows only those three. A row whose source is a local path has the
risk `local-source` in every plan.

### 5.2 Reading upstream content

The engine reads a tree from git objects (`git ls-tree -r -z` and `git cat-file --batch`). It never
uses `git archive` or `git checkout`, so no attribute of the upstream repository changes a byte.

A row is `unsafe-upstream` when a tree that the engine reads for it — the locked tree, the newest
tree, or a candidate for adoption — has:

- a symbolic link (mode `120000`) or a submodule (mode `160000`);
- a path segment that is `.`, `..` or `.git` (any case), contains `\` or `:`, ends with `.` or a
  space, or is a Windows reserved name;
- two paths that differ only in case.

The files `__pycache__/…`, `.DS_Store` and `Thumbs.db` are ignored on both sides: in the upstream
tree, in the live copy, in every tree hash and in every comparison.

### 5.3 The cache

- **Location.** `$SKILLS_RESYNC_CACHE` when set, else the platform's cache directory:
  - `%LOCALAPPDATA%\skills-resync` on Windows;
  - `~/Library/Caches/skills-resync` on macOS;
  - `$XDG_CACHE_HOME/skills-resync`, or `~/.cache/skills-resync`, on Linux.

  When none of these can be found (for example a container user with no home directory), the
  engine refuses: `no cache directory: set SKILLS_RESYNC_CACHE`.
- **Repositories.** `repos/<key>/` is a bare repository for one source. The key is the first 12 hex
  digits of the SHA-256 of the canonical URL. `--refresh` fetches all branches and tags of the
  source with their full history (`+refs/heads/*` and `+refs/tags/*`), with `--prune
  --prune-tags` and `transfer.fsckObjects=true`. The engine never fetches a commit by its id.
- **Fetch lock.** During a fetch, the engine holds `repos/<key>.lock`, created with exclusive
  create. A second process that finds it waits up to 60 seconds, then reports the row as a failed
  fetch.
- **Atomic entries.** git writes the refs only after all objects of a fetch are complete. A
  repository with no refs counts as absent, so an interrupted first fetch starts again.
- **Resolutions.** `--refresh` stores the newest upstream of every row of a target in
  `resolved/<key>.tsv`, where the key is the first 12 hex digits of the SHA-256 of the target's real
  path. The file also records the hashes of `manifest.tsv` and `marketplaces.tsv`. When either file
  changed, the stored resolution does not count, and every row is `refresh-needed`.
- **Definite and failed resolutions.** When the source answers that the repository, the ref or the
  path does not exist, `--refresh` stores that answer, and the row is `upstream-missing`. When a
  fetch fails for any other reason (network, authentication, a held fetch lock), it drops that
  row's resolution, and the row is `refresh-needed`. In both cases it names the row and the reason,
  goes on with the other rows, and exits `1`.
- **Known targets.** `targets.tsv` lists the targets of this machine (section 11).
- **Network.** Only `--refresh` and `--migrate` use the network. Every other command reads the
  cache, and reports `refresh-needed` when an object is missing.
- **Pruning.** `--clean` removes the repositories that no lock and no stored resolution of a known
  target refers to. The cache is disposable, so a wrong prune costs only a new fetch.

### 5.4 Trust in committed state (ADR-014)

In a project, the manifest, the marketplace table and the lock are committed files. The engine
checks the lock against the sources:

- **Content comes only from the source.** The engine fetches content only from the source URL. The
  URL in a lock line is never a fetch address.
- **A commit that no branch or tag contains is BLOCKED.** When the source's stored resolution
  counts, the cache holds every branch and tag of the source with its full history. A locked
  commit that is missing from the cache is then in none of them, and the row is
  `unreachable-commit`. This is the sign of a fork commit or of a rewritten history.
- **A changed source.** When the source URL differs from the URL in the lock line, the engine looks
  for the locked commit in the source. When the source has it, the other rules apply as usual.
  When it does not, the engine treats the commit as unknown (`-`). In both cases every item of
  the row has the risk `source-change`.
- **An off-ref commit is never installed.** An install of a row whose locked commit is not on-ref
  takes the newest upstream instead, with the risk `off-ref`. An update uses an off-ref commit
  only as the base of its comparison.
- **Every lock line is checked against its commit.** When the locked tree's hash differs from the
  hash in the lock line, the row is `lock-mismatch`.
- **Source changes are visible.** Every plan item shows its source and its commits. An item whose
  source URL differs from the URL in its lock line has the risk `source-change`.
- **A target's engine is checked before it runs.** `--verify-engine` (section 7) gives one exit
  code; the skill procedure runs a target's engine only after exit `0` (section 14).

**The trust boundary.** A project's own `.claude` content, its own procedure and its own engine
are trusted like the project, because Claude Code loads the project's skills and runs its hooks
anyway. These checks protect every install, and a user who has their own engine, from a lock that
names other content than the manifest's sources.

## 6. Row states

`--check` gives each row one state. A state has a stable code and belongs to one bucket.

| State | When | Bucket |
|---|---|---|
| `identical` | The live copy equals the locked tree, with the declared regime | OK |
| `local-only` | The live copy equals the locked tree plus the patch, with the declared regime | OK |
| `unsnapshotted` | The live copy differs from the locked tree, there is no patch, and the row is not `adoptable` | REVIEW |
| `patch-stale` | A patch exists, its replay onto the locked tree does not give the live copy, and the row is not `adoptable` | REVIEW |
| `patch-rejects` | The newest tree differs from the locked tree, and the patch neither replays onto the newest tree nor merges with it (section 3.6) | REVIEW |
| `update-available` | The newest tree differs from the locked tree | UPDATE |
| `regime-drift` | The content is in an OK state, the newest tree equals the locked tree, and the live regime differs from the declared regime | UPDATE |
| `adoptable` | The live copy matches the tree of an on-ref commit (see below), and the lock has no line for the row, or its line names another commit | UPDATE |
| `moved` | The lock line's `dest` differs from the manifest's `dest` (see below) | UPDATE |
| `renamed` | The row has no lock line, and an orphaned lock line has the row's `dest` | UPDATE |
| `orphaned` | A lock line that no row and no `renamed` row claims | UPDATE |
| `not-installed` | The row has no lock line, and its `dest` is absent | INSTALL |
| `missing` | The row has a lock line, and its `dest` is absent | INSTALL |
| `conflict` | Content is at `dest`, and the row is neither locked nor `adoptable` | BLOCKED |
| `unreachable-commit` | No branch or tag of the source contains the locked commit, and the lock line's URL is the source URL | BLOCKED |
| `lock-mismatch` | The locked tree's hash differs from the hash in the lock line | BLOCKED |
| `unsafe-upstream` | The upstream path or tree fails a rule of section 5.1 or 5.2 | BLOCKED |
| `kind-mismatch` | A tree that the engine reads for the row is a directory where `dest` is `agents/…` or `rules/…`, or a file where `dest` is `skills/<x>` | BLOCKED |
| `regime-invalid` | The row declares `slash` or `auto`, and its upstream is not a directory with a `SKILL.md` that has frontmatter | BLOCKED |
| `upstream-missing` | The source answered that the repository, ref or path does not exist | BLOCKED |
| `unsupported-source` | The catalog uses a source kind that the engine cannot fetch (section 5.1) | BLOCKED |
| `refresh-needed` | An object the check needs is not in the cache, or the stored resolution does not count | REFRESH |

**Adoptable.** The engine takes the live copy, removes the regime line, and reverses the patch when
a patch exists. When the result equals the row's tree at an on-ref commit, the row is `adoptable`
at that commit. The engine searches the history of the source's ref, newest commit first. Adoption
writes only the lock line; a later plan then shows any update. So content without a lock, a v1.x
installation, and a copy left by a stopped apply all come under management without a rewrite.

**Moved.** When the lock line's `dest` differs from the manifest's `dest`:

| Old `dest` | New `dest` | Result |
|---|---|---|
| present | absent | `moved`: the `move` action renames the row |
| absent | present, and it matches the locked tree plus the patch and the regime | `moved`: the `move` action writes only the lock line |
| present | present, and it matches the locked tree plus the patch and the regime | `moved`: the `move` action writes only the lock line; the old copy is then `UNMAPPED` |
| absent | absent | `missing` at the new `dest` |
| any | present, otherwise | `conflict` |

**`patch-rejects`.** The state holds only when the patch fails twice: the replay onto the newest
tree, and the three-way merge of section 3.6. The detail names the commit whose tree refuses the
patch, and the files that conflict: `the patch conflicts with <commit> in <files>` when the merge
reached a conflict. `the patch does not replay onto <commit>` when no merge was possible: the
locked commit is unknown, or the patch does not replay onto the locked tree either. A row whose
patch merges is `update-available`, and the item then replays the merged copy (section 9).

**Order of evaluation.** The engine tests these conditions in this order and gives the row the
first state that matches:

1. `refresh-needed` — except a locked commit that is missing under a resolution that counts, which
   is step 3;
2. `unsupported-source`, `unsafe-upstream`, `kind-mismatch`, `upstream-missing`, `regime-invalid`;
3. `unreachable-commit`, `lock-mismatch`;
4. presence: no lock line and `dest` absent → `not-installed`; no lock line and `dest` present →
   `renamed`, else `adoptable`, else `conflict`; a lock line whose `dest` differs → the table
   above; a lock line and `dest` absent → `missing`;
5. the live copy against the locked tree: when it does not match, `adoptable`, else `patch-stale`,
   else `unsnapshotted`;
6. the newest tree against the locked tree: `patch-rejects`, then `update-available`;
7. the regime: `regime-drift`;
8. `local-only` when a patch exists, else `identical`.

So a row with local edits that no patch holds is never in UPDATE. A row whose upstream moved and
whose regime also changed is `update-available`, and the update sets the declared regime. A
`regime-drift` row is never changed without approval: it is a plan item with the risk `regime`
(ADR-006).

**A lock line with commit `-`.** The locked tree cannot be read, so step 5 compares tree hashes.
The engine takes the live copy, reverses the patch when one exists, and computes the hash of the
result three times: as it is, with the regime line removed, and with the regime line added. The
live copy matches when one of the three equals the lock's hash. When the patch does not reverse,
or no hash matches, the row goes on to the rest of step 5.

**Unmanaged files.** `--check` lists as `UNMAPPED` every directory under `skills/` that holds a
`SKILL.md`, and every `.md` file under `agents/` and `rules/`, that no row's `dest` covers. It lists
as orphaned patches the patch files that no row names. The engine never removes either.

**Blockers.** A target that holds a kept copy (section 12) has a blocker. `--check` lists every
blocker before the rows.

## 7. Commands

Every command takes `--target`. Every command exits `0` on success, `1` on a refusal or failure,
and `2` on wrong usage.

| Command | What it does | Writes |
|---|---|---|
| `--status` | Prints the target, and each row's source, locked commit and state | nothing |
| `--refresh` | Resolves the newest upstream of every row, and fetches every source repository | cache only |
| `--check` | Gives each row its state (section 6), the blockers, the bucket lists, the regime summary and the shadowing report (section 11); when a `--no-patch` apply has set a patch aside, one line `rejected patches: <name>…` | nothing |
| `--plan [--install] [--no-patch <name>…] [--format text\|json]` | Computes the plan (section 8) | nothing |
| `--apply --plan-id <id> [--install] [--no-patch <name>…] [<name>…]` | Computes the plan again and applies it, or only the named items of it (section 9) | target, lock |
| `--diff <name> [--incoming]` | Shows the live copy against the locked tree; with `--incoming`, what the row's plan item would write, against what is there now (for an install, against an empty tree). A row held as `patch-rejects` has no item: with `--incoming`, the best effort of its merge, conflict markers included, and exit `0`; without a merge, the reason of the held row, and exit `1` | nothing |
| `--snapshot <name>…` | Writes the patch of each named row (section 3.6), and removes the `<name>.patch.rejected` file when it writes the patch | `fleet/patches/` |
| `--adopt <name> --at <commit>` | Writes the row's lock line at an on-ref commit that you name. The content stays; the row then shows its edits as `unsnapshotted`, which `--snapshot` keeps. | lock |
| `--drop-commit <name>…` | Sets the named rows' locked commit to `-` and keeps their lines | lock |
| `--verify-engine` | Checks the target's own engine without running it (section 5.4). It exits `0` when the target's `skills-resync` row is installed and not in BLOCKED or REFRESH, its live copy equals its locked tree with no patch and with the declared regime, its locked commit is on-ref, and, when the user target has a `skills-resync` row too, both rows have the same repository URL. A pending update does not count against it. Otherwise it exits `1` and prints the reason. | nothing |
| `--lint` | Reports paths that do not resolve and dispatches that cannot run, over the skills that a session loads (section 11) | nothing |
| `--clean [--dry-run]` | Removes the engine's own temporary entries, lists every kept copy, and prunes the cache | target leftovers, cache |
| `--init --from <dir>` | Makes a directory a target, from a starter (section 4) | `fleet/` |
| `--migrate …` | Converts an inventory installation (section 17) | `fleet/`, the old engine directory |
| `--targets`, `--forget <path>` | Lists the known targets; removes one from the list | cache |
| `--hash <path>` | Prints the tree hash of a directory or file | nothing |
| `--self-test` | Runs the fixtures in a scratch directory | nothing real |

`--no-patch <name>…` is an option of `--plan` and `--apply`. The option repeats, one name each.
It takes each named row without its patch: every row with a patch whose action is an `install` or
an `update` moves without the edit, and the apply renames the patch file to
`fleet/patches/<name>.patch.rejected`. A name that fails one of three rules refuses the whole
plan: `--no-patch: <name>: no row with this name in the manifest`, `--no-patch: <name> has no
patch`, `--no-patch: <name> is <state>, not an install or an update`. `--snapshot <name>` removes
that file when it writes the patch again; when the file cannot be removed, the row counts as
failed, the patch stays written, and the exit is `1`.

`--apply`, `--clean`, `--snapshot`, `--adopt`, `--drop-commit`, `--init` and `--migrate` hold the
apply lock (section 12) from start to end.

`--refresh`, `--check`, `--status` and `--plan` also take `--all`: they then run once for each
known target, one after another. `--apply` never takes `--all`.

## 8. The plan

`--plan` computes, without writing anything, the exact writes for one target in one mode:

- **update mode** (the default) takes the rows in UPDATE;
- **install mode** (`--install`) takes the rows in INSTALL and in UPDATE.

With `--format json`, it prints the plan as JSON. Keys and codes are stable English identifiers.
They are never translated.

```json
{
  "format": 1,
  "target": {"root": "/home/me/.claude", "kind": "user"},
  "mode": "update",
  "inputs": {"manifest": "…", "marketplaces": "…", "lock": "…", "resolved": "…"},
  "blockers": [],
  "items": [
    {
      "name": "interview-me",
      "action": "update",
      "dest": "skills/interview-me",
      "source": "https://github.com/addyosmani/agent-skills",
      "from": {"url": "…", "commit": "…", "tree": "…"},
      "to": {"url": "…", "commit": "…", "path": "…", "tree": "…"},
      "live": "…",
      "files": {"added": [], "changed": ["SKILL.md"], "removed": []},
      "patch": {"state": "replays", "hash": "…"},
      "regime": {"before": "auto", "after": "auto"},
      "risk": ["patch"],
      "self": false
    }
  ],
  "held": [
    {"name": "build-mcp-app", "state": "patch-rejects", "reason": "the patch conflicts with 1a2b3c4d5e6f in SKILL.md"}
  ],
  "untouched": {"identical": 30, "local-only": 6, "unmapped": ["consolidate-specs"], "orphaned_patches": []},
  "table": "| row | action | source | from → to | patch | regime | risk |\n|---|…",
  "plan_id": "3f9c0a1b7d2e4c58"
}
```

Rules:

- **`action`.**

  | Action | State | What `--apply` does |
  |---|---|---|
  | `install` | `not-installed`, `missing` | creates the row (see `at`) |
  | `update` | `update-available`; `patch-rejects`, when `--no-patch` names the row | replaces the row with the newest upstream |
  | `regime` | `regime-drift` | sets the declared regime |
  | `adopt` | `adoptable` | writes the lock line at the matching commit |
  | `move` | `moved` | renames the row to the manifest's `dest`, or writes only the lock line (section 6) |
  | `rename` | `renamed` | renames the patch file when one exists, then the lock line |
  | `unlock` | `orphaned` | removes the lock line; the content stays and becomes unmanaged |
- **`at`.** On an `install` item only. `locked` for a `missing` row whose locked commit is on-ref;
  `newest` for a `not-installed` row, and for a `missing` row whose locked commit is off-ref or
  unknown. The table shows it after the commit.
- **`patch`.** `state` is `none` (no patch), `replays` (the replay on a scratch copy gave the new
  copy), `merges` (the replay failed, and the three-way merge of section 3.6 gave it), or
  `dropped` (`--no-patch` names the row, and the item moves it without its edit). `hash` is the
  SHA-256 of the patch file. An item that merges carries `writes` too: the SHA-256 of the patch
  that `--apply` writes after the lock line, or `null` when the merge leaves no edit. A patch
  that neither replays nor merges sends the row to `held` as `patch-rejects`.
- **`live`.** The tree hash of the live copy, or `null` when `dest` is absent.
- **`risk`.** Zero or more codes: `new` (a copy is created), `patch` (local edits are replayed),
  `patch-drop` (the item moves the row without its patch, under `--no-patch`), `regime` (the
  regime changes), `self` (the engine's own row), `removes-files` (upstream deleted files),
  `source-change` (section 5.4), `off-ref` (an install does not use the locked commit, because it
  is off-ref or unknown), `local-source` (section 5.1), `moves` (the row changes place).
- **`held`.** Every row that needs a person instead of a write: REVIEW, BLOCKED and REFRESH rows,
  and INSTALL rows in update mode (the reason says that install mode creates them). The reason of
  a `patch-rejects` row is one of the two texts of section 6. A `patch-rejects` row leaves `held`
  when `--no-patch` names it, and its item then moves the row without its edit. Otherwise these
  rows are never in `items`.
- **`blockers`.** Every kept copy of the target. When the list is not empty, `items` is empty.
- **`untouched`.** What the plan does not change, with the unmanaged files and the orphaned
  patches. The presentation states it.
- **`table`.** One markdown table line per item and per held row, with the columns
  `row | action | source | from → to | patch | regime | risk`. Every cell is a code, a name, a
  short commit or a path. The text format prints this table, then the blockers, the untouched
  summary and the plan id.
- **Identity.** `plan_id` is the first 16 hex digits of the SHA-256 of the canonical JSON (sorted
  keys, no spaces, lists sorted by name) of `mode`, `inputs`, `blockers`, `items`, `held` and the
  target's real path. Each item carries its patch hash and its live tree hash, so a new patch or a
  local edit after the preview changes the id. The names of `--no-patch` enter through the items:
  each name sets `patch.state` to `dropped`, and turns a held `patch-rejects` row into an item.
  `table` is not part of the id, because the engine derives it from the other fields.
- **Determinism.** The same target, lock, manifest, live copies and cache give the same plan, byte
  for byte. Time and machine data never enter a plan.

## 9. Apply

`--apply --plan-id <id> [--install] [--no-patch <name>…] [<name>…]`:

1. Computes the plan in the given mode. When its id is not `<id>`, it writes nothing and prints
   `plan changed since it was shown — run --plan again`.
2. When names are given, it keeps only those items. A name that is not an item is refused.
3. When the plan has `blockers`, it refuses and lists them.
4. When an item is the engine's own row, it continues from a temporary copy (ADR-013). An item is
   the engine's own row when the real path of its `dest` is the directory that holds the running
   engine. The running engine finds this before it takes the apply lock, starts the copy with
   absolute arguments and an internal marker, and waits without the lock.
5. Takes the apply lock (section 12), and computes the plan again. When the id changed, it
   releases the lock and stops with the same message as step 1.
6. Applies the items one at a time, the engine's own row last. For `install`, `update` and
   `regime`:
   1. builds the new copy in a scratch directory outside every target: it reads a tree from the
      cache (section 5.2) — the newest tree for `update`, the tree that `at` names for `install`,
      the locked tree for `regime` — replays the patch onto it (section 3.6; under `--no-patch`
      the copy gets no patch), and sets the declared regime;
   2. copies the new copy into the work area, and compares the two byte for byte, content and
      executable bit;
   3. writes `state.json` in the work area: the row, its `dest`, the commits from and to, and the
      last step that finished; the engine updates it after each of the next steps;
   4. moves the live copy, when there is one, into the work area's `backup/`;
   5. renames the new copy into `dest`;
   6. compares `dest` with the new copy byte for byte;
   7. writes the row's lock line, then the item's patch (ADR-017): an item whose patch merges
      gets the patch of the new copy against the new tree, the patch that `--snapshot` would
      write; when the merge leaves no edit, it removes the patch. An item under `--no-patch` gets
      its patch file renamed to `<name>.patch.rejected`;
   8. renames `backup/` to `discard/`, then deletes `discard/`.

   Two checks run before the item writes anything. The patch that a `merges` item would write is
   computed again from the built copy, and compared with the `writes` hash of the item: another
   patch fails the item, and nothing changed. An item under `--no-patch` is refused while
   `<name>.patch.rejected` exists.

   On a failure in steps 4 to 6, and in the lock line of step 7, it rolls back the item: it
   removes the new copy from `dest` and moves the backup back. When the lock line fails, the lock
   is unchanged, so the rollback restores the state before the item. The patch write follows the
   lock line, and a failure there rolls nothing back: the copy and the lock line stay, the item is
   failed and not applied, and the message names what is left to do (`--snapshot <name>`, or the
   rename of the patch file by hand). `adopt`, `rename` and `unlock` change only the lock and the
   patch file name; `rename` renames the patch file first. `move` renames the row into its new
   `dest` on the same filesystem, compares it byte for byte, and writes the lock line.
7. **After a failed item.** When the rollback was complete, it goes on with the next item. When the
   failed item left a kept copy, it stops. When any item failed, it does not apply the engine's own
   row. It exits `1` when any item failed.
8. Runs `--check` and `--lint` on the target, and reports success only when every applied row is
   in the OK bucket.

**Renames on Windows.** When Windows refuses a rename with an access or sharing error (an antivirus
scan, the search indexer), the engine tries again up to five times over about two seconds before
it reports the failure.

**Messages that need a person.** The engine keeps these four messages and their rule:

| Message | Meaning |
|---|---|
| `could not move the live copy aside (in use?), nothing changed` | A program holds the row open. Close it and plan again. For the engine's own row, the message adds `run from outside <dir>`. |
| `KEPT: <path>` followed by the content of `state.json` and what to do | The work directory holds a copy from before the apply. What to do depends on the last finished step (below). |
| `apply lock is held - <owner>` followed by what to check | Another run holds the target (section 12). |
| `ROLLBACK FAILED - <reason>` | The engine could not put the previous copy back. The backup is kept. |

What to do with a kept copy, by the last finished step in its `state.json`:

- **step 3:** when `dest` is absent, move `backup/<row>` to `dest`;
- **step 4 or 5:** delete `dest` when it exists (it holds a new copy that was not compared), then
  move `backup/<row>` to `dest`;
- **step 6 or later:** `dest` holds the new, compared copy. Keep it and delete the kept copy. The
  next plan shows the row as `adoptable` when step 7 did not finish, and in the OK bucket when it
  did.

The rule: **the engine never deletes a copy that it could not restore.** A work directory whose
`backup/` is not empty is a kept copy. The engine renames it to `fleet/.kept-<random>/` when it
stops, and every later `--plan` lists it as a blocker until you remove it. A work directory that
holds only `discard/` is not a kept copy; `--clean` deletes it.

## 10. Install from nothing

Install is the plan in install mode, applied like any plan. Each starting state is handled as
follows:

| Starting state | Fleet content | Lock | Result |
|---|---|---|---|
| Empty | none | none, or a starter's lock | Rows with a lock line are `missing`, the others `not-installed`. The plan installs all of them: `missing` rows at their locked commit when it is on-ref, the others at the newest upstream. |
| Plugins only | none | any | The same as Empty: the engine does not read plugin state. |
| Content with a lock | all present | a line per row | Normal check and update. |
| Content without a lock | all present | none | Each row is `adoptable` at the commit it matches, or `conflict`. |
| Partial or interrupted | some rows present | some lines | Rows that are present and locked are checked normally; the plan installs the absent rows. An apply writes a lock line only after a verified row, so the next plan continues from there. A run stopped in the middle of a row leaves a kept copy, which blocks the next plan until you resolve it. |
| Complete | all present and current | a line per row | The plan is empty, and the engine prints `nothing to do`. |

Further rules:

- **Intent.** Only install mode creates a copy. In update mode, `not-installed` and `missing` rows
  are held, and the reason says that install mode creates them. The engine cannot tell from
  committed files whether a `missing` row was lost or never installed in this place, so it does
  not guess. The one case where a new copy could hide the only previous copy — an apply stopped
  after a move-aside — leaves a kept copy, which blocks every plan.
- **Collisions.** A `conflict` is never overwritten. You move or delete the content, or you adopt
  it with `--adopt <name> --at <commit>`, then plan again.
- **Complete result.** An install applies the patches and the declared regime of each row, so a
  `slash` skill is slash-only from its first copy.
- **Partial network failure.** `--refresh` reports each fetch that failed. The plan holds those rows
  as `refresh-needed` and installs the others.

## 11. Several targets

- **Known targets.** `targets.tsv` in the cache lists the real path of every target that the engine
  has written to on this machine, or in this container. `--targets` lists them, and marks a path
  that no longer exists as `missing`. `--forget` removes one. The engine never removes a line by
  itself. Deleting the cache forgets the list.
- **Separate state.** Each target has its own manifest, lock and patches. Two targets can hold the
  same row at different commits. That is declared state, and `--check` does not report it as
  drift.
- **Shadowing.** For a project target, `--check` also reads the user target, when it is a target,
  and reports every name that both hold, with both locked commits. The report states which copy
  Claude Code uses, by kind:
  - **skills:** the user copy (personal over project);
  - **agents:** the project copy (project over user);
  - **rules:** both load, and neither replaces the other. The report marks these `both-load`.
- **Lint.** For a project target, `--lint` resolves skill names against the union that a session
  loads: the project's skills plus the user's skills, with the user copy winning on a shared name.

## 12. Concurrency and the work area

- **Work area.** `--apply` works in `fleet/.work-<random>/`, inside the target root, so every move
  between it and a destination is one rename on one filesystem. Before the first move, the engine
  checks that each destination's parent is on the same device as the work area, and refuses
  otherwise.
- **Apply lock.** `.fleet-lock/` in the target root holds `owner.json`. It sits outside `fleet/`,
  so `--init` and `--migrate` can hold it before `fleet/` exists. `owner.json` records `host`,
  `machine` (`/etc/machine-id` on Linux, the machine GUID on Windows, the hardware UUID on macOS),
  `pidns` (the inode of `/proc/self/ns/pid`, where it exists), `pid`, the process start time,
  `started` (UTC) and the engine's own tree hash.
  - When the lock is held and `host`, `machine` and `pidns` are all this process's own, the engine
    tests the process. On POSIX it uses `os.kill(pid, 0)`; on Windows it uses `OpenProcess` and
    `GetExitCodeProcess`, never `os.kill`, which ends the process there. When the process exists
    and has the recorded start time, it reports `running`; otherwise `left by a stopped run`.
  - In every other case — another host, another machine, another PID namespace, or an identity
    that the engine cannot read — it reports `cannot tell: held by <host> since <time>`.
  - The engine never breaks a lock. The message says what to check and how to remove it.
- **Kept copies.** These are kept copies:
  - `fleet/.kept-<random>/`;
  - a `fleet/.work-<random>/` whose `backup/` is not empty;
  - a `fleet.new-<random>/` that holds `legacy/` (section 17);
  - in any target root, the inventory engine's `.skills-resync-kept-*` and `.skills-resync-work-*`
    directories.

  `--clean` lists every kept copy and never deletes one.
- **Git.** The engine writes `fleet/.gitignore` with `.work-*`, `.kept-*` and `legacy/`, so none
  of them is committed with a project. A `.fleet-lock/` that a stopped run left sits in the target
  root; in a project, git shows it until you remove it.

## 13. The engine and its portability rules

**Shape (ADR-002, ADR-012).**

- `scripts/resync.py` holds the whole engine.
- `scripts/resync_selftest.py` holds the fixtures.
- `scripts/resync.sh` (POSIX `sh`) and `scripts/resync.cmd` (cmd and PowerShell) are launchers.
  They find `python3`, `python` or `py -3`, check that the version is 3.8 or later, and start
  `resync.py` with `-I -B -X utf8`. When none is found, they print how to install Python.
- **Requirements:** Python 3.8+ and git 2.30+, on every platform. bash is not required.

**Rules that the code must keep.** Each rule has a fixture.

1. Read and write file contents as bytes or explicit UTF-8. At start, reconfigure `stdout` and
   `stderr` to UTF-8 with `newline='\n'`.
2. Fold CRLF to LF only in the tree hash, in patch generation and replay, and in the comparison of
   a live copy with a tree. Compare a copy with its source byte for byte.
3. Keep the executable bit of every file that git records as executable.
4. Before each rename, test that the destination is absent. On POSIX, `os.rename` can replace an
   empty directory without an error.
5. Delete trees with a handler that clears the read-only bit.
6. Never call `os.kill(pid, 0)` on Windows.
7. Never run git inside a target. git runs only in the cache and in scratch directories outside
   every target, with `GIT_CEILING_DIRECTORIES` set above each scratch directory.
8. Run every git command with a pinned configuration: no external diff, no textconv, no colour,
   `core.autocrlf=false`, `core.longpaths=true`, and `protocol.allow=never` with only `https`,
   `ssh` and `file` allowed. Set `GIT_TERMINAL_PROMPT=0` and `GCM_INTERACTIVE=never`. Set
   `GIT_SSH_COMMAND="ssh -o BatchMode=yes"` only when neither `GIT_SSH_COMMAND`, `GIT_SSH` nor
   `core.sshCommand` is set, so the user's own ssh setup keeps working.
9. Set `sys.dont_write_bytecode`. Never write into the engine's own directory.
10. Before a self-update, change the working directory to `fleet/`.
11. `resync.sh` starts Python with `exec`. In `resync.cmd`, call Python and exit on one line:
    `"%PY%" %PYARGS% -I -B -X utf8 "%~dp0resync.py" %* & exit /b`, where `PY` is the interpreter's
    path and `PYARGS` its own arguments (`-3` for `py`).
12. `cmd.exe` interprets `& | < > ^ %` in an argument before Python starts. For a path that holds
    one of these characters, start `resync.py` directly with the same flags.
13. Turn `SIGINT`, `SIGTERM` and, on Windows, `SIGBREAK` into an exception, so `finally` blocks
    run. A hard kill runs no code, so recovery is by content: a work directory whose `backup/` is
    not empty is a kept copy.
14. On Windows, use extended-length paths (`\\?\`) for file operations, so a deep upstream path
    does not fail at 260 characters.
15. Compare `dest` values, names and target paths without regard to case where the filesystem
    ignores case.

## 14. The skill procedure

`SKILL.md` holds the generic procedure. The rulings of each target are in its `fleet/RULINGS.md`.
The procedure:

1. **Choose the target.**
   - When the user names one, use it.
   - Otherwise, when this procedure's own directory is `<root>/skills/skills-resync/` of a target
     other than the user target, use that target.
   - Otherwise, list the candidates: the current project's `.claude` when it is a target, and the
     user target when it is a target. Ask once which one.
   - Always pass `--target`.
2. **Start the engine.** In a POSIX shell, run `sh "<skill dir>/scripts/resync.sh" …`. In
   PowerShell, run `& "<skill dir>\scripts\resync.cmd" …`. Give `--refresh` and `--apply` the
   maximum tool timeout.
3. **Choose the engine.** When the target's `skills-resync` row is installed, the target's own
   engine manages it, because a personal copy of the skill shadows a project copy, and the engine
   that manages a target must be the one its lock records. When that engine is not the one beside
   this procedure, first run this procedure's engine with `--refresh` and then `--verify-engine` on
   the target. Run the target's engine only after exit `0`. Otherwise, show the user the reason and
   `--diff skills-resync`, and ask.
4. `--refresh`, then `--check`. Show the blockers first. Handle REVIEW rows with `--diff`, the
   rulings and `--snapshot`. A row held as `patch-rejects` holds an edit that the newest upstream
   does not take: `--diff <name> --incoming` shows the merge with its conflict markers;
   `--plan --no-patch <name>…` and `--apply --plan-id <id> --no-patch <name>…` move the rows
   without their edits, and set each patch aside as `<name>.patch.rejected`; the edit is made
   again by hand, by the rulings, and `--snapshot <name>` writes the patch again and removes that
   file.
5. `--plan --format json`. Stop when `format` is not a number that this procedure knows.
   **Present the plan:**
   - first, one line with the target's real path and the mode;
   - then the `table`, as the engine rendered it;
   - then, in plain language, only the rows that need judgement: blockers, held rows, and items
     with the risk `patch`, `patch-drop`, `regime`, `self`, `removes-files`, `source-change`,
     `off-ref` or `local-source`;
   - then what the plan does not touch;
   - tell the user that `--diff <name> --incoming` shows what an item writes;
   - a diagram only when it helps — for example many rows across several targets — and never in
     place of the table.
6. **Ask once** for the whole plan. Accept a subset by name. No approval, no write — also when
   another workflow started this skill.
7. `--apply --plan-id <id>` with the approved names. Report the result from the final `--check`,
   not from the exit code.
8. **Offer the newest versions after an install (ADR-019).** An install gives the commits that
   the starter was tested with, and upstream may have moved since. When the plan had `--install`
   and the `--check` of step 7 shows rows in UPDATE, say so in one sentence and offer a second
   plan, in update mode. When the user accepts, run steps 4 to 7 again without `--install`. The
   second plan needs its own approval: that of the first plan covers the install only.
9. When the target's `fleet/` is in a git repository, tell the user which files changed there, so
   they can commit them.

**Language (ADR-010).** Present the plan and ask in English, unless Claude Code's `language`
setting names another language. Keep codes, names, paths and commands as they are, in every
language. Write in short sentences, put the answer first, and explain every term at its first use.

## 15. Distribution of the harness

(ADR-001, ADR-011.)

- **ClaudeHarness as an upstream.** The harness is a `git+` source. Its rows: the four agents
  (file rows under `agents/`), the rule (a file row under `rules/`), `skills-resync` and
  `model-config-sync` (directory rows, regime `upstream`).
- **Two starters, and you choose (ADR-018).** The repository ships two:
  - `starters/harness`: the 7 rows of the harness — the four agents, the rule, and the two
    maintenance skills. No third-party row, and no patch.
  - `starters/author`: the fleet of the author — 52 rows with 14 local edits.
  Each starter has a manifest, a marketplace table, a lock, patches and rulings. Its manifest pins
  the harness rows to the release tag (`git+<harness URL>@v<version>`). Its lock records the
  third-party rows at the commits the release was tested with.
- **An install gives the tested commits.** The first install puts every third-party row at its
  locked commit (section 10), and the harness rows at the commit that the release tag names, so
  the target holds the state that the release was tested in. Upstream may have moved since: one
  more plan, in update mode, brings every row to the newest upstream.
- **A starter cannot grow old in silence (ADR-019).** `python build_release.py --check-starters`
  installs each starter into a scratch directory, checks every third-party row of it against
  upstream, and exits `1`, naming the rows that are behind upstream (`update-available`) or whose
  patch rejects on the newest upstream (`patch-rejects`); it refuses when it cannot check a row.
  The workflow `.github/workflows/fleet-drift.yml` runs that check every Monday, and by hand; it
  holds `permissions: contents: read`. `CONTRIBUTING.md`, section *Refresh the starters before a
  release*, tells the maintainer what to do when the check names a row.
- **Release zip.** `build_release.py` builds a zip that holds `skills-resync` and the starters,
  nothing else, and writes `SHA256SUMS` beside it.
- **First install.** Expand the zip, or clone the repository, into any folder outside the target.
  From there, run the engine with `--target user --init --from <folder>/starters/harness`, then
  `--refresh`, `--plan --install` and `--apply`. The engine installs every row from git, its own
  row included. Then delete the folder. The engine row updates the engine from then on.
- **Upgrade from a v1.x install.** Get the engine the same way, then run `--migrate` with
  `--from <folder>/starters/harness` (section 17), then `--refresh`, `--plan --install` and
  `--apply`.
- **Release history.** The first release, v2.0.0, is a root commit. Each later release is one
  commit on top of the previous release. A release tag is never moved or deleted, and `master` is
  never force-pushed. Release CI fails when the new tag does not descend from the previous release
  tag. When there is no earlier release tag, it fails unless the tagged commit is a root commit in
  a clone that is not shallow. Locks, starters and adoption depend on this rule (ADR-016).
- **Version stamp.** The lock records the commit of every installed row, the harness rows
  included.
- **Notices.** `THIRD-PARTY-NOTICES.md` is generated from the starters' manifests and locks and
  from `licenses.tsv` in the repository root (`repository URL <TAB> SPDX identifier <TAB>
  copyright holder`). It lists, for every third-party repository that any shipped file comes
  from — the starters' rows and the shipped patches — the URL, the license and the holder. CI
  fails when a repository has no license entry, or when the generated file differs from the
  committed one.
- **Changelog.** `CHANGELOG.md`, one section per release, grouped by kind: engine, rows,
  patches, agents, rules, documentation. CI on a release tag fails when the changelog has no
  section for that tag.
- **Not shipped as rows.** `settings.json`. It is merged, not replaced; `model-config-sync` helps
  with it.

## 16. The project door

(Issue #6, ADR-001.) A project that wants its own fleet holds `skills-resync` as a row of its own
target. Then:

- in that project, `/skills-resync` previews, confirms and updates the project's fleet. When the
  user also has a personal copy of the skill, Claude Code loads the personal copy, which asks once
  whether the project or the user target is meant (section 14, step 1), and then runs the
  project's own engine after `--verify-engine` (step 3);
- from the host, `sh <project>/.claude/skills/skills-resync/scripts/resync.sh --target
  <project>/.claude …` does the same thing;
- inside a container where the project is mounted at `/project`,
  `sh /project/.claude/skills/skills-resync/scripts/resync.sh --target /project/.claude …` does
  the same thing. Calling `sh` explicitly does not depend on the executable bit of a mounted file.
  The plan id there differs from the host's, because the id includes the target's path: each
  environment previews and applies its own plan;
- a new project gets its door with `--init --from <starter>`, then an install.

There is no separate door skill. The container is an execution environment, not a storage place:
the fleet's durable home is the project folder, which git versions. A container has its own cache.
A container that runs as `root` creates files in the mounted project that the host user may not
be able to change. Run the container as the host user's uid when possible.

## 17. Migration from the inventory layout

`--migrate --target <root> --from <starter> --marketplace <name>=<url>… [--inventory <file>]
[--patches <dir>]` converts an inventory installation once. `--inventory` and `--patches` default
to `INVENTORY` and `PATCHES` when they are set, and otherwise to the inventory engine's own
defaults inside `<root>/skills/skills-resync/`.

1. **Preconditions.** It refuses when `fleet/` exists, when the target root holds an inventory
   engine's kept copy, work directory or lock (`.skills-resync-kept-*`, `.skills-resync-work-*`,
   `.skills-resync.lock`), when a marketplace name of the inventory has no `--marketplace` URL, or
   when a `fleet.new-*` directory that holds `legacy/` exists. That last case means that an earlier
   migration stopped after it moved the old engine: move `fleet.new-*/legacy/skills-resync/` back
   to `skills/skills-resync/`, delete the `fleet.new-*` directory, and run `--migrate` again.
2. **Fetch.** It fetches every source, like `--refresh`.
3. **Build.** It builds everything in `fleet.new-<random>/`, and renames it to `fleet/` at the end.
4. **Manifest.** One row per inventory row; a 5th-column `dest` relative to the skills directory
   becomes relative to the root (`../references` becomes `references`). Then the starter's harness
   rows; a starter row whose name or `dest` the inventory already uses is not added, and the report
   names it.
5. **Lock.** One line for every inventory row with a baseline, whether or not its live copy exists,
   so an absent copy is `missing` and comes back at its locked version. The engine searches the
   history of the source's ref, newest commit first, for the commit whose tree has the baseline
   hash under the **inventory hash rule**: the tree hash of section 3.5 with the ignored files
   included, as the inventory engine computed it. When it finds the commit, the line records that
   commit and the tree hash of section 3.5. Otherwise the line records `-`, and a hash under the
   rule of section 3.5: the engine rebuilds the baseline from the live copy (the patch reversed,
   the regime line tested both ways), and records the rebuilt tree's hash when its hash under the
   inventory hash rule equals the baseline. When no rebuild matches, it records the baseline as it
   is; the live copy then holds edits that no patch holds, and the row reads `unsnapshotted` or
   `patch-stale`. The harness rows get no lock line; the next plan shows them as `adoptable` or
   `not-installed`.
6. **Regime.** For each skill row, it compares the regime of the live copy with the regime of the
   upstream at the locked commit that step 5 found, or of the newest upstream when step 5 found
   none: the live copy has the flag and the upstream does not → `slash`; the live copy does not
   have the flag and the upstream does → `auto`; the same → `upstream`. When the live copy or the
   upstream cannot be read, the regime is `upstream`, and the report names the row. This is the
   only time the engine reads a regime from a live file.
7. **Patches and rulings.** The patches are copied. `RULINGS.md` and the L-flag index of `SKILL.md`
   are copied into `fleet/RULINGS.md` by hand, because they are prose.
8. **The old engine.** It moves the inventory engine's directory, complete, from
   `skills/skills-resync/` to `fleet.new-<random>/legacy/skills-resync/` before the final rename.
   There it keeps the old inventory, patches and rulings for step 7. It is never a blocker, and
   `--clean` lists it and never deletes it. The next install plan installs the new engine row.

## 18. Test matrix

`--self-test` and CI (ubuntu, windows, macos; macOS also with the system Python of the Xcode
tools; one ubuntu job with Python 3.8) cover:

- each row state of section 6 and each action of section 8, against local fixture repositories
  (no network);
- the tree hash against the inventory engine's hash for the same trees, and the inventory hash
  rule;
- each source kind of section 5.1, a `github` entry that names another repository, a catalog path
  with `..`, and the canonical forms of URLs;
- an upstream with a symbolic link, a submodule, a reserved name or two paths that differ in case;
  each refused `dest` of section 3.3, including a case variant of `fleet`; a linked container
  directory in the user target and in a project target;
- a lock line whose commit only a fork has, an off-ref lock line, a lock line whose hash differs
  from its commit, and a lock line whose URL differs from the source;
- `--verify-engine` on an identical, an edited, an off-ref and a not-installed engine row, and on
  one with an update pending;
- a source change, with and without the locked commit in the new source;
- a CRLF manifest; an unknown format number;
- file rows: hash, patch, install and `kind-mismatch`;
- the three-way merge of section 3.6, per file: one side's change alone, the same change on both
  sides, changes apart that merge, a change on a line next to an edited line, a file that both
  sides add, a binary file, a deletion against a change, the executable bit of a merged file, and
  a `git merge-file` that fails (`t_merge_three_way`); the state of a row whose patch merges or
  conflicts, with the commit `-` (`t_states_merge`);
- the patch fields of an item (`replays`, `merges` with `writes`, `dropped`), `--no-patch` on
  `--plan` and `--apply`, its three refusals, the repeating option, and the plan id with the names
  (`t_plan_merge`);
- `--diff --incoming` on a row held as `patch-rejects`, and on a name that no row carries
  (`t_diff_incoming_held`);
- the apply of an item whose patch merges: the patch written again, the same edit on both sides,
  a patch that is not the planned one, and a patch file that cannot be written (`t_apply_merge`);
- the apply under `--no-patch`: the renamed patch, the line of `--check`, the refusal while
  `.patch.rejected` exists, `--snapshot` after, and `--snapshot` that cannot remove the file
  (`t_apply_no_patch`);
- `--no-patch` in a plan that holds the engine's own row (`t_self_update_no_patch`); `--init`
  from a starter that holds a `.patch.rejected` file: the target does not inherit it
  (`t_init_from_starter`);
- adoption at an older commit, `--adopt --at`, `--drop-commit`, `renamed`, every case of `moved`,
  and `orphaned`;
- plan determinism (two runs, same bytes); a refused `--apply` after the lock, the manifest, a
  patch or a live copy changed; a refused `--apply` with another target's plan id;
- the starting states of section 10, a resumed install, a collision, and a run stopped at each
  step of section 9 (the kept copy, its `state.json`, the blocker, and the row state after you
  resolve it);
- a failed item followed by the next item, a failure that stops the run, and a skipped self item;
- a plan that includes the engine's own row, also when started by path, without `--target`, from
  another directory;
- the apply lock held by another host, another PID namespace, and a stopped run;
- `SIGTERM` during an apply;
- a partial `--refresh`, an `upstream-missing` answer, and two processes that fetch the same
  repository;
- a migration: an absent copy with a baseline, a baseline found in history and one not found, a
  local regime flag, the harness rows, the old engine directory, a migration interrupted before
  and after the move of the old engine, and a refusal while a legacy kept copy exists;
- release CI: a new release tag that does not descend from the previous one fails; with no earlier
  tag, a root commit passes, and a longer history or a shallow clone fails;
- the shadowing report for skills, agents and rules, and the union lint;
- a non-ASCII target path on the Windows job;
- a Windows job that starts `resync.cmd` from PowerShell and checks its exit code;
- a Linux container job (`ubuntu:24.04` with python3 and git, an empty home) that installs a
  target from fixture repositories.

## To be confirmed

- **`metadata.pluginRoot`.** Does `marketplace.json` still document a `metadata.pluginRoot` that
  prefixes relative plugin sources? If it does, section 5.1 must apply it. The marketplace
  reference still documents the field (read on 2026-12-22, line of that day in the escalations).
  Section 5.1 has no text on it.
- **Workshop base images.** The Workshop documentation does not list the packages of its Ubuntu
  base images. That python3 and git are present is an inference (cloud-init is written in Python).
  The container job of section 18 settles it for `ubuntu:24.04`.
- **Rule files with the same name.** The Claude Code documentation says that user and project rules
  both load and that neither overrides the other. It does not say what happens when two rule files
  have the same file name. Section 11 reports them as `both-load`.
- **`user-invocable: false`.** Claude Code documents a second invocation field. This spec covers
  only `disable-model-invocation`. Decide whether the regime column needs a third value.
- **A "latest release" ref for harness rows.** Section 15 uses explicit tags. Decide in the work on
  issue #4 whether a ref form that follows the newest release tag is needed.
- **The size of large sources.** Section 5.3 fetches full history. If a source grows too large, a
  partial clone (`--filter=blob:none`) is the next step; it needs a way to stop git from fetching
  objects during commands other than `--refresh`.
- **A divergence found during the analysis, not resolved here.** `skills/README.md` says that
  `code-review` lives in `~/.claude/commands/`. `skills/skills-resync/RULINGS.md`, "What the
  inventory cannot say", says that it is no longer vendored, because Claude Code ships its own
  `/code-review`.
- **The exit code of `resync.cmd`.** Section 13 rule 11 and ADR-012 give the engine line with a
  bare `& exit /b` and say that it keeps Python's exit code. On Windows 11, `cmd /c resync.cmd`
  with that line returns 0 when Python returns 2. `resync.cmd` uses
  `& call exit /b %%errorlevel%%`, which keeps the code and is still one parsed line. Decide
  whether rule 11 and ADR-012 take that form.
- **`.` segments in catalog paths.** Section 5.1 applies the `path` rules of section 3.3 to the
  relative paths of a catalog, and these rules refuse a `.` segment. Real catalogs use `./plugins/<x>`
  and `./`. Applied as written, each relative catalog source is `unsafe-upstream`. Decide whether a
  leading `./` is normalised before the check.
- **Commands with no target.** Section 4 says that each command prints a `target:` line and section
  7 says that each command takes `--target`. Neither fits `--hash`, `--self-test`, `--targets` and
  `--forget`. Decide whether these four commands print no `target:` line.
- **Rule 9 against the engine's own directory.** Section 13 rule 9 says: never write into the
  engine's own directory. The removed inventory engine wrote its data there: the rebased inventory
  and the patches. The fleet engine writes the data of a target in the `fleet/` directory of that
  target. The files `inventory.tsv` and `patches/` stay in `skills/skills-resync/scripts/` until S4
  moves them. Decide whether this layout closes the divergence.
- **The shape of the engine.** Section 13 and ADR-012 say that `resync.py` holds the whole engine.
  `resync.py` is the entry point, and the package `resync_engine/` beside it holds the modules.
  Decide whether section 13 and the ADRs take this form.
- **`--snapshot` before the approval.** Section 14 step 4 handles REVIEW rows with `--snapshot`,
  which writes `fleet/patches/`. Step 6 says: no approval, no write. `SKILL.md` has the same order,
  and says "Never write before the user approves." Decide whether `--snapshot` needs its own
  approval, or whether the rule covers only the writes of a plan.
- **The header of a new file in a patch.** Section 3.6 says that a patch has the paths `a/<file>`
  and `b/<file>`. For a file that only the live copy has, the engine writes the header
  `diff --git b/<file> b/<file>`, then `--- /dev/null` and `+++ b/<file>`. The replay accepts it.
  Decide whether section 3.6 describes this form.
- **The place of the command.** Sections 15 and 16 and ADR-011 write `--target` before the command.
  The engine accepts the command only as the first argument, and answers the other order with exit
  `2`. Decide whether the text or the parser changes.
- **License texts and the place of the notices.** Section 15 lists the URL, the license and the
  holder of each repository, and does not say where `THIRD-PARTY-NOTICES.md` is. The patch of L4
  ships a whole file of an MIT repository, and MIT asks for its notice in copies. Decide whether the
  notices hold the full license texts, and where the file is.
- **An identity that the engine cannot read.** Section 12 reports `cannot tell` for it. The engine
  does so for the host and the machine. A `pidns` that is absent on both sides counts as equal,
  because section 12 records it only "where it exists". Decide whether a container without a machine
  id may recognise its own stopped lock.
- **A failed fetch during `--migrate`.** Section 17 does not say what happens. The engine writes the
  commit `-` and the regime `upstream` for each row that it could not fetch, moves the old engine,
  names the rows, and exits `0`. The regimes of these live copies are then not recorded. Decide
  whether `--migrate` refuses while a fetch failed.
- **Links in a live copy.** The tree hash of section 3.5 has no rule for a link inside a live copy.
  The engine does not follow the link. It hashes it as one entry: the path of the link, and a marker
  with the target of the link as the content. Such a copy never equals an upstream tree, and no patch
  can hold the link. Is this the rule of section 3.5?
- **A regime item with an unknown locked commit.** Section 9 step 6.1 names only the locked tree for
  `regime`. The locked commit is unknown when the lock line has `-`, or when the source changed and
  the new source does not have the commit. The engine then builds the item from the newest tree,
  whose content equals the locked tree in the state `regime-drift`. Does step 6.1 name this case?
- **A `.git` segment in a `dest`.** Section 3.3 does not refuse it. The engine accepts `skills/.git`
  and `references/.git/<x>` as a `dest`, and refuses a `.git` segment in the paths of an upstream
  tree. Does section 3.3 refuse a `.git` segment in a `dest`?
