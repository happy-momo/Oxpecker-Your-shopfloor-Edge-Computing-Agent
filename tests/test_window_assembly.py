"""Watermark window-assembly regression tests (v0.8.1).

Root cause they guard: buffered connectors (MQTT / OPC UA) drain their buffer
destructively on ``pull``. When ``monitor_interval_s < window_s`` the legacy
full-window pulls overlap, and every overlapping sample is consumed by the
FIRST pull that covers it — the next window is silently short and a perfectly
healthy 1 Hz stream reads as coverage ~0.5 forever.

``window_assembly=watermark`` decouples the drain interval from the analysis
window: each tick pulls only ``[last_pull_end, now)`` and the scheduler
assembles ``[now - window_s, now)`` from a bounded per-asset buffer.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, UTC
from pathlib import Path

import pytest

from oxpecker.config.loader import load_config
from oxpecker.config.model import AdviserConfig, AssetSpec, MetricSpec
from oxpecker.core.asset_store import AssetStore
from oxpecker.core.scheduler import Supervisor
from oxpecker.core.window_assembly import WindowBuffer, compute_pull_bounds

UTC = UTC


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=UTC).isoformat()


# --------------------------------------------------------------------------- #
# shared fixtures
# --------------------------------------------------------------------------- #
def make_asset() -> AssetSpec:
    return AssetSpec(
        asset_id="pump1", name="Feed Pump", kind="pump",
        window_s=60, sample_freq_s=1.0,
        metrics=[MetricSpec(key="temp", unit="degC")],
    )


class _Learn:
    def buffer_snapshot(self, *a, **k):  # noqa: ANN001, ANN002
        return None


class _Gw:
    async def astart(self): pass

    async def aclose(self): pass


def _make_sup(tmp_path: Path, **cfg_kw) -> tuple[Supervisor, AssetSpec]:
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset], **cfg_kw)
    store = AssetStore(tmp_path)
    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore[arg-type]
                     report_gen=None, learner=_Learn())  # type: ignore[arg-type]
    return sup, asset


class TapeDrainSource:
    """A faithful destructive-drain connector.

    A fixed 1 Hz tape is generated up front; ``pull(ws, we)`` returns the tape
    samples inside ``[ws, we)`` that were not consumed by an earlier pull —
    exactly the accounting of the MQTT/OPC UA buffers, where a sample handed
    to one window is gone for the next.
    """

    kind = "mqtt"

    def __init__(self, span_before_s: float = 120.0, span_after_s: float = 300.0,
                 freq_s: float = 1.0):
        t0 = datetime.now(UTC).timestamp()
        n = int((span_before_s + span_after_s) / freq_s)
        self.tape = [t0 - span_before_s + i * freq_s for i in range(n)]
        self._consumed: set[float] = set()
        self.pulls: list[tuple[datetime, datetime]] = []

    async def pull(self, ws: datetime, we: datetime) -> list[dict]:
        self.pulls.append((ws, we))
        lo, hi = ws.timestamp(), we.timestamp()
        out = []
        for t in self.tape:
            if lo <= t < hi and t not in self._consumed:
                self._consumed.add(t)
                out.append({"ts": _iso(t), "temp": 50.0})
        return out

    async def aclose(self) -> None:
        pass


class _BoomSource:
    kind = "mqtt"

    async def pull(self, ws, we):
        raise RuntimeError("boom")

    async def aclose(self) -> None:
        pass


# --------------------------------------------------------------------------- #
# pure assembly math (full clock control)
# --------------------------------------------------------------------------- #
def test_pull_bounds_first_pull_anchors_full_window() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    start, end = compute_pull_bounds(None, now, 60.0)
    assert (end - start).total_seconds() == 60.0
    assert end is now


def test_pull_bounds_subsequent_pull_is_incremental() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    wm = now - timedelta(seconds=30)
    start, end = compute_pull_bounds(wm, now, 60.0)
    assert start == wm
    assert end == now


def test_pull_bounds_same_instant_rerun_is_noop() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    start, end = compute_pull_bounds(now, now, 60.0)
    assert start == now and end == now


def test_pull_bounds_clock_ahead_does_not_stall_drain() -> None:
    """v0.8.7 regression: a device clock running ahead of the local clock
    made last_pull_end > now, so the drain collapsed to a zero span every
    tick (start>=now → [now, now)) — a positive-span contract violation the
    connector would reject, and an hour of empty windows for a +1h skew.
    The drain must cover the ahead-stamped span [now, last_pull_end) so the
    accounting stays contiguous in the device clock domain."""
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    wm = now + timedelta(hours=1)  # device clock +1h ahead
    start, end = compute_pull_bounds(wm, now, 60.0)
    assert start == now and end == wm
    assert (end - start).total_seconds() == 3600.0


def test_buffer_accepts_clock_ahead_samples_and_prunes_by_wall() -> None:
    """Ahead-stamped samples are buffered (not dropped) and pruned on the
    wall-clock horizon — they appear in analysis windows once wall time
    reaches their stamps, never silently discarded."""
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    ahead = {"ts": _iso(now.timestamp() + 30), "temp": 51.0}
    buf = WindowBuffer(60.0, slack_s=0.0)
    kept = buf.extend([ahead], now=now, pull_end=now)
    assert kept == 1
    assert buf.last_pull_end is not None
    assert buf.last_pull_end.timestamp() == now.timestamp() + 30
    # still buffered past its own stamp (horizon is wall-clock based)
    assert buf.assemble(now - timedelta(seconds=60),
                        now + timedelta(seconds=60)) == [ahead]
    # 91s of wall time later the ahead stamp (now+30) is strictly beyond
    # window+slack (horizon = later-60 = now+31 > stamp) and it is gone
    later = now + timedelta(seconds=91)
    buf._prune(later)
    assert buf.assemble(later - timedelta(seconds=60), later) == []


def test_pull_bounds_legacy_mode_keeps_full_window() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    start, end = compute_pull_bounds(now - timedelta(seconds=1), now, 60.0,
                                     mode="legacy")
    assert (end - start).total_seconds() == 60.0


def test_buffer_assembles_half_open_window_sorted_and_deduped() -> None:
    buf = WindowBuffer(60.0, slack_s=0.0)
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    s_a = {"ts": _iso(now.timestamp() - 10), "temp": 1.0}
    s_b = {"ts": _iso(now.timestamp() - 20), "temp": 2.0}
    s_c = {"ts": _iso(now.timestamp() - 10), "temp": 3.0}  # duplicate ts
    kept = buf.extend([s_a, s_b, s_c, {"temp": 4.0}], now=now)
    assert kept == 3  # unparseable ts dropped
    out = buf.assemble(now - timedelta(seconds=60), now)
    # sorted (b before a) and duplicate ts dropped
    assert [s["temp"] for s in out] == [2.0, 1.0]


def test_buffer_prunes_beyond_window_plus_slack() -> None:
    buf = WindowBuffer(60.0, slack_s=0.0)
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    old = {"ts": _iso(now.timestamp() - 61), "temp": 0.0}
    fresh = {"ts": _iso(now.timestamp() - 10), "temp": 1.0}
    buf.extend([old, fresh], now=now)
    out = buf.assemble(now - timedelta(seconds=60), now)
    assert [s["temp"] for s in out] == [1.0]


def test_buffer_watermark_tracks_max_sample_ts() -> None:
    """Device-clock watermark: extend() advances to the max SAMPLE timestamp
    (no pull_end needed); record_pull only ever advances, never rewinds."""
    buf = WindowBuffer(60.0)
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    # samples buffered: watermark = max sample ts (device clock domain)
    buf.extend([{"ts": _iso(now.timestamp() - 5), "temp": 1.0}], now=now)
    assert buf.last_pull_end is None or buf.last_pull_end.timestamp() == \
        pytest.approx(now.timestamp() - 5)
    buf.record_pull(now - timedelta(seconds=1))
    assert buf.last_pull_end == now - timedelta(seconds=1)
    # a failed (earlier) pull end must not rewind it
    buf.record_pull(now - timedelta(seconds=10))
    assert buf.last_pull_end == now - timedelta(seconds=1)


def test_buffer_empty_first_pull_anchors_wall_clock() -> None:
    """An empty FIRST pull anchors the watermark to the wall clock so the
    drain is not stuck at the full-window anchor forever."""
    buf = WindowBuffer(60.0)
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    buf.extend([], now=now, pull_end=now)
    assert buf.last_pull_end == now
    # later empty pulls (failed drain retried) do NOT rewind it
    buf.extend([], now=now + timedelta(seconds=5),
               pull_end=now + timedelta(seconds=1))
    assert buf.last_pull_end == now


# --------------------------------------------------------------------------- #
# scheduler-level: legacy vs watermark on a destructive drain
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_legacy_overlapping_pulls_lose_samples(tmp_path: Path) -> None:
    """interval < window_s + destructive drain = permanently short windows."""
    sup, asset = _make_sup(tmp_path)  # default window_assembly = legacy
    tape = TapeDrainSource()
    snap1 = await sup.run_once(asset, tape)
    assert snap1["coverage"] >= 0.98
    # every tick requests the FULL 60s window even though ticks are ~1s apart
    assert (tape.pulls[0][1] - tape.pulls[0][0]).total_seconds() == 60.0
    await asyncio.sleep(1.1)
    snap2 = await sup.run_once(asset, tape)
    assert (tape.pulls[1][1] - tape.pulls[1][0]).total_seconds() == 60.0
    # the overlap was already consumed by tick 1 → tick 2 sees only the new ~1s
    assert snap2["coverage"] <= 0.1
    assert snap2["status"] in ("partial", "insufficient")


@pytest.mark.asyncio
async def test_watermark_assembly_keeps_full_coverage(tmp_path: Path) -> None:
    """same source, same cadence — the watermarked assembly hands every
    sample to exactly one window, so coverage reflects the real stream."""
    sup, asset = _make_sup(tmp_path, window_assembly="watermark")
    tape = TapeDrainSource()
    snap1 = await sup.run_once(asset, tape)
    assert snap1["coverage"] >= 0.98
    # first pull anchors to the full window (watermark None)
    assert (tape.pulls[0][1] - tape.pulls[0][0]).total_seconds() == 60.0
    await asyncio.sleep(1.1)
    snap2 = await sup.run_once(asset, tape)
    # the second tick drains ONLY the ~1s since the last pull…
    span2 = (tape.pulls[1][1] - tape.pulls[1][0]).total_seconds()
    assert 1.0 <= span2 <= 5.0, f"second pull should be incremental, got {span2}s"
    # …yet the assembled window is still full-depth
    assert snap2["coverage"] >= 0.95
    assert snap2["status"] in ("healthy", "partial")


@pytest.mark.asyncio
async def test_same_instant_rerun_assembles_without_error(tmp_path: Path) -> None:
    """Back-to-back run_once with no elapsed time: the pull is skipped (zero
    span would violate the connector contracts) and the window is assembled
    from the buffer instead of raising "pull failed"."""
    sup, asset = _make_sup(tmp_path, window_assembly="watermark")
    tape = TapeDrainSource()
    snap1 = await sup.run_once(asset, tape)
    assert snap1["sample_count"] > 0
    snap2 = await sup.run_once(asset, tape)
    # no error, and the assembled window is still full-depth: only the few
    # hundred ms the two calls actually took can slide the 1 Hz stream out
    # of the half-open window (at most 1 sample), never a data-loss cliff
    assert "error" not in snap2
    assert abs(snap2["sample_count"] - snap1["sample_count"]) <= 1


@pytest.mark.asyncio
async def test_failed_pull_does_not_advance_watermark(tmp_path: Path) -> None:
    """A failed pull keeps the watermark: the failed span is retried next tick."""
    sup, asset = _make_sup(tmp_path, window_assembly="watermark")
    tape = TapeDrainSource()
    await sup.run_once(asset, tape)
    wm = sup._buffers["pump1"].last_pull_end
    assert wm is not None
    snap_fail = await sup.run_once(asset, _BoomSource())
    assert snap_fail["status"] in ("insufficient", "offline")
    assert sup._buffers["pump1"].last_pull_end == wm, \
        "failed pull must not advance the watermark"
    await asyncio.sleep(1.1)
    await sup.run_once(asset, tape)
    start, end = tape.pulls[-1]
    assert start == wm  # re-drained from the old watermark, gap not lost
    assert (end - start).total_seconds() >= 1.0


# --------------------------------------------------------------------------- #
# config loading
# --------------------------------------------------------------------------- #
def _write_cfg(tmp_path: Path, extra: dict) -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"workspace": str(tmp_path), **extra}), encoding="utf-8")
    return p


def test_loader_default_is_legacy(tmp_path: Path) -> None:
    cfg = load_config(_write_cfg(tmp_path, {}))
    assert cfg.window_assembly == "legacy"


def test_loader_accepts_watermark(tmp_path: Path) -> None:
    cfg = load_config(_write_cfg(tmp_path, {"window_assembly": "watermark"}))
    assert cfg.window_assembly == "watermark"


def test_loader_rejects_unknown_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="window_assembly"):
        load_config(_write_cfg(tmp_path, {"window_assembly": "bogus"}))


# --------------------------------------------------------------------------- #
# loader guardrail: legacy + buffered source + interval < window must WARN
# (the shipped configs sidestep the trap by declaring watermark; a hand-written
# config that omits the key must not fall into silently halved coverage)
# --------------------------------------------------------------------------- #
def _trap_cfg(tmp_path: Path, **overrides) -> Path:
    base = {
        "monitor_interval_s": 30,
        "assets": [{"asset_id": "pump1", "window_s": 60,
                    "metrics": [{"key": "temp"}]}],
        "sources": [{"kind": "mqtt", "asset_id": "pump1",
                     "params": {"host": "127.0.0.1"}, "topic": "a/b"}],
    }
    base.update(overrides)
    return _write_cfg(tmp_path, base)


def test_loader_warns_on_legacy_buffered_trap(tmp_path: Path, capsys) -> None:
    cfg = load_config(_trap_cfg(tmp_path))  # no window_assembly → legacy default
    assert cfg.window_assembly == "legacy"  # warning, never a hard failure
    err = capsys.readouterr().err
    assert "window_assembly" in err and "watermark" in err
    assert "mqtt" in err and "monitor_interval_s=30" in err


def test_loader_warns_for_opcua_and_modbus_too(tmp_path: Path, capsys) -> None:
    cfg_path = _trap_cfg(tmp_path, sources=[
        {"kind": "opcua", "asset_id": "pump1", "url": "opc.tcp://x:4840"},
        {"kind": "modbus", "asset_id": "pump1", "params": {"host": "x"}},
    ])
    load_config(cfg_path)
    err = capsys.readouterr().err
    assert "modbus, opcua" in err


def test_loader_silent_when_watermark(tmp_path: Path, capsys) -> None:
    load_config(_trap_cfg(tmp_path, window_assembly="watermark"))
    assert "window_assembly" not in capsys.readouterr().err


def test_loader_silent_when_interval_covers_window(tmp_path: Path, capsys) -> None:
    # interval >= window_s → legacy pulls never overlap, nothing to warn about
    load_config(_trap_cfg(tmp_path, monitor_interval_s=60))
    assert "window_assembly" not in capsys.readouterr().err


def test_loader_silent_for_rest_only(tmp_path: Path, capsys) -> None:
    # REST re-fetches on demand (no destructive drain) — legacy is fine
    load_config(_trap_cfg(tmp_path, sources=[
        {"kind": "rest", "asset_id": "pump1", "url": "http://x/api"}]))
    assert "window_assembly" not in capsys.readouterr().err


def test_loader_silent_when_trap_assets_disabled(tmp_path: Path, capsys) -> None:
    load_config(_trap_cfg(tmp_path, assets=[
        {"asset_id": "pump1", "window_s": 60, "enabled": False,
         "metrics": [{"key": "temp"}]}]))
    assert "window_assembly" not in capsys.readouterr().err
