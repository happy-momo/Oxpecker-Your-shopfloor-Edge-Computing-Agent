"""Single-instance capacity probe (zero LLM).

Question answered: how many devices can one box (one Oxpecker instance) watch?

Method: the production scheduler path Supervisor.run_tick (sharded parallel
pull -> analyze -> archive -> runlog) against synthetic connectors (4 metrics
per asset, 1 Hz, 60 s window — same shape as the press-line devices), with an
injectable per-device read latency. The LLM lane is deliberately excluded:
it is isolated behind the max_concurrent_jobs semaphore (tests/test_scale_out.py
proves ticks never block on LLM jobs), so capacity is split honestly into
"observation path" (measured here) and "LLM digestion" (measured separately).

Usage (repo root):
    python scripts/capacity_probe.py
    # options: --tiers 5,10,20,40,80 --ticks 5 --latency-ms 5 --shard 8
    #          --out PATH  (default: docs/benchmarks/capacity-results.json)

Results doc: docs/benchmarks/2026-12-23-single-instance-capacity.md
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if sys.platform == "win32":
    # mirror oxpecker.cli / tests conftest: selector loop on Windows
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from loguru import logger  # noqa: E402

logger.remove()  # keep the probe output readable; runlog still audits

from oxpecker.config.model import AdviserConfig, AssetSpec, MetricSpec  # noqa: E402
from oxpecker.core.asset_store import AssetStore  # noqa: E402
from oxpecker.core.scheduler import Supervisor  # noqa: E402

OUT = ROOT / "docs" / "benchmarks" / "capacity-results.json"

METRICS = [
    MetricSpec(key="temp", unit="C", warn_max=68.0, crit_max=80.0, persist=3),
    MetricSpec(key="vibration", unit="mm/s", warn_max=3.0, crit_max=4.5, persist=3),
    MetricSpec(key="current", unit="A", warn_max=260.0, crit_max=320.0, persist=3),
    MetricSpec(key="pressure", unit="MPa", warn_max=21.0, crit_max=25.0, persist=3),
]


class SyntheticSource:
    """In-window synthetic device: 1 Hz rows, 4 metrics, optional read latency.

    pull() honors the requested span like a real buffered connector; the
    latency knob models per-device protocol round-trip cost (Modbus RTU
    gateways, loaded PLCs) without needing 80 real servers.
    """

    kind = "synthetic"

    def __init__(self, asset_id: str, latency_s: float) -> None:
        self.asset_id = asset_id
        self.latency_s = latency_s

    async def pull(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        if self.latency_s > 0:
            await asyncio.sleep(self.latency_s)
        n = max(1, int((end - start).total_seconds()))
        rows = []
        for s in range(n):
            ts = start.timestamp() + s
            rows.append({
                "ts": dt.datetime.fromtimestamp(ts, dt.UTC).isoformat(),
                "temp": 48.0 + (s % 7) * 0.3,
                "vibration": 2.1 + (s % 5) * 0.05,
                "current": 180.0 + (s % 11) * 2.0,
                "pressure": 16.0 + (s % 3) * 0.4,
            })
        return rows

    async def aclose(self) -> None:
        pass


class _Gw:
    async def astart(self) -> None:
        pass

    async def aclose(self) -> None:
        pass


class _Learner:
    def __init__(self) -> None:
        self.buffered = 0

    def buffer_snapshot(self, *a, **k) -> None:
        self.buffered += 1


def _assets(n: int) -> list[AssetSpec]:
    return [AssetSpec(asset_id=f"dev{i:03d}", name=f"dev{i:03d}",
                      window_s=60, sample_freq_s=1.0,
                      metrics=list(METRICS)) for i in range(n)]


def _pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(p * (len(s) - 1))))], 3)


async def run_tier(n: int, ticks: int, latency_s: float, shard: int,
                   tmp: Path) -> dict:
    assets = _assets(n)
    config = AdviserConfig(
        workspace=tmp, assets=assets,
        deep_report_cron="", learn_cron="", eval_cron="",
        max_shard_size=shard, max_concurrent_jobs=2)
    store = AssetStore(tmp)
    learner = _Learner()
    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore[arg-type]
                     report_gen=None, learner=learner)  # type: ignore[arg-type]
    sup._sources = {a.asset_id: SyntheticSource(a.asset_id, latency_s)
                    for a in assets}

    tick_s: list[float] = []
    run_s: list[float] = []
    healthy = 0
    total = 0

    async def _deliver(asset, snap):
        nonlocal healthy, total
        total += 1
        if snap.get("status") == "healthy":
            healthy += 1
        run_s.append(float(snap.get("_elapsed_s", 0.0)))

    for _ in range(ticks):
        t0 = time.perf_counter()
        covered = await sup.run_tick(on_snapshot=_deliver)
        tick_s.append(time.perf_counter() - t0)
        assert covered == n
    await sup.stop()

    disk_bytes = sum(p.stat().st_size for p in tmp.rglob("*") if p.is_file())
    return {
        "assets": n, "shard": shard, "latency_ms": round(latency_s * 1000, 1),
        "ticks": ticks,
        "tick_wall_s": {"p50": _pct(tick_s, 0.5), "p95": _pct(tick_s, 0.95),
                        "max": round(max(tick_s), 3)},
        "per_asset_run_s": {"p50": _pct(run_s, 0.5), "p95": _pct(run_s, 0.95),
                            "max": round(max(run_s), 3)},
        "healthy_ratio": round(healthy / total, 4) if total else 0.0,
        "snapshots_delivered": total,
        "disk_bytes_after": disk_bytes,
        "assets_per_s": round(n / statistics.mean(tick_s), 1),
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiers", default="5,10,20,40,80")
    ap.add_argument("--ticks", type=int, default=5)
    ap.add_argument("--latency-ms", type=float, default=5.0)
    ap.add_argument("--shard", type=int, default=8)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    out = args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    import oxpecker
    env = {
        "version": oxpecker.__version__,
        "python": sys.version.split()[0],
        "os": platform.platform(),
        "cpu_count": __import__("os").cpu_count(),
        "machine": platform.machine(),
        "date_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "method": "Supervisor.run_tick, synthetic 4-metric 1Hz sources, "
                  "60s window, no LLM (cron disabled), real archive+runlog I/O",
    }
    results = []
    import tempfile
    for n in [int(x) for x in args.tiers.split(",")]:
        with tempfile.TemporaryDirectory(prefix=f"cap{n}_") as td:
            r = await run_tier(n, args.ticks, args.latency_ms / 1000.0,
                               args.shard, Path(td))
        results.append(r)
        print(f"assets={n:>3}  tick p50={r['tick_wall_s']['p50']:>6.3f}s  "
              f"p95={r['tick_wall_s']['p95']:>6.3f}s  "
              f"run p95={r['per_asset_run_s']['p95']:>6.3f}s  "
              f"healthy={r['healthy_ratio']:.2%}  "
              f"throughput={r['assets_per_s']:>6.1f} assets/s")
    payload = {"env": env, "tiers": results}
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nsaved: {out}")


if __name__ == "__main__":
    asyncio.run(main())