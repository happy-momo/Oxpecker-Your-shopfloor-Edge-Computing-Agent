"""P0/P1/P2 scale-out fixes.

P0 — cron jobs must not block the scheduler tick. Before the fix,
run_due_jobs awaited deep_report/learn/eval inline — with N assets hitting the
same cron slot, one tick serially ran N × (23–37 s) of LLM calls (~50 min for
100 assets), every snapshot went STALE past data_freshness_s, and the read
gates refused everything ("the 03:00 avalanche"). These tests pin the new
contract:

  * the tick returns while the LLM call is still running (non-blocking),
  * the job semaphore caps concurrent LLM calls (local models are safest
    at 1–2),
  * the per-asset lock still serializes a background job against run_once
    on the same asset,
  * stop() drains in-flight jobs,
  * the slot bookkeeping stays synchronous (no double-fire per slot).

P1 — HEALTHY-state coverage tolerance for real polled sources. A real OPC UA
source measures 0.967 on a healthy device (device-clock samples straddle the
wall-clock window cut), which the legacy `< 1.0 → PARTIAL` verdict permanently
mis-classified. The tolerance affects the STATE verdict only; the numeric
coverage stays honest (audit / eval / LLM evidence see the true fraction).

P2 — run_tick shards assets in parallel (asyncio.gather over max_shard_size),
stopping tick time from scaling linearly with the fleet size.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest

from oxpecker.config.model import (AdviserConfig, AlertLevel, AssetSpec,
                                   AssetState, MetricSpec, SourceKind,
                                   SourceSpec, TrustLevel)
from oxpecker.core.asset_store import AssetStore
from oxpecker.core.scheduler import Supervisor
from oxpecker.ingest.base import PollingSource
from oxpecker.llm.gateway import LLMResult


def _asset(aid: str) -> AssetSpec:
    return AssetSpec(asset_id=aid, name=aid, window_s=60, sample_freq_s=1.0,
                     metrics=[MetricSpec(key="temp")])


class _Gw:
    async def astart(self):
        pass

    async def aclose(self):
        pass

    async def run(self, *a, **k):
        return LLMResult(content="")


class _SlowLearner:
    """Learner whose i-th LLM call blocks until gate[i] is set.

    Tracks the maximum number of simultaneously in-flight calls so the
    semaphore cap can be asserted deterministically.
    """

    def __init__(self, n_gates: int = 8) -> None:
        self.calls = 0
        self.max_concurrent = 0
        self._active = 0
        self.gates = [asyncio.Event() for _ in range(n_gates)]

    def buffer_snapshot(self, *a, **k):
        pass

    async def learn_asset(self, *a, **k):
        i = self.calls
        self.calls += 1
        self._active += 1
        self.max_concurrent = max(self.max_concurrent, self._active)
        await self.gates[i].wait()          # simulate a 30 s LLM call
        self._active -= 1
        return LLMResult(content="learned")


def _sup(tmp_path: Path, learner, n_assets: int = 1,
         max_jobs: int = 2) -> Supervisor:
    assets = [_asset(f"a{i}") for i in range(n_assets)]
    config = AdviserConfig(workspace=tmp_path, assets=assets,
                           deep_report_cron="", learn_cron="* * * * *",
                           max_concurrent_jobs=max_jobs)
    store = AssetStore(tmp_path)
    for a in assets:
        store.save_snapshot(a.asset_id, {
            "asset_id": a.asset_id,
            "window_end": datetime.now(timezone.utc).isoformat(),
            "status": "healthy", "overall_level": "info",
            "sample_count": 10, "coverage": 1.0, "metrics": [],
        })
    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore
                     report_gen=_NoopGen(), learner=learner)  # type: ignore
    return sup


class _NoopGen:
    async def generate(self, *a, **k):
        return LLMResult(content="# R")

    def archive(self, *a, **k):
        return None


def test_cron_job_does_not_block_tick(tmp_path: Path) -> None:
    """run_due_jobs returns while the LLM call is still in flight."""
    learner = _SlowLearner()
    sup = _sup(tmp_path, learner)
    asset = sup.config.assets[0]
    t = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)

    async def scenario():
        # the learner blocks until gate[0] is set, so a BLOCKING dispatch
        # would hang here. Give it a bounded deadline.
        await asyncio.wait_for(sup.run_due_jobs(asset, t), timeout=2.0)
        # dispatch succeeded fast; now the job must be in flight (or queued)
        assert bool(sup._bg_tasks)
        # drain: release the fake LLM call and let the task finish
        learner.gates[0].set()
        for _ in range(200):
            if not sup._bg_tasks:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert learner.calls == 1


def test_job_semaphore_caps_concurrency(tmp_path: Path) -> None:
    """With max_concurrent_jobs=1, learn calls run strictly one at a time."""
    learner = _SlowLearner(n_gates=3)
    sup = _sup(tmp_path, learner, n_assets=3, max_jobs=1)
    t = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)

    async def scenario():
        for asset in sup.config.assets:
            await sup.run_due_jobs(asset, t)
        # let the first job start; the other two must stay queued (sema=1)
        await asyncio.sleep(0.05)
        assert learner.calls == 1
        # finish the first; the second starts only after it
        learner.gates[0].set()
        await asyncio.sleep(0.05)
        assert learner.calls == 2
        learner.gates[1].set()
        await asyncio.sleep(0.05)
        assert learner.calls == 3
        learner.gates[2].set()
        for _ in range(200):
            if not sup._bg_tasks:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert learner.calls == 3
    assert learner.max_concurrent == 1  # strictly serial


def test_stop_drains_background_jobs(tmp_path: Path) -> None:
    """stop() cancels and gathers in-flight jobs instead of leaking them."""
    learner = _SlowLearner()
    sup = _sup(tmp_path, learner)
    asset = sup.config.assets[0]
    t = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)

    async def scenario():
        await sup.run_due_jobs(asset, t)
        assert bool(sup._bg_tasks)
        learner.gates[0].set()
        await sup.stop()      # must not hang; must drain the finished task
        assert not sup._bg_tasks

    asyncio.run(scenario())


def test_job_failure_audited_not_raised(tmp_path: Path) -> None:
    """A crashing job is audited in the runlog and never raised into the loop."""
    class _BoomLearner(_SlowLearner):
        async def learn_asset(self, *a, **k):
            raise RuntimeError("boom")

    learner = _BoomLearner()
    sup = _sup(tmp_path, learner)
    asset = sup.config.assets[0]
    t = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)

    async def scenario():
        await sup.run_due_jobs(asset, t)
        for _ in range(200):
            if not sup._bg_tasks:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())  # no exception propagates
    from oxpecker.core.runlog import read_runlog
    events = read_runlog(sup.store, asset.asset_id, limit=10)
    assert any(e["kind"] == "learn" and e["outcome"] == "exception"
               and "boom" in e.get("reason", "") for e in events)


# ---------------------------------------------------------------------------
# P1: coverage_full_tol — HEALTHY-state tolerance for real polled sources
# ---------------------------------------------------------------------------

def _tol_config(tmp_path: Path, tol: float, threshold: float = 0.8) -> AdviserConfig:
    return AdviserConfig(workspace=tmp_path, assets=[_asset("a0")],
                         coverage_threshold=threshold, coverage_full_tol=tol)


def test_real_source_coverage_967_is_healthy(tmp_path: Path) -> None:
    """Measured case: a healthy real OPC UA asset lands at 0.967, not 1.0.

    Legacy behavior classified it PARTIAL forever; with the default 0.05
    tolerance it is HEALTHY with FULL trust, while the numeric coverage stays
    0.967 in the snapshot (honest audit / eval / LLM evidence).
    """
    from oxpecker.analytics import analyze

    cfg = AdviserConfig(workspace=tmp_path, assets=[_asset("a0")])
    # 58 samples in a 60 s window at 1 Hz → 58/60 = 0.967
    samples = [{"ts": f"2026-12-04T04:11:{i % 60:02d}", "temp": 40.0 + i * 0.01}
               for i in range(58)]
    snap = analyze(cfg.assets[0], samples, source="opcua",
                   window_start="2026-12-04T04:11:00",
                   window_end="2026-12-04T04:12:00", config=cfg)
    assert snap.coverage == 0.967
    assert snap.status == AssetState.HEALTHY
    assert snap.trust == TrustLevel.FULL


def test_thin_window_still_partial(tmp_path: Path) -> None:
    """A genuinely thin window (0.79) is NOT promoted to HEALTHY.

    The tolerance must never let a below-threshold window pass: default
    coverage_threshold=0.8 with full_tol=0.05 means HEALTHY needs ≥ 0.95.
    """
    from oxpecker.analytics import analyze

    cfg = AdviserConfig(workspace=tmp_path, assets=[_asset("a0")])
    # 47 samples / 60 → 0.783 → below even the tolerance band
    samples = [{"ts": f"2026-12-04T04:11:{i % 60:02d}", "temp": 40.0 + i * 0.01}
               for i in range(47)]
    snap = analyze(cfg.assets[0], samples, source="opcua",
                   window_start="2026-12-04T04:11:00",
                   window_end="2026-12-04T04:12:00", config=cfg)
    assert snap.coverage == 0.783
    assert snap.status == AssetState.PARTIAL


def test_no_config_keeps_legacy_verdict(tmp_path: Path) -> None:
    """analyze(config=None) stays bit-for-bit legacy: 0.967 → PARTIAL.

    Old callers (demo mode, stored tests) must not change behavior when they
    don't opt in.
    """
    from oxpecker.analytics import analyze

    samples = [{"ts": f"2026-12-04T04:11:{i % 60:02d}", "temp": 40.0 + i * 0.01}
               for i in range(58)]
    snap = analyze(_asset("a0"), samples, source="opcua",
                   window_start="2026-12-04T04:11:00",
                   window_end="2026-12-04T04:12:00")
    assert snap.coverage == 0.967
    assert snap.status == AssetState.PARTIAL


def test_full_tol_boundary(tmp_path: Path) -> None:
    """Exactly 1.0 - tol is HEALTHY (>=), just below is PARTIAL (<)."""
    from oxpecker.analytics.engine import _infer_data_state

    # one confident metric verdict so the state isn't UNKNOWN/INSUFFICIENT
    class _R:
        level = AlertLevel.INFO

    rs = [_R()]
    assert _infer_data_state(rs, 0.95, full_tol=0.05) == AssetState.HEALTHY
    assert _infer_data_state(rs, 0.949, full_tol=0.05) == AssetState.PARTIAL
    assert _infer_data_state(rs, 0.967, full_tol=0.0) == AssetState.PARTIAL
    # negative tol is clamped to 0 (pure legacy behavior)
    assert _infer_data_state(rs, 0.999, full_tol=-0.5) == AssetState.PARTIAL


def test_loader_rejects_oversized_tol(tmp_path: Path) -> None:
    """coverage_full_tol >= coverage_threshold/2 fails at load time.

    Red line: the tolerance must never let a below-threshold window be
    promoted to HEALTHY. threshold=0.8 → tol must be < 0.4.
    """
    import json
    from oxpecker.config.loader import load_config

    path = tmp_path / "cfg.json"
    base = {"workspace": str(tmp_path), "assets": [], "sources": []}
    path.write_text(json.dumps({**base, "coverage_full_tol": 0.5}), encoding="utf-8")
    with pytest.raises(ValueError, match="coverage_full_tol"):
        load_config(str(path))

    path.write_text(json.dumps({**base, "coverage_full_tol": -0.1}), encoding="utf-8")
    with pytest.raises(ValueError, match="coverage_full_tol"):
        load_config(str(path))


def test_loader_accepts_valid_tol(tmp_path: Path) -> None:
    """The default 0.05 (with threshold 0.8) loads; values are honored."""
    import json
    from oxpecker.config.loader import load_config

    path = tmp_path / "cfg.json"
    base = {"workspace": str(tmp_path), "assets": [], "sources": []}
    path.write_text(json.dumps(base), encoding="utf-8")
    cfg = load_config(str(path))
    assert cfg.coverage_full_tol == 0.05

    path.write_text(json.dumps({**base, "coverage_full_tol": 0.1,
                                "coverage_threshold": 0.6}), encoding="utf-8")
    cfg = load_config(str(path))
    assert cfg.coverage_full_tol == 0.1


# ---------------------------------------------------------------------------
# P2: run_tick — sharded-parallel asset runs per tick
# ---------------------------------------------------------------------------

class _ShardSource:
    """Fake source whose pull blocks on a gate, tracking concurrent pulls.

    With sharding, assets in the same shard must overlap (parallel pulls);
    assets in different shards run after each other. Overlap is observable
    ACROSS sources, so a class-level tracker counts in-flight pulls.
    """

    kind = "simulator"

    # shared across all instances (per-test reinit via reset())
    _inflight: int = 0
    _max_inflight: int = 0

    @classmethod
    def reset(cls) -> None:
        cls._inflight = 0
        cls._max_inflight = 0

    def __init__(self) -> None:
        self.calls = 0
        self.gate: "asyncio.Event | None" = None

    def latch(self) -> None:
        import asyncio
        self.gate = asyncio.Event()

    async def pull(self, start, end):
        import datetime as _dt
        type(self)._inflight += 1
        type(self)._max_inflight = max(type(self)._max_inflight,
                                       type(self)._inflight)
        self.calls += 1
        try:
            if self.gate is not None:
                await asyncio.wait_for(self.gate.wait(), timeout=1.0)
        finally:
            type(self)._inflight -= 1
        # one row per second in-window so coverage is healthy
        rows = []
        n = int((end - start).total_seconds())
        for s in range(max(1, n)):
            rows.append({"ts": _dt.datetime.fromtimestamp(
                start.timestamp() + s, _dt.timezone.utc).isoformat(),
                "temp": 40.0})
        return rows

    async def aclose(self):
        pass


def _shard_sup(tmp_path: Path, n_assets: int, shard: int) -> tuple:
    """Supervisor wired with one blocking fake source per asset."""
    assets = [_asset(f"a{i}") for i in range(n_assets)]
    config = AdviserConfig(workspace=tmp_path, assets=assets,
                           deep_report_cron="", learn_cron="", eval_cron="",
                           max_shard_size=shard)
    store = AssetStore(tmp_path)
    sources = {a.asset_id: _ShardSource() for a in assets}
    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore
                     report_gen=_NoopGen(), learner=_SlowLearner())  # type: ignore
    sup._sources = sources
    return sup, sources


def test_run_tick_shards_parallel(tmp_path: Path) -> None:
    """Same-shard pulls overlap (max_inflight == shard); every asset runs once."""
    import asyncio

    _ShardSource.reset()
    sup, sources = _shard_sup(tmp_path, n_assets=4, shard=2)
    srcs = list(sources.values())
    for s in srcs:
        s.latch()  # gate every pull so overlap is observable

    async def scenario():
        # pull() waits on its gate with timeout=1.0, so a tick completes in
        # ~1 s per shard even without manual releases
        await asyncio.wait_for(sup.run_tick(), timeout=10.0)

    asyncio.run(scenario())
    assert all(s.calls == 1 for s in srcs)
    assert _ShardSource._max_inflight == 2  # shard=2 → two overlapping pulls


def test_run_tick_delivers_snapshots(tmp_path: Path) -> None:
    """on_snapshot sees every archived snapshot, keyed by asset."""
    import asyncio

    _ShardSource.reset()
    sup, sources = _shard_sup(tmp_path, n_assets=3, shard=3)
    seen: list[str] = []

    async def _deliver(asset, snap):
        assert snap.get("asset_id") == asset.asset_id
        seen.append(asset.asset_id)

    async def scenario():
        covered = await sup.run_tick(on_snapshot=_deliver)
        assert covered == 3

    asyncio.run(scenario())
    assert sorted(seen) == ["a0", "a1", "a2"]


# ---------------------------------------------------------------------------
# P3: PollingSource — shared background poll-loop backbone (OPC UA / Modbus)
# ---------------------------------------------------------------------------

class _FakePolling(PollingSource):
    """Minimal PollingSource: session is a counter, reads tick a clock."""

    kind = "simulator"  # kind only labels logs

    def __init__(self, spec, *, fail_reads: int = 0):
        super().__init__(spec)
        self.reads = 0
        self.opens = 0
        self.closes = 0
        self._fail_reads = fail_reads

    async def _open_session(self):
        self.opens += 1
        return object()

    async def _close_session(self, session) -> None:
        self.closes += 1

    async def _read_one_sample(self, session):
        if self._fail_reads and self.reads < self._fail_reads:
            self.reads += 1
            raise RuntimeError("simulated read failure")
        self.reads += 1
        return {"ts": datetime.now(timezone.utc).isoformat(), "v": float(self.reads)}

    def _fail_forever(self) -> None:
        self._fail_reads = 10**9


def _poll_spec(tmp_path: Path, poll: float = 0.1) -> SourceSpec:
    return SourceSpec(kind=SourceKind.SIMULATOR, asset_id="a0",
                      poll_interval_s=poll)


def test_polling_source_buffers_and_drains(tmp_path: Path) -> None:
    """The background loop buffers samples; pull drains [start, end)."""
    import asyncio
    from datetime import timedelta

    src = _FakePolling(_poll_spec(tmp_path))

    async def scenario():
        end = datetime.now(timezone.utc)
        # window includes the near future so buffered samples land inside
        rows = await asyncio.wait_for(
            src.pull(end - timedelta(seconds=2), end + timedelta(seconds=2)),
            timeout=3)
        assert rows, "first pull should return the first buffered sample"
        assert src.reads >= 1
        await asyncio.sleep(0.3)  # ~3 more polls at 0.1 s
        end2 = datetime.now(timezone.utc) + timedelta(seconds=2)
        # wide window: covers samples buffered since the FIRST pull drained
        # the buffer (start2 must predate the 0.3 s of accumulation)
        rows2 = await src.pull(end2 - timedelta(seconds=5), end2)
        assert len(rows2) >= 2, "loop should keep buffering between pulls"
        await src.aclose()

    asyncio.run(scenario())
    assert src.opens == 1  # long-lived session across pulls
    assert src.closes == 1  # closed exactly once on aclose


def test_polling_source_reconnects_after_failure(tmp_path: Path) -> None:
    """A failing read tears the session down; the loop reopens with backoff."""
    import asyncio
    from datetime import timedelta

    src = _FakePolling(_poll_spec(tmp_path), fail_reads=1)

    async def scenario():
        # wide window: reconnection (1 s + backoff) delays the first good
        # sample past a narrow window's end
        end = datetime.now(timezone.utc) + timedelta(seconds=10)
        rows = await asyncio.wait_for(
            src.pull(end - timedelta(seconds=10), end), timeout=8)
        assert rows  # eventually a good read came through
        # drain INSIDE the same event loop: a background task cannot hop
        # loops after asyncio.run closes the first one
        await src.aclose()

    asyncio.run(scenario())
    assert src.opens >= 2, "session must be reopened after read failures"
    assert src.closes >= 1
    # the first backoff is 1 s; recovery within ~3 s proves the loop is alive


# ---------------------------------------------------------------------------
# P4: truncate_jsonl — cheap-path row counting (no rewrite under the cap)
# ---------------------------------------------------------------------------

def test_truncate_cheap_path_skips_rewrite(tmp_path: Path) -> None:
    """Under the cap: no file rewrite (mtime unchanged), counter maintained."""
    from oxpecker.core.asset_store import AssetStore

    store = AssetStore(tmp_path)
    ledger = tmp_path / "a0" / "runlog.jsonl"
    for i in range(5):
        store.append_row(ledger, {"i": i})
    before = ledger.stat().st_mtime_ns

    dropped = store.truncate_jsonl(ledger, keep=10)
    assert dropped == 0
    assert ledger.stat().st_mtime_ns == before  # untouched on the cheap path
    assert store._jsonl_rows[ledger] == 5

    # counter survives without re-reading: 6th append, still under cap
    store.append_row(ledger, {"i": 5})
    dropped = store.truncate_jsonl(ledger, keep=10)
    assert dropped == 0
    assert store._jsonl_rows[ledger] == 6


def test_truncate_over_cap_rewrites_and_resets(tmp_path: Path) -> None:
    """Over the cap: rewrite keeps newest rows; counter resets to keep."""
    from oxpecker.core.asset_store import AssetStore

    store = AssetStore(tmp_path)
    ledger = tmp_path / "a0" / "runlog.jsonl"
    for i in range(8):
        store.append_row(ledger, {"i": i})

    dropped = store.truncate_jsonl(ledger, keep=5)
    assert dropped == 3
    rows = [ln for ln in ledger.read_text(encoding="utf-8").splitlines() if ln]
    import json as _json
    assert [_json.loads(r)["i"] for r in rows] == [3, 4, 5, 6, 7]
    assert store._jsonl_rows[ledger] == 5

    # post-truncation appends keep counting from the reset point
    store.append_row(ledger, {"i": 8})
    dropped = store.truncate_jsonl(ledger, keep=5)
    assert dropped == 1
    assert store._jsonl_rows[ledger] == 5


def test_truncate_recounts_external_writes(tmp_path: Path) -> None:
    """A ledger written by another process is recounted on first touch."""
    from oxpecker.core.asset_store import AssetStore

    store = AssetStore(tmp_path)
    ledger = tmp_path / "a0" / "runlog.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    import json as _json
    ledger.write_text("".join(
        _json.dumps({"i": i}) + "\n" for i in range(7)), encoding="utf-8")
    # no append_row ever touched it — first truncate must count then truncate
    dropped = store.truncate_jsonl(ledger, keep=4)
    assert dropped == 3
    rows = [ln for ln in ledger.read_text(encoding="utf-8").splitlines() if ln]
    assert len(rows) == 4


def test_append_runlog_rides_counter(tmp_path: Path) -> None:
    """append_runlog maintains the same counter as truncate_jsonl."""
    from oxpecker.core.asset_store import AssetStore

    store = AssetStore(tmp_path)
    for i in range(3):
        store.append_runlog("a0", {"i": i})
    ledger = store.runlog_path("a0")
    assert store._jsonl_rows[ledger] == 3
    assert store.truncate_jsonl(ledger, keep=10) == 0
