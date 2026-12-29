# Install

One tool installs everything: the engine of the skill `skills-resync`. You get the engine once, name a **target**, and the engine installs the harness into it from git. A target is a directory shaped like `.claude`: your own `~/.claude`, or the `.claude` of a project. The commands are the same for each one.

```mermaid
flowchart TD
    A{"What do you have?"}
    A -- "an install of v1.x" --> U["Upgrade from v1.x"]
    A -- "an install of v2 or later" --> N["Take a new release"]
    A -- "the fleet/ of another computer" --> C["A new computer"]
    A -- "nothing yet" --> B{"Who uses the harness?"}
    B -- "you, in every session" --> S["Install for yourself"]
    B -- "one project, also in a container" --> P["Install into a project"]
    S --> F["Finish the setup"]
    P --> F
    C --> F
```

## Contents

- [Before you start](#before-you-start)
- [Get the engine](#get-the-engine)
- [Install for yourself](#install-for-yourself)
- [Install into a project](#install-into-a-project)
- [Run the engine in a container](#run-the-engine-in-a-container)
- [Finish the setup](#finish-the-setup)
- [Take a new release](#take-a-new-release)
- [A new computer](#a-new-computer)
- [Remove the harness](#remove-the-harness)
- [Common problems](#common-problems)

To convert an install of v1.x, go to [Upgrade from v1.x](UPGRADE-FROM-V1.md).

## Before you start

The engine needs only Python 3.8+ (`python3`, `python` or `py -3`) and git 2.30+ on PATH, with network access to the sources.

The configuration is for current Claude Code releases. It uses model aliases in the frontmatter of the subagents, and `disable-model-invocation` in the frontmatter of the manual skills.

Three words come back in every section:

- A **row** is one skill, one agent, one rule or one shared directory that the engine keeps in step with its source.
- `fleet/`, inside the target, holds the state of the target. You write `fleet/manifest.tsv`, which declares the rows. The engine writes `fleet/lock.tsv`, which records the installed commit of each row.
- A **starter** is a ready `fleet/`. The repository ships two: `starters/harness` declares the seven rows of the harness; `starters/author` declares the fleet of the author: 45 third-party rows, 14 of them with a local edit as a patch, and the harness rows.

Every command starts with its name (`--init`, `--plan`), and the options follow it. `--target user` is `$CLAUDE_CONFIG_DIR`, or `~/.claude` when that variable is unset. When Claude Code runs the commands for you, give `--refresh`, `--apply` and `--migrate` the maximum tool timeout.

Every install has the same four steps:

```mermaid
sequenceDiagram
    actor You
    participant Engine
    participant Git as Source repositories
    participant Target
    You->>Engine: --init --from starter
    Engine->>Target: write fleet/ only
    You->>Engine: --refresh
    Engine->>Git: fetch into the cache
    You->>Engine: --plan --install
    Engine-->>You: the table and the plan id
    You->>Engine: --apply --install --plan-id ID
    Engine->>Target: write the rows and the lock
```

## Get the engine

Every [release](https://github.com/StefanoZaghi1987/ClaudeHarness/releases) carries `claude-harness.zip` and `SHA256SUMS`. The zip holds the engine and the starters. Unpack it into any folder outside `~/.claude`; the blocks below use `~/claude-harness`. They unpack only a zip that matches its checksum.

POSIX shell on Linux or macOS (where `sha256sum` is missing, write `shasum -a 256 -c -` in place of `sha256sum -c -`):

```bash
mkdir ~/claude-harness && cd ~/claude-harness
curl -fsSLO https://github.com/StefanoZaghi1987/ClaudeHarness/releases/latest/download/claude-harness.zip
curl -fsSLO https://github.com/StefanoZaghi1987/ClaudeHarness/releases/latest/download/SHA256SUMS
grep ' claude-harness\.zip$' SHA256SUMS | sha256sum -c - && python3 -m zipfile -e claude-harness.zip .
```

PowerShell:

```powershell
New-Item -ItemType Directory "$HOME\claude-harness" | Set-Location
$release = 'https://github.com/StefanoZaghi1987/ClaudeHarness/releases/latest/download'
Invoke-WebRequest "$release/claude-harness.zip" -OutFile claude-harness.zip -UseBasicParsing
Invoke-WebRequest "$release/SHA256SUMS" -OutFile SHA256SUMS -UseBasicParsing
$expected = ((Select-String ' claude-harness\.zip$' SHA256SUMS).Line -split ' ')[0]
if ((Get-FileHash claude-harness.zip -Algorithm SHA256).Hash -eq $expected) {
  Expand-Archive claude-harness.zip -DestinationPath .
} else { Write-Error 'claude-harness.zip does not match SHA256SUMS' }
```

A clone gives the same folder. In PowerShell, write `"$HOME\claude-harness"` in place of `~/claude-harness`:

```bash
git clone https://github.com/StefanoZaghi1987/ClaudeHarness.git ~/claude-harness
```

## Install for yourself

This installs the harness into `~/.claude`, for every session on the computer. If your `~/.claude` holds a v1.x install, go to [Upgrade from v1.x](UPGRADE-FROM-V1.md) instead.

The commands of this page install `starters/harness`. To install the fleet of the author instead, write `starters/author` in its place; [Getting started](../README.md#getting-started) says who each starter is for.

POSIX shell:

```bash
engine=~/claude-harness/skills/skills-resync/scripts/resync.sh
sh "$engine" --init --target user --from ~/claude-harness/starters/harness
sh "$engine" --refresh --target user
sh "$engine" --plan --install --target user
```

PowerShell:

```powershell
$engine = "$HOME\claude-harness\skills\skills-resync\scripts\resync.cmd"
& $engine --init --target user --from "$HOME\claude-harness\starters\harness"
& $engine --refresh --target user
& $engine --plan --install --target user
```

In the target, `--init` writes only `fleet/`. `--refresh` fetches the sources into a cache outside the target. `--plan --install` shows one table line for each row, with the action, the source, the commits and the risk, and ends with a **plan id**. No row is written before `--apply`.

A file of yours that already sits at the place of a row reads `conflict`. The plan holds that row and never overwrites the file. To install less, delete the lines you do not want from `fleet/manifest.tsv`, then run `--refresh` and `--plan --install` again.

When the plan is what you want, apply it with its id:

```bash
sh "$engine" --apply --install --plan-id <id> --target user
```

```powershell
& $engine --apply --install --plan-id <id> --target user
```

The engine is a row too, so it is now installed in `~/.claude/skills/skills-resync/`. Leave the folder `~/claude-harness` (`cd ~`) and go on with [Finish the setup](#finish-the-setup). Keep the folder while you also [install into a project](#install-into-a-project), which starts from it; delete it when you are done.

## Install into a project

The commands are the same, with the `.claude` directory of the project as the target. They start from the folder of the engine: [get the engine](#get-the-engine) again when you deleted it.

POSIX shell:

```bash
engine=~/claude-harness/skills/skills-resync/scripts/resync.sh
target=~/my-project/.claude
sh "$engine" --init --target "$target" --from ~/claude-harness/starters/harness
sh "$engine" --refresh --target "$target"
sh "$engine" --plan --install --target "$target"
sh "$engine" --apply --install --plan-id <id> --target "$target"
```

PowerShell:

```powershell
$engine = "$HOME\claude-harness\skills\skills-resync\scripts\resync.cmd"
$target = "$HOME\my-project\.claude"
& $engine --init --target $target --from "$HOME\claude-harness\starters\harness"
& $engine --refresh --target $target
& $engine --plan --install --target $target
& $engine --apply --install --plan-id <id> --target $target
```

Commit `.claude/fleet/` with the project: it holds the rows, their commits and your local edits. Commit the installed files too when a clone must work at once. When they are not in the clone, [get the engine](#get-the-engine) and run the same commands without `--init`: each row comes back at its locked commit. When a source has a newer version of a row than the lock, `--apply` exits with 1 after it installs every row. After the apply, such a row is `update-available`, and a new plan updates it. If your patch conflicts with the newer version, the row is `patch-rejects`, and a plan holds it until you resolve it; [Common problems](#common-problems) has the way out.

The project now has its own engine. There are three ways to run it, and each one updates this project only:

1. **In Claude Code:** start `/skills-resync` in the project. It shows the plan, asks once, and applies. When you also have the skill in `~/.claude`, Claude Code loads that personal copy. It asks which target you mean, and checks the engine of the project before it runs it.
2. **From the host:** run the engine of the project.
3. **From a container that mounts the project:** [run the same engine there](#run-the-engine-in-a-container).

From the host, in a POSIX shell:

```bash
engine=~/my-project/.claude/skills/skills-resync/scripts/resync.sh
sh "$engine" --refresh --target ~/my-project/.claude
sh "$engine" --plan --target ~/my-project/.claude
sh "$engine" --apply --plan-id <id> --target ~/my-project/.claude
```

From the host, in PowerShell:

```powershell
$engine = "$HOME\my-project\.claude\skills\skills-resync\scripts\resync.cmd"
& $engine --refresh --target "$HOME\my-project\.claude"
& $engine --plan --target "$HOME\my-project\.claude"
& $engine --apply --plan-id <id> --target "$HOME\my-project\.claude"
```

## Run the engine in a container

A container that mounts a project uses the engine of that project. Start a shell in an image that has Python 3.8+, git 2.30+ and CA certificates. POSIX shell:

```bash
docker run --rm -it --user "$(id -u):$(id -g)" -e SKILLS_RESYNC_CACHE=/tmp/skills-resync -v ~/my-project:/project <image> sh
```

PowerShell:

```powershell
docker run --rm -it -e SKILLS_RESYNC_CACHE=/tmp/skills-resync -v "$HOME\my-project:/project" <image> sh
```

Then, inside the container:

```bash
engine=/project/.claude/skills/skills-resync/scripts/resync.sh
sh "$engine" --refresh --target /project/.claude
sh "$engine" --plan --target /project/.claude
sh "$engine" --apply --plan-id <id> --target /project/.claude
```

- **Run as your own uid.** A container that runs as `root` creates files in the project that you may not be able to change on the host. The `--user` option prevents this. Windows has no uid, so the PowerShell command does not use it.
- **Name a writable cache.** A uid with no passwd entry has `HOME=/`, so the default cache directory is not writable. `SKILLS_RESYNC_CACHE` names one that is. Keep the same cache from `--refresh` to `--apply`: run the three commands in one container, or mount a directory for the cache.
- **Use the plan id of the same environment.** The id includes the path of the target, so the host and the container have different ids for the same change. Make the plan and apply it in the same place.

## Finish the setup

Claude Code loads every `.md` file in `~/.claude/rules/` into each session by itself. Do not import the rule from `~/.claude/CLAUDE.md`: an `@` import there loads it twice.

Restart Claude Code, or start a new session. The subagents are then available by name, to the planner and to you.

**Optional: the rest of the model routing.** The four subagents name their own tier in their frontmatter, so they work as soon as they are installed. The other half of the routing applies to your whole account and is in `~/.claude/settings.json`. This repository does not ship that file, because an install must never overwrite your settings. To get the same routing, merge these keys into your file by hand:

```jsonc
{
  // one tier down per entry, within the documented chain-length cap
  "fallbackModel": ["<next tier>", "<tier below that>", "..."],
  // the advisor sits on the highest tier available to your account
  "advisorModel": "<highest tier alias>"
}
```

Use tier aliases, never versioned model IDs. Leave `model` absent, so the default of your plan applies. Set no persistent `effortLevel`: the [`effort-escalation`](../rules/effort-escalation.md) rule handles the effort of each task. Then run [`model-config-sync`](../skills/model-config-sync/SKILL.md). It fetches the current official docs, checks what each alias resolves to for *your* account, and reports what to change before you edit anything.

Run the self-test of the engine once on a new machine: `--self-test`. On Windows and macOS it can take many minutes.

## Take a new release

The manifest pins the harness rows to one release, `@v<version>`. While it names that release, `--check` reads `identical` and `--plan` prints `nothing to do`, also when a newer release exists. The [releases page](https://github.com/StefanoZaghi1987/ClaudeHarness/releases) and [CHANGELOG.md](../CHANGELOG.md) show what is new.

First, see what you have. `--status` prints each row with its source, its installed commit and its state.

```bash
engine=~/.claude/skills/skills-resync/scripts/resync.sh
sh "$engine" --status --target user
```

```powershell
$engine = "$HOME\.claude\skills\skills-resync\scripts\resync.cmd"
& $engine --status --target user
```

Then open `~/.claude/fleet/manifest.tsv` and change `@v<version>` to the new release in the source of every harness row, the lines that contain `StefanoZaghi1987/ClaudeHarness`. Refresh, read the plan, and apply it:

```bash
sh "$engine" --refresh --target user
sh "$engine" --plan --target user
sh "$engine" --apply --plan-id <id> --target user
```

```powershell
& $engine --refresh --target user
& $engine --plan --target user
& $engine --apply --plan-id <id> --target user
```

The plan replays your local edits onto the new version. A change of the new version in another part of a file merges with the edit, and the apply writes the patch again against the new version. A change in the same lines, or in the line beside them, is a conflict: the row is `patch-rejects`, and the plan holds it until you resolve it; [Common problems](#common-problems) has the way out. `--diff <name> --incoming` shows what the plan writes for one row, a held row included. When the changelog names a new row, add its line to the manifest and use `--install` with `--plan` and `--apply`.

To follow the newest release without this edit, write `@master` in place of `@v<version>`: `master` gets one commit for each release. Then `--refresh` finds a new release, and `--plan` shows it.

## A new computer

The directory `fleet/` is enough to build the same target again: it holds the rows, their commits, your patches and your rulings. Copy it, or clone the repository you keep it in, to `~/.claude/fleet` on the new computer. [Get the engine](#get-the-engine), then install without `--init`.

POSIX shell:

```bash
engine=~/claude-harness/skills/skills-resync/scripts/resync.sh
sh "$engine" --refresh --target user
sh "$engine" --plan --install --target user
sh "$engine" --apply --install --plan-id <id> --target user
```

PowerShell:

```powershell
$engine = "$HOME\claude-harness\skills\skills-resync\scripts\resync.cmd"
& $engine --refresh --target user
& $engine --plan --install --target user
& $engine --apply --install --plan-id <id> --target user
```

Each row comes back at its locked commit, with your patch and its regime. When a source has a newer version of a row than the lock, `--apply` exits with 1 after it installs every row. After the apply, such a row is `update-available`, and a new plan updates it. If your patch conflicts with the newer version, the row is `patch-rejects`, and a plan holds it until you resolve it; [Common problems](#common-problems) has the way out. Copy by hand only what no row covers: `--check` on the old computer lists those skills, agents and rules as `UNMAPPED`.

## Remove the harness

The engine has no uninstall command. Every file that it wrote is at the destination of a row, and `--status` lists the rows.

1. Delete the copies that you do not want: the agents in `agents/`, the rule in `rules/`, the skills in `skills/`. Your other files in these directories are not part of the harness.
2. To keep the engine for other rows, delete also the lines of these rows from `fleet/manifest.tsv`, then run `--refresh`, `--plan` and `--apply`. The plan removes their lines from the lock.
3. To remove everything, delete the row copies and then `fleet/`. This deletes your patches and rulings too, so copy them first if you need them.
4. Delete the cache. [Requirements](ENGINE.md#requirements) says where it is.

## Common problems

| What you see | What it means | What to do |
|---|---|---|
| `resync: needs Python 3.8+` | No suitable Python is on PATH. | Install Python, then open a new terminal. |
| `no target: pass --target <path> or --target user` | The engine runs from a folder that is not a target. | Add `--target`. |
| `init: … exists` | The target has a `fleet/` already. | Leave out `--init`, and go on with `--refresh`. |
| exit code 2 and the usage text | The command is not the first argument, or an option is wrong. | Write the command first, for example `--plan --target user`. |
| `refresh-needed` | The cache lacks something, or the manifest changed after the last refresh. | Run `--refresh`, then make a new plan. |
| `update-available` right after an install | An install gives the commits that the starter was tested with; upstream has moved since. | Run `--refresh`, then `--plan` and `--apply` without `--install`. |
| `conflict` | A file of yours is at the place of the row. | Move it away and plan again. To keep it, use `--adopt <name> --at <commit>` (it records the commit that your copy comes from), then `--snapshot <name>`. |
| `patch-rejects` | Your patch conflicts with the new version of the row. | `--diff <name> --incoming` shows the merge with its markers. `--plan --no-patch <name>` and `--apply --plan-id <id> --no-patch <name>` take the row without the edit; repeat `--no-patch` for each row. Edit the new copy, then run `--snapshot <name>`. |
| `plan changed since it was shown` | Something changed after the plan, or `--install` is on only one of the two commands. | Run `--plan` again, read it, and use the new id. |
| `apply lock is held` | Another run works on the target, or a stopped run left the lock. | Do what the message says. The engine never removes the lock. |
| `KEPT:` or a blocker | A stopped apply left the previous copy of a row. | Follow the text of the message, then plan again. |
| `--check` lists a skill as `UNMAPPED` | No row covers it. This is normal for your own skills. | Nothing, or add a row for it. |
| An agent or skill does not appear in Claude Code | The session started before the install. | Start a new session. |

The [states of a row](ENGINE.md#states) explain every other code.
