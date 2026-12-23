# ADR-002: The engine runs on Python and git only

## Status
Accepted

## Date
2026-12-20

## Context
The engine must run on Windows, macOS and Linux, on a host and inside a container (for example a
Canonical Workshop container, or a dev container). Today it is 2031 lines of bash, with Python
embedded in heredocs for parsing and hashing. So it needs three runtimes: bash, Python and git.

Facts checked in the official documentation on 2026-12-20:

- Claude Code on native Windows no longer requires Git for Windows. Without Git Bash, it uses a
  PowerShell tool. In that shell, `bash` starts WSL, which sees a different home directory.
- The native installer of Claude Code ships a standalone binary, so Node.js is not guaranteed.
- No runtime is guaranteed on all platforms. git is needed in every option, because every
  upstream is a git repository.

## Decision
The engine runs on **Python 3.8 or later, and git**. bash is no longer required.

## Alternatives Considered

### Extend the bash
- Pros: no port, no regression risk now.
- Cons: three runtimes; it cannot run on a PowerShell-only Windows machine; JSON plans, locks and
  several targets would go into more heredocs.
- Rejected: the new features make the weak points of bash worse.

### A compiled binary (Go or Rust)
- Pros: git is the only dependency.
- Cons: one binary per operating system and CPU (Workshop supports amd64, arm64 and riscv64);
  an opaque binary contradicts the trust model in `SECURITY.md`; with ADR-001 the engine would
  download and run a new binary when it updates itself, and no plan could show that change.
- Rejected: reviewability is a hard requirement for a tool that writes model instructions.

### Node.js
- Rejected: not guaranteed by the native installer.

### PowerShell 7
- Rejected: not installed by default on Linux, macOS or Workshop images.

## Consequences
- Python is not installed by default on Windows. It is already required today, so the
  requirement does not grow. The launchers print an install hint when no interpreter is found.
- Native path handling removes the `cygpath` and MSYS workarounds and the bash 3.2 limits.
- The same command runs from bash, zsh, PowerShell and cmd.
- The port must keep every platform fix of the bash engine (ADR-005).
