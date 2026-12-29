# Learning guide — understand Oxpecker by using it

[中文版](learning-guide.zh-CN.md) · [Docs index](README.md) ·
[Quick start](quickstart.md) · [Operations manual](manual.md)

The quick start gets you running; this guide gets you *fluent*. Each chapter
pairs one concept with a hands-on exercise you can run against the offline
demo, and a checkpoint that proves you saw the real behavior — not a
description of it. Work through them in order the first time; afterwards
they stand alone as refreshers.

**Prerequisite:** a running demo ([quick start §1](quickstart.md#1-boot-it-pick-one-path)).
Chapters 1–5 need nothing else; chapter 6 needs a config file you can edit.

## Concept map

```
measurement ──► trust gate ──► interpretation ──► operator
   (numpy)      (refuse or      (LLM, bounded      (card / report / answer)
                 pass)          context)                │
      ▲                                                 ▼
      │                                            feedback + vote
      │                                                 │
  snapshots ◄── collect ◄── device          MEMORY.md ◄─┘ (learn pass)
                                                │
                        knowledge bundle ◄──────┘ (export / restore)

        self-monitor watches the whole loop; the audit runlog records every step
```

Every arrow is a chapter below. The one sentence to keep: **the model never
computes a measurement, and every refusal is a recorded decision.**

## Chapter 1 · Facts: the deterministic engine

**Concept.** Each collection window becomes an `AnalyticsSnapshot`:
statistics, threshold-band exceedance runs, trends, coverage, sample counts,
freshness — all computed in numpy. Window states (`healthy / partial /
insufficient / unknown / offline / planned_downtime`) are *computed, never
LLM-judged*. This is the fact spine everything else stands on.

**Exercise.**
1. Open an asset's detail page and watch one full collection cycle.
2. Find the same window on disk: `workspace/assets/<id>/snapshots/*.json`.
   Match the chart's mean/max/coverage against the JSON fields.
3. CLI equivalent, no LLM involved at all:
   `oxpecker run config.demo.json <asset>`.

**Checkpoint.** You can point at a number in the UI and name the snapshot
field it came from. If you can't, the number shouldn't be there — that's the
product's own rule.

**Go deeper:** [manual §1 concepts](manual.md), [DESIGN.md](../DESIGN.md).

## Chapter 2 · Trust: gates and honest refusal

**Concept.** Before Q&A or a deep report, the read gate checks snapshot
presence, freshness, coverage, and sample sufficiency. Missing or stale data
stops the model call *before it happens*. One deliberate exception: a thin
window that already carries a deterministic warn/critical verdict passes
*degraded* with an explicit low-confidence annotation — a real alarm is
never buried by a coverage verdict.

**Exercise.**
1. Ask a question about a healthy asset → note the data-scope metadata
   (which snapshot, what window) attached to the answer.
2. Stop the simulator (or pick an asset with no data) and ask again → the
   gate refuses, the reason is shown, and **no provider call is made**.
3. Open the audit page → find the `qa` row with outcome `gated` and the
   refusal reason. Refusals are rows, not silence.

**Checkpoint.** You have seen the same question answered and refused, and
can explain which gate condition changed.

**Go deeper:** [manual gate table](manual.md), `oxpecker/analytics/gates.py`.

## Chapter 3 · Interpretation: routing, fallback, bounded context

**Concept.** Tasks route to different providers: interactive Q&A and routine
summaries on a fast non-thinking model (seconds); learning and deep reports
on a thinking model. On timeout or API failure the gateway falls back
locally and stamps `degraded: true` plus the provider actually used. Context
is bounded — compressed snapshot, asset profile, a relevance-ranked slice of
knowledge — never the raw series. An oversized prompt is refused *before*
the provider call (`prompt_too_large` in the runlog).

**Exercise.**
1. Ask a question and generate a deep report back-to-back; compare elapsed
   times in the audit rows (fast lane vs thinking lane).
2. In the report, find the provider metadata and the degraded flag.
3. With a real provider configured ([LLM setup](llm-setup.md)), stop Ollama
   mid-question and watch the fallback stamp — or read the circuit-breaker
   behavior in `provider_breaker_threshold` / `provider_breaker_cooldown_s`.

**Checkpoint.** You can read an audit row and say which provider answered,
whether it degraded, and what it cost in tokens.

**Go deeper:** [LLM setup](llm-setup.md), [manual §2 LLM governance](manual.md).

## Chapter 4 · Feedback: acknowledgements and votes become evidence

**Concept.** Two operator signals feed the system, and they are deliberately
different:

- **Acknowledgement + note** — "I handled this, here's what I did." The note
  lands in `feedback.jsonl` verbatim and is consumed by the next learn pass
  (feedback never *triggers* learning — each pass costs a model call).
- **Triage vote** — "was this card helpful?" One click, optional, signature
  optional. Only explicit votes count toward the useful rate. **Silence is
  not approval** — with zero votes the panel shows `—`, not 0%.

The quality baseline (`/api/stats` → `triage`; Settings → Triage quality)
aggregates the on-disk triage ledger and vote feedback: hit rate = delivered
cards (degraded included) ÷ all requests; honest refusals listed separately;
totals, per-asset, and weekly for the last 8 ISO weeks. No new storage.

**Exercise.**
1. Acknowledge an alert with a one-sentence note; find it in the asset's
   `feedback.jsonl` and in the feedback ledger UI.
2. Open the triage card on the same alert, vote **Useful**.
3. Settings → Triage quality: watch the vote count go from 0 to 1 and the
   useful rate appear. Check the per-asset row and the ISO-week row.

**Checkpoint.** You can state the difference between the hit rate and the
useful rate, and why a refused request lowers neither.

**Go deeper:** [manual §5–6](manual.md), [API reference](api-reference.md).

## Chapter 5 · Knowledge: the learning loop and its guards

**Concept.** A scheduled learn pass distills observed behavior into a
git-versioned per-asset `MEMORY.md`. Three guards keep it honest:

- **Learn gate** (soft/strict) keeps low-quality input out of verified
  knowledge.
- **Validation** rejects untraceable numbers (every figure must trace to a
  snapshot within tolerance), excessive growth, and section deletion.
- **Conservative conflict policy** keeps contradicting claims *contested* —
  excluded from retrieval — unless snapshot evidence corroborates them.

The retrospective evaluation loop (`eval_cron`) samples historical
snapshots, asks the model, has a reviewer role score the answers, and
archives a ledger: the observable answer to "did learning actually help?"

**Exercise.**
1. Trigger a learn pass (`oxpecker learn config.demo.json <asset>` or the
   HMI action) and diff `MEMORY.md` — your chapter-4 note should appear in
   the 运维反馈记录 section even if the model pass fails.
2. Run `oxpecker eval config.demo.json <asset>` and read the evaluation
   ledger.
3. For the full offline quality evidence, run
   `oxpecker benchmark config.demo.json --llm` (needs the checkout) and
   compare against the archived [benchmark reports](benchmarks/).

**Checkpoint.** You can name the three guards and what each one rejects.

**Go deeper:** [manual §6](manual.md), [DESIGN.md](../DESIGN.md),
`oxpecker/learn/validator.py`.

## Chapter 6 · Resilience: self-monitoring, disk budget, backup, rollback

**Concept.** The agent watches itself and its own disk:

- **Self-monitor** (`selfcheck_interval_s`, floor 30 s; `0` = off) checks
  scheduler heartbeat, LLM queue backlog (`selfcheck_queue_max`, default 8),
  and model success rate (`selfcheck_llm_success_min`, default 0.5, minimum
  5 samples). Two consecutive failures raise an alert; recovery clears the
  streak; unacknowledged alerts dedupe with a 30-min resend cooldown. Self
  alerts land in the `_system` pseudo-asset ledger (subject `self`), show as
  "Oxpecker itself", and are **not** cleared by fleet-wide acknowledge.
  Machine webhook channels don't receive them unless explicitly subscribed
  to the `self` subject / `_system` asset.
- **Disk budget** (`workspace_budget_mb`, `0` = off): over budget, the
  oldest snapshots are thinned round-robin (at least 1 per asset);
  MEMORY/feedback/claims are **never** touched. If knowledge alone exceeds
  the budget, a critical self alert fires instead of deleting knowledge.
- **Knowledge bundle**: export carries MEMORY/claims/conflicts/feedback/
  learn_state/ASSET.md for every asset — no snapshots, no credentials.
  Restore is all-or-nothing (whole-bundle validation before the first
  write): **merge** appends unseen feedback only (local MEMORY wins);
  **replace** is disaster recovery, double-confirmed with signature +
  confirmation word.
- **Upgrade/rollback**: the workspace is plain files on a volume; upgrades
  replace code/image only. Cross-version compatibility is exercised by a
  rehearsal test: old-spelling workspace → normalized on upgrade (idempotent)
  → export → mixed-version bundle restore → unified on-disk format.

**Exercise.**
1. Set `"workspace_budget_mb": 1` in `config.demo.json`, restart, let the
   demo grow past it → watch the budget gauge in Settings turn red and a
   self alert appear in the alert center. Try fleet-ack: the self alert
   survives. Acknowledge it separately with your signature.
2. Export the knowledge bundle; delete an asset's `MEMORY.md` on disk;
   restore in **replace** mode (signature + confirmation word) → the file
   is back, byte-identical.
3. Walk the [deployment guide's upgrade/rollback section](../deploy/README.md#4-upgrade--rollback)
   once on your demo box *before* you ever need it on a real one.

**Checkpoint.** You have personally seen a self alert, a budget prune, and
a knowledge restore — the three things that make a dead box recoverable.

**Go deeper:** [manual §2 self-monitoring keys](manual.md),
[manual §7 storage](manual.md), [deployment guide](../deploy/README.md).

## Where this guide ends

You now know what every arrow in the concept map does and have touched each
one. From here:

- **Commissioning a real line:** [connect your first device](tutorials/connect-your-first-device.md)
  → [deployment guide](../deploy/README.md) → the go-live checklist.
- **Daily operation:** [manual §5](manual.md) is the shift handover document.
- **Contributing:** [CONTRIBUTING.md](../CONTRIBUTING.md) — the ground rule
  you already internalized: never ask the LLM to compute a measurement.