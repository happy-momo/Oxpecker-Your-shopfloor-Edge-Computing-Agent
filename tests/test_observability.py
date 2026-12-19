"""v0.8.6 observability (B1 + B2) — breaker state and queue watermark.

B1: provider_health() lands in /api/metrics (Prometheus labeled gauges) and
    /api/stats (JSON), without crashing on gateways that expose nothing
    (MockGateway / demo mode / test stubs).
B2: queue_stats() reports free permits + queued waiters split by lane
    (interactive vs batch) at both endpoints.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.config.model import AdviserConfig, ModelRole, ProviderSpec  # noqa: E402
from oxpecker.llm.gateway import LLMGateway, _PrioritySemaphore  # noqa: E402
from oxpecker.server.router_metrics import render_metrics  # noqa: E402

_PIN = "1357"


def _config(tmp_path: Path) -> AdviserConfig:
    return AdviserConfig(
        workspace=tmp_path,
        defaults={"config_path": str(tmp_path / "runtime.json")},
        providers={
            "online": ProviderSpec(role=ModelRole.ONLINE, model_preset="online-p"),
            "offline": ProviderSpec(role=ModelRole.OFFLINE, model_preset="offline-p"),
            "routine": ProviderSpec(role=ModelRole.ROUTINE, model_preset="routine-p"),
        },
    )


# --------------------------------------------------------------------------- #
# B2: _PrioritySemaphore.stats / LLMGateway.queue_stats
# --------------------------------------------------------------------------- #
def test_priority_semaphore_stats_buckets() -> None:
    """Waiters are bucketed by lane: interactive (priority>0) vs batch."""
    sema = _PrioritySemaphore(2)
    assert sema.stats() == {"free": 2, "interactive": 0, "batch": 0}

    async def scenario():
        await sema.acquire(0)  # free: 2 -> 1
        await sema.acquire(0)  # free: 1 -> 0
        # three queued waiters: 1 interactive + 2 batch
        t1 = asyncio.create_task(sema.acquire(0))
        t2 = asyncio.create_task(sema.acquire(0))
        t3 = asyncio.create_task(sema.acquire(1))
        await asyncio.sleep(0.01)
        stats = sema.stats()
        # drain without deadlock
        for _ in range(4):
            sema.release()
        await asyncio.gather(t1, t2, t3)
        return stats

    stats = asyncio.run(asyncio.wait_for(scenario(), timeout=5.0))
    assert stats["free"] == 0
    assert stats["interactive"] == 1
    assert stats["batch"] == 2


def test_gateway_queue_stats_reflects_permits(tmp_path: Path) -> None:
    """queue_stats() reports the semaphore watermark of a real gateway."""
    gw = LLMGateway(_config(tmp_path), None)  # type: ignore[arg-type]
    qs = gw.queue_stats()
    assert qs["free"] == gw.config.llm_max_concurrent
    assert qs["interactive"] == 0 and qs["batch"] == 0


def test_gateway_queue_stats_no_waiters_leak(tmp_path: Path) -> None:
    """After a completed call the semaphore returns to all-free: the watermark
    must not drift (leaked permits would show up here)."""
    class _Bot:
        class runtime:  # noqa: N801
            @staticmethod
            def add_context_provider(cb):
                return lambda: None

        async def run(self, prompt, *, session_key="", model_preset=None,
                      model=None, attributes=None, **kw):
            class _R:
                content = "ok"
                error = None
                usage = {}
            return _R()

    gw = LLMGateway(_config(tmp_path), None)  # type: ignore[arg-type]
    gw._bot = _Bot()
    before = gw.queue_stats()["free"]

    async def scenario():
        await gw.run("q", role=ModelRole.ONLINE)

    asyncio.run(scenario())
    assert gw.queue_stats()["free"] == before


# --------------------------------------------------------------------------- #
# B1: provider_health in render_metrics (Prometheus text)
# --------------------------------------------------------------------------- #
def test_render_metrics_breaker_series(tmp_path: Path) -> None:
    text = render_metrics(
        assets=1, snapshots={}, provider_calls=0, provider_ok=0, gated=0,
        unacked=0, tick_age=None, sse_active_n=0, pin_failures=0,
        breaker={"online-p": {"open": True, "consecutive_failures": 3,
                               "cooldown_s": 45.7, "open_cycles": 1}},
        queue={"free": 0, "interactive": 1, "batch": 2})
    assert 'oxpecker_llm_breaker_open{provider="online-p"} 1' in text
    assert 'oxpecker_llm_breaker_consecutive_failures{provider="online-p"} 3' in text
    assert 'oxpecker_llm_breaker_cooldown_seconds{provider="online-p"} 45.7' in text
    assert 'oxpecker_llm_queue_waiters{lane="interactive"} 1' in text
    assert 'oxpecker_llm_queue_waiters{lane="batch"} 2' in text
    assert "oxpecker_llm_permits_free 0" in text
    # provider keys containing quotes must be escaped, never break the line
    text2 = render_metrics(
        assets=1, snapshots={}, provider_calls=0, provider_ok=0, gated=0,
        unacked=0, tick_age=None, sse_active_n=0, pin_failures=0,
        breaker={'bad"key': {"open": False, "consecutive_failures": 0,
                             "cooldown_s": 0.0, "open_cycles": 0}},
        queue=None)
    assert 'provider="bad\'key"' in text2
    assert text2.count("\n") == text2.strip().count("\n") + 1  # no stray lines


def test_render_metrics_omits_governance_when_absent() -> None:
    """No breaker/queue state (mock gateways) → series simply absent."""
    text = render_metrics(
        assets=1, snapshots={}, provider_calls=0, provider_ok=0, gated=0,
        unacked=0, tick_age=None, sse_active_n=0, pin_failures=0)
    assert "oxpecker_llm_breaker_open" not in text
    assert "oxpecker_llm_queue_waiters" not in text
    assert "oxpecker_llm_permits_free" not in text


# --------------------------------------------------------------------------- #
# end-to-end: real gateway behind /api/metrics and /api/stats
# --------------------------------------------------------------------------- #
def _app_client(tmp_path: Path, gateway):
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = {
        "workspace": str(tmp_path / "ws"),
        "hmi_pin": _PIN,
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return TestClient(create_app(tmp_path / "config.json", gateway=gateway))


class _GovernedGateway:
    """Exposes provider_health/queue_stats like the real LLMGateway."""

    def __init__(self) -> None:
        self._breaker = {"online-p": {"open": True, "consecutive_failures": 3,
                                      "cooldown_s": 42.0, "open_cycles": 1}}

    async def astart(self): pass

    async def aclose(self): pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub")

    def provider_health(self):
        return self._breaker

    def queue_stats(self):
        return {"free": 0, "interactive": 1, "batch": 0}


class _BareGateway:
    """MockGateway-style: run() only, nothing else (B1's getattr guard)."""

    async def astart(self): pass

    async def aclose(self): pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub")


def _auth_client(tmp_path: Path, gateway):
    """Client + token for PIN-protected endpoints (/stats is behind the gate)."""
    client = _app_client(tmp_path, gateway)
    r = client.post("/api/auth/pin", json={"pin": _PIN})
    return client, r.json()["data"]["token"]


def test_metrics_endpoint_exposes_governance(tmp_path: Path) -> None:
    client, token = _auth_client(tmp_path, _GovernedGateway())
    resp = client.get("/api/metrics", params={"token": token})
    assert resp.status_code == 200
    assert 'oxpecker_llm_breaker_open{provider="online-p"} 1' in resp.text
    assert 'oxpecker_llm_queue_waiters{lane="batch"} 0' in resp.text
    assert "oxpecker_llm_permits_free 0" in resp.text


def test_metrics_endpoint_bare_gateway_is_safe(tmp_path: Path) -> None:
    """A gateway without provider_health/queue_stats must not 500."""
    client, token = _auth_client(tmp_path, _BareGateway())
    resp = client.get("/api/metrics", params={"token": token})
    assert resp.status_code == 200
    assert "oxpecker_assets" in resp.text
    assert "oxpecker_llm_breaker_open" not in resp.text


def test_stats_endpoint_llm_section(tmp_path: Path) -> None:
    client, token = _auth_client(tmp_path, _GovernedGateway())
    d = client.get("/api/stats", params={"token": token}).json()["data"]
    assert d["llm"]["breaker"]["online-p"]["open"] is True
    assert d["llm"]["breaker"]["online-p"]["cooldown_s"] == 42.0
    assert d["llm"]["queue"] == {"free": 0, "interactive": 1, "batch": 0}


def test_stats_endpoint_bare_gateway_llm_is_null(tmp_path: Path) -> None:
    client, token = _auth_client(tmp_path, _BareGateway())
    d = client.get("/api/stats", params={"token": token}).json()["data"]
    assert d["llm"] == {"breaker": None, "queue": None}
