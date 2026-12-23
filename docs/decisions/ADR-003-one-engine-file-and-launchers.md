# ADR-003: One engine file, one test file, two launchers with no logic

## Status
Superseded by ADR-012

## Date
2026-12-20

## Context
ADR-002 moves the engine to Python. The code can be one file or a package of modules. Two facts
decide the shape:

- With ADR-001 the engine updates its own directory. Code that loads later in the same run could
  load the new version after the swap, which gives two versions inside one run.
- Python writes a bytecode cache (`__pycache__`) beside every module it imports. In the engine's
  own skill directory, that cache is a local file that upstream does not have, so the engine row
  would always read as changed.

## Decision
- `scripts/resync.py`: the whole engine, in sections, one class per concern (target, sources,
  plan, apply, lint, lock).
- `scripts/resync_selftest.py`: the fixtures. Only `--self-test` imports it.
- `scripts/resync.sh` (POSIX `sh`) and `scripts/resync.cmd` (cmd and PowerShell): launchers with
  no logic. Each finds `python3`, `python` or `py -3` and starts `resync.py` with `-I -B`
  (isolated mode, no bytecode).
- The engine sets `sys.dont_write_bytecode` before it imports the test file.
- In `resync.cmd`, the call to Python is the last line: `cmd.exe` reads a batch file line by line
  while it runs, so nothing may follow the call when the file can change under it.

**Trigger to split.** Move to a package when the engine file grows past about 3,000 lines, or
when a second tool needs the engine as a library.

## Alternatives Considered

### A package of modules
- Pros: one module per concern; easier to reuse as a library.
- Cons: run as a directory, its module names become top-level names and can hide
  standard-library modules; every module must load at start to avoid a mixed-version run; a
  self-update must copy the whole package; every launcher must turn off bytecode.
- Rejected for now: the self-update and isolation hazards weigh more than modularity. The split
  trigger above records when to revisit this.

## Consequences
- One file loads completely at start, so the self-update of ADR-004 copies one file.
- Isolated mode (`-I`) means no module in the user's project can be imported in place of an
  engine module.
- The engine file is long. Clear sections and classes keep it readable, as the bash is today.
