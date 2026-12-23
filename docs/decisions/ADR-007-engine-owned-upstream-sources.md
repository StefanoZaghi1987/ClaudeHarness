# ADR-007: The engine resolves upstream from its own sources, not from Claude Code plugin state

## Status
Accepted. Its consequences are amended by ADR-014 and ADR-015.

## Date
2026-12-20

## Context
Today `plugin@marketplace` rows resolve through Claude Code's plugin state:
`plugins/installed_plugins.json` and the marketplace clones under `plugins/marketplaces/`.
`--refresh` runs `claude plugin marketplace update`, which updates every marketplace of the user,
not only the ones the fleet uses. `--clean` sweeps orphaned clones in the plugin cache.

The official documentation does not describe that layout as a stable interface. A new computer
or a fresh container has none of it, so most rows read `upstream-missing`, although every
upstream is a public git repository.

Two more defects came out of the analysis:

- A `{source: github}` catalog entry resolves to the marketplace clone. That is correct only when
  the plugin repository is the marketplace repository; otherwise the engine compares against
  the wrong tree and gives no warning.
- The catalog now documents more source kinds (`git-subdir`, `url` with `ref` and no `sha`,
  `npm`, `archive`, `command`), and the engine handles none of them.

## Decision
- Rows keep the `plugin@marketplace` form. A small source table in the target maps each
  marketplace name to its public git URL.
- The engine clones each catalog into **its own cache** and reads the plugin entry there. It
  supports every git-based kind: relative path, `github` (any repository), `url` and
  `git-subdir`, each with `sha` or `ref`. `npm`, `archive` and `command` are reported as
  unsupported.
- `git+<repo>@<ref>` rows work as today, with tags and commits as refs too.
- The engine never reads or writes Claude Code plugin state. `--refresh` no longer runs
  `claude plugin marketplace update`, and `--clean` no longer touches the plugin cache.

## Alternatives Considered

### Rewrite every row as `git+<url>@<ref>`
- Pros: one simple grammar.
- Cons: the curator's pins in the catalog are lost; each row must name a repository and a ref by
  hand.
- Rejected.

### Plugin state first, declared URLs as a fallback
- Pros: no extra fetch where plugins are installed.
- Cons: a stale install cache can win; two paths to test; a fresh container works only through
  the fallback.
- Rejected.

## Consequences
- The engine needs network access for `--refresh`, and only there.
- Cache entries are keyed by repository and commit, so they never change once fetched.
- Cleaning orphaned plugin clones is no longer the engine's job.
