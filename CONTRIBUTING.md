# Contributing

Thank you for your interest. This page says how to propose a change, how to build and test, and how a release is made.

By taking part, you accept the [Code of Conduct](CODE_OF_CONDUCT.md).

## Propose a change

- **A bug or an idea:** open an [issue](https://github.com/StefanoZaghi1987/ClaudeHarness/issues/new/choose).
- **A security problem:** do not open an issue. [SECURITY.md](SECURITY.md#reporting-a-vulnerability) says how to report it in private.
- **A small fix:** open a pull request against `master`.
- **A larger change:** open an issue first, so the design is agreed before you write the code.

`master` holds one commit per release ([ADR-016](docs/decisions/ADR-016-the-history-starts-at-v2.0.0.md)). So an accepted pull request is not merged by itself: its change goes into the commit of the next release.

## Where things are

| You want to change… | Look at |
|---|---|
| the workflow | `WORKFLOW.md` and `workflow/` |
| a subagent, the rule or a skill | `agents/`, `rules/`, `skills/` |
| the engine | `skills/skills-resync/scripts/`: `resync.py` is the entry point, `resync_engine/` holds the modules, `resync_selftest.py` holds the fixtures |
| what an install contains | `starters/harness/manifest.tsv` |
| the build of a release | `build_release.py` and `tests/` |

A new file in `agents/` or `rules/`, or a new directory in `skills/`, needs a row in both starters. The build fails without it.

## Rules for the documents

- Write short sentences in plain English, and explain a term at its first use or link to the [glossary](docs/GLOSSARY.md).
- Give each fact one home, and link to it from the other pages.
- The [specification](docs/SPEC-fleet-targets.md) describes the engine as it is now: edit the sentence, and add no revision notes.
- A decision goes into a new record in [`docs/decisions/`](docs/decisions/). An accepted record is not rewritten: a later one supersedes it.
- The files in `prompts/` are a historical record. Do not change them.

## Build and test

You need Python 3.8+ and git 2.30+, and nothing else.

```bash
python build_release.py dev                                          # check the tree, build into dist/
python -B -m unittest discover -s tests                              # the tests of the build, the install and the upgrade
sh skills/skills-resync/scripts/resync.sh --self-test                # the fixtures of the engine
```

The self-test works in a scratch directory and never touches your real setup. On Windows and macOS it can take many minutes.

`python build_release.py [version]` checks the tree, then builds into `dist/`. It uses no network. It checks that:

- each starter is a fleet that the engine accepts, its harness rows match the files of this repository, all of them name one release tag, and each third-party row has a locked commit;
- `CHANGELOG.md` has a section for that release;
- `starters/THIRD-PARTY-NOTICES.md` is current, and each third-party repository has a license entry;
- each skill has a `SKILL.md` with a valid `name`, a `description` and a `compatibility`.

The zip holds `skills/skills-resync/` and `starters/`, and nothing else, because the engine installs the rest from git. `dist/` gets it twice, as `claude-harness-<version>.zip` and as `claude-harness.zip`, with the checksums of both in `SHA256SUMS`. After a change to `licenses.tsv`, `licenses/`, or the rows and patches of a starter, `python build_release.py --write-notices` writes the notices again.

Two workflows run on GitHub. `validate` runs for every push and every pull request: the build, the tests and the self-test on Windows, Linux and macOS, and the self-test also on Python 3.8 and in a container. `release` runs on `v*` tags.

## Publish a release

This part is for the maintainer. A release is one commit on top of the last release.

1. Change `@v<version>` to the new version in the harness rows of both starters.
2. Add a section for the version to `CHANGELOG.md`, with its changes under the headings Engine, Rows, Patches, Agents, Rules and Documentation.
3. Run `python build_release.py --write-notices`, then the build and the tests.
4. Commit everything as one commit on `master`, and check that commit:

   ```bash
   git fetch --tags
   python build_release.py --check-tag v<version>
   ```

5. Push `master`, and wait for `validate`.
6. Create the tag and push it:

   ```bash
   git tag -a v<version> -m "v<version>"
   git push origin v<version>
   ```

The `release` workflow then repeats the self-test, the release checks and the tests, and attaches the two zips and `SHA256SUMS` to a GitHub Release.

`--check-tag` runs every check of the build on the tree. It also checks that the starters name this release, and that the commit descends from the previous release tag. It refuses a tree with an uncommitted change to a tracked file, because the checks read the files on disk and not the commit; untracked files do not count. Run it before you create the tag: a published tag never moves, so an error found after the push costs a version number.
