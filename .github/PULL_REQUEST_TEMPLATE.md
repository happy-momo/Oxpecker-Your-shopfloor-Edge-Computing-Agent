## Summary

<!-- One or two sentences: what this change does and why. Reference the issue
if one exists (e.g. "Closes #12"). -->

## Scope

- [ ] Connector / ingest
- [ ] Deterministic analytics / trust gate
- [ ] LLM routing / gateway / context
- [ ] HMI (Vue)
- [ ] CLI
- [ ] Server / API / SSE
- [ ] Deployment (Docker / systemd) / CI
- [ ] Docs / packaging / version

## Behaviors to verify

<!-- Check the ones this change touches, and note any deterministic claim the
PR makes about data (coverage, trust, verdicts) that a reviewer can reproduce:

- [ ] Reproduces offline in demo mode (`oxpecker web config.demo.json --demo`)
- [ ] Deterministic path unaffected (no LLM in the fact layer)
- [ ] Refusals/gated outcomes still recorded in the audit runlog
- [ ] No credentials / endpoints / mock-data sources added to the repo

## Test status

- Backend: `pytest -q` — N passed
- HMI: `npm run typecheck` + `npm test` — N passed

## Notes

<!-- Anything a reviewer must know to evaluate this safely -->