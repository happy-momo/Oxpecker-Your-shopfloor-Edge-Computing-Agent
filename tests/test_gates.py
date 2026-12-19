"""Read-gate freshness, offline/downtime state machine, QA refusal, regime inject."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, UTC
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))


from oxpecker.config.model import (  # noqa: E402
    AdviserConfig,
    AssetSpec,
    AssetState,
    MetricSpec,
    SourceKind,
    SourceSpec,
)
from oxpecker.core import AssetStore  # noqa: E402
from oxpecker.analytics.engine import empty_snapshot  # noqa: E402
from oxpecker.analytics.gates import (  # noqa: E402
    classify_snapshot_state,
    gate_snapshot_for_read,
)
from oxpecker.llm.gateway import LLMResult  # noqa: E402
from oxpecker.qa.engine import QAEngine  # noqa: E402
from oxpecker.core.scheduler import Supervisor  # noqa: E402


def make_asset() -> AssetSpec:
    return AssetSpec(
        asset_id="pump1", name="Test Pump", window_s=60, sample_freq_s=1.0,
        metrics=[MetricSpec(key="temp", unit="degC", warn_max=68, crit_max=73, persist=1)],
    )


def make_config(**kw) -> AdviserConfig:
    base = AdviserConfig(
        workspace=_tmp_root(),
        assets=[make_asset()],
        data_freshness_s=100,
        max_empty_windows=3,
        analysis_regime="clean",
        read_gate="off",
    )
    for k, v in kw.items():
        setattr(base, k, v)
    return base


_tmp_root = lambda: Path(__file__).resolve().parent.parent / "_tmp_gates"  # noqa: E731


def test_freshness_gate_stale(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = make_config(data_freshness_s=100)
    # write an old snapshot
    old = empty_snapshot(asset, state=AssetState.OFFLINE)
    old["window_end"] = (datetime.now(UTC) - timedelta(seconds=5000)).isoformat()
    old["status"] = "healthy"
    store.save_snapshot(asset.asset_id, old)
    g = gate_snapshot_for_read(store, asset, config)
    assert not g.ok
    assert g.state == AssetState.STALE


def test_freshness_gate_ok(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = make_config(data_freshness_s=100)
    snap = empty_snapshot(asset, state=AssetState.HEALTHY)
    store.save_snapshot(asset.asset_id, snap)  # fresh (window_end ~ now)
    g = gate_snapshot_for_read(store, asset, config)
    assert g.ok
    assert g.state == AssetState.HEALTHY


def test_qa_ask_no_snapshot_no_llm(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset])

    calls = {"n": 0}

    class _Stub:
        async def astart(self):
            pass

        async def run(self, *a, **k):
            calls["n"] += 1
            return LLMResult(content="fake")

    qa = QAEngine(config, store, _Stub())  # type: ignore
    res = asyncio.run(qa.ask(asset, "current status?"))
    assert res.error and "no_fresh_snapshot" in res.error
    assert calls["n"] == 0  # model never invoked without fresh data


def test_qa_ask_degraded_pass_annotates_answer(tmp_path: Path) -> None:
    """MED-6: INSUFFICIENT + a real critical metric → the QA gate passes with
    a degraded annotation; the answer carries a low-confidence prefix and the
    degraded flag instead of being refused (alarm reachability)."""
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset],
                           read_gate="strict", coverage_threshold=0.8,
                           data_freshness_s=3600)
    store.save_snapshot(asset.asset_id, {
        "window_end": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": "insufficient",
        "trust": "low",
        "coverage": 0.2,
        "metrics": [{"key": "temp", "level": "critical", "mean": 75.0,
                     "over_crit_runs": 1, "n": 5}],
    })

    class _Stub:
        async def astart(self):
            pass

        async def run(self, *a, **k):
            return LLMResult(content="温度超限，建议检查。")

    qa = QAEngine(config, store, _Stub())  # type: ignore
    res = asyncio.run(qa.ask(asset, "current status?"))
    assert res.degraded is True
    assert "degraded:insufficient_with_real_alert" in (res.error or "")
    assert res.content.startswith("[confidence: low:")
    assert "温度超限" in res.content


def test_allow_stale_override_marks_degraded(tmp_path: Path) -> None:
    """An allow_stale answer that skipped the read gate must never look like a
    full-trust verdict: degraded=True, a low-confidence prefix, and an error
    marker that distinguishes the operator override from a gate-admitted
    degraded window (weld-line test, 2026-12-19)."""
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset],
                           read_gate="strict", coverage_threshold=0.8,
                           data_freshness_s=3600)
    # a STALE snapshot: the gate would refuse without allow_stale
    store.save_snapshot(asset.asset_id, {
        "window_end": (datetime.now(UTC) - timedelta(hours=2)).isoformat(
            timespec="seconds"),
        "status": "healthy",
        "trust": "full",
        "coverage": 1.0,
        "metrics": [],
    })

    class _Stub:
        async def astart(self):
            pass

        async def run(self, *a, **k):
            return LLMResult(content="正常。")

    qa = QAEngine(config, store, _Stub())  # type: ignore
    # sanity: without the override the gate refuses
    refused = asyncio.run(qa.ask(asset, "current status?"))
    assert refused.error and refused.error.startswith("no_fresh_snapshot")
    # with the override the answer is marked degraded
    res = asyncio.run(qa.ask(asset, "current status?", allow_stale=True))
    assert res.degraded is True
    assert (res.error or "").startswith("degraded_read: overridden:")
    assert res.content.startswith("[confidence: low:")
    assert "override" in res.content.split("\n", 1)[0]


def test_classify_offline_after_empty_windows() -> None:
    asset = make_asset()
    config = make_config(max_empty_windows=3)
    now = datetime.now(UTC)
    empty = {"sample_count": 0}
    assert classify_snapshot_state(asset, empty, 1, now, config) == AssetState.INSUFFICIENT
    assert classify_snapshot_state(asset, empty, 2, now, config) == AssetState.INSUFFICIENT
    assert classify_snapshot_state(asset, empty, 3, now, config) == AssetState.OFFLINE


def test_classify_planned_downtime() -> None:
    now = datetime.now(UTC)
    asset = AssetSpec(
        asset_id="pump1", name="p", window_s=60, sample_freq_s=1.0,
        metrics=[], downtime_windows=[
            {"start": (now - timedelta(minutes=1)).isoformat(),
             "end": (now + timedelta(minutes=1)).isoformat()},
        ],
    )
    config = make_config()
    assert classify_snapshot_state(asset, {"sample_count": 0}, 10, now, config) \
        == AssetState.PLANNED_DOWNTIME


async def _downtime_with_live_samples(tmp_path: Path, endpoint: str) -> dict:
    """run_once on an asset INSIDE its downtime window while samples flow."""
    from conftest import pump1_node_map
    now = datetime.now(UTC)
    asset = make_asset()
    asset.downtime_windows = [
        {"start": (now - timedelta(minutes=1)).isoformat(),
         "end": (now + timedelta(minutes=5)).isoformat()},
    ]
    config = AdviserConfig(
        workspace=tmp_path, assets=[asset],
        sources=[SourceSpec(kind=SourceKind.OPCUA, asset_id="pump1",
                            url=endpoint, poll_interval_s=0.2,
                            params={"node_map": pump1_node_map()})],
    )
    store = AssetStore(tmp_path)

    class _Learn:
        def buffer_snapshot(self, *a, **k):
            pass

    class _Gw:
        async def astart(self): pass
        async def aclose(self): pass
        async def run(self, *a, **k): return LLMResult(content="")

    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore
                     report_gen=None, learner=_Learn(),  # type: ignore
                     default_regime=config.analysis_regime)
    from oxpecker.ingest import create_source
    src = create_source(config.sources[0])
    try:
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now + timedelta(seconds=1))
        await asyncio.sleep(4.5)
        return await sup.run_once(asset, src)
    finally:
        await src.aclose()


def test_planned_downtime_overrides_live_data_verdict(pressline_server, tmp_path: Path) -> None:
    """Zero-config smoke regression: OP40 idle-reports samples during its die
    change (zero takt, standby current), so the non-empty analyze path produced
    a HEALTHY snapshot and the card read healthy through the declared window.
    Planned downtime is a CONFIG declaration — it must win over the data
    verdict on the non-empty path too, not only on empty windows."""
    snap = asyncio.run(_downtime_with_live_samples(tmp_path, pressline_server.endpoint))
    assert snap.get("sample_count", 0) > 0, "fixture must deliver live samples"
    assert snap["status"] == AssetState.PLANNED_DOWNTIME.value
    assert snap["trust"] == "none"


async def _regime_injected_once(tmp_path: Path, endpoint: str) -> str:
    from conftest import pump1_node_map
    config = AdviserConfig(
        workspace=tmp_path, assets=[make_asset()],
        analysis_regime="clean",
        sources=[SourceSpec(kind=SourceKind.OPCUA, asset_id="pump1",
                            url=endpoint, poll_interval_s=0.2,
                            params={"node_map": pump1_node_map()})],
    )
    store = AssetStore(tmp_path)
    class _Learn:
        def buffer_snapshot(self, *a, **k):
            pass

    class _Gw:
        async def astart(self): pass
        async def aclose(self): pass
        async def run(self, *a, **k): return LLMResult(content="")
    gw = _Gw()  # type: ignore
    from oxpecker.ingest import create_source
    sup = Supervisor(config=config, store=store, gateway=gw,  # type: ignore
                     report_gen=None, learner=_Learn(),  # type: ignore
                     default_regime=config.analysis_regime)
    src = create_source(config.sources[0])
    try:
        # warm the real poll loop, then let samples accumulate — run_once
        # pulls [now-window, now) and needs data ALREADY in the buffer
        from datetime import datetime, timedelta, UTC
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now + timedelta(seconds=1))
        await asyncio.sleep(2.5)
        snap = await sup.run_once(config.assets[0], src)
    finally:
        await src.aclose()
    return snap["regime"]


def test_regime_injected(pressline_server) -> None:
    regime = asyncio.run(_regime_injected_once(
        Path(__file__).resolve().parent / "_tmp_regime",
        pressline_server.endpoint))
    assert regime == "clean"  # not the legacy hardcoded "degrade"


def test_qa_prompt_carries_interpretation_discipline(tmp_path: Path) -> None:
    """Observed live (B2 probe): without the discipline block the 4b model read
    R²=0.04 as '统计显著', a scheduled dress-count +1 as '明显磨损', and an
    in-band maximum as '超出正常范围'. The report prompt got this contract in
    P6; QA must carry the same rules."""
    store = AssetStore(tmp_path)
    asset = make_asset()
    config = make_config(workspace=tmp_path, data_freshness_s=3600)
    snap = empty_snapshot(asset, state=AssetState.HEALTHY)
    store.save_snapshot(asset.asset_id, snap)
    prompts: list[str] = []

    class _Capture:
        async def astart(self):
            pass

        async def run(self, prompt, *a, **k):
            prompts.append(prompt)
            return LLMResult(content="ok")

    qa = QAEngine(config, store, _Capture())  # type: ignore
    asyncio.run(qa.ask(asset, "状态如何？"))
    assert prompts, "model was never called"
    p = prompts[0]
    assert "Interpretation discipline" in p
    assert "slope_r2 >= 0.5" in p          # trend significance rule
    assert "COUNTERS" in p                 # scheduled counter steps are normal
    assert "LEVEL vs BAND" in p            # in-band max is not an exceedance
    assert "trend_word" in p               # B4: quote the machine direction word


# --------------------------------------------------------------------------- #
# A1/A2: QA shares the report/learn context pre-flight and runs ephemeral —
# a growing MEMORY.md must not silently push QA past the provider's window.
# --------------------------------------------------------------------------- #
class _QaCaptureGw:
    def __init__(self):
        self.calls = 0
        self.kwargs: dict = {}

    async def astart(self):
        pass

    async def run(self, prompt, *a, **k):
        self.calls += 1
        self.kwargs = k
        return LLMResult(content="运行正常。")


def _qa_preflight_env(tmp_path: Path, context_tokens: int):
    from oxpecker.config.model import ModelRole, ProviderSpec
    store = AssetStore(tmp_path)
    asset = make_asset()
    store.ensure_asset(asset)
    cfg = AdviserConfig(workspace=tmp_path, assets=[asset], providers={
        "routine": ProviderSpec(role=ModelRole.ROUTINE, max_tokens=1024,
                                context_tokens=context_tokens),
    })
    gw = _QaCaptureGw()
    return asset, store, cfg, gw, QAEngine(cfg, store, gw)  # type: ignore


def test_qa_preflight_prompt_too_large_never_calls_provider(tmp_path: Path) -> None:
    asset, store, cfg, gw, qa = _qa_preflight_env(tmp_path, 1500)  # absurd window
    snap = empty_snapshot(asset, state=AssetState.HEALTHY)
    res = asyncio.run(qa.ask_with_snapshot(asset, "状态如何？", snap))
    assert res.error and res.error.startswith("prompt_too_large")
    assert gw.calls == 0
    rows = store.read_runlog("pump1")
    assert any(r.get("kind") == "qa" and r.get("outcome") == "prompt_too_large"
               for r in rows)


def test_qa_preflight_trims_knowledge_but_keeps_facts(tmp_path: Path) -> None:
    asset, store, cfg, gw, qa = _qa_preflight_env(tmp_path, 16384)
    store.write_memory_md("pump1", "# 运行记忆\n\n## 运行洞察\n\n"
                          + "- 历史观察记录，供趋势参考。" * 2000)
    snap = empty_snapshot(asset, state=AssetState.HEALTHY)
    res = asyncio.run(qa.ask_with_snapshot(asset, "状态如何？", snap))
    assert not res.error
    assert gw.calls == 1                       # fittable prompt is NOT refused
    sources = [b.source for b in gw.kwargs.get("blocks") or []]
    assert "analytics-snapshot" in sources     # facts never dropped


def test_qa_runs_ephemeral(tmp_path: Path) -> None:
    asset, store, cfg, gw, qa = _qa_preflight_env(tmp_path, 16384)
    snap = empty_snapshot(asset, state=AssetState.HEALTHY)
    res = asyncio.run(qa.ask_with_snapshot(asset, "状态如何？", snap))
    assert not res.error
    assert gw.kwargs.get("ephemeral") is True  # A2: no session persistence
