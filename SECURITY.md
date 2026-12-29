# Security

This repository ships configuration, not a service. This page describes what you trust when you
install it, and what the engine checks.

## Supported versions

Only the latest [release](https://github.com/StefanoZaghi1987/ClaudeHarness/releases) is
supported. There are no maintenance branches.

## The trust model

### A skill is a prompt, and a prompt is the thing the model obeys

`skills-resync` installs skills, agents and rules from git repositories into a target, for
example `~/.claude` or the `.claude` of a project. The engine never runs the files that it copies.
But Claude Code loads them as instructions, and the model follows them in your sessions, with your
tools and your credentials. A skill can also hold scripts. The row `skills-resync` is the engine
itself, so an update of that row changes the program that runs next.

> **When you vendor a skill, you trust the people who control its source. You trust them as much as
> anything else that can tell the model what to do.**

The `fleet/manifest.tsv` of the target names the source of each row. A `git+` row names its
repository. A plugin row (`plugin@marketplace`) names only its marketplace, whose address is in
`fleet/marketplaces.tsv`. The catalog of that marketplace names the repository, and its owner can
point the entry at another one with no change to your manifest. So you trust the owner of each
catalog too. The plan shows the repository of each write, and `fleet/lock.tsv` records the
repository of each installed row. You trust the owner of each of these repositories. A **starter**
is a fleet that is ready to install: it names its rows in `manifest.tsv`, and its `lock.tsv`
records the repository and the commit of each third-party row.
[`starters/author/manifest.tsv`](starters/author/manifest.tsv) and
[`starters/author/lock.tsv`](starters/author/lock.tsv) hold the 45 third-party rows of the
author's fleet. [`starters/harness/manifest.tsv`](starters/harness/manifest.tsv) holds the seven
rows of this repository, and no third-party row.

This diagram shows who can change what reaches your sessions, and where you decide:

```mermaid
flowchart LR
    SRC["Source repository<br/>its owner can change it"] -->|"--refresh"| CACHE["Cache of the engine<br/>git objects, never run"]
    CAT["Marketplace catalog<br/>its owner names the repository"] --> SRC
    MAN["fleet/manifest.tsv<br/>you name the sources"] --> PLAN["--plan<br/>sources, commits, risks, plan id"]
    CACHE --> PLAN
    LOCK["fleet/lock.tsv<br/>the installed commits"] --> PLAN
    PLAN --> YOU{{"You read the plan<br/>and approve its id"}}
    YOU -->|"--apply"| TARGET["Target<br/>Claude Code loads it"]
```

### Some sources are pinned and some are not

| Source | What the engine reads | What that means for you |
|---|---|---|
| A catalog entry with a `sha` | that commit | It cannot change under you. A new `sha` in the catalog shows in the plan. |
| A tag (`git+<repo>@<tag>`, or a catalog entry with such a `ref`) | the commit of the tag | It changes only when the publisher moves the tag, or pushes a branch of the same name: the engine reads a ref as a branch before a tag. |
| A branch (`git+<repo>@<branch>`, a catalog entry with such a `ref` or with neither `ref` nor `sha`) | the newest commit of the branch | **Mutable by design.** Whoever can push to that branch can change what a plan offers you next. |
| A catalog entry that is a path inside the marketplace repository | the commit of the ref in `fleet/marketplaces.tsv`: a branch, or a tag; the default branch when the line has no ref | **Mutable when that ref is a branch or absent.** Whoever can push to that branch can change what a plan offers you next. |

Think before you adopt a source that is a branch. It gives you the newest version, and no pinned
commit.

The lock, `fleet/lock.tsv`, records the source, the commit and the tree hash of each installed
row. A source that moves changes nothing until you apply a plan. The engine takes content only
from the source that the manifest, or for a plugin row the catalog, names, never from the
address in a lock line. It blocks a row whose locked commit is in no branch or tag of its source
(`unreachable-commit`), and a row whose tree does not match the lock line (`lock-mismatch`).
When the source address changed and the new source lacks the commit, the engine treats the
commit as unknown. A plan marks a changed source address with the risk `source-change`.

In a project, the manifest and the lock are committed files. The content of the project's
`.claude`, its engine included, is trusted like the project itself. If you have your own engine,
`--verify-engine` checks the engine of the project, and the skill runs that engine only when the
check passes. The engine loads no byte code from its directory, so the check covers every file
that the engine runs.

### The review step

Nothing is written to a row before `--apply`. `--plan` lists each write with its source, its
commits and its risk, and ends with a **plan id**. `--diff <name> --incoming` shows what the plan
writes for one row. When the plan holds a row back because your patch no longer applies to the new
text, the same command shows the best merge of your patch into it, conflict markers included.
`--apply --plan-id <id>` computes the plan again and writes only when the id is the same, so a
change after your approval stops the run. The skill `/skills-resync` shows the plan and asks once
before the first write.

For each row, `--apply` builds the new copy outside the target, applies your patch to it, sets the
regime, swaps the copy in, compares it byte for byte and records the commit. A patch that applies
to the new text is replayed onto it. Otherwise, when the text the patch was written against is
known and differs from the new text, the engine merges it as a three-way merge: that text, that
text with the patch, and the new text. Changes apart merge. A change of an edited line, or of the
line beside it, is a conflict: then the engine holds the row as `patch-rejects`, writes nothing
for it, and the plan names the files. After a clean merge, `--apply` writes the patch again from
the new copy, or removes it
when upstream has made the same edit. A plan can also leave a patch out (`--no-patch <name>`, the
risk `patch-drop`): the row is then updated without your edit, and the patch file is renamed
beside the others, `<name>.patch.rejected`, until `--snapshot <name>` replaces it. Nothing in
these steps deletes your edit. When a step fails, it puts the previous copy back. The engine never
deletes a copy that it could not put back: it keeps the copy in `fleet/.kept-<random>/` and blocks
every plan of that target until you resolve it.

None of these checks tells you whether you want the model to read the new text. Read the plan and
the diff before you approve.

### The two starters

The repository ships two starters. [`starters/harness`](starters/harness/manifest.tsv) holds the
seven rows of this repository: the four subagents, the effort rule and the two maintenance skills.
It has no third-party row, and no patch. [`starters/author`](starters/author/manifest.tsv) is the
fleet the author installs and uses: 52 rows, 45 of them third-party, with 14 local edits saved as
patches. Its [`RULINGS.md`](starters/author/RULINGS.md) gives the reason for each row and each
edit, and you can take the fleet as it is and remove the rows you do not want. Start from
`starters/harness`, and add only the rows whose sources you trust.

### What the rest of the repository does

- The four subagents in `agents/` have only `Read`, `Grep` and `Glob`, except `code-reviewer`.
  It also has `Bash`, for one purpose: it runs `git diff` to collect its own diff.
- `rules/effort-escalation.md` sets the policy for the reasoning effort, and nothing else.
- `model-config-sync` fetches the official Claude Code documentation over the network and
  **never applies an edit without your approval**.
- `build_release.py` checks the tree and builds the release zip. It has no dependencies. Its build
  starts the engine and git, and makes no network call. Its `--check-starters` installs each
  starter into a scratch target, and reports the third-party rows that are behind upstream or
  whose patch rejects. That check contacts the network only to fetch the sources, which git does;
  it reads what the sources ship, and runs none of it.
- The GitHub Actions workflows pin every action to a full commit SHA, not a floating tag.
  `fleet-drift.yml` runs `--check-starters` every week, and by hand.

A release carries `SHA256SUMS` beside its zip, and the checksum protects the download. The lock
covers a row from the time it has a lock line. A starter brings the lines of its third-party rows,
so a first install gives the commits that the release was tested with. The newest commits of every
row are a second plan, in update mode. A starter has no lock line for the harness rows, the engine
included, so their first install trusts the release tag.

### Run the self-test first

```bash
sh ~/.claude/skills/skills-resync/scripts/resync.sh --self-test
```

The self-test runs the fixtures of the engine in a scratch directory and never touches your real
setup. Run it once on a new machine. [Install](docs/INSTALL.md) has the commands of the install.

## Reporting a vulnerability

Use the **private vulnerability reporting** of GitHub on this repository (Security → Report a
vulnerability). Do not open a public issue.

Please report:

- anything that lets a third party change the content of a target without the confirmation step;
- anything that makes `--apply` leave a row partially replaced;
- anything in the shipped subagents or rule that gives them more tool access than this page
  describes.

This is a personal project with no service-level commitment. Expect a best-effort reply, with no
guaranteed time.
