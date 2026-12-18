"""ReportGenerator — produce and archive professional analysis reports.

A deep report combines:
  * the deterministic AnalyticsSnapshot (facts)
  * a markdown narrative produced by the LLM (interpretation)

It archives `report.md` + a machine-readable `snapshot.json` under
`<assets>/<asset_id>/reports/<YYYY-MM-DD>/`, and appends a one-line conclusion to
the asset's historical knowledge so the learn loop can reference it.
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from loguru import logger

from ..config.model import AdviserConfig, AssetSpec, ModelRole
from ..core.asset_store import AssetStore
from ..core.runlog import log_run_event
from ..llm.context import (
    ContextBuilder,
    preflight_prompt,
)
# Back-compat re-exports: budget helpers now live in llm.context (A1); older
# callers/tests import them from this module.
from ..llm.context import estimate_tokens as _estimate_tokens  # noqa: F401
from ..llm.context import fit_blocks as _fit_blocks  # noqa: F401
from ..llm.gateway import LLMGateway, LLMResult
from ..llm.providers import asset_session
from .badge import build_badge, render_frontmatter

_REPORT_PROMPT = """You are a senior industrial reliability engineer.
A deterministic analytics engine produced the following FACTUAL snapshot about
the asset named below. Interpret the numbers and write a professional,
concise maintenance report in Markdown.

The snapshot is ground truth: do not invent numbers. Use the asset profile for
units and normal ranges, and the provided historical knowledge to explain
trends or recommend actions.

The DATA-SCOPE block below is a machine-generated, ground-truth record of the
data that produced this snapshot (sample count, coverage, window, provider,
degradation). Reference its values in the "Confidence & Data Scope" section and
DO NOT invent, rewrite, contradict, or omit them. If trust is low or the data is
insufficient/stale, say so and recommend re-checking data acquisition before
acting on any recommendation.

Interpretation discipline (violations make the report misleading):
- TREND CLAIMS: a slope alone is not a trend. Every metric carries a
  machine-decided "trend_word" (上升/下降/波动（拟合弱）/趋势未知). Quote that
  word verbatim for direction claims — never derive your own direction from
  raw slope/min/max numbers. The machine already applied the significance
  rule (slope_r2 >= 0.5 AND change material versus the metric's noise std):
  only call a rise/fall "明显/显著" when trend_word is 上升/下降. With
  波动（拟合弱）, say "波动/基本平稳，拟合趋势不显著" and cite the r2. A single
  60 s window cannot establish aging, wear or degradation — those need a
  baseline or multi-day history; without one, do NOT claim
  老化/磨损加剧/持续恶化.
- COUNTERS: monotonically increasing counters (cycle/dress/part counts) tick
  as part of NORMAL scheduled operation. A small step (e.g. +1) within one
  window is expected behaviour, not wear or a fault; only an unusual RATE
  versus the documented cadence is noteworthy.
- Cross-machine differences within one window may be design constants
  (station offsets); without a per-machine baseline, report the difference
  as an observation, not a fault.

Produce this section structure (keep the section headers EXACTLY as written
below in English — they are parsed by downstream tooling; do not translate,
rename, or reorder them):
# <Asset Name> — Operational Report
## Executive Summary       (2-3 sentences: overall state, top risk)
## Key Metrics             (table: metric | unit | mean | min | max | 95th | trend | status)
## Anomalies & Detections  (list any warn/critical band events, change-points, trends)
## Assessment              (what the numbers mean for the asset)
## Recommendations         (prioritized list of actions)
## Confidence & Data Scope (sampling window, source, any limitations)

Write the report BODY (all prose, table cells, list items) in Chinese
(Simplified). Keep metric keys, units, numbers, and markdown formatting
unchanged.

DATA-SCOPE (machine generated):
{badge}

Current date: {date_text}
"""


class ReportGenerator:
    def __init__(self, config: AdviserConfig, store: AssetStore, gateway: LLMGateway,
                 *, context_builder: ContextBuilder | None = None):
        self.config = config
        self.store = store
        self.gateway = gateway
        # v0.8.6: share the builder (per-asset MemoryService cache) with the
        # gateway/QAEngine so retrieval indexes survive across requests.
        if context_builder is not None:
            self.builder = context_builder
        else:
            self.builder = getattr(gateway, "ctx", None) or ContextBuilder(config, store)

    async def generate(
        self,
        asset: AssetSpec,
        snapshot: dict[str, Any],
        *,
        role: ModelRole = ModelRole.ONLINE,
        source: str = "",
        regime: str = "",
    ) -> LLMResult:
        """Run the LLM to interpret a snapshot and return the report markdown."""
        builder = self.builder
        blocks: list[Any] = []
        ab = builder.build_asset_block(asset)
        if ab:
            blocks.append(ab)
        blocks.append(builder.build_snapshot_block(snapshot))
        kb = builder.build_knowledge_block(asset.asset_id, query=str(snapshot.get("headline", "")))
        if kb:
            blocks.append(kb)
        # disclose superseded knowledge so the narrative doesn't repeat facts
        # the conflict ledger has already flagged as contradicted
        cb = builder.build_conflict_block(asset.asset_id)
        if cb:
            blocks.append(cb)

        badge_md = render_frontmatter(build_badge(snapshot))
        prompt = _REPORT_PROMPT.format(
            date_text=datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
            badge=badge_md,
        )
        # B8/A1: shared context pre-flight (llm.context) — fit auxiliary
        # blocks to the declared window first; fail honestly BEFORE the call
        # when even the irreducible facts (asset profile + snapshot) cannot
        # fit. The estimator and fitter are the SAME ones QA/learn use.
        spec = self.config.providers.get(role.value)
        blocks, too_large = preflight_prompt(spec, prompt, blocks)
        if too_large:
            reason = f"report {too_large}"
            logger.warning("report: prompt over context budget for {a}: {r}",
                           a=asset.asset_id, r=reason)
            log_run_event(self.store, asset.asset_id, "deep_report",
                          "prompt_too_large", reason=reason[:200])
            return LLMResult(content="", error=f"prompt_too_large: {reason}")
        session_key = asset_session(asset.asset_id, "report")
        return await self.gateway.run(
            prompt,
            role=role,
            session_key=session_key,
            blocks=blocks,
            # A2: a report is a stateless single-turn task. Persisting every
            # 20k-char prompt into the session replayed history into later
            # turns (live: 219 messages, tokens_in 23–27k, archive-overflow
            # warnings) and let stale conclusions leak back into new reports.
            ephemeral=True,
        )

    def archive(self, asset: AssetSpec, snapshot: dict[str, Any],
                report_md: str, *, source: str = "", degraded: bool = False,
                provider: str = "", generated_at: str | None = None,
                day: str | None = None) -> Path | None:
        """Write report.md + snapshot.json into the dated report folder.
        Returns the report directory.

        Prepends a machine-generated DATA-SCOPE front-matter so the report's data
        provenance is deterministic and auditable, independent of the model.
        `day` overrides the archive date (YYYY-MM-DD) — used by the demo seeder to
        backdate reports; defaults to today.
        """
        from .verify import verify_report_numbers

        mode = getattr(self.config, "report_number_check", "stamp")
        verification = verify_report_numbers(
            report_md,
            snapshot,
            asset=asset,
            tol_abs=getattr(self.config, "learn_trace_tol_abs", 0.5),
            tol_rel=getattr(self.config, "learn_trace_tol_rel", 0.05),
        )
        if mode == "strict" and not verification.ok:
            return None

        day = day or datetime.now(UTC).strftime("%Y-%m-%d")
        out = self.store.reports_dir(asset.asset_id) / day
        out.mkdir(parents=True, exist_ok=True)

        # P3: the badge is written directly (deterministic), not left to the model.
        meta = build_badge(snapshot, provider=provider, degraded=degraded,
                           generated_at=generated_at or datetime.now(UTC).isoformat(timespec="seconds"))
        front = render_frontmatter(meta)
        md = (
            f"<!-- asset: {asset.asset_id} | generated: {datetime.now(UTC).isoformat(timespec='seconds')} | provider: {provider} | degraded: {degraded} -->\n"
            f"{front}"
            f"{'--- end data-scope ---'}\n\n"
            f"{report_md}\n"
        )
        if mode != "off":
            md = (
                "<!-- numbers_verified: "
                f"{str(verification.ok).lower()} "
                f"untraceable: {','.join(f'{v:g}' for v in verification.untraceable_numbers)} -->\n"
                f"{md}"
            )
            # B5: structure drift (renamed/missing sections, non-Chinese body)
            # is stamped as an observable warning — never a block in stamp
            # mode, and never folded into numbers_verified (numeric truth and
            # structural discipline are different claims).
            if verification.warnings:
                md = ("<!-- structure_warnings: "
                      + "; ".join(verification.warnings) + " -->\n" + md)
        (out / "report.md").write_text(md, encoding="utf-8")

        # Persist the extracted one-line conclusion so the learn loop's
        # _prev_conclusion (which reads this file) actually sees the previous
        # report's takeaway instead of a permanent "(no previous report)".
        snapshot_doc = {
            "asset_id": asset.asset_id,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "provider": provider,
            "degraded": degraded,
            "source": source,
            "conclusion": (
                _extract_conclusion(report_md)
                if mode == "off" or verification.ok
                else ""
            ),
            "numbers_verified": (
                True if mode == "off" else verification.ok
            ),
            "conclusion_verified": (
                True if mode == "off" else verification.ok
            ),
            "structure_warnings": list(verification.warnings),
            "meta": meta.to_dict(),
            "snapshot": snapshot,
        }
        (out / "snapshot.json").write_text(
            json.dumps(snapshot_doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return out

    def latest_conclusion(self, asset_id: str) -> str:
        """One-line conclusion of the most recent report for the learn loop."""
        files = sorted(self.store.reports_dir(asset_id).glob("*/report.md"))
        if not files:
            return ""
        return _extract_conclusion(files[-1].read_text(encoding="utf-8"))


def _extract_conclusion(md: str) -> str:
    if "## Executive Summary" in md:
        seg = md.split("## Executive Summary", 1)[1]
        first_par = next((p.strip() for p in seg.split("\n\n") if p.strip()), "")
        return first_par.strip().replace("\n", " ")[:400]
    return md.strip()[-400:]