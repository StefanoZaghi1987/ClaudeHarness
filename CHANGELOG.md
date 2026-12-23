# Changelog

There is one section per release, and the newest is first. The subsections group the changes by kind. The tag has the date.

## v2.0.0

This release rebuilds the harness around one engine that manages the fleet of one target. A reader who upgrades from v1.7.0 gets:

### Engine

- The engine needs Python 3.8 or later and git 2.30 or later. It does not need bash. `skills/skills-resync/scripts/resync.py` is the entry point, `scripts/resync_engine/` holds its modules, and `resync.sh` and `resync.cmd` are launchers that find Python and start the engine.
- A target holds its state in `fleet/`: `manifest.tsv` declares the rows, `marketplaces.tsv` names the marketplaces, `lock.tsv` records the upstream repository and commit of each installed row, `patches/` holds the protected local edits, and `RULINGS.md` holds the rulings.
- `--plan` computes the exact writes of one update, and a plan id identifies them. `--apply --plan-id <id>` writes only the writes of that plan, verified row by row. `--check` gives each row a state before the plan.
- The harness is a source of the engine: the four agents, the rule and the two skills are rows, and the manifest pins them to the release tag. The engine is a row too, so an update of that row updates the engine. `--verify-engine` checks the engine of a target before the skill procedure runs it. The engine loads no byte code from its directory, so the check covers every file that the engine runs.
- `--init --from <starter>` makes an empty directory a target. It refuses a starter in which `manifest.tsv`, `marketplaces.tsv`, `lock.tsv`, `RULINGS.md`, `patches/` or an entry of `patches/` is a symbolic link or a junction. Install mode (`--plan --install`, then `--apply --plan-id <id> --install`) installs every row from git, the engine's own row included.
- On Windows, `resync.cmd` and a direct start of `resync.py` run no program of the current directory: Python and git come from PATH.
- The engine no longer reads `SKILLS_DIR`, `INVENTORY` or `PATCHES`. When one of them is set, a command stops and says what replaced it. Only `--migrate` still reads `INVENTORY` and `PATCHES`.
- The release zip is a bootstrap: it holds `skills/skills-resync` and `starters/`. `SHA256SUMS` is beside it. The first install and the upgrade run from the zip, and the engine installs everything else from git.
- `python build_release.py --check-tag <tag>` runs every check of the build before the tag exists, and refuses a tree with an uncommitted change to a tracked file. With no earlier release tag, it accepts only a root commit. An unknown option is a usage error.
- A target is a directory that `--target` names: `~/.claude`, the `.claude` of a project, or another folder. Without `--target`, an engine installed in a project updates that project only, from the host or from a container that mounts it. `--refresh`, `--status`, `--check` and `--plan` take `--all` to visit every known target.
- The engine reads its sources from git into its own cache, and checks the lock against them: a locked commit that no branch or tag of the source holds, or a tree that does not match its lock line, blocks the row.
- When a step fails, the engine puts the previous copy back. It never deletes a copy that it could not put back: it keeps the copy in `fleet/`, and blocks every plan of the target until you resolve it.
- A catalog's `metadata.pluginRoot` applies to the source names that are bare names.
- The upgrade from a v1.x install:
  1. Expand the release zip into a folder outside the target.
  2. `python3 <folder>/skills/skills-resync/scripts/resync.py --migrate --target user --from <folder>/starters/harness --marketplace claude-plugins-official=https://github.com/anthropics/claude-plugins-official --marketplace addy-agent-skills=https://github.com/addyosmani/agent-skills`

     Give one `--marketplace <name>=<url>` for each marketplace that the old inventory names. Prepare that inventory first, as [Upgrade from v1.x](docs/UPGRADE-FROM-V1.md) says.
  3. `python3 <folder>/skills/skills-resync/scripts/resync.py --refresh --target user`
  4. `python3 <folder>/skills/skills-resync/scripts/resync.py --plan --install --target user`
  5. `python3 <folder>/skills/skills-resync/scripts/resync.py --apply --plan-id <id> --install --target user`

  Then delete `<folder>`.

### Rows

- `starters/harness` and `starters/author` replace `skills/skills-resync/scripts/inventory.tsv`: `starters/harness` declares the harness rows only, and `starters/author` holds the author's fleet as a worked example.
- Each starter has its own `marketplaces.tsv`, `lock.tsv` and `RULINGS.md`, and `starters/author` also has `patches/`. The lock records the third-party rows at the commits the release was tested with. After `--migrate`, the target holds them in `fleet/`.
- The 45 third-party rows stay, and the harness rows join the fleet: the four agents, `rules/effort-escalation.md`, `skills-resync` and `model-config-sync`.
- `starters/THIRD-PARTY-NOTICES.md` is generated from the starters and `licenses.tsv`.

### Documentation

- The release history starts at v2.0.0. The release and the tag v1.7.0 are gone; the upgrade adopts an edited file at v2.0.0 instead (ADR-016).
- `docs/SPEC-fleet-targets.md` specifies the engine, and `docs/decisions/ADR-001` to `ADR-016` record its decisions.
- `docs/` has one guide for each goal: `INSTALL.md`, `UPGRADE-FROM-V1.md`, `ENGINE.md`, `GLOSSARY.md`, and `README.md` as the index. The `README.md` of the repository keeps the overview and a quick start.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and the templates for issues and pull requests say how to take part.
- `starters/author/RULINGS.md` follows the declared regime and the layout of `fleet/`.
- `SECURITY.md`, `skills/README.md`, `agents/README.md` and `workflow/TOOLS.md` describe the fleet model: sources, lock, plan and approval, and the harness rows.
