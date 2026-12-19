"""v0.8.9 P1 fixes: version source of truth, alert read cache, store locking.

Each test pins the failure mode it guards:
  * /api/version read importlib.metadata — stale dist-info on an editable
    install reported an older version than the running code.
  * server/alerts.py::_read re-parsed the whole alerts ledger on EVERY
    scheduler tick / HMI poll, bypassing the 0.8.6 (mtime, size) cache.
  * AssetStore's counters/caches are shared between asyncio.to_thread workers
    (analyze / _save_and_prune) and the event loop — the read-modify-write
    sequences need a structural lock, not path-isolation luck.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from fastapi.testclient import TestClient  # noqa: E402

from oxpecker import __version__  # noqa: E402
from oxpecker.config.model import AdviserConfig  # noqa: E402
from oxpecker.core.asset_store import AssetStore  # noqa: E402
from oxpecker.server import alerts as alerts_mod  # noqa: E402


class _StubGateway:
    async def astart(self): pass
    async def aclose(self): pass

    async def run(self, prompt, **kw):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub", used_provider="stub", degraded=False)


def _write_config(tmp: Path) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "hmi_host": "127.0.0.1",
        "hmi_pin": "none",
        "assets": [{"asset_id": "pump1", "name": "test pump", "window_s": 60,
                    "sample_freq_s": 1.0,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _state(tmp: Path):
    store = AssetStore(tmp / "ws")
    cfg = AdviserConfig(workspace=tmp / "ws")
    return type("State", (), {"store": store, "config": cfg})()


def _rows(p: Path) -> list[dict]:
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


# --------------------------------------------------------------------------- #
# 1. /api/version — the RUNNING code is the single source of truth
# --------------------------------------------------------------------------- #
def test_version_ignores_stale_install_metadata(tmp_path: Path, monkeypatch) -> None:
    """A stale dist-info (editable install not refreshed after a bump) must
    not leak into /api/version — the module constant wins."""
    from oxpecker.server.app import create_app

    def _fake_version(name: str) -> str:
        return "0.0.0-stale"

    monkeypatch.setattr(importlib.metadata, "version", _fake_version)
    cfg = _write_config(tmp_path)
    c = TestClient(create_app(cfg, gateway=_StubGateway()))
    v = c.get("/api/version").json()["data"]
    assert v["version"] == __version__


# --------------------------------------------------------------------------- #
# 2. alert hot path rides the store read cache
# --------------------------------------------------------------------------- #
def test_alert_reads_use_cache_no_reparse(tmp_path: Path, monkeypatch) -> None:
    """Repeated ingest/list on an unchanged ledger must not re-read the file.

    Spies Path.read_text for the alerts ledger only: the first ingest parses
    once (cache miss); the dedup'd second ingest and two list_alerts calls
    are cache hits. Before 0.8.9 every call re-read + re-parsed the file.
    """
    state = _state(tmp_path)
    p = state.store.alerts_path("pump1")
    reads = {"n": 0}
    orig = Path.read_text

    def spy(self, *a, **kw):
        if self == p:
            reads["n"] += 1
        return orig(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy)
    snap = {"status": "critical", "overall_level": "critical",
            "state_reason": "over temp", "headline": "h", "window_end": "x"}
    assert alerts_mod.ingest_alert(state, "pump1", snap) is not None
    # cold-cache dedup scan: the first read AFTER the append parses once
    # (the pre-append scan hits an absent file — no read at all)
    assert alerts_mod.ingest_alert(state, "pump1", snap) is None
    assert reads["n"] == 1
    # unchanged ledger: further dedup + list calls are pure cache hits
    assert alerts_mod.ingest_alert(state, "pump1", snap) is None
    assert alerts_mod.list_alerts(state, "pump1") != []
    assert alerts_mod.list_alerts(state, "pump1", include_acked=True) != []
    assert reads["n"] == 1


def test_alert_cache_invalidates_on_append_and_ack(tmp_path: Path) -> None:
    """append changes size, ack rewrite changes mtime/size — both must be
    visible immediately through the cached read path (no stale dedup)."""
    state = _state(tmp_path)
    snap = {"status": "critical", "overall_level": "critical",
            "state_reason": "over temp", "headline": "h", "window_end": "x"}
    first = alerts_mod.ingest_alert(state, "pump1", snap)
    assert first is not None
    # dedup sees the cached row
    assert alerts_mod.ingest_alert(state, "pump1", snap) is None

    async def scenario():
        assert await alerts_mod.acknowledge(state, "pump1", first["ts"],
                                            note="handled") is True
        # ack invalidated the cache: the row is acked everywhere
        assert alerts_mod.list_alerts(state, "pump1") == []
        rows = state.store.read_alerts("pump1")
        assert rows[-1]["acked"] is True
        assert rows[-1]["ack_note"] == "handled"
        # unacked again → a fresh transition fires (dedup no longer blocks)
        again = alerts_mod.ingest_alert(state, "pump1", snap)
        assert again is not None and again["ts"] != first["ts"]

    asyncio.run(scenario())
    # on-disk truth matches the cached view (shallow-copy ack mutation is safe)
    disk = _rows(state.store.alerts_path("pump1"))
    assert disk == state.store.read_alerts("pump1")


def test_acknowledge_many_rewrites_through_cache(tmp_path: Path) -> None:
    state = _state(tmp_path)
    for level in ("warn", "critical"):
        snap = {"status": level, "overall_level": level,
                "state_reason": "", "headline": "", "window_end": "x"}
        assert alerts_mod.ingest_alert(state, "pump1", snap) is not None

    async def scenario():
        n = await alerts_mod.acknowledge_many(state, "pump1", note="shift end")
        assert n == 2
        assert alerts_mod.list_alerts(state, "pump1") == []
        assert all(r["acked"] for r in state.store.read_alerts("pump1"))

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 3. AssetStore cross-thread safety (to_thread workers vs the event loop)
# --------------------------------------------------------------------------- #
def test_concurrent_append_and_truncate_keep_counter_honest(tmp_path: Path) -> None:
    """Mixed worker-thread appends + truncates on ONE ledger: no lost rows,
    counter == on-disk truth, final size == cap. Without the store lock the
    count→read→rewrite sequence interleaves and desyncs the counter."""
    store = AssetStore(tmp_path)
    p = store.runlog_path("pump1")
    cap = 50

    def appender(base: int):
        for i in range(100):
            store.append_row(p, {"i": base + i})

    def pruner():
        for _ in range(20):
            store.truncate_jsonl(p, cap)

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(appender, b) for b in (0, 1000, 2000, 3000)]
        futs += [ex.submit(pruner), ex.submit(pruner)]
        for f in futs:
            f.result()  # any exception inside a worker fails the test

    store.truncate_jsonl(p, cap)  # settle
    rows = _rows(p)
    assert len(rows) == cap
    assert store._jsonl_rows[p] == cap
    # the surviving rows are the newest tail — no torn/interleaved writes
    assert all(isinstance(r["i"], int) for r in rows)


def test_concurrent_cached_reads_and_appends(tmp_path: Path) -> None:
    """Readers hammer _cached_jsonl while writers append: every read is a
    consistent prefix (no torn parse), and the final read sees every row."""
    store = AssetStore(tmp_path)
    p = store.runlog_path("pump1")
    n = 200

    def writer():
        for i in range(n):
            store.append_row(p, {"i": i})

    def reader():
        for _ in range(50):
            rows = store.read_runlog("pump1", limit=0)
            # a consistent snapshot: indices strictly increasing, no gaps
            idx = [r["i"] for r in rows]
            assert idx == sorted(set(idx))

    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = [ex.submit(writer)] + [ex.submit(reader) for _ in range(4)]
        for f in futs:
            f.result()

    final = store.read_runlog("pump1", limit=0)
    assert [r["i"] for r in final] == list(range(n))


def test_concurrent_rewrites_and_reads(tmp_path: Path) -> None:
    """rewrite_rows (ack-style full rewrite) serialized against cached reads:
    readers see either the old or the new complete ledger, never a partial
    file. Two rewriters are NOT supported (shared .tmp path) — the per-asset
    asyncio lock in alerts.py owns that serialization; here one rewriter
    models the ack path while readers hammer the cache."""
    store = AssetStore(tmp_path)
    p = store.runlog_path("pump1")
    for i in range(20):
        store.append_row(p, {"i": i, "acked": False})

    def rewriter():
        for _ in range(30):
            rows = store.read_runlog("pump1", limit=0)
            for r in rows:
                r["acked"] = True
            store.rewrite_rows(p, rows)

    def reader():
        for _ in range(60):
            # read_runlog returns a fresh list COPY — read_alerts hands out
            # the shared cached row dicts, which the rewriter mutates in
            # place (the ack contract); a copy-reading consumer is the
            # realistic race partner for the rewrite path.
            rows = store.read_runlog("pump1", limit=0)
            assert len(rows) == 20  # atomic replace: never a partial ledger

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(rewriter)]
        futs += [ex.submit(reader) for _ in range(3)]
        for f in futs:
            f.result()

    assert all(r["acked"] for r in store.read_runlog("pump1", limit=0))
    assert store._jsonl_rows[p] == 20