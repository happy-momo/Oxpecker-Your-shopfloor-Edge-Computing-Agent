"""Fleet-level observability endpoint.

Answers the three questions field engineers actually ask about a deployed
adviser:
  * is the model layer doing its job — provider call counts, success rate,
    latency (from the audit runlog, so no extra state to persist);
  * how fast do we respond to trouble — alert→ack MTTA per asset;
  * is the disk story under control — workspace size + retention headroom.

All figures are derived from files already on disk (runlog, alerts, snapshots).
The aggregation is blocking IO over the whole workspace — on a fat ledger it
takes seconds, so it runs in a worker thread (the scheduler's offload pattern)
and the payload is cached for a short TTL: the Settings page polls every 60 s
and must never stall the shared event loop or the credential panel behind it.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from ..core.asset_store import AssetStore
from .deps import AppState
from .schemas import ok

router = APIRouter(prefix="/api", tags=["stats"])


async def _state(request: Request) -> AppState:
    return request.app.state.edge


def _read_jsonl(path: Path, limit_rows: int = 0) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if limit_rows and len(out) >= limit_rows:
                break
    except OSError:
        return []
    return out


def _dir_size(store: AssetStore, path: Path) -> int:
    """Throttled delegate — /stats polls this per page load and the tree walk
    is the expensive part (v0.8.6: store.dir_size TTL cache)."""
    return store.dir_size(path)


def _provider_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate provider success/latency from audited runlog rows.

    Kinds audited with a provider reason: qa, deep_report, learn, monitor.
    'gated'/'no_data' outcomes are excluded from the provider success rate —
    they mean the deterministic gate refused, not that a provider was called.
    """
    called = [r for r in rows
              if r.get("kind") in ("qa", "deep_report", "learn", "monitor")
              and r.get("outcome") in ("ok", "provider_failed")]
    ok_rows = [r for r in called if r.get("outcome") == "ok"]
    latencies = [r["elapsed_s"] for r in ok_rows
                 if isinstance(r.get("elapsed_s"), (int, float))]
    gated = [r for r in rows
             if r.get("kind") in ("qa", "deep_report", "learn", "monitor")
             and r.get("outcome") in ("gated", "no_data")]
    # v0.8.7: token spend over the audited window — the cost side of
    # "cost by design" must be observable like everything else
    tokens_in = sum(r["tokens_in"] for r in ok_rows
                    if isinstance(r.get("tokens_in"), (int, float)))
    tokens_out = sum(r["tokens_out"] for r in ok_rows
                     if isinstance(r.get("tokens_out"), (int, float)))
    return {
        "calls": len(called),
        "ok": len(ok_rows),
        "success_rate": round(len(ok_rows) / len(called), 3) if called else None,
        "avg_elapsed_s": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "max_elapsed_s": round(max(latencies), 3) if latencies else None,
        "gated_refusals": len(gated),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }


def _mtta_s(rows: list[dict[str, Any]]) -> float | None:
    """Mean time-to-acknowledge over acked alerts (seconds).

    Each acked alert carries ts (fired) and acked_at (handled) — the gap is the
    responsiveness of the operation, the number a plant manager asks about.
    """
    gaps = [r["acked_at"] - r["ts"] for r in rows
            if r.get("acked") and isinstance(r.get("ts"), (int, float))
            and isinstance(r.get("acked_at"), (int, float))
            and r["acked_at"] >= r["ts"]]
    return round(sum(gaps) / len(gaps), 1) if gaps else None


# --------------------------------------------------------------------------- #
# v0.7: retrospective evaluation stats
# --------------------------------------------------------------------------- #
def _eval_accuracy(rows: list[dict[str, Any]]) -> float | None:
    """Weighted accuracy; unknown (failed reviews) excluded from the denominator."""
    scores = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}
    vals = [scores[r["verdict"]] for r in rows if r.get("verdict") in scores]
    return round(sum(vals) / len(vals), 3) if vals else None


def _evaluation_stats(state: AppState) -> dict[str, Any]:
    """Accuracy of the learned knowledge, from the eval ledgers on disk."""
    if not state.config.eval_cron:
        # loop off: present but explicitly disabled, not merely empty
        return {"enabled": False}
    per_asset: dict[str, Any] = {}
    all_rows: list[dict[str, Any]] = []
    by_day: dict[str, list[dict[str, Any]]] = {}
    verdict_counts: Counter[str] = Counter()
    for asset in state.config.assets:
        rows = _read_jsonl(state.store.asset_dir(asset.asset_id) / "evals.jsonl")
        if not rows:
            continue
        all_rows.extend(rows)
        acc = _eval_accuracy(rows)
        per_asset[asset.asset_id] = {
            "n": len(rows),
            "accuracy": acc,
        }
        for r in rows:
            verdict_counts[r.get("verdict") or "unknown"] += 1
            ts = r.get("ts")
            if isinstance(ts, (int, float)):
                day = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
                by_day.setdefault(day, []).append(r)
    if not all_rows:
        return {"enabled": True, "last_run_ts": None, "last_run_accuracy": None,
                "accuracy_7d": [], "per_asset": {}, "verdict_counts": {}}
    # 7-day trend, oldest first, one point per UTC day that has data
    accuracy_7d = [
        {"date": day, "n": len(rows),
         "correct": sum(1 for r in rows if r.get("verdict") == "correct"),
         "partial": sum(1 for r in rows if r.get("verdict") == "partial"),
         "wrong": sum(1 for r in rows if r.get("verdict") == "wrong"),
         "accuracy": _eval_accuracy(rows)}
        for day, rows in sorted(by_day.items())[-7:]
    ]
    return {
        "enabled": True,
        "last_run_ts": max(r.get("ts") or 0 for r in all_rows) or None,
        "last_run_accuracy": _eval_accuracy(
            [r for r in all_rows
             if r.get("ts") == max(x.get("ts") or 0 for x in all_rows)]),
        "accuracy_7d": accuracy_7d,
        "per_asset": per_asset,
        "verdict_counts": dict(verdict_counts),
    }


# --------------------------------------------------------------------------- #
# triage-card quality baseline — does the advice actually help?
# --------------------------------------------------------------------------- #
def _iso_week(ts: float) -> str:
    """ISO year-week bucket label (Monday-based, UTC) for a unix timestamp."""
    y, w, _ = datetime.fromtimestamp(ts, tz=UTC).isocalendar()
    return f"{y}-W{w:02d}"


def _row_ts(row: dict[str, Any]) -> float | None:
    """Epoch seconds from a runlog/feedback row's ISO timestamp; None if absent."""
    raw = row.get("timestamp") or row.get("ts")
    if isinstance(raw, (int, float)):
        return float(raw)
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def _triage_quality(triage_rows: list[dict[str, Any]],
                    votes: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate the triage outcome ledger + operator votes into one shape.

    cards = ok + degraded (a degraded card still delivers deterministic facts);
    refused = gated (the gate said no — honest refusal, not a model failure).
    useful_rate counts ONLY explicit votes — silence is not consent.
    """
    outcomes = Counter(r.get("outcome") or "?" for r in triage_rows)
    cards = outcomes.get("ok", 0) + outcomes.get("degraded", 0)
    refused = outcomes.get("gated", 0)
    useful = sum(1 for v in votes if v.get("verdict") == "useful")
    not_useful = sum(1 for v in votes if v.get("verdict") == "not_useful")
    total_votes = useful + not_useful
    return {
        "cards": cards,
        "ok": outcomes.get("ok", 0),
        "degraded": outcomes.get("degraded", 0),
        "refused": refused,
        "useful": useful,
        "not_useful": not_useful,
        "votes": total_votes,
        "useful_rate": round(useful / total_votes, 3) if total_votes else None,
    }


def _triage_stats(state: AppState, per_asset_rows: dict[str, list[dict[str, Any]]],
                  now: float) -> dict[str, Any]:
    """Fleet triage quality: totals, per-asset, and an 8-ISO-week trend.

    All inputs are ledgers already on disk (runlog kind="triage", feedback
    kind="triage_vote") — no new state to persist, same discipline as the
    provider stats above.
    """
    cutoff = now - 56 * 86400.0
    per_asset: dict[str, Any] = {}
    weeks: dict[str, dict[str, list]] = {}
    all_triage: list[dict[str, Any]] = []
    all_votes: list[dict[str, Any]] = []
    for asset in state.config.assets:
        rows = [r for r in per_asset_rows.get(asset.asset_id, [])
                if r.get("kind") == "triage"]
        votes = [v for v in state.store.read_feedback(asset.asset_id)
                 if v.get("kind") == "triage_vote"]
        all_triage.extend(rows)
        all_votes.extend(votes)
        if rows or votes:
            per_asset[asset.asset_id] = _triage_quality(rows, votes)
        for r in rows:
            ts = _row_ts(r)
            if ts is not None and ts >= cutoff:
                b = weeks.setdefault(_iso_week(ts), {"triage": [], "votes": []})
                b["triage"].append(r)
        for v in votes:
            ts = _row_ts(v)
            if ts is not None and ts >= cutoff:
                b = weeks.setdefault(_iso_week(ts), {"triage": [], "votes": []})
                b["votes"].append(v)
    weekly = [
        {"week": week, **_triage_quality(b["triage"], b["votes"])}
        for week, b in sorted(weeks.items())[-8:]
    ]
    return {
        "totals": _triage_quality(all_triage, all_votes),
        "per_asset": per_asset,
        "weekly": weekly,
    }


def _collect_stats(state: AppState) -> dict[str, Any]:
    """Blocking aggregation — always call via asyncio.to_thread, never inline."""
    started = time.time()

    assets_out: list[dict[str, Any]] = []
    total_bytes = 0
    per_kind: Counter[str] = Counter()
    provider_rows: list[dict[str, Any]] = []
    rows_by_asset: dict[str, list[dict[str, Any]]] = {}
    all_alerts: list[dict[str, Any]] = []

    for asset in state.config.assets:
        size = _dir_size(state.store, state.store.asset_dir(asset.asset_id))
        total_bytes += size
        snap_count = len(state.store.list_snapshots(asset.asset_id, limit=100000))
        runlog = state.store.read_runlog(asset.asset_id, limit=0)
        alerts = state.store.read_alerts(asset.asset_id)
        all_alerts.extend(alerts)
        for r in runlog:
            per_kind[(r.get("kind") or "?") + ":" + (r.get("outcome") or "?")] += 1
        provider_rows.extend(runlog)
        rows_by_asset[asset.asset_id] = runlog
        assets_out.append({
            "asset_id": asset.asset_id,
            "snapshot_count": snap_count,
            "snapshot_cap": state.config.max_snapshots,
            "runlog_rows": len(runlog),
            "runlog_cap": state.config.max_runlog_rows,
            "alert_count": len(alerts),
            "unacked_alerts": sum(1 for a in alerts if not a.get("acked")),
            "mtta_s": _mtta_s(alerts),
            "disk_bytes": size,
        })

    import shutil
    usage = shutil.disk_usage(state.config.workspace)

    # v0.8.6: live LLM gateway governance state (breaker + queue watermark).
    # getattr: MockGateway (demo mode) and test stubs expose run() only —
    # they report null instead of raising a 500 on the settings page.
    ph = getattr(state.gateway, "provider_health", None)
    qs = getattr(state.gateway, "queue_stats", None)

    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "assets": assets_out,
        "providers": _provider_stats(provider_rows),
        "llm": {
            "breaker": ph() if callable(ph) else None,
            "queue": qs() if callable(qs) else None,
        },
        "alerts": {
            "total": len(all_alerts),
            "unacked": sum(1 for a in all_alerts if not a.get("acked")),
            "mtta_s": _mtta_s(all_alerts),
        },
        "evaluation": _evaluation_stats(state),
        "triage": _triage_stats(state, rows_by_asset, time.time()),
        "activity": dict(per_kind.most_common(20)),
        "storage": {
            "workspace_bytes": total_bytes,
            "workspace_mb": round(total_bytes / (1024 * 1024), 2),
            "disk_free_bytes": usage.free,
            "disk_total_bytes": usage.total,
            # W2: budget knob mirrored here so the Settings storage panel can
            # render usage-vs-budget without a second /api/config round-trip
            "budget_mb": state.config.workspace_budget_mb,
            # last sweep outcome (None = never swept / budget off)
            "budget_sweep": getattr(
                getattr(state, "self_monitor", None), "last_budget_result", None),
        },
        "elapsed_s": round(time.time() - started, 3),
    }


# short-TTL payload cache: the Settings page refreshes every 60 s and several
# tabs may poll at once — one aggregation serves them all. Keyed per AppState
# so tests (fresh app per case) never see another case's payload.
_STATS_TTL_S = 15.0
_stats_cache: dict[int, tuple[float, dict[str, Any]]] = {}
_stats_locks: dict[int, asyncio.Lock] = {}


@router.get("/stats")
async def fleet_stats(request: Request) -> Any:
    state: AppState = await _state(request)
    key = id(state)
    lock = _stats_locks.setdefault(key, asyncio.Lock())
    async with lock:  # single-flight: concurrent polls share one aggregation
        cached = _stats_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < _STATS_TTL_S:
            return ok(data=cached[1])
        payload = await asyncio.to_thread(_collect_stats, state)
        # bound the map: states are per-process, but a long-lived test session
        # creates many — drop entries older than the TTL when it grows
        if len(_stats_cache) > 32:
            now = time.monotonic()
            for k in [k for k, v in _stats_cache.items()
                      if now - v[0] >= _STATS_TTL_S]:
                _stats_cache.pop(k, None)
                _stats_locks.pop(k, None)
        _stats_cache[key] = (time.monotonic(), payload)
        return ok(data=payload)
