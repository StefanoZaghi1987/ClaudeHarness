---
name: skills-resync
description: Manage the skill fleet of one target (--target). Refresh it, check it, present one plan, and apply the approved plan after one approval.
disable-model-invocation: true
allowed-tools: Bash, Read, Glob, Grep, Edit, Write
compatibility: Designed for Claude Code. Requires only Python 3.8+ (`python3`, `python` or `py -3`) and git 2.30+ on PATH.
---

This procedure manages the fleet of skills of one target. The engine does every mechanical step.
This document holds the judgement: the choice of the target, the presentation of the plan, and one
approval before the first write. The rulings of each target are in its `fleet/RULINGS.md`.

Never write before the user approves.

Terms and placeholders:

- A **target** is a directory that holds `fleet/manifest.tsv`, the file that declares its fleet.
- The **user target** is `$CLAUDE_CONFIG_DIR`, or `~/.claude` when that variable is unset.
- `<skill dir>` is the directory of this `SKILL.md`, in every step.
- `<root>` is the root directory of a target, the directory that holds its `fleet/` directory.
- `<target>` is the argument of `--target`: the path of a target, or `user` for the user target.
- `<name>` is the name of a row of the manifest.
- `<id>` is the plan id, the value of `plan_id` in the JSON that `--plan` returns.

## Procedure

1. **Choose the target.**
   - When the user names a target, use it.
   - Otherwise, when `<skill dir>` is `<root>/skills/skills-resync/` of a target other than the
     user target, use that target.
   - Otherwise, list the candidates: the `.claude` directory of the current project when it is a
     target, and the user target when it is a target. Ask once which one.
   - Always pass `--target <target>`.
2. **Start the engine.** `<engine>` is the launcher of this procedure's engine, until step 3
   changes it:
   - in a POSIX shell, `sh "<skill dir>/scripts/resync.sh"`;
   - in PowerShell, `& "<skill dir>\scripts\resync.cmd"`.

   Use the absolute path of `<skill dir>`, because the working directory is the user's project, not
   this skill. Give `--refresh` and `--apply` the maximum tool timeout.
3. **Choose the engine.** The engine that manages a target must be the one that its lock records,
   and a personal copy of the skill shadows a project copy. So, when the `skills-resync` row of the
   target is installed, the engine of the target manages the target.
   - **When the row is not installed, or when the engine of the target is the one beside this
     procedure:** `<engine>` stays this procedure's engine. Go to step 4.
   - **When the row is installed and the engine of the target is another one:** run these two
     commands with this procedure's engine:
     - `<engine> --refresh --target <target>`
     - `<engine> --verify-engine --target <target>`

     Run the engine of the target only after exit `0`. Otherwise, show the user the reason and the
     output of `<engine> --diff skills-resync --target <target>`, and ask.

     After exit `0`, `<engine>` in the steps below is the launcher of the engine of the target:
     - in a POSIX shell, `sh "<root>/skills/skills-resync/scripts/resync.sh"`;
     - in PowerShell, `& "<root>\skills\skills-resync\scripts\resync.cmd"`.

     Use the absolute path of `<root>`, which the `target:` line of each command shows.
4. **Refresh and check.** Run `<engine> --refresh --target <target>`, then
   `<engine> --check --target <target>`. Show the blockers first. Handle each REVIEW row with:
   - `<engine> --diff <name> --target <target>`;
   - the rulings of the target, in its `fleet/RULINGS.md`;
   - `<engine> --snapshot <name> --target <target>`.

   A row held as `patch-rejects` holds an edit that the newest upstream does not take. Move the
   row without its edit, then make the edit again:
   - `<engine> --diff <name> --incoming --target <target>` shows the merge of the edit with the
     newest upstream, conflict markers included;
   - `<engine> --plan --no-patch <name>… --target <target>`, then
     `<engine> --apply --plan-id <id> --no-patch <name>… --target <target>` move the row without
     its edit, and the apply sets the old patch aside as `fleet/patches/<name>.patch.rejected`;
   - make the edit again by hand, following the rulings, then
     `<engine> --snapshot <name> --target <target>` writes the patch again and removes the
     `.rejected` file.
5. **Make the plan.** Run `<engine> --plan --format json --target <target>`. To create the rows in
   INSTALL, add `--install`. With `--format json`, stdout is exactly the JSON plan. The `target:`
   line goes to stderr. Read `format` in the JSON. This procedure knows the number `1`. Stop when
   `format` is another number.

   **Present the plan:**
   - First, write one line with the real path of the target and the mode.
   - Then show the `table`, as the engine rendered it.
   - Then, in plain language, show only the rows that need judgement: the blockers, the held rows,
     and each item with the risk `patch`, `patch-drop`, `regime`, `self`, `removes-files`,
     `source-change`, `off-ref` or `local-source`.
   - Then show what the plan does not touch.
   - Tell the user that `<engine> --diff <name> --incoming --target <target>` shows what an item
     writes.
   - Add a diagram only when it helps, for example when many rows sit across several targets.
     Never put a diagram in place of the table.
6. **Ask once** for the whole plan. Accept a subset when the user names one. No approval, no
   write. This rule holds also when another workflow started this skill.
7. **Apply the plan.** Run
   `<engine> --apply --plan-id <id> [--install] --target <target> [<name>…]`.
   - Give the names of the approved items as separate arguments. With no name, the command applies
     every item of the plan.
   - Give `--install` again when the plan had it, because the mode is part of the plan id.

   Then run `<engine> --check --target <target>` again. Report the result from that `--check`, not
   from the exit code of `--apply`.
8. **Offer the newest versions after an install.** An install gives the commits that the starter
   was tested with, and upstream may have moved since. When the plan had `--install` and the
   `--check` of step 7 shows rows in UPDATE, tell the user this in one sentence and offer a second
   plan, in update mode. When the user accepts, run steps 4 to 7 again without `--install`. The
   second plan needs its own approval: that of the first plan covers the install only.
9. **Report the changes.** When the `fleet/` directory of the target is in a git repository, tell
   the user which files changed there. The user can then commit them.

## Language

Present the plan and ask in English, unless the `language` setting of Claude Code names another
language. Keep codes, names, paths and commands as they are, in every language. Write in short
sentences, put the answer first, and explain every term at its first use.
