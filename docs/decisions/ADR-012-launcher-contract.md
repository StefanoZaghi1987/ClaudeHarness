# ADR-012: One engine file, one test file, and launchers that start an isolated UTF-8 interpreter

## Status
Accepted

## Date
2026-12-20

## Supersedes
ADR-003. The shape is the same. Two parts of the launcher contract changed: the interpreter
flags, and the form of the call in `resync.cmd`.

## Context
ADR-002 moves the engine to Python. Three facts decide the shape of the code and of its
launchers:

- With ADR-001 the engine updates its own directory. Code that loads later in the same run could
  load the new version after the swap, which gives two versions inside one run.
- Python writes a bytecode cache (`__pycache__`) beside every module it imports. In the engine's
  own skill directory, that cache is a local file that upstream does not have.
- On Windows, a Python process whose output goes to a pipe writes in the ANSI code page (cp1252)
  and ends lines with CRLF. A non-ASCII path such as `C:\Users\Nicolò` then reaches the caller as
  bytes that are not UTF-8, and a TSV or JSON reader sees a `\r` at the end of each line. The bash
  engine avoided this with `PYTHONUTF8=1`. The flag `-I` implies `-E`, so Python ignores that
  variable.

Gate 1 found a fourth fact. After a `call` returns, `cmd.exe` reads the batch file again from the
byte offset where it stopped. When a self-update has replaced `resync.cmd` with a longer file,
`cmd.exe` reads text from the middle of the new file and runs it as a command. A call on the last
line is therefore not safe.

## Decision
- `scripts/resync.py`: the whole engine, in sections, one class per concern (target, sources,
  plan, apply, lint, lock).
- `scripts/resync_selftest.py`: the fixtures. Only `--self-test` imports it. The engine sets
  `sys.dont_write_bytecode` before it imports the file.
- `scripts/resync.sh` (POSIX `sh`) and `scripts/resync.cmd` (cmd and PowerShell): launchers with
  no logic. Each finds `python3`, `python` or `py -3`, checks that the version is 3.8 or later,
  and starts `resync.py` with `-I -B -X utf8` (isolated mode, no bytecode, UTF-8 mode). A
  launcher keeps the interpreter's path and its own arguments (`-3` for `py`) in two variables, so
  that the path can be quoted alone.
- `resync.sh` starts Python with `exec`, so no shell process stays open with its working directory
  or the launcher file inside the engine's directory.
- At start, the engine reconfigures `stdout` and `stderr` to UTF-8 with `newline='\n'`.
- In `resync.cmd`, the call and the exit are one parsed line:

  `"%PY%" %PYARGS% -I -B -X utf8 "%~dp0resync.py" %* & exit /b`

  `cmd.exe` parses the whole line before it runs it, so it never reads the file again after
  Python starts. `exit /b` with no number keeps Python's exit code.

**Trigger to split.** Move to a package when the engine file grows past about 3,000 lines, or
when a second tool needs the engine as a library. A package changes only what the self-update
copies (ADR-013): the whole package directory instead of two files.

## Alternatives Considered

### A package of modules now
- Pros: one module per concern; easier to reuse as a library.
- Cons: run as a directory, its module names become top-level names and can hide
  standard-library modules; every module must load at start to avoid a mixed-version run; every
  launcher must turn off bytecode.
- Rejected for now. The split trigger records when to revisit this.

### `PYTHONUTF8=1` set by the launchers
- Rejected: `-I` ignores every `PYTHON*` variable, and dropping `-I` would let a module in the
  user's project replace an engine module.

### The call to Python on the last line of `resync.cmd`
- Rejected: `cmd.exe` reads the file again after the call returns. The last line is not the end
  of the reads.

## Consequences
- One file loads completely at start, so the self-update copies one file.
- Isolated mode means no module in the user's project can be imported in place of an engine
  module.
- The JSON plan and every path the engine prints are UTF-8 with LF line ends, on every platform.
- `cmd.exe` interprets `& | < > ^ %` in the arguments before Python starts. For a path that
  holds one of these characters, the user starts `resync.py` directly with the same flags.
- The self-test has a fixture with a non-ASCII target path, and the Windows CI job checks that
  `resync.cmd` returns the engine's exit code to PowerShell.
