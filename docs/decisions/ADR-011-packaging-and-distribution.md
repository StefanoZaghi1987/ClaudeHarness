# ADR-011: Distribution — a bootstrap zip that runs the engine, which installs everything

## Status
Accepted. ADR-016 supersedes the item "Release history".

## Date
2026-12-20

## Context
The repository has two install paths: copy from a clone, or expand the release zip into
`~/.claude`. Both overwrite files with the same name, including the user state that the bash
engine keeps in its own directory. Nothing records which release is installed. Issue #4 asks for
a recorded packaging decision — zip, plugin, or git copy — with checksums, the commands a user
runs on each platform, an installed-version stamp, and attribution that CI can check.

ADR-001 makes ClaudeHarness an upstream of the engine. ADR-009 moves user state out of the skill
directory. ADR-014 makes every install resolve its sources first.

## Decision
- **The zip is a bootstrap, not an install.** The release zip holds `skills-resync` and the
  starters, nothing else. The user expands it in any folder, not in `~/.claude`, and runs the
  engine from there with an explicit target:
  `--target user --init --from <folder>/starters/harness`, then `--refresh`, `--plan --install`
  and `--apply`. The engine then installs every row from git, its own row included. The folder can
  be deleted afterwards. A clone of the repository works the same way.
- **One install story.** The same commands install the harness into `~/.claude`, into a project's
  `.claude`, and into a project mounted in a container. No path needs an adoption step or a
  special case for the engine.
- **Upgrade from a v1.x install.** The user gets the engine the same way, then runs `--migrate`
  with the old inventory and patches and with `--from <folder>/starters/harness`. The migration
  adds the starter's harness rows to the manifest and moves the old `skills-resync` directory,
  complete, to `fleet/legacy/`. The next install plan installs the new engine. Agents, the rule
  and `model-config-sync` that came from a v1.x zip are adopted at the commit they match; a file
  that the user edited is adopted with `--adopt <name> --at <commit>`, then kept with
  `--snapshot`.
- **The lock is the installed-version stamp.** It records the commit of every row, the harness
  rows included. No separate release manifest is installed.
- **Starters.** Each starter has a manifest and a lock. The harness rows in a starter's manifest
  are pinned to the release tag (`git+<harness URL>@v<version>`), because a lock written in a
  commit cannot record that same commit. The starter's lock records the third-party rows at the
  commits the release was tested with. `--init` copies both.
- **Release history.** From the first fleet release on, each release is one commit on top of the
  previous release, starting from the v1.7.0 commit. A release tag is never moved or deleted, and
  `master` is never force-pushed. Release CI fails when the new tag does not descend from the
  previous release tag.
- **Checksums.** The release carries `SHA256SUMS` beside the zip. It protects the download. The
  lock protects everything after.
- **Third-party content.** `THIRD-PARTY-NOTICES.md` is generated from the starters' manifests and
  locks and from a license table that the repository keeps for release tooling. CI fails when a
  repository has no license entry, or when the generated file differs from the committed one. The
  repository already ships third-party text: the L4 patch carries a full upstream file.
- **Changes.** `CHANGELOG.md` has one section per release, grouped by kind (engine, rows,
  patches, agents, rules, documentation). CI on a release tag fails when the changelog has no
  section for that tag.

## Alternatives Considered

### Expand the zip into `~/.claude`, then adopt the engine row
- Pros: the engine is in its final place after one step.
- Cons: the engine row has no lock line, so it needs an adoption rule against a release manifest;
  that manifest must sit outside the row, or the row reads `conflict`. The zip path and the clone
  path then differ.
- Rejected: it adds a special case that the bootstrap does not need.

### Keep the full zip of `agents/`, `skills/` and `rules/`
- Rejected: unzipping still overwrites files, and the zip carries the author's inventory and
  patches.

### Package ClaudeHarness as a Claude Code plugin
- Pros: the marketplace updates it, and the plugin has a version.
- Cons: plugin skills get a namespace (`claude-harness:skills-resync`); a plugin cannot ship a
  rule file; the installed copy lives in the plugin cache, where local edits are not protected;
  it reintroduces the plugin dependency that ADR-007 removes for every other upstream.
- Rejected: the harness would be the one thing that does not follow its own model.

### Git clone and copy only
- Rejected as the install itself: no stamp, no preview, and user state is overwritten unless the
  user remembers an exception. A clone stays a valid bootstrap.

### A release manifest inside the zip
- Rejected: after the bootstrap, the lock records every installed commit, and `SHA256SUMS`
  already protects the download.

### Keep the single-commit release routine
- The routine collapses the history into one commit, deletes the previous tag and release, and
  force-pushes `master`.
- Cons: at each release, every pinned tag disappears and every locked harness commit becomes
  unreachable; files from an older release can never be adopted.
- Rejected: locks and starters need published commits to stay reachable.

### Collapse the history, but keep the old tags
- Cons: adoption and `--verify-engine` would have to accept a commit on any release tag, also an
  old tag with a known defect (ADR-014).
- Rejected.

### Signed releases
- Deferred: `SHA256SUMS` covers transport integrity. A signature (for example a Sigstore
  attestation) adds identity, and its trigger is a request from a consumer who verifies it.

## Consequences
- An upgrade can no longer overwrite user state, because that state is in the target's `fleet/`
  directory, and no install step expands files into a target.
- The first install needs network access and git, like every later install.
- The README has one install story for all platforms: get the engine once, run it, and let it
  install the rest.
- The history grows by one commit per release, so it stays short and every lock stays valid.
- `build_release.py` builds the bootstrap zip, `SHA256SUMS` and the notices check, not a copy of
  the live tree.
