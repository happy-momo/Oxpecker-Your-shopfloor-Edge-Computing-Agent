"""v0.8.6 read-path caching (A1 + A2) — the indexes survive, the disk does not.

A1: ContextBuilder keeps one MemoryService per asset (FTS/keyword index built
    once, reused across QA/report/learn requests).
A2: AssetStore caches parsed runlog/alerts keyed by (mtime, size) — safe
    because every append changes size and every rewrite changes mtime — and
    throttles directory tree walks with a small TTL.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.config.model import AdviserConfig, AssetSpec  # noqa: E402
from oxpecker.core.asset_store import AssetStore  # noqa: E402
from oxpecker.llm.context import ContextBuilder  # noqa: E402


def _cfg(tmp_path: Path, *asset_ids: str) -> AdviserConfig:
    return AdviserConfig(
        workspace=tmp_path,
        assets=[AssetSpec(asset_id=a, name=a) for a in asset_ids],
    )


def _seed_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# A1: per-asset MemoryService cache on the ContextBuilder
# --------------------------------------------------------------------------- #
def test_memory_service_is_cached_per_asset(tmp_path: Path) -> None:
    """Same asset → same instance (the expensive index is built once)."""
    store = AssetStore(tmp_path)
    builder = ContextBuilder(_cfg(tmp_path, "pump1", "feeder1"), store)
    s1 = builder.memory_service("pump1")
    s2 = builder.memory_service("pump1")
    assert s1 is s2, "repeated retrieval must reuse the per-asset MemoryService"
    f = builder.memory_service("feeder1")
    assert f is not s1, "different asset → different service instance"


def test_memory_service_unknown_asset_is_none(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    builder = ContextBuilder(_cfg(tmp_path, "pump1"), store)
    assert builder.memory_service("ghost") is None
    # repeated misses must not poison the cache either
    assert builder.memory_service("ghost") is None


def test_qa_engine_reuses_gateway_builder(tmp_path: Path) -> None:
    """A gateway exposing `ctx` (LLMGateway does) shares its builder with the
    QAEngine — the per-asset memory cache survives across questions."""
    from oxpecker.qa.engine import QAEngine

    cfg = _cfg(tmp_path, "pump1")
    store = AssetStore(tmp_path)
    shared = ContextBuilder(cfg, store)

    class _WithCtx:
        ctx = shared

        async def run(self, *a, **k):  # pragma: no cover - construction only
            raise AssertionError("not called in this test")

    class _Bare:
        async def run(self, *a, **k):  # pragma: no cover
            raise AssertionError("not called in this test")

    qa = QAEngine(cfg, store, _WithCtx())  # type: ignore[arg-type]
    assert qa.builder is shared, "QAEngine must adopt the gateway's builder"
    # MockGateway-style stubs (no ctx attr) still build their own
    qa2 = QAEngine(cfg, store, _Bare())  # type: ignore[arg-type]
    assert isinstance(qa2.builder, ContextBuilder)
    assert qa2.builder is not shared


def test_report_generator_reuses_gateway_builder(tmp_path: Path) -> None:
    from oxpecker.report.generator import ReportGenerator

    cfg = _cfg(tmp_path, "pump1")
    store = AssetStore(tmp_path)
    shared = ContextBuilder(cfg, store)

    class _WithCtx:
        ctx = shared

    gen = ReportGenerator(cfg, store, _WithCtx())  # type: ignore[arg-type]
    assert gen.builder is shared


# --------------------------------------------------------------------------- #
# A2: (mtime, size)-keyed jsonl cache in AssetStore
# --------------------------------------------------------------------------- #
def test_runlog_cache_hit_and_invalidation(tmp_path: Path) -> None:
    """Cached parse is reused while (mtime, size) hold; an external append
    (size change) invalidates it and the new row is visible immediately."""
    store = AssetStore(tmp_path)
    p = store.asset_dir("pump1") / "runlog.jsonl"
    _seed_jsonl(p, [{"kind": "qa", "outcome": "ok", "elapsed_s": 1.0}])

    rows1 = store.read_runlog("pump1", limit=0)
    rows2 = store.read_runlog("pump1", limit=0)
    assert rows1 == rows2 == [{"kind": "qa", "outcome": "ok", "elapsed_s": 1.0}]

    # simulate another writer (size grows → the cache key no longer matches)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "learn", "outcome": "ok"}) + "\n")
    rows3 = store.read_runlog("pump1", limit=0)
    assert len(rows3) == 2, "appended row must be visible without a new store"
    # limit still applies over the cached list
    assert store.read_runlog("pump1", limit=1) == rows3[-1:]


def test_alerts_cache_and_rewrite_invalidation(tmp_path: Path) -> None:
    """In-place rewrite (ack flips acked=True) changes mtime AND size may stay
    equal-ish — the (mtime, size) key must still catch it."""
    store = AssetStore(tmp_path)
    p = store.asset_dir("pump1") / "alerts.jsonl"
    _seed_jsonl(p, [{"ts": 1.0, "acked": False, "subject": "warn"}])

    first = store.read_alerts("pump1")
    assert first[0]["acked"] is False

    # rewrite the file in place (the ack path does exactly this)
    rows = json.loads(p.read_text(encoding="utf-8").splitlines()[0])
    rows["acked"] = True
    p.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")

    again = store.read_alerts("pump1")
    assert again[0]["acked"] is True, "rewrite must invalidate the cache"


def test_read_alerts_returns_defensive_copy(tmp_path: Path) -> None:
    """The cached list is shared, so callers get a copy — one poller mutating
    its result must not corrupt the next reader's view."""
    store = AssetStore(tmp_path)
    _seed_jsonl(store.asset_dir("pump1") / "alerts.jsonl",
                [{"ts": 1.0, "acked": False, "subject": "warn"}])
    a = store.read_alerts("pump1")
    a.append({"injected": True})
    b = store.read_alerts("pump1")
    assert len(b) == 1 and "injected" not in b[0]


def test_dir_size_ttl_throttle(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    d = tmp_path / "adir"
    d.mkdir()
    (d / "a.bin").write_bytes(b"x" * 10)
    assert store.dir_size(d) == 10
    # within the TTL window the tree walk is skipped: a new file is invisible
    (d / "b.bin").write_bytes(b"x" * 5)
    assert store.dir_size(d) == 10, "TTL window must serve the cached size"
    # ttl_s=0 forces a fresh walk
    assert store.dir_size(d, ttl_s=0.0) == 15
    # and the refreshed value is cached again
    assert store.dir_size(d) == 15
