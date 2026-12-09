"""Audit ledger: empty-window archiving + runlog, learn-gate keeps memory intact."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import pytest  # noqa: E402

from oxpecker.config.model import (  # noqa: E402
    AdviserConfig,
    AssetSpec,
    MetricSpec,
    SourceKind,
    SourceSpec,
)
from oxpecker.core import AssetStore  # noqa: E402


def make_asset() -> AssetSpec:
    return AssetSpec(
        asset_id="pump1", name="Test Pump", window_s=60, sample_freq_s=1.0,
        metrics=[MetricSpec(key="temp", unit="degC", warn_max=68, crit_max=73, persist=1)],
    )


async def _run_once_with_empty_source(tmp_path: Path) -> tuple[dict, AssetStore]:
    config = AdviserConfig(
        workspace=tmp_path, assets=[make_asset()],
        analysis_regime="clean",
        sources=[SourceSpec(kind=SourceKind.SIMULATOR, asset_id="pump1",
                            params={"regime": "clean"})],
    )
    store = AssetStore(tmp_path)
    from oxpecker.ingest import create_source

    class _Learn:
        def buffer_snapshot(self, *a, **k):
            pass

    from oxpecker.llm.gateway import LLMResult
    from oxpecker.llm.context import ContextBuilder

    class _Gw:
        async def astart(self): pass
        async def aclose(self): pass
        async def run(self, *a, **k): return LLMResult(content="")

    from oxpecker.core.scheduler import Supervisor
    ctx = ContextBuilder(config, store)
    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore
                     report_gen=None, learner=_Learn(),  # type: ignore
                     default_regime=config.analysis_regime)
    src = create_source(config.sources[0])
    # simulate an always-empty source by pulling a zero-length window
    snap = await sup.run_once(config.assets[0], _EmptySource(src))
    return snap, store


class _EmptySource:
    def __init__(self, wrapped):
        self.wrapped = wrapped
        self.kind = wrapped.kind

    async def pull(self, ws, we):
        return []  # no data

    async def aclose(self):  # pragma: no cover
        pass


def test_empty_window_archives_and_runlog(tmp_path: Path) -> None:
    snap, store = asyncio.run(_run_once_with_empty_source(tmp_path))
    # an offline/incomplete snapshot is archived, not dropped
    assert snap.get("sample_count") == 0
    assert snap.get("status") in ("insufficient", "offline")
    assert store.list_snapshots("pump1", limit=1)  # file persisted
    # runlog records the no_data outcome
    recs = store.read_runlog("pump1")
    assert recs and any(r.get("kind") == "run_once" and r.get("outcome") == "no_data"
                        for r in recs)


def test_deep_report_no_snapshot_audited(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset], data_freshness_s=100)
    from oxpecker.core.scheduler import Supervisor
    from oxpecker.llm.gateway import LLMResult

    class _Learn:
        def buffer_snapshot(self, *a, **k): pass

    class _Gw:
        async def astart(self): pass
        async def aclose(self): pass
        async def run(self, *a, **k): return LLMResult(content="")

    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore
                     report_gen=None, learner=_Learn())  # type: ignore
    res = asyncio.run(sup.run_deep_report(asset))
    assert "no_fresh_snapshot" in str(res.get("error", ""))
    recs = store.read_runlog("pump1")
    assert any(r.get("kind") == "deep_report" and r.get("outcome") == "no_data"
               for r in recs)


def test_learn_gate_strict_keeps_memory_untouched(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset], learn_gate="strict",
                           data_freshness_s=100)
    from oxpecker.learn.learner import Learner
    from oxpecker.llm.gateway import LLMResult

    calls = {"n": 0}

    class _Gw:
        async def astart(self): pass
        async def aclose(self): pass
        async def run(self, *a, **k):
            calls["n"] += 1
            return LLMResult(content="# New\nunsupported fact")

    learner = Learner(config, store, _Gw())  # type: ignore
    # feed an untrustworthy snapshot (insufficient)
    bad = {"asset_id": "pump1", "status": "insufficient", "coverage": 0.2,
           "overall_level": "insufficient", "window_end": "2026-01-01T00:00:00Z"}
    learner.buffer_snapshot("pump1", bad)
    res = asyncio.run(learner.learn_asset(asset))
    assert res.error and "insufficient_data" in res.error
    assert calls["n"] == 0  # model not invoked under strict gate
    assert not store.memory_md("pump1").exists()  # MEMORY.md never written

def test_log_run_event_records_token_usage(tmp_path: Path) -> None:
    """v0.8.7 cost audit: usage passed to log_run_event lands as
    tokens_in/tokens_out in the runlog row; rows without usage keep None."""
    store = AssetStore(tmp_path)
    from oxpecker.core.runlog import log_run_event

    log_run_event(store, "pump1", "qa", "ok", actor="hmi",
                  usage={"input_tokens": 120, "output_tokens": 45})
    log_run_event(store, "pump1", "learn", "ok", actor="cron",
                  usage={"input_tokens": 10, "output_tokens": 3})
    log_run_event(store, "pump1", "run_once", "ok", actor="scheduler")  # no usage

    rows = store.read_runlog("pump1", limit=0)
    by_kind = {r["kind"]: r for r in rows}
    assert by_kind["qa"]["tokens_in"] == 120
    assert by_kind["qa"]["tokens_out"] == 45
    assert by_kind["learn"]["tokens_out"] == 3
    assert by_kind["run_once"]["tokens_in"] is None
    assert by_kind["run_once"]["tokens_out"] is None

    # malformed usage must not crash the writer
    log_run_event(store, "pump1", "qa", "ok", usage={"input_tokens": "abc"})
    rows2 = store.read_runlog("pump1", limit=1)
    assert rows2[0]["tokens_in"] is None


def test_provider_stats_aggregates_tokens(tmp_path: Path) -> None:
    """_provider_stats folds tokens_in/out into the /metrics + /stats payload."""
    from oxpecker.server.router_stats import _provider_stats

    rows = [
        {"kind": "qa", "outcome": "ok", "tokens_in": 100, "tokens_out": 20},
        {"kind": "qa", "outcome": "ok", "tokens_in": 50, "tokens_out": 10},
        {"kind": "run_once", "outcome": "ok"},  # not an LLM kind
        {"kind": "monitor", "outcome": "ok"},   # LLM kind without usage keys
    ]
    stats = _provider_stats(rows)
    assert stats["tokens_in"] == 150
    assert stats["tokens_out"] == 30
    assert stats["calls"] == 3 and stats["ok"] == 3


def test_render_metrics_emits_token_counters() -> None:
    from oxpecker.server.router_metrics import render_metrics

    body = render_metrics(assets=1, snapshots={"p1": 3}, provider_calls=2,
                          provider_ok=2, gated=0, unacked=0, tick_age=None,
                          sse_active_n=0, pin_failures=0,
                          tokens_in=150, tokens_out=30)
    assert "oxpecker_llm_tokens_in_total 150" in body
    assert "oxpecker_llm_tokens_out_total 30" in body

    # gateways that never report usage omit the series entirely (not zeroed)
    body2 = render_metrics(assets=1, snapshots={}, provider_calls=0,
                           provider_ok=0, gated=0, unacked=0, tick_age=None,
                           sse_active_n=0, pin_failures=0)
    assert "oxpecker_llm_tokens_in_total" not in body2
