"""/metrics — Prometheus text exposition for plant monitoring stacks.

Hand-rolled metrics exposition 0.0.4 rather than prometheus-client: the gauges
here are aggregates over runlog/snapshots that /api/stats already computes, and
a client library would drag a dependency into an edge image that does not need
it. The endpoint mounts at /api/metrics so the shared PIN gate covers it
(wrapped separately it would need its own auth path); prometheus scrapes set
`metrics_path: /api/metrics` and use the ?token= GET allowance (the
EventSource precedent) when PIN mode is on.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from .deps import AppState

router = APIRouter(prefix="/api", tags=["metrics"])


def render_metrics(*, assets: int, snapshots: dict[str, int],
                   provider_calls: int, provider_ok: int, gated: int,
                   unacked: int, tick_age: float | None,
                   sse_active_n: int, pin_failures: int,
                   breaker: dict[str, dict[str, Any]] | None = None,
                   queue: dict[str, int] | None = None,
                   tokens_in: int | None = None,
                   tokens_out: int | None = None) -> str:
    lines: list[str] = []

    def gauge(name: str, help_: str, val: Any) -> None:
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name} {val}")

    def counter(name: str, help_: str, val: Any) -> None:
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} counter")
        lines.append(f"{name} {val}")

    gauge("oxpecker_assets", "enabled assets", assets)
    # per-asset snapshot archive depth (a gauge: restarts reset nothing, but
    # the cap prunes — it is a level, not an append-only total)
    lines.append("# HELP oxpecker_snapshots_total archived snapshots per asset")
    lines.append("# TYPE oxpecker_snapshots_total gauge")
    for aid, n in sorted(snapshots.items()):
        lines.append(f'oxpecker_snapshots_total{{asset_id="{aid}"}} {n}')
    counter("oxpecker_provider_calls_total", "LLM provider calls audited", provider_calls)
    counter("oxpecker_provider_ok_total", "LLM provider calls that returned ok", provider_ok)
    counter("oxpecker_gated_refusals_total", "deterministic gate refusals (no data → no model)", gated)
    # v0.8.7: audited token spend over the runlog retention window (None when
    # the gateway never reports usage — the series is omitted, not zeroed)
    if tokens_in is not None:
        counter("oxpecker_llm_tokens_in_total",
                "input tokens over audited runlog rows", tokens_in)
    if tokens_out is not None:
        counter("oxpecker_llm_tokens_out_total",
                "output tokens over audited runlog rows", tokens_out)
    gauge("oxpecker_alerts_unacked", "alerts awaiting acknowledgement", unacked)
    # -1 = no tick yet (Prometheus convention for 'not applicable'); otherwise
    # a healthy tick is < monitor_interval_s and a dead loop grows unbounded
    gauge("oxpecker_scheduler_last_tick_age_seconds", "age of last scheduler tick",
          -1 if tick_age is None else round(tick_age, 1))
    gauge("oxpecker_sse_streams_active", "open SSE streams (bus subscriptions)", sse_active_n)
    counter("oxpecker_pin_failed_attempts_total", "wrong PIN exchanges since process start", pin_failures)
    # v0.8.6 gateway governance: breaker state (per provider) and the
    # concurrency-gate queue watermark. Labeled gauges; absent (None) means
    # this gateway type exposes no governance state (mock/demo) and the
    # series is simply omitted for that process.
    if breaker:
        lines.append("# HELP oxpecker_llm_breaker_open Provider circuit breaker is open (1) or closed (0)")
        lines.append("# TYPE oxpecker_llm_breaker_open gauge")
        lines.append("# HELP oxpecker_llm_breaker_consecutive_failures Consecutive failures per provider")
        lines.append("# TYPE oxpecker_llm_breaker_consecutive_failures gauge")
        lines.append("# HELP oxpecker_llm_breaker_cooldown_seconds Remaining breaker cooldown")
        lines.append("# TYPE oxpecker_llm_breaker_cooldown_seconds gauge")
        for key in sorted(breaker):
            st = breaker[key]
            safe = key.replace('"', "'")
            lines.append(f'oxpecker_llm_breaker_open{{provider="{safe}"}} {1 if st.get("open") else 0}')
            lines.append(f'oxpecker_llm_breaker_consecutive_failures{{provider="{safe}"}} {st.get("consecutive_failures", 0)}')
            lines.append(f'oxpecker_llm_breaker_cooldown_seconds{{provider="{safe}"}} {round(float(st.get("cooldown_s", 0.0)), 1)}')
    if queue:
        lines.append("# HELP oxpecker_llm_queue_waiters Requests queued at the LLM concurrency gate, per lane")
        lines.append("# TYPE oxpecker_llm_queue_waiters gauge")
        lines.append(f'oxpecker_llm_queue_waiters{{lane="interactive"}} {queue.get("interactive", 0)}')
        lines.append(f'oxpecker_llm_queue_waiters{{lane="batch"}} {queue.get("batch", 0)}')
        gauge("oxpecker_llm_permits_free", "LLM concurrency permits free", queue.get("free", 0))
    return "\n".join(lines) + "\n"


async def _state(request: Request) -> AppState:
    return request.app.state.edge


@router.get("/metrics")  # → /api/metrics (prefix above)
async def metrics(request: Request) -> Any:
    state: AppState = await _state(request)
    from .router_stats import _provider_stats  # same package; the aggregate of record

    snap_counts: dict[str, int] = {}
    provider_rows: list[dict[str, Any]] = []
    unacked = 0
    for asset in state.config.assets:
        snap_counts[asset.asset_id] = len(
            state.store.list_snapshots(asset.asset_id, limit=100000))
        # v0.8.6: cached parses (mtime+size keyed) instead of full-file
        # re-reads on every Prometheus scrape
        provider_rows.extend(state.store.read_runlog(asset.asset_id, limit=0))
        unacked += sum(1 for r in state.store.read_alerts(asset.asset_id)
                       if not r.get("acked"))
    prov = _provider_stats(provider_rows)
    tick_age = (time.time() - state.last_tick) if state.last_tick else None
    limiter = getattr(state, "pin_limiter", None)
    # v0.8.6: live governance state; getattr keeps MockGateway/demo-mode
    # gateways (run() only) scrapable without a 500.
    ph = getattr(state.gateway, "provider_health", None)
    qs = getattr(state.gateway, "queue_stats", None)
    body = render_metrics(
        assets=len([a for a in state.config.assets if a.enabled]),
        snapshots=snap_counts,
        provider_calls=prov["calls"], provider_ok=prov["ok"],
        gated=prov["gated_refusals"],
        tokens_in=prov.get("tokens_in"), tokens_out=prov.get("tokens_out"),
        unacked=unacked, tick_age=tick_age,
        sse_active_n=state.bus.watcher_count(),
        pin_failures=getattr(limiter, "total_failures", 0) if limiter else 0,
        breaker=ph() if callable(ph) else None,
        queue=qs() if callable(qs) else None)
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8")
