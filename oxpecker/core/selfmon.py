"""Self-monitoring — the agent watches the machines; this watches the agent.

Three persisted-failure surfaces an unattended edge box actually hits:
  * the scheduler wedges (ticks stop landing while the process stays up),
  * the model layer degrades (provider success collapses / queue saturates),
  * the disk fills (per-store row caps bound counts, not bytes).

Design contract (same discipline as the alert pipeline):
  * conditions must PERSIST (2 consecutive checks) before an alert fires —
    one slow tick is not an incident;
  * alerts land in a reserved system ledger (assets/_system/alerts.jsonl),
    never in an asset's ledger — the learner must not digest agent trouble
    as maintenance knowledge;
  * push rides the SAME NotificationDispatcher/webhook channels as machine
    alerts (fire-and-forget, bounded retries, audited);
  * the disk budget prunes the OLDEST SNAPSHOTS first (facts, regenerable by
    waiting) — MEMORY/feedback/claims are the product's asset and are never
    touched; at least one snapshot per asset always survives.

Everything is opt-in: selfcheck_interval_s=0 (default) disables the health
checks, workspace_budget_mb=0 (default) disables the budget sweep.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, UTC
from typing import Any

from loguru import logger

from .asset_store import AssetStore
from .runlog import log_run_event

# Reserved pseudo-asset for agent-self records. The leading underscore can
# never collide with a configured asset_id (loader enforces identifier rules)
# and the directory is excluded from every config.assets-driven read path.
SYSTEM_ASSET_ID = "_system"

# consecutive failing checks before a condition fires (anti-flap)
_PERSIST_CHECKS = 2
# minimum audited provider calls before the success-rate check judges
_MIN_PROVIDER_CALLS = 5
# re-alert cooldown per condition key (an unacked alert also dedups)
_REFIRE_COOLDOWN_S = 1800.0
# never prune an asset below this many snapshot files
_MIN_KEEP_SNAPSHOTS = 1
# audit retention for the system ledger (same order as asset runlogs)
_SYSTEM_RUNLOG_CAP = 2000


def _recent_provider_rate(store: AssetStore, asset_ids: list[str],
                          window_s: float = 900.0) -> tuple[int, float | None]:
    """(calls, success_rate) over recent audited provider outcomes.

    Same vocabulary as router_stats._provider_stats: only ok/provider_failed
    rows count as calls — gated/no_data are deterministic refusals, not
    provider health evidence.
    """
    cutoff = datetime.now(UTC).timestamp() - window_s
    called = 0
    ok = 0
    for asset_id in asset_ids:
        for r in store.read_runlog(asset_id, limit=200):
            if r.get("kind") not in ("qa", "deep_report", "learn", "monitor", "triage"):
                continue
            if r.get("outcome") not in ("ok", "provider_failed", "degraded"):
                continue
            raw = r.get("timestamp")
            try:
                ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
            except (ValueError, TypeError):
                continue
            if ts < cutoff:
                continue
            called += 1
            if r.get("outcome") == "ok":
                ok += 1
    return called, (ok / called) if called else None


def workspace_bytes(store: AssetStore) -> int:
    """Whole-workspace size, UNCACHED — budget decisions must see the current
    tree (the /stats TTL cache would report pre-prune bytes right after a
    sweep and misjudge `over`)."""
    return store.dir_size(store.workspace, ttl_s=0.0)


def enforce_disk_budget(store: AssetStore, asset_ids: list[str],
                        budget_mb: int) -> dict[str, Any]:
    """Prune oldest snapshots until the workspace fits the budget.

    Returns {"removed": n, "bytes_before": b, "bytes_after": a, "over": bool}.
    ``over`` stays True when the budget cannot be met by snapshot pruning
    alone (knowledge/ledgers dominate) — the caller raises a disk self-alert
    instead of deleting the product's learned knowledge.
    """
    budget = budget_mb * 1024 * 1024
    before = workspace_bytes(store)
    if budget_mb <= 0 or before <= budget:
        return {"removed": 0, "bytes_before": before, "bytes_after": before,
                "over": False}
    # oldest-first across assets: name order IS chronological (window_end
    # stamps); round-robin one file per asset per pass so no single asset
    # loses its whole history while others keep theirs.
    per_asset: dict[str, list] = {}
    for asset_id in asset_ids:
        files = store.list_snapshots(asset_id, limit=100000)
        per_asset[asset_id] = list(reversed(files))  # oldest first
    removed = 0
    freed = 0
    while before - freed > budget:
        progressed = False
        for files in per_asset.values():
            if len(files) <= _MIN_KEEP_SNAPSHOTS:
                continue
            victim = files.pop(0)
            try:
                size = victim.stat().st_size
                victim.unlink()
            except OSError:
                continue
            removed += 1
            freed += size
            progressed = True
            if before - freed <= budget:
                break
        if not progressed:
            break
    after = workspace_bytes(store)
    return {"removed": removed, "bytes_before": before, "bytes_after": after,
            "over": after > budget}


class SelfMonitor:
    """Periodic self-checks + budget sweep; owned by the scheduler loop.

    ``tick_age`` is a callable returning seconds since the last scheduler
    heartbeat (inf before the first tick) — injected so the monitor never
    imports the server layer (headless serve shares this class).
    """

    def __init__(self, config: Any, store: AssetStore, gateway: Any,
                 notifier: Any, tick_age: Any, publish: Any = None):
        self.config = config
        self.store = store
        self.gateway = gateway
        self.notifier = notifier
        self._tick_age = tick_age
        # optional async bus publish (web mode wires state.bus so open HMI
        # tabs see self alerts live; headless serve leaves it None)
        self._publish = publish
        self._last_check = 0.0
        self._strikes: dict[str, int] = {}
        self._last_fired: dict[str, float] = {}
        self._pending: list[dict[str, Any]] = []
        # last budget-sweep result (read-side observability for /api/stats;
        # None until the first sweep — budget off means it stays None)
        self.last_budget_result: dict[str, Any] | None = None

    # ------------------------------------------------------------------ #
    # loop entry
    # ------------------------------------------------------------------ #
    async def maybe_check(self) -> None:
        """Called once per scheduler tick; internally rate-limited.

        Never raises into the loop — a broken self-check must not take down
        machine monitoring (the watched must keep running when the watcher
        hiccups).
        """
        interval = float(getattr(self.config, "selfcheck_interval_s", 0.0) or 0.0)
        budget_mb = int(getattr(self.config, "workspace_budget_mb", 0) or 0)
        if interval <= 0 and budget_mb <= 0:
            return
        now = time.monotonic()
        if now - self._last_check < max(30.0, interval):
            return
        self._last_check = now
        try:
            if budget_mb > 0:
                await asyncio.to_thread(self._sweep_budget, budget_mb)
            if interval > 0:
                self._check_health()
            await self._drain_pending()
        except Exception as exc:  # noqa: BLE001 — watcher must not kill the loop
            logger.warning("self-monitor check failed: {e}", e=exc)

    # ------------------------------------------------------------------ #
    # budget
    # ------------------------------------------------------------------ #
    def _sweep_budget(self, budget_mb: int) -> None:
        ids = [a.asset_id for a in self.config.assets]
        result = enforce_disk_budget(self.store, ids, budget_mb)
        result["checked_at"] = time.time()
        self.last_budget_result = result
        if result["removed"]:
            log_run_event(
                self.store, SYSTEM_ASSET_ID, "selfcheck", "ok",
                actor="system", reason="disk_budget_prune",
                detail=(f"removed={result['removed']} "
                        f"before_mb={result['bytes_before'] / 1048576:.1f} "
                        f"after_mb={result['bytes_after'] / 1048576:.1f}"))
            self.store.truncate_jsonl(
                self.store.runlog_path(SYSTEM_ASSET_ID), _SYSTEM_RUNLOG_CAP)
        if result["over"]:
            self._fire(
                "disk_budget",
                headline=(f"工作区超出磁盘预算 {budget_mb}MB（快照已抽稀仍超）"
                          f" / workspace over {budget_mb}MB budget after pruning"),
                reason=(f"workspace={result['bytes_after'] / 1048576:.1f}MB "
                        f"budget={budget_mb}MB removed_snapshots={result['removed']}"),
                level="critical")

    # ------------------------------------------------------------------ #
    # health conditions
    # ------------------------------------------------------------------ #
    def _check_health(self) -> None:
        max_age = max(float(self.config.monitor_interval_s) * 3, 120.0)
        age = float(self._tick_age())
        self._judge("scheduler_stall", age > max_age,
                    headline="调度器心跳停滞 / scheduler heartbeat stalled",
                    reason=f"tick_age_s={age:.0f} threshold_s={max_age:.0f}",
                    level="critical")

        qs = getattr(self.gateway, "queue_stats", None)
        queued = 0
        if callable(qs):
            stats = qs() or {}
            queued = int(stats.get("interactive", 0)) + int(stats.get("batch", 0))
        qmax = int(getattr(self.config, "selfcheck_queue_max", 8))
        self._judge("llm_queue", queued > qmax,
                    headline="模型队列积压 / LLM queue backlog",
                    reason=f"queued={queued} threshold={qmax}",
                    level="warn")

        calls, rate = _recent_provider_rate(
            self.store, [a.asset_id for a in self.config.assets])
        rmin = float(getattr(self.config, "selfcheck_llm_success_min", 0.5))
        bad = (calls >= _MIN_PROVIDER_CALLS and rate is not None and rate < rmin)
        # reason is built lazily: on a quiet box rate is None (no audited
        # calls yet) and an eager f-string would crash the whole health pass.
        self._judge("llm_success", bad,
                    headline="模型成功率过低 / LLM success rate collapsed",
                    reason=(f"success_rate={rate:.2f} calls={calls} "
                            f"threshold={rmin:.2f} window=15min") if bad else "",
                    level="warn")

    def _judge(self, key: str, bad: bool, *, headline: str, reason: str,
               level: str) -> None:
        """Strike-counting gate: fire only on persisted conditions."""
        if not bad:
            self._strikes.pop(key, None)
            return
        self._strikes[key] = self._strikes.get(key, 0) + 1
        if self._strikes[key] < _PERSIST_CHECKS:
            return
        last = self._last_fired.get(key, 0.0)
        if time.time() - last < _REFIRE_COOLDOWN_S:
            return
        if self._fire(key, headline=headline, reason=reason, level=level):
            self._last_fired[key] = time.time()

    # ------------------------------------------------------------------ #
    # alert landing (system ledger + bus + webhook)
    # ------------------------------------------------------------------ #
    def _fire(self, key: str, *, headline: str, reason: str, level: str) -> bool:
        """Persist + broadcast + push one self alert. True when newly landed."""
        dedup = f"{SYSTEM_ASSET_ID}:{key}"
        for existing in self.store.read_alerts(SYSTEM_ASSET_ID):
            if existing.get("dedup_key") == dedup and not existing.get("acked"):
                return False  # already open — the operator has not dealt with it
        alert = {
            "asset_id": SYSTEM_ASSET_ID,
            "state": "selfcheck",
            # "self" keeps agent incidents OUT of the machine-fault subject
            # vocabulary (warn/critical/offline/stale) everywhere downstream:
            # channel routing, severity filters, ack sweeps.
            "subject": "self",
            "reason": reason,
            "overall_level": level,
            "headline": headline,
            "window_end": "",
            "ts": time.time(),
            "acked": False,
            "acked_at": None,
            "dedup_key": dedup,
        }
        self.store.append_row(
            self.store.alerts_path(SYSTEM_ASSET_ID), alert)
        self._pending.append(alert)
        log_run_event(self.store, SYSTEM_ASSET_ID, "selfcheck", "alert",
                      actor="system", reason=key, detail=reason[:200])
        self.store.truncate_jsonl(
            self.store.runlog_path(SYSTEM_ASSET_ID), _SYSTEM_RUNLOG_CAP)
        if self.notifier is not None:
            try:
                self.notifier.dispatch(alert)
            except Exception:  # noqa: BLE001 — push must never break landing
                pass
        return True

    async def _drain_pending(self) -> None:
        """Broadcast freshly landed self alerts on the bus (web mode only)."""
        if self._publish is None:
            self._pending.clear()
            return
        while self._pending:
            alert = self._pending.pop(0)
            try:
                await self._publish(alert)
            except Exception:  # noqa: BLE001 — bus trouble must not break checks
                pass