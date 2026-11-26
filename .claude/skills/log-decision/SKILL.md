---
name: log-decision
description: Record an architectural decision for Doc Keeper and propagate it across the docs. Use whenever a design choice is settled (storage, models, Paperless config, pipeline, security, tooling) so docs/DECISIONS.md stays the single source of truth. Trigger on "let's go with", "decision:", "we'll use X instead of Y", or after resolving an open question.
---

# Log a decision

1. **Read** `docs/DECISIONS.md` and find the highest `ADR-0NN`.
2. **Add the ADR at the top** of `## Decisions` (newest first):
   ```
   ### ADR-0NN - <short title>
   **YYYY-MM-DD.** <the choice, why, what was rejected and why>. <"Supersedes ADR-0MM" if reversing.>
   ```
   Use today's date from the session context. No em dashes.
3. **Close the open question** it answers (`*Resolved:* Q-N → ADR-0NN`); add any new questions.
4. **Propagate:** grep docs and code comments for the old choice or duplicated rationale and
   replace with a link `(see ADR-0NN)`. Check `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`,
   `docs/RUNBOOK.md`, `CLAUDE.md` hard constraints, `config.py` defaults.
5. **Memory:** update the project memory if the decision is durable.
6. **Commit** on the current PR branch: `decision: ADR-0NN <title>`, listing propagated files.

Guardrails: never restate rationale in two places; if a decision contradicts a CLAUDE.md hard
constraint, stop and ask the owner first.
