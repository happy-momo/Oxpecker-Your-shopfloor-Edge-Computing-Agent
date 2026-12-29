"""Compose the runtime services behind the FastAPI HMI server.

This mirrors ``cli._build``/``cli._supervisor`` so the web layer reuses exactly the
same objects the CLI drives. The server never mutates the fact spine; it only
exposes and triggers the existing deterministic services.

The HMI keeps the "deterministic facts vs LLM interpretation" split visible:
read-side endpoints return snapshots as ground truth, action endpoints always go
through the freshness gate (``gate_snapshot_for_read``) so a missing/stale
snapshot is refused instead of driving the model to guess.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from ..config import load_config
from ..config.model import AdviserConfig
from ..core.asset_store import AssetStore
from ..core.bus import EventBus, KIND_ALERT
from ..core.selfmon import SelfMonitor
from ..core.task_journal import TaskJournal
from .security import PinRateLimiter


class AppState:
    """Hold every service + the event bus so routers can inject just what they need."""

    def __init__(self, config: AdviserConfig, store: AssetStore, gateway: Any | None = None):
        from ..graph import build_service_graph
        graph = build_service_graph(config, store=store, gateway=gateway)
        self.config = graph.config
        self.store = graph.store
        self.configuration_lock = asyncio.Lock()
        self.task_journal = TaskJournal(store.workspace)
        self.credential_vault = graph.credential_vault

        self.bus = EventBus(replay=1)

        # set by create_app (server/app.py) so /api/version can carry the
        # brute-force observability counters; routers read it defensively
        # (getattr) so it stays Optional here.
        self.pin_limiter: PinRateLimiter | None = None

        # Live credential state for the single-user PIN gate. create_app
        # initializes both from config; change-pin/logout mutate them so the
        # auth middleware and SSE liveness checks see rotations immediately
        # (they must read THESE, not a closure snapshot of the config).
        self.auth_pin: str = config.hmi_pin
        self.auth_gen: int = 0
        # HMAC secret for bearer tokens — set by create_app from the persisted
        # workspace file; SSE liveness closures read it instead of re-loading.
        self.auth_secret: str = ""

        # scheduler liveness: the web loop stamps a monotonic heartbeat each
        # tick so /api/health can distinguish "server up but scheduler dead"
        # from a healthy service (a watchdog probing a static "ok" can't).
        import time as _time
        self.last_tick: float = 0.0
        self._time = _time

        # Everything below comes from the shared ServiceGraph — the web
        # layer assembles nothing itself (0.8.8: this is what wires eval).
        self.gateway = graph.gateway
        self.report_gen = graph.report_gen
        self.learner = graph.learner
        self.qa = graph.qa
        self.triage = graph.triage
        self.feedback = graph.feedback
        self.eval_engine = graph.eval_engine
        self.supervisor = graph.supervisor
        self.notifier = graph.notifier

        # W2: agent self-monitoring rides the SAME scheduler loop; the bus
        # hook lets open HMI tabs see self alerts live (headless serve wires
        # the same class without a publish hook).
        async def _publish_self(alert: dict[str, Any]) -> None:
            await self.bus.publish(KIND_ALERT, alert["asset_id"], payload=alert)

        self.self_monitor = SelfMonitor(
            self.config, self.store, self.gateway, self.notifier,
            tick_age=self.tick_age_s, publish=_publish_self)

    def heartbeat(self) -> None:
        """Stamp the scheduler-loop liveness (called once per tick)."""
        self.last_tick = self._time.time()

    def tick_age_s(self) -> float:
        """Seconds since the last scheduler tick (inf before the first tick)."""
        if not self.last_tick:
            return float("inf")
        return self._time.time() - self.last_tick

    async def start(self) -> None:
        await self.supervisor.start()

    async def stop(self) -> None:
        await self.supervisor.stop()
        await self.bus.aclose()


def build_state(config_path: str | Path, gateway: Any | None = None,
                demo: bool | None = None) -> AppState:
    """Load the config from disk and build the full service graph.

    The workspace is resolved against the config file's directory so a daemon or
    manual launch is consistent regardless of the process CWD (fixes a CLI trap).

    ``demo`` forces demo mode BEFORE the service graph is built — the gateway
    choice (MockGateway vs LLMGateway) is made inside AppState, so setting
    ``config.demo`` afterwards would leave a real gateway wired while claiming
    to be a demo run.
    """
    cfg = load_config(config_path)
    if demo is not None:
        cfg.demo = bool(demo)
    if not cfg.workspace.is_absolute():
        base = Path(config_path).resolve().parent
        cfg.workspace = (base / cfg.workspace).resolve()
    # Container deployments point the workspace at a mounted volume without
    # editing the config: OXPECKER_WORKSPACE overrides whatever the file says
    # (same rule as cli._build — both entry points honor the override).
    env_ws = os.environ.get("OXPECKER_WORKSPACE")
    if env_ws:
        cfg.workspace = Path(env_ws)
    store = AssetStore(cfg.workspace)
    for asset in cfg.assets:
        store.ensure_asset(asset)
    return AppState(cfg, store, gateway=gateway)


async def publish_error(state: AppState, kind: str, asset_id: str, error: str, **extra: Any) -> None:
    """Best-effort bus publish that never raises into a request handler."""
    try:
        await state.bus.publish(kind, asset_id, payload={"error": error, **extra})
    except Exception:  # noqa: BLE001
        pass