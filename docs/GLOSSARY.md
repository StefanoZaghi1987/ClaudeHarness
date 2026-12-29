# Glossary

The documents of this repository use these words with a specific meaning.

## The harness and Claude Code

| Term | Meaning |
|---|---|
| **harness** | The whole setup around the model: subagents, rules, skills and settings. This repository is a harness. |
| **skill** | A folder with a `SKILL.md` file that teaches Claude Code one specific job. |
| **manual skill** | A skill that only you can start, by its name. Its frontmatter has `disable-model-invocation: true`. |
| **subagent** | A helper agent with its own context window, its own model and its own tools. You start it by name, it does one job, and it reports back. |
| **rule** | A small instruction file. Claude Code loads it in every session, so it affects every turn. |
| **context window** | Everything the model can see in one turn. It is shared and limited. |
| **vendored skill** | A skill copied from its plugin or source repository into your own `skills/` folder. No update of the plugin or the repository can change or remove the copy. |

## The workflow

| Term | Meaning |
|---|---|
| **phase** | A durable step in the work. It has a goal, produces an artifact, and ends at a stated exit criterion. |
| **gate** | An agent review, then a human approval. Work moves forward only through a gate. |
| **artifact** | What crosses the boundary between two phases: a file, at a known path, that the next phase reads. Anything that is not in an artifact is dropped at the boundary. |
| **route** | One worked path through all five phases, with one choice of tools for each phase. The shape of the job decides the route. A route is advice, not a requirement. |

[WORKFLOW.md](../WORKFLOW.md) explains these four words with examples.

## The engine

| Term | Meaning |
|---|---|
| **engine** | The program of the skill `skills-resync`. It installs and updates the rows of a target. |
| **target** | A directory shaped like `.claude` that holds `fleet/manifest.tsv`: your `~/.claude`, the `.claude` of a project, or another folder. |
| **user target** | `$CLAUDE_CONFIG_DIR`, or `~/.claude` when that variable is unset. |
| **fleet** | All the rows of one target. |
| **row** | One skill, one agent, one rule or one shared directory that the engine keeps in step with its source. |
| **source** | The git repository that a row comes from, and the branch, tag or commit in it. |
| **manifest** | `fleet/manifest.tsv`: the rows you want. You write it. |
| **lock** | `fleet/lock.tsv`: the installed commit of each row. Only the engine writes it. |
| **patch** | `fleet/patches/<name>.patch`: your saved edits to a row. The engine replays them onto each new copy, as a three-way merge when the new copy has changed. |
| **three-way merge** | The replay of a patch onto a copy that has changed. Three versions of each file meet: the locked tree, that tree plus the patch, and the new tree. Changes in different parts of the file merge into one. |
| **conflict** | A change that a three-way merge cannot settle: the same or adjacent lines changed on both sides, a file that one side changed and the other deleted, a file both sides add with another content, or a binary file changed on both sides. The row is then `patch-rejects`, and the plan holds it. |
| **rulings** | `fleet/RULINGS.md`: the reasons for your edits and your regimes. You write it. |
| **regime** | Whether the model may start a skill by itself (`auto`), only you may start it (`slash`), or the choice of the source stays (`upstream`). |
| **starter** | A ready set of `fleet/` files. `--init` copies it into a new target. The repository ships two: `starters/harness` and `starters/author`. |
| **plan** | The exact list of the writes that `--apply` makes. |
| **plan id** | A short hash of the plan. `--apply` writes only when the id is the one that you give. |
| **cache** | The engine's own copies of the source repositories, outside every target. You can delete it at any time. |
| **kept copy** | A previous copy that the engine could not put back. The engine never deletes it, and blocks every plan of the target until you resolve it. |

[The specification](ENGINE.md#1-terms) has the exact definitions.
