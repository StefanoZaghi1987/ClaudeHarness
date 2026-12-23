# ADR-010: Runtime explanations are in English unless the Claude Code `language` setting asks otherwise

## Status
Accepted

## Date
2026-12-20

## Context
The issues require that everything this repository produces is in plain, technically correct
English, and that a user can choose the language of the explanations shown at run time (the plan
presentation and the confirmation question). Machine-readable output must stay language-neutral.

Facts checked on 2026-12-20 (settings reference of Claude Code): `language` is a documented
setting in any settings file. Its value is free text ("italian", "japanese"). Claude Code passes it
to the model as an instruction to answer in that language. It is unset by default, and unset does
not mean English. No environment variable exposes it to scripts.

## Decision
- The engine prints stable codes (states, actions, risk levels) and short English text. Its JSON
  plan uses stable English keys and codes only. It never translates.
- The skill procedure tells the agent to present the plan and ask for approval in English, unless
  Claude Code's `language` setting names another language. The clarity rules (short sentences, the
  answer first, every term explained at first use) apply in every language.
- Codes, file names and commands are never translated, in any language.

## Alternatives Considered

### A `language` key in each target's configuration
- Rejected: a second setting for a choice that Claude Code already records once per user.

### English only
- Rejected: it does not meet the requirement of the issues.

## Consequences
- No new configuration. A user who sets `"language": "italian"` gets Italian explanations
  from the same procedure.
- The engine stays simple: it never renders text in more than one language.
