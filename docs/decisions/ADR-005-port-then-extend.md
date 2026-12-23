# ADR-005: Port the engine first, extend it after

## Status
Accepted

## Date
2026-12-20

## Context
The bash engine holds many fixes for real failures: a Windows rename refused while a directory is
open, CRLF in patches and hashes, a lock that tells a running owner from a killed one, an
interrupt in the narrow window after a move. Issues #3 and #5 change the behaviour of almost every
command. If the language and the behaviour change in the same step, a regression cannot be told
apart from an intended change.

## Decision
Two steps:

1. **Port.** `resync.py` has the same flags, the same output and the same results as
   `resync.sh`. Every bash fixture becomes a Python fixture. A **differential test** runs the
   old and the new engine on the same scratch worlds and compares their output and the final
   trees. CI runs both engines until the differential test is green on all three platforms. Then
   the bash engine is removed and `resync.sh` becomes a launcher.
2. **Extend.** Only after step 1, add targets, the manifest and lock, the plan, install and
   self-update.

## Alternatives Considered

### Write the new engine with the new features directly
- Pros: faster.
- Cons: no oracle for the old behaviour; each lost platform fix shows up only in use.
- Rejected.

### Strangler: new features in Python, old flags in bash, moved one by one
- Pros: small steps.
- Cons: two engines live together for a long time, and their boundary is environment variables
  and text output.
- Rejected.

## Consequences
- Step 1 adds no user-visible feature. Its value is a verified base.
- The differential test is temporary. It goes away with the bash engine.
