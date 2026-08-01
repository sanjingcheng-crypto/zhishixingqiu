# Domain Docs

This is a single-context repository.

## Before exploring

- Read root `CONTEXT.md` and use its canonical domain terms.
- Read ADRs under `docs/adr/` that affect the area being changed.
- If either location is absent, proceed silently; `domain-modeling` creates entries lazily when decisions resolve.

## Consumer rules

- Do not substitute terms that `CONTEXT.md` explicitly marks to avoid.
- If a needed domain concept is missing, reconsider the wording or note the gap for `domain-modeling`.
- Surface any proposal that contradicts an existing ADR instead of silently overriding it.
