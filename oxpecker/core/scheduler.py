"""Supervisor — orchestrates the recurring workload for all assets.

Runs an async event loop that, for each configured asset:
  * pulls a fresh data window from its data source,
  * computes an AnalyticsSnapshot,
  * buffers it for the learner,
  * archives the snapshot,
  * emits a lightweight monitor message (routine / local model) when the data
    warrants attention or on a cadence,
  * triggers a deep report on a schedule (cron),
  * runs the learn loop on its own schedule.

The Supervisor is intentionally simple (no external scheduler): an asyncio tick
loop with per-asset cadence. Cron parsing for deep-report / learn uses stdlib
`croniter`-substitute via a minimal matcher to avoid extra deps.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from loguru import logger

from ..analytics import analyze, empty_snapshot
from ..analytics.gates import (classify_snapshot_state, gate_snapshot_for_read,
                               in_planned_downtime, trust_from_state)
from ..config.model import AdviserConfig, AssetSpec, AssetState, ModelRole, SourceSpec
from ..core.asset_store import AssetStore
from ..core.runlog import log_run_event
from ..core.window_assembly import WindowBuffer, compute_pull_bounds
from ..ingest import create_source
from ..ingest.base import DataSource
from ..llm.gateway import LLMGateway, LLMResult
from ..report.generator import ReportGenerator
from ..learn.learner import Learner
from ..qa.engine import QAEngine
from ..errors import _MSG


@dataclass
class ScheduleState:
    last_monitor: float = 0.0
    last_deep: float = 0.0
    last_learn: float = 0.0
    last_eval: float = 0.0
    next_learn_ok: bool = False
    consecutive_empty: int = 0  # N4: how many back-to-back empty windows
    # cron slot bookkeeping: the last minute-slot each cron job fired in, so a
    # job runs at most once per matching slot even across multiple ticks
    last_deep_slot: Any = None
    last_learn_slot: Any = None
    last_eval_slot: Any = None  # v0.7: retrospective evaluation loop


@dataclass
class Supervisor:
    config: AdviserConfig
    store: AssetStore
    gateway: LLMGateway
    report_gen: ReportGenerator
    learner: Learner
    monitor_interval_s: float = 60.0
    # N9: regime label injected by the caller (replaces the hardcoded "degrade").
    default_regime: str | None = None
    credential_lookup: Callable[[str], dict[str, str]] | None = None
    # v0.7: retrospective evaluation loop (optional; None = not wired).
    eval_engine: Any = None
    # 0.8.8: the graph's shared QAEngine — run_monitor used to construct a
    # fresh QAEngine per call, rebuilding per-asset memory indexes every tick.
    qa: Any = None
    _sources: dict[str, DataSource] = field(default_factory=dict)
    _state: dict[str, ScheduleState] = field(default_factory=dict)
    # v0.8.1 watermark mode: per-asset sample buffers + pull watermarks so
    # each tick drains only [last_pull_end, now) and the analysis window is
    # assembled in the scheduler (see core/window_assembly.py). Empty in
    # legacy mode; bounded by window_s + slack on the buffer itself.
    _buffers: dict[str, WindowBuffer] = field(default_factory=dict)
    # per-asset job mutex: a manual run-now/report/learn must not execute the
    # same window concurrently with a scheduler tick (two snapshots in one
    # window, double LLM spend, interleaved runlog). Locks are created lazily
    # per asset and never removed (bounded by the asset count).
    _asset_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    # P0 (scale-out): cron jobs (deep-report/learn/eval) run as background tasks
    # instead of blocking the tick — a 100-asset cron day would otherwise run
    # ~50 min of serial LLM calls inside ONE tick and every snapshot goes STALE
    # (the 03:00 avalanche). The semaphore caps concurrent LLM calls (local
    # models are safest at 1-2; queued jobs run in FIFO order); tasks are kept
    # in _bg_tasks so they cannot be garbage-collected mid-run and can be
    # drained on stop().
    _job_sema: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    _bg_tasks: set[asyncio.Task] = field(default_factory=set)
    # one queued job per (asset, kind): a slow local model can take longer
    # than the cron interval, and without this every due slot would stack
    # another learn/report for the same asset — an unbounded backlog that
    # saturates _job_sema for hours. Slot bookkeeping still advances so the
    # NEXT due slot dispatches normally once the in-flight job finishes.
    _bg_inflight: set[tuple[str, str]] = field(default_factory=set)

    def __post_init__(self) -> None:
        # P0: size the job semaphore from the loaded config right at
        # construction — embedders that never call start() (CLI one-shots)
        # still get the configured cap, not the field placeholder.
        try:
            cap = max(1, int(getattr(self.config, "max_concurrent_jobs", 2) or 2))
        except (TypeError, ValueError):
            cap = 2
        self._job_sema = asyncio.Semaphore(cap)

    def _lock_for(self, asset_id: str) -> asyncio.Lock:
        lock = self._asset_locks.get(asset_id)
        if lock is None:
            lock = self._asset_locks[asset_id] = asyncio.Lock()
        return lock

    async def run_tick(self, *,
                       on_snapshot: Callable[[AssetSpec, dict[str, Any]], Awaitable[None]] | None = None) -> int:
        """Run one monitoring tick over ALL enabled assets, sharded in parallel.

        P2 (scale-out): the legacy loops (web _scheduler_loop / cli serve)
        ran assets strictly serially — with 30+ assets the tick stretched
        linearly (N × (pull + analyze)) and monitor_interval_s degraded into
        "every asset is late". run_once is already per-asset serialized and
        its numeric work runs in the thread pool, so shards of
        ``max_shard_size`` assets run via asyncio.gather with no ordering
        change per asset. Delivery (bus publish / alert derivation / printing)
        stays the CALLER's concern via the ``on_snapshot`` callback — that
        keeps bus/alerts side effects out of the shared loop body. ``shard=1``
        reproduces legacy serial behavior exactly.

        Returns the number of enabled assets the tick covered. Cron jobs
        (run_due_jobs) are NOT fired here: they remain fire-and-forget
        background tasks driven by the caller's loop, where their slot
        bookkeeping lives.
        """
        assets = [a for a in self.config.assets if a.enabled]
        shard = max(1, int(getattr(self.config, "max_shard_size", 8) or 8))

        async def _one(asset: AssetSpec) -> None:
            try:
                snap = await self.run_once(asset)
            except Exception as exc:  # noqa: BLE001 — one asset must not sink the tick
                logger.error("run failed for {a}: {e}", a=asset.asset_id, e=exc)
                return
            if on_snapshot is None or not isinstance(snap, dict) or not snap.get("asset_id"):
                return
            try:
                await on_snapshot(asset, snap)
            except Exception as exc:  # noqa: BLE001
                logger.warning("snapshot delivery failed for {a}: {e}",
                               a=asset.asset_id, e=exc)

        for i in range(0, len(assets), shard):
            await asyncio.gather(*(_one(a) for a in assets[i:i + shard]))
        return len(assets)

    def _buffer_for(self, asset: AssetSpec) -> WindowBuffer:
        buf = self._buffers.get(asset.asset_id)
        if buf is None or buf.window_s != asset.window_s:
            buf = self._buffers[asset.asset_id] = WindowBuffer(asset.window_s)
        return buf

    def _uses_watermark(self) -> bool:
        return self.config.window_assembly == "watermark"

    async def start(self) -> None:
        await self.gateway.astart()
        for spec in self._iter_sources():
            if spec.asset_id not in self._sources:
                try:
                    self._sources[spec.asset_id] = self.prepare_source(spec)
                except NotImplementedError as exc:
                    # Keep configured-but-unavailable sources visible in the audit trail.
                    logger.warning("source not available for {a}: {e}", a=spec.asset_id, e=exc)
                    log_run_event(self.store, spec.asset_id, "serve_start", "no_data",
                                  reason=f"source_unwired: {spec.kind.value}",
                                  detail=str(exc)[:200])
                except Exception as exc:
                    # 0.5.2: any other construction failure (bad MQTT URL, missing
                    # OPC-UA cert, invalid Modbus register map — the 0.5.0
                    # validators raise ValueError) must isolate the BAD ASSET,
                    # not prevent the whole HMI from coming up. The asset's run
                    # path archives empty windows → offline state machine →
                    # alert, so the failure stays visible to the operator.
                    logger.warning("source init failed for {a}: {e}", a=spec.asset_id, e=exc)
                    log_run_event(self.store, spec.asset_id, "serve_start", "no_data",
                                  reason=f"source_failed: {spec.kind.value}",
                                  detail=str(exc)[:200])
        # P4: warn + audit any asset with zero snapshots at startup so a cold
        # asset is never silently treated as healthy.
        for asset in self.config.assets:
            if not asset.enabled:
                continue
            if not self.store.list_snapshots(asset.asset_id, limit=1):
                msg = f"asset {asset.asset_id} has no snapshots at startup"
                logger.warning(msg)
                log_run_event(self.store, asset.asset_id, "serve_start",
                              "no_data", reason="zero_snapshots", detail=msg)

    async def stop(self) -> None:
        # P0: drain background cron jobs before closing sources — a mid-flight
        # learn would otherwise race the gateway close (its LLM call fails with
        # "gateway not started" instead of finishing cleanly).
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()
        for src in self._sources.values():
            try:
                await src.aclose()
            except Exception:
                pass
        self._sources.clear()
        await self.gateway.aclose()

    def _iter_sources(self):
        # one source per asset (first match); if none configured, warn
        for asset in self.config.assets:
            if not asset.enabled:
                continue
            spec = next((s for s in self.config.sources if s.asset_id == asset.asset_id), None)
            if spec is None:
                logger.warning("no source for asset {a}; skipping", a=asset.asset_id)
                continue
            yield spec

    def prepare_source(self, spec: SourceSpec) -> DataSource:
        credentials = None
        if spec.credential_id and self.credential_lookup is not None:
            credentials = self.credential_lookup(spec.credential_id)
        return create_source(spec, credentials=credentials)

    async def install_source(self, asset_id: str, replacement: DataSource) -> str | None:
        """Swap a prepared source and close the previous connection."""
        previous = self._sources.get(asset_id)
        self._sources[asset_id] = replacement
        if previous is not None:
            try:
                await previous.aclose()
            except Exception as exc:
                logger.warning("old source close failed for {a}: {e}", a=asset_id, e=exc)
                return _MSG["warn_prev_connector_close"]
        return None

    async def replace_source(self, spec: SourceSpec) -> None:
        """Create a replacement before swapping, preserving the active source on failure."""
        replacement = self.prepare_source(spec)
        await self.install_source(spec.asset_id, replacement)

    async def remove_source(self, asset_id: str) -> str | None:
        previous = self._sources.pop(asset_id, None)
        # drop the watermark buffer too — a re-added asset must not resume
        # from a stale pull horizon as if the drain history still applied
        self._buffers.pop(asset_id, None)
        if previous is not None:
            try:
                await previous.aclose()
            except Exception as exc:
                logger.warning("source close failed for {a}: {e}", a=asset_id, e=exc)
                return _MSG["warn_connector_close"]
        return None

    def _save_and_prune(self, asset_id: str, snap_dict: dict[str, Any]) -> None:
        """Archive a snapshot with configured retention (best-effort pruning)."""
        self.store.save_snapshot(asset_id, snap_dict, keep=self.config.max_snapshots)
        if self.config.runlog_enabled and self.config.max_runlog_rows > 0:
            try:
                self.store.truncate_jsonl(self.store.runlog_path(asset_id),
                                          self.config.max_runlog_rows)
            except Exception:  # noqa: BLE001 — pruning must never break a run
                pass
        # M-1 (0.8.8): archived reports were the one unbounded store on disk;
        # prune day-directories alongside the other ledgers.
        if self.config.max_reports > 0:
            try:
                self.store.prune_reports(asset_id, self.config.max_reports)
            except Exception:  # noqa: BLE001 — pruning must never break a run
                pass

    async def _save_and_prune_async(self, asset_id: str, snap_dict: dict[str, Any]) -> None:
        """Thread-pool variant of _save_and_prune.

        Snapshot serialization + retention pruning are blocking file I/O on the
        scheduler's event loop; with many assets (or big windows) they stall the
        SSE heartbeat and every API handler sharing the loop. Offloading keeps
        the loop responsive while the durable write happens in a worker thread.
        """
        await asyncio.to_thread(self._save_and_prune, asset_id, snap_dict)

    async def _archive_empty(self, asset: AssetSpec, st: ScheduleState,
                             now: Any, started: float, *, reason: str,
                             kind: str) -> dict[str, Any]:
        """Archive an empty-window snapshot, advance the offline counter, audit.

        Shared by the pull-failed, empty-window, and analyze-failed paths so all
        three produce the same auditable record and drive the OFFLINE state
        machine identically.
        """
        st.consecutive_empty += 1
        state = classify_snapshot_state(
            asset, {"sample_count": 0}, st.consecutive_empty, now, self.config)
        snap_dict = empty_snapshot(asset, now, state=state)
        await self._save_and_prune_async(asset.asset_id, snap_dict)
        self.learner.buffer_snapshot(asset.asset_id, snap_dict)
        log_run_event(self.store, asset.asset_id, "run_once", kind,
                      reason=f"{reason}; consecutive={st.consecutive_empty}",
                      state=state.value)
        snap_dict["_elapsed_s"] = round(time.time() - started, 3)
        snap_dict.setdefault("error", reason if kind == "exception" else "")
        return snap_dict

    async def run_once(self, asset: AssetSpec, src: DataSource | None = None) -> dict[str, Any]:
        """Pull, analyze, archive a single window for one asset.

        Now data-integrity-aware: empty windows are archived as an
        INSUFFICIENT/OFFLINE snapshot (audit + state machine), the consecutive-empty
        counter drives the offline verdict, and a runlog entry records the outcome.
        Serialized per asset against run_deep_report/run_learn so a manual
        trigger cannot interleave with a scheduler tick on the same asset.

        The lock wait is BOUNDED: a minutes-long background LLM job holding the
        per-asset lock must not stall the whole sharded tick (every asset's
        snapshot goes stale and the scheduler reads as dead). A contended asset
        is skipped for this round — audited, never silent — and picked up by
        the next tick once the job releases the lock.
        """
        lock = self._lock_for(asset.asset_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=5.0)
        except TimeoutError:
            log_run_event(self.store, asset.asset_id, "run_once", "skipped",
                          reason="asset lock busy (background job in flight)")
            return {"asset_id": asset.asset_id,
                    "error": "asset lock busy — tick skipped"}
        try:
            return await self._run_once_locked(asset, src)
        finally:
            lock.release()

    async def _run_once_locked(self, asset: AssetSpec,
                               src: DataSource | None = None) -> dict[str, Any]:
        import datetime as _dt
        started = time.time()
        st = self._state.setdefault(asset.asset_id, ScheduleState())
        src = src or self._sources.get(asset.asset_id)
        if src is None:
            log_run_event(self.store, asset.asset_id, "run_once", "no_data",
                          reason="no_source")
            return {"asset_id": asset.asset_id, "error": "no source"}
        regime = self.default_regime or self.config.analysis_regime  # N9
        now = _dt.datetime.now(_dt.UTC)
        watermark = self._uses_watermark()
        buf = self._buffer_for(asset) if watermark else None
        if watermark:
            pull_start, pull_end = compute_pull_bounds(
                buf.last_pull_end, now, asset.window_s, mode="watermark")
        else:
            pull_start = now - _dt.timedelta(seconds=asset.window_s)
            pull_end = now
        try:
            samples: list[Any] = []
            if pull_start < pull_end:
                # zero-span tick (same-instant rerun): nothing new since the
                # last drain — skip the pull instead of violating the
                # connectors' positive-span contract, assemble from the buffer
                samples = await src.pull(pull_start, pull_end)
        except Exception as exc:
            # treat a failed pull exactly like an empty window: archive the empty
            # snapshot and advance the state machine so persistent failures still
            # reach OFFLINE and leave an audit trail instead of vanishing silently.
            # (watermark stays put — the failed span is retried on the next tick)
            return await self._archive_empty(asset, st, now, started,
                                       reason=f"pull failed: {exc}", kind="exception")
        if watermark:
            buf.extend(samples, now=now, pull_end=pull_end)
            samples = buf.assemble(now - _dt.timedelta(seconds=asset.window_s), now)
        if not samples:
            return await self._archive_empty(asset, st, now, started,
                                       reason="empty_window", kind="no_data")
        start = now - _dt.timedelta(seconds=asset.window_s)
        try:
            st.consecutive_empty = 0
            # numpy statistics can take real CPU time on large windows — run in
            # a worker thread so the shared event loop (SSE heartbeat, API
            # handlers) is not stalled mid-analysis
            snapshot = await asyncio.to_thread(
                analyze, asset, samples, source=src.kind, regime=regime,
                # full precision: a seconds-truncated window_end silently drops
                # the last sample when it lands inside the truncated fraction
                # (the clip is half-open [start, end) — the sanitizer is the
                # only consumer, snapshot bounds come from the data itself)
                window_start=start.isoformat(),
                window_end=now.isoformat(),
                # P1: real-source calibration — coverage within coverage_full_tol
                # of 1.0 keeps the STATE verdict HEALTHY (numeric coverage stays
                # honest); a healthy polled source measures 0.967, not 1.0
                config=self.config)
        except Exception as exc:
            # analysis must never escape run_once: in web mode the loop swallows
            # exceptions, which would drop the asset from monitoring with no
            # snapshot, no runlog entry, and no offline transition.
            return await self._archive_empty(asset, st, now, started,
                                       reason=f"analyze failed: {exc}", kind="exception")
        snap_dict = snapshot.to_dict()
        # Planned downtime is a CONFIG declaration and wins over the data
        # verdict (classify_snapshot_state precedence) — the empty-window path
        # already applies it, but a machine in a declared die change may still
        # idle-report samples (zero takt, standby current). Without this overlay
        # the press-line demo's OP40 read healthy through its own change window.
        if in_planned_downtime(asset, now):
            snap_dict["status"] = AssetState.PLANNED_DOWNTIME.value
            snap_dict["trust"] = trust_from_state(AssetState.PLANNED_DOWNTIME).value
        await self._save_and_prune_async(asset.asset_id, snap_dict)
        self.learner.buffer_snapshot(asset.asset_id, snap_dict)
        log_run_event(self.store, asset.asset_id, "run_once", "ok",
                      reason="", state=snap_dict.get("status"))
        snap_dict["_elapsed_s"] = round(time.time() - started, 3)
        return snap_dict

    async def run_monitor(self, asset: AssetSpec) -> LLMResult:
        """Lightweight routine monitor using the cheap/local model.

        Gated on a fresh snapshot: without one, we refuse to drive the model and
        record the non-production in the runlog so it is traceable.
        """
        gate = gate_snapshot_for_read(self.store, asset, self.config)
        if not gate.ok:
            log_run_event(self.store, asset.asset_id, "monitor", "no_data",
                          reason=f"no_fresh_snapshot: {gate.reason}", state=gate.state.value)
            return LLMResult(content="", error=f"no_fresh_snapshot: {gate.reason}")
        # MED-6: a degraded pass (thin window carrying a real alert) is
        # auditable — the runlog row must show the alarm was seen, not gated
        if gate.reason.startswith("degraded:"):
            log_run_event(self.store, asset.asset_id, "monitor", "ok",
                          reason=gate.reason, state=gate.state.value)
        snap = gate.snapshot or {}
        question = ("Routine monitoring: summarize any change worth attention in this "
                    f"asset's latest snapshot. Overall level: {snap.get('overall_level')}. "
                    "Use only these facts. Be brief.")
        # 0.8.8: prefer the graph's shared QAEngine; constructing one here
        # per call rebuilt the per-asset memory indexes on every tick.
        qa = self.qa if self.qa is not None else QAEngine(
            self.config, self.store, self.gateway)
        return await qa.ask(asset, question, role=ModelRole.ROUTINE)

    async def _latest(self, asset: AssetSpec) -> dict[str, Any] | None:
        # v0.8.4: route through the store's mtime-keyed snapshot cache
        return self.store.latest_snapshot(asset.asset_id)

    async def run_deep_report(self, asset: AssetSpec) -> dict[str, Any]:
        """Full deep report via strong model + archive.

        Gated on a fresh snapshot; a missing/stale snapshot is recorded in the
        runlog so a day with no report is traceable (P2). Serialized per asset
        against run_once/run_learn (same-window double execution).
        """
        async with self._lock_for(asset.asset_id):
            return await self._run_deep_report_locked(asset)

    async def _run_deep_report_locked(self, asset: AssetSpec) -> dict[str, Any]:
        gate = gate_snapshot_for_read(self.store, asset, self.config)
        if not gate.ok:
            log_run_event(self.store, asset.asset_id, "deep_report", "no_data",
                          reason=f"no_fresh_snapshot: {gate.reason}", state=gate.state.value)
            return {"asset_id": asset.asset_id,
                    "error": f"no_fresh_snapshot: {gate.reason}",
                    "state": gate.state.value}
        snap = gate.snapshot or {}
        result = await self.report_gen.generate(asset, snap, role=ModelRole.ONLINE)
        # A provider failure produced no interpretation — archiving an "(empty)"
        # report would fake a successful day. Record the failure in the runlog
        # instead so "no report" stays traceable (P2) without polluting the
        # report archive.
        if result.error and not result.content.strip():
            # B8: a context-budget refusal is a prompt-size problem, not a
            # provider fault — the generator already audited prompt_too_large
            # before the call; don't double-count it as provider_failed here.
            outcome = ("prompt_too_large"
                       if result.error.startswith("prompt_too_large")
                       else "provider_failed")
            log_run_event(self.store, asset.asset_id, "deep_report", outcome,
                          reason=result.error)
            return {"asset_id": asset.asset_id,
                    "error": f"{outcome}: {result.error}",
                    "state": gate.state.value}
        outdir = self.report_gen.archive(
            asset, snap, result.content or "(empty)",
            source="", degraded=result.degraded, provider=result.used_provider,
        )
        if outdir is None:
            log_run_event(
                self.store,
                asset.asset_id,
                "deep_report",
                "numbers_unverified",
                reason="strict report number verification rejected archive",
            )
            return {
                "asset_id": asset.asset_id,
                "error": "numbers_unverified",
                "state": gate.state.value,
            }
        # The scheduler lane audits its own success — the HMI path writes its
        # own actor="hmi" row, so cron runs must not stay invisible here.
        log_run_event(self.store, asset.asset_id, "deep_report", "ok",
                      reason=f"provider={result.used_provider or ''}",
                      detail=str(outdir)[:200], usage=result.usage)
        return {"asset_id": asset.asset_id, "report_dir": str(outdir),
                "degraded": result.degraded, "error": result.error,
                # v0.8.7: usage rides along so every runlog writer can audit
                # token spend without reaching back into the gateway
                "usage": result.usage,
                "used_provider": result.used_provider}

    async def run_learn(self, asset: AssetSpec) -> LLMResult:
        async with self._lock_for(asset.asset_id):
            return await self.learner.learn_asset(asset, role=ModelRole.ONLINE)

    async def run_due_jobs(self, asset: AssetSpec, now: Any) -> None:
        """Fire deep-report / learn when their cron expressions are due.

        The configured ``deep_report_cron`` / ``learn_cron`` promise scheduled
        runs; this is what actually honors them. Both CLI ``serve`` and the web
        scheduler loop call this once per tick per asset. A job runs at most
        once per cron-slot: the last-fired wall clock must be strictly before
        the slot boundary this tick belongs to. Errors are logged and audited,
        never raised into the calling loop.

        P0: jobs are dispatched as background tasks (bounded by the job
        semaphore) so an LLM call never blocks the tick — see _bg_tasks. The
        slot bookkeeping happens synchronously here (before any await), so a
        cron job can never double-fire on a later tick in the same slot, and
        the per-asset lock inside run_deep_report/run_learn serializes a
        background job against the next tick's run_once on the same asset.
        """
        from ..core.cron import cron_matches

        st = self._state.setdefault(asset.asset_id, ScheduleState())
        slot = now.replace(second=0, microsecond=0)
        try:
            if self.config.deep_report_cron and \
                    cron_matches(self.config.deep_report_cron, now) and \
                    (st.last_deep_slot is None or st.last_deep_slot < slot):
                st.last_deep_slot = slot
                st.last_deep = time.time()
                self._spawn_bg_job("deep_report", asset)
        except Exception as exc:  # noqa: BLE001 — cron dispatch must not kill the loop
            logger.error("deep report dispatch failed for {a}: {e}", a=asset.asset_id, e=exc)
            log_run_event(self.store, asset.asset_id, "deep_report", "exception",
                          reason=str(exc)[:200])
        try:
            if self.config.learn_cron and \
                    cron_matches(self.config.learn_cron, now) and \
                    (st.last_learn_slot is None or st.last_learn_slot < slot):
                st.last_learn_slot = slot
                st.last_learn = time.time()
                self._spawn_bg_job("learn", asset)
        except Exception as exc:  # noqa: BLE001
            logger.error("learn dispatch failed for {a}: {e}", a=asset.asset_id, e=exc)
            log_run_event(self.store, asset.asset_id, "learn", "exception",
                          reason=str(exc)[:200])
        try:
            # v0.7: retrospective evaluation loop — same cron/slot discipline as
            # deep-report/learn. Disabled by empty eval_cron or an unwired engine.
            if self.eval_engine is not None and self.config.eval_cron and \
                    cron_matches(self.config.eval_cron, now) and \
                    (st.last_eval_slot is None or st.last_eval_slot < slot):
                st.last_eval_slot = slot
                st.last_eval = time.time()
                self._spawn_bg_job("eval", asset, seed_key=slot.strftime("%Y-%m-%d"))
        except Exception as exc:  # noqa: BLE001 — cron dispatch must not kill the loop
            logger.error("eval dispatch failed for {a}: {e}", a=asset.asset_id, e=exc)
            log_run_event(self.store, asset.asset_id, "eval", "exception",
                          reason=str(exc)[:200])

    def _spawn_bg_job(self, kind: str, asset: AssetSpec,
                      *, seed_key: str | None = None) -> None:
        """Dispatch one cron job as a semaphore-bounded background task.

        The task body mirrors the old inline behavior: the job coroutine runs
        under the per-asset lock (it queues behind a tick's run_once on the
        same asset — local, bounded delay — instead of stalling every other
        asset), failures are logged and audited, and the task removes itself
        from _bg_tasks when done. Dispatch itself never raises into the loop.
        ``seed_key`` preserves the eval loop's slot-derived determinism (the
        tick's ``now``, not the wall clock at execution time).
        """
        key = (asset.asset_id, kind)
        if key in self._bg_inflight:
            # previous pass still running (slow local model): drop this slot
            # instead of queueing a duplicate — see _bg_inflight.
            logger.info("{k} still in flight for {a}; skipping this cron slot",
                        k=kind, a=asset.asset_id)
            log_run_event(self.store, asset.asset_id, kind, "skipped",
                          reason="previous job still in flight")
            return
        self._bg_inflight.add(key)
        task = asyncio.create_task(self._run_bg_job(kind, asset, seed_key))
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            self._bg_inflight.discard(key)

        task.add_done_callback(_done)

    async def _run_bg_job(self, kind: str, asset: AssetSpec,
                          seed_key: str | None = None) -> None:
        # v0.8.4: a background job must never inherit an interactive priority
        # context (a request handler spawning tasks would leak "interactive"
        # into the batch lane). create_task snapshots the CURRENT context, so
        # pin this task back to batch before any LLM call happens.
        from ..llm.gateway import BATCH, LLM_PRIORITY
        _prio_token = LLM_PRIORITY.set(BATCH)
        try:
            async with self._job_sema:
                try:
                    if kind == "deep_report":
                        await self.run_deep_report(asset)
                    elif kind == "learn":
                        await self.run_learn(asset)
                    elif kind == "eval":
                        await self.eval_engine.eval_all(
                            seed_key=seed_key or _now_seed_key(),
                            asset_filter=asset.asset_id)
                    else:  # pragma: no cover — dispatch only sends known kinds
                        logger.warning("unknown background job kind: {k}", k=kind)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — a failed job must not kill the loop
                    logger.error("{k} failed for {a}: {e}", k=kind, a=asset.asset_id, e=exc)
                    log_run_event(self.store, asset.asset_id, kind, "exception",
                                  reason=str(exc)[:200])
        finally:
            LLM_PRIORITY.reset(_prio_token)


def _now_seed_key() -> str:
    import datetime as _dt
    return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%d")


async def _main(supervisor: Supervisor) -> None:
    """Reference recurring loop: monitor every tick + cron-scheduled jobs.

    The CLI ``serve`` command and the web scheduler loop each implement this
    pattern with their own delivery concerns (printing / bus publishing); this
    helper stays for SDK-style embedding.
    """
    import datetime as _dt
    await supervisor.start()
    try:
        while True:
            for asset in supervisor.config.assets:
                if not asset.enabled:
                    continue
                try:
                    await supervisor.run_once(asset)
                except Exception as exc:  # noqa: BLE001
                    logger.error("run failed for {a}: {e}", a=asset.asset_id, e=exc)
                await supervisor.run_due_jobs(asset, _dt.datetime.now(_dt.UTC))
            await asyncio.sleep(supervisor.monitor_interval_s)
    finally:
        await supervisor.stop()