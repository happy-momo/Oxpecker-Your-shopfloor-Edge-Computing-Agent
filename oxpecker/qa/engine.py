"""QAEngine — answer "what is the status of my asset right now?" as a chat.

Retrieves the asset snapshot (most recent), asset profile, and learned knowledge,
then asks the model to answer from those facts. Runs with the configured role
(default routine → cheap/local; falls back to online automatically).
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from ..config.model import AdviserConfig, AssetSpec, ModelRole
from ..analytics.gates import gate_snapshot_for_read
from ..core.asset_store import AssetStore
from ..core.runlog import log_run_event
from ..llm.context import ContextBuilder, preflight_prompt
from ..llm.gateway import LLMGateway, LLMResult
from ..llm.providers import asset_session
from ..errors import _MSG
from .consistency import deterministic_fallback, has_numeric_contradiction

_QA_SYSTEM = """You are an industrial equipment advisor. A user asks about the status
of a piece of equipment. Use ONLY the provided snapshot and knowledge; do not
invent numbers. Answer in the user's language, be concise but technical, and if
the user asks for a recommendation, give a prioritized action list grounded in
the data.

Delivery: write the complete answer as your final reply text. Do NOT deliver
the answer through the message() tool or any tool call — a chat receipt like
"已完成回答输出" instead of the answer itself is a failed run.

Interpretation discipline (violations make the answer misleading):
- TREND CLAIMS: a slope alone is not a trend. Every snapshot metric carries a
  machine-decided "trend_word" (上升/下降/波动（拟合弱）/趋势未知). Quote that
  word verbatim for direction claims — never derive your own direction from
  raw slope/min/max numbers. The machine already applied the significance
  rule (slope_r2 >= 0.5 AND change material versus the metric's noise std):
  only call a rise/fall "明显/显著" when trend_word is 上升/下降. With
  波动（拟合弱）, say "波动/基本平稳，拟合趋势不显著" and cite the r2. A low
  r2 NEVER indicates statistical significance — it indicates the opposite.
- COUNTERS: monotonically increasing counters (cycle/dress/part counts) tick
  as part of NORMAL scheduled operation. A small step (e.g. +1) within one
  window is expected behaviour, not wear or a fault; only an unusual RATE
  versus the documented cadence is noteworthy.
- LEVEL vs BAND: a value is "超出正常范围" ONLY when it actually crosses the
  asset profile's warn/critical bands. A high in-window maximum inside the
  normal band is load variation, not an exceedance.
- DATA VINTAGE: the snapshot block carries window_start/window_end — the
  answer describes THAT window, not "now". Open numeric conclusions with the
  window reference ("截至 HH:MM 的分析窗口" / "as of the HH:MM window") and
  never present a window statistic as a live reading. If the window is more
  than a few collection intervals old, say so and suggest a fresh run.
- LEVEL CITATION: when quoting a machine level (info/warn/critical), compare
  the value against each band edge of the spec explicitly (norm/warn/crit).
  Never echo the spec's norm_max as if it described the current state —
  writing "INFO (<55)" next to a 56.2 °C reading is a self-contradiction.
- Cross-machine differences within one window may be design constants
  (station offsets); without a per-machine baseline, report the difference
  as an observation, not a fault.
"""

_QA_PROMPT = """Question: {question}

Snapshot window: {window_start} .. {window_end} (UTC). Answer from the blocks
below; open with the data vintage.
"""


class QAEngine:
    def __init__(self, config: AdviserConfig, store: AssetStore, gateway: LLMGateway,
                 *, context_builder: ContextBuilder | None = None):
        self.config = config
        self.store = store
        self.gateway = gateway
        # v0.8.6: share the context builder (per-asset MemoryService cache)
        # with the gateway so retrieval indexes survive across requests.
        # Prefer an explicit builder, then the gateway's own (LLMGateway.ctx),
        # else build a local one (tests with stub gateways).
        if context_builder is not None:
            self.builder = context_builder
        else:
            self.builder = getattr(gateway, "ctx", None) or ContextBuilder(config, store)

    def _latest_snapshot(self, asset_id: str) -> dict[str, Any] | None:
        # v0.8.4: route through the store's mtime-keyed snapshot cache —
        # returning the cached dict (read-only view) instead of re-reading and
        # re-parsing the file on every interactive ask.
        return self.store.latest_snapshot(asset_id)

    async def ask(self, asset: AssetSpec, question: str,
                  *, role: ModelRole = ModelRole.ROUTINE,
                  allow_stale: bool = False) -> LLMResult:
        """Answer a free-form question about an asset.

        Gated on a fresh snapshot: without one (or one that is stale), we REFUSE
        to drive the model and return a deterministic "no data to assess" instead
        of letting the model fabricate from an empty snapshot block. Pass
        allow_stale=True to suppress the gate (e.g. for manual debugging).
        """
        gate = gate_snapshot_for_read(self.store, asset, self.config)
        suppressed: str | None = None
        if not gate.ok:
            if not allow_stale:
                return LLMResult(
                    content=_MSG["qa_no_data"].format(reason=gate.reason),
                    error=f"no_fresh_snapshot: {gate.reason}",
                )
            # the operator override must stay visible on the answer
            suppressed = gate.reason
        snapshot = gate.snapshot or self._latest_snapshot(asset.asset_id)
        result = await self.ask_with_snapshot(asset, question, snapshot, role=role)
        # allow_stale override: an answer that skipped the read gate must never
        # look like a full-trust verdict. Same contract as the degraded pass
        # below — low-confidence prefix + degraded=True, with the suppressed
        # gate reason preserved so audit/UI can tell "override" from "gate
        # admitted a degraded window".
        if suppressed is not None:
            result.degraded = True
            result.error = f"degraded_read: overridden:{suppressed}"
            prefix = _MSG["qa_degraded_prefix"].format(
                reason=f"override: {suppressed}") + "\n"
            if not result.content.startswith(prefix):
                result.content = prefix + (result.content or "")
        # MED-6 degraded pass: when the gate admitted a thin window carrying a
        # real alert, the answer must say so — the operator sees a
        # low-confidence verdict WITH the alarm, never a silently gated one.
        elif gate.ok and gate.reason.startswith("degraded:"):
            result.degraded = True
            result.error = f"degraded_read: {gate.reason}"
            prefix = _MSG["qa_degraded_prefix"].format(reason=gate.reason[len('degraded:'):]) + "\n"
            if not result.content.startswith(prefix):
                result.content = prefix + (result.content or "")
        return result

    async def ask_with_snapshot(self, asset: AssetSpec, question: str,
                                snapshot: dict[str, Any] | None,
                                *, role: ModelRole = ModelRole.ROUTINE,
                                session_mode: str = "qa",
                                extra_blocks: list[Any] | None = None,
                                system_prefix: str | None = None,
                                knowledge_query: str | None = None) -> LLMResult:
        """Build context for a *specific* snapshot and ask the model.

        The shared entry point for interactive QA (latest snapshot, after the
        read gate) and the retrospective evaluation loop (a sampled historical
        snapshot). Attaches the snapshot's provenance to the result so any UI
        badge reflects the data the answer was actually built from.

        Triage-card extensions (all default to the plain QA behaviour):
        ``extra_blocks`` are appended after the standard blocks (chronic
        facts / experience — metadata-only, same framing); ``system_prefix``
        REPLACES the QA system prompt (the triage output contract); and
        ``knowledge_query`` overrides the retrieval query so handling notes
        about the same subject/metrics rank first.
        """
        builder = self.builder
        blocks: list[Any] = []
        ab = builder.build_asset_block(asset)
        if ab:
            blocks.append(ab)
        if snapshot:
            blocks.append(builder.build_snapshot_block(snapshot))
        # cross-window mini-series right after the current window: wear-style
        # failures are CLIMBS, and the single-window weak fit understates them
        tb = builder.build_trend_block(asset.asset_id)
        if tb:
            blocks.append(tb)
        kb = builder.build_knowledge_block(
            asset.asset_id,
            query=question if knowledge_query is None else knowledge_query)
        if kb:
            blocks.append(kb)
        pc = builder.build_prev_conclusion_block(asset.asset_id)
        if pc:
            blocks.append(pc)
        # disclose known superseded/contradicted knowledge so the answer can
        # caveat it instead of silently repeating a flagged conclusion
        cb = builder.build_conflict_block(asset.asset_id)
        if cb:
            blocks.append(cb)
        if extra_blocks:
            blocks.extend(extra_blocks)

        # the window stamps ride the QUESTION text (not just the snapshot JSON)
        # so the model can't open with "current values" while burying the
        # vintage it was told to disclose (the R1 fix's teeth)
        prompt = (system_prefix if system_prefix is not None else _QA_SYSTEM) + "\n\n" + _QA_PROMPT.format(
            question=question,
            window_start=(snapshot or {}).get("window_start") or "unknown",
            window_end=(snapshot or {}).get("window_end") or "unknown",
        )
        # A1: the QA path shares the report/learn context pre-flight. Without
        # it, a growing MEMORY.md silently pushed the assembled blocks past
        # the provider's window (the exact failure B8 fixed for reports).
        spec = self.config.providers.get(role.value)
        blocks, too_large = preflight_prompt(spec, prompt, blocks)
        if too_large:
            reason = f"qa {too_large}"
            logger.warning("qa: prompt over context budget for {a}: {r}",
                           a=asset.asset_id, r=reason)
            log_run_event(self.store, asset.asset_id, "qa",
                          "prompt_too_large", reason=reason[:200])
            return LLMResult(content="", error=f"prompt_too_large: {reason}")
        result = await self.gateway.run(
            prompt,
            role=role,
            session_key=asset_session(asset.asset_id, session_mode),
            blocks=blocks,
            # A2: each ask is a self-contained single-turn task — the snapshot
            # and knowledge blocks carry all state. Persisting turns replayed
            # old prompts (and old, possibly wrong conclusions) into new asks.
            ephemeral=True,
        )
        if snapshot and result.content and not result.error \
                and has_numeric_contradiction(result.content, asset, snapshot):
            # Never repair a wrong comparison with regex substitution. Withdraw
            # the generated prose and expose only deterministic snapshot facts.
            logger.warning("qa: numeric contradiction rejected for {a}", a=asset.asset_id)
            log_run_event(self.store, asset.asset_id, "qa", "degraded",
                          reason="degraded_read:numeric_contradiction")
            result = LLMResult(
                content=deterministic_fallback(asset, snapshot),
                used_provider=result.used_provider,
                used_role=result.used_role,
                degraded=True,
                error="degraded_read:numeric_contradiction",
                usage=result.usage,
                truncated=result.truncated,
            )
        # attach the provenance of the snapshot this answer was built from so
        # the HMI badge reflects the data actually used, not live telemetry
        if snapshot:
            result.snapshot_meta = {
                "window_end": snapshot.get("window_end", ""),
                "trust": snapshot.get("trust", ""),
                "status": snapshot.get("status", ""),
                "overall_level": snapshot.get("overall_level", ""),
            }
        return result