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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config.model import AdviserConfig, AssetSpec, ModelRole
from ..core.asset_store import AssetStore
from ..llm.context import ContextBuilder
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
            date_text=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            badge=badge_md,
        )
        session_key = asset_session(asset.asset_id, "report")
        return await self.gateway.run(
            prompt,
            role=role,
            session_key=session_key,
            blocks=blocks,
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

        day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        out = self.store.reports_dir(asset.asset_id) / day
        out.mkdir(parents=True, exist_ok=True)

        # P3: the badge is written directly (deterministic), not left to the model.
        meta = build_badge(snapshot, provider=provider, degraded=degraded,
                           generated_at=generated_at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
        front = render_frontmatter(meta)
        md = (
            f"<!-- asset: {asset.asset_id} | generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')} | provider: {provider} | degraded: {degraded} -->\n"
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
        (out / "report.md").write_text(md, encoding="utf-8")

        # Persist the extracted one-line conclusion so the learn loop's
        # _prev_conclusion (which reads this file) actually sees the previous
        # report's takeaway instead of a permanent "(no previous report)".
        snapshot_doc = {
            "asset_id": asset.asset_id,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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