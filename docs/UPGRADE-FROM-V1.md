# Upgrade from v1.x

In v1.x, the engine kept its inventory and patches in its own directory, and an install overwrote them. `--migrate` converts such an install once: it turns the inventory into `fleet/`, adds the harness rows, and moves the old engine to `fleet/legacy/`. It changes no other skill, and no agent or rule.

```mermaid
flowchart TD
    A["Get the engine"] --> B["Prepare the old inventory<br/>delete and rewrite rows"]
    B --> C["--migrate"]
    C --> D["Finish by hand<br/>regimes, rulings, variables"]
    D --> E["--refresh, --plan --install, --apply"]
    E --> F{"Is a harness file in conflict?"}
    F -- "yes" --> G["--adopt, then --snapshot<br/>or move the file away"]
    F -- "no" --> H["--plan --install again<br/>until nothing is left"]
    G --> H
    H --> I["--check, then clean up"]
```

## 1. Get the engine

Follow [Get the engine](INSTALL.md#get-the-engine), then come back.

## 2. Prepare the old inventory

The old inventory is `~/.claude/skills/skills-resync/scripts/inventory.tsv`:

- **Delete each row that you do not want.** v1.x shipped the inventory of the author. After the migration, an install plan creates every row that has no copy in the target.
- **Rewrite each row whose catalog entry has a source that starts with `./`.** The engine refuses such a path. The entry is in `.claude-plugin/marketplace.json` of the marketplace repository. Make the row a `git+` row: the source is `git+<repository>@<branch>`, the path starts at the root of the repository, and the hash in the fourth column stays. In the shipped inventory, these are the five rows `claude-automation-recommender`, `skill-creator`, `build-mcp-server`, `build-mcp-app` and `build-mcpb`. For example, `skill-creator` gets the source `git+github.com/anthropics/claude-plugins-official@main` and the path `plugins/skill-creator/skills/skill-creator`.

## 3. Migrate

Run the migration with one `--marketplace <name>=<url>` for each marketplace that the inventory names. It fetches the full history of every source, so give it the maximum tool timeout when Claude Code runs it.

POSIX shell:

```bash
engine=~/claude-harness/skills/skills-resync/scripts/resync.sh
sh "$engine" --migrate --target user --from ~/claude-harness/starters/harness \
  --marketplace claude-plugins-official=https://github.com/anthropics/claude-plugins-official \
  --marketplace addy-agent-skills=https://github.com/addyosmani/agent-skills
```

PowerShell:

```powershell
$engine = "$HOME\claude-harness\skills\skills-resync\scripts\resync.cmd"
& $engine --migrate --target user --from "$HOME\claude-harness\starters\harness" `
  --marketplace claude-plugins-official=https://github.com/anthropics/claude-plugins-official `
  --marketplace addy-agent-skills=https://github.com/addyosmani/agent-skills
```

When your inventory or patches are outside the old engine directory, add `--inventory <file>` and `--patches <dir>`. Without these options, `--migrate` reads the variables `INVENTORY` and `PATCHES`.

The report has one line for each row: its name, its commit and its regime (whether the model may start the skill by itself). A commit `-` has two meanings:

- **On a row of the inventory:** no commit of the source has the recorded hash, or the source did not resolve: the fetch failed, or the source is gone or the engine refuses it.
- **On a harness row:** the row has no lock line yet. The next plan adopts the copy you have, or installs the row. A row of the inventory that never had a hash reads the same.

## 4. Finish by hand

Do these steps before the next plan:

1. For each line `<name>: regime not compared - <reason>`, set the regime of that row in `fleet/manifest.tsv`. The engine could not compare your copy with its source, so the line of that row has four columns: add the fifth. A line `fetch failed` for the same row names one possible cause; a source that is gone or that the engine refuses is another. The fifth column takes `slash` (only you start the skill: its `SKILL.md` has `disable-model-invocation: true`), `auto` (the model may start it) or `upstream` (as the source ships it). When the reason is `the live copy is absent`, there is no regime to keep.
2. Copy your rulings from `fleet/legacy/skills-resync/RULINGS.md`, and the L-flag index of the old `SKILL.md` beside it, into `fleet/RULINGS.md`.
3. Remove `SKILLS_DIR`, `INVENTORY` and `PATCHES` from the `env` block of `~/.claude/settings.json`, and start a new session. While one of them is set, every command except `--migrate` stops and says what replaced it. Remove `PLUGINS_JSON`, `PLUGIN_CACHE`, `MARKETPLACES`, `MIRRORS` and `ORPHAN_MIN_AGE` too: the engine does not read them.

## 5. Install

```bash
sh "$engine" --refresh --target user
sh "$engine" --plan --install --target user
sh "$engine" --apply --install --plan-id <id> --target user
```

```powershell
& $engine --refresh --target user
& $engine --plan --install --target user
& $engine --apply --install --plan-id <id> --target user
```

The plan adopts each harness file that you did not change: it writes the lock line and leaves the file. Run `--plan --install` again after the apply: a row that was adopted at an older commit of its source shows its update only then. When it prints `nothing to do`, go on. Otherwise, apply that plan with its own id.

## 6. Keep an edited file

A harness file that you edited reads `conflict`, and the engine never overwrites it. To keep the edit, adopt the row at v2.0.0, then save the edit as a patch. The agents, the rule and `model-config-sync` are the same files in v1.7.0 and in v2.0.0, so the patch then holds only your edit. For the agent `code-reviewer`:

```bash
sh "$engine" --adopt code-reviewer --at v2.0.0 --target user
sh "$engine" --snapshot code-reviewer --target user
```

```powershell
& $engine --adopt code-reviewer --at v2.0.0 --target user
& $engine --snapshot code-reviewer --target user
```

An install older than v1.7.0 can have a `conflict` on a file that you did not edit. Move that file out of the target, and the next install plan writes the current one.

## 7. Clean up

`--check` lists the patch of a row that you deleted from the inventory as orphaned: delete that file in `fleet/patches/`. When `--check` shows what you expect, delete `~/claude-harness`. `fleet/legacy/` is yours to delete after you copied the rulings.

Then go on with [Finish the setup](INSTALL.md#finish-the-setup).
