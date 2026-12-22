"""v0.8.4 reliability fixes: single-writer ledgers, snapshot cache, FTS5.

Regression targets (each pinned to the failure mode it guards):
  * alerts/eval ledgers used to bypass AssetStore.append_row (raw open("a")),
    desyncing the truncate_jsonl row counter -> `cached <= keep` held forever
    -> ledgers grew unboundedly on long-running deployments.
  * alert acknowledgment rewrote the ledger with a raw open("w") — a crash
    mid-write truncated the whole ledger (atomicity now via rewrite_rows).
  * the QA read gate re-read + re-parsed the newest snapshot on every ask
    (IO amplification on the interactive path) — now mtime-keyed cached.
  * FTS5 bm25 retrieval (opt-in) must rank English AND 2-char Chinese queries
    and fall back to keywords when sqlite lacks FTS5.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, UTC
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import pytest  # noqa: E402

from oxpecker.config.model import AdviserConfig, AssetSpec  # noqa: E402
from oxpecker.core.asset_store import AssetStore  # noqa: E402
from oxpecker.core.memory_service import (  # noqa: E402
    FtsMemoryIndex,
    KeywordMemoryIndex,
    MemoryService,
    _fts5_available,
    _new_memory_index,
    split_sections,
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _make_store(tmp_path: Path, asset_id: str = "pump1") -> AssetStore:
    store = AssetStore(tmp_path)
    store.ensure_asset(AssetSpec(asset_id=asset_id, name="Pump"))
    return store


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# --------------------------------------------------------------------------- #
# D1: single-writer ledger discipline
# --------------------------------------------------------------------------- #
def test_append_row_then_truncate_actually_prunes(tmp_path: Path) -> None:
    """The bug: raw appends desynced the counter so truncate never fired."""
    store = _make_store(tmp_path)
    p = store.alerts_path("pump1")
    for i in range(10):
        store.append_row(p, {"i": i})
    removed = store.truncate_jsonl(p, keep=3)
    assert removed == 7
    assert len(_rows(p)) == 3
    # counter stays honest across a store-routed cycle
    assert store._jsonl_rows[p] == 3


def test_rewrite_rows_is_atomic_and_recounts(tmp_path: Path) -> None:
    """rewrite_rows replaces content, sets the counter, leaves no tmp file."""
    store = _make_store(tmp_path)
    p = store.alerts_path("pump1")
    for i in range(5):
        store.append_row(p, {"i": i})
    store.rewrite_rows(p, [{"i": 100}, {"i": 101}])
    assert [r["i"] for r in _rows(p)] == [100, 101]
    assert store._jsonl_rows[p] == 2
    assert not p.with_suffix(".jsonl.tmp").exists()
    # truncate cheap-path is honest after the rewrite
    assert store.truncate_jsonl(p, keep=5) == 0
    assert store.truncate_jsonl(p, keep=1) == 1


def test_alerts_ledger_enforces_cap_end_to_end(tmp_path: Path) -> None:
    """alerts.jsonl grows past its cap -> the next publish prunes it.

    Mirrors publish_alert's retention step: truncate to config.max_runlog_rows
    (alerts share the runlog cap by design). With the old raw-open append the
    counter stayed at its first value and this truncate was a no-op forever.
    """
    from oxpecker.server import alerts as alerts_mod

    store = _make_store(tmp_path)
    cap = 20
    cfg = AdviserConfig(workspace=tmp_path, max_runlog_rows=cap)
    state = type("State", (), {"store": store, "config": cfg})()

    p = store.alerts_path("pump1")
    for i in range(cap + 5):
        alerts_mod._append(store, "pump1", {"i": i, "acked": True})
    assert len(_rows(p)) == cap + 5
    # the retention step publish_alert runs after every append
    alerts_mod._append(store, "pump1", {"i": "x", "acked": True})
    store.truncate_jsonl(p, cap)
    assert len(_rows(p)) == cap
    # and the counter now matches the on-disk truth
    assert store._jsonl_rows[p] == cap
    # dedup still works on the pruned ledger (unacked rows survive)
    snap = {"status": "critical", "overall_level": "critical",
            "state_reason": "over temp"}
    alert = alerts_mod.ingest_alert(state, "pump1", snap)  # type: ignore[arg-type]
    assert alert is not None and alert["subject"] == "critical"


def test_eval_ledger_appends_then_prunes(tmp_path: Path) -> None:
    """eval's _append_eval_row keeps the ledger within its cap over time.

    The old version rewrote the whole file per append AND under-truncated via
    the desynced counter — each case net-grew the ledger by one row forever.
    """
    from oxpecker.eval import engine as eval_mod

    store = _make_store(tmp_path)
    cap = 5
    orig = eval_mod._EVAL_LEDGER_CAP
    eval_mod._EVAL_LEDGER_CAP = cap
    try:
        eng = eval_mod.EvalEngine(config=AdviserConfig(workspace=tmp_path),
                                  store=store, gateway=None)  # type: ignore[arg-type]
        p = eng.evals_path("pump1")
        for i in range(cap + 3):
            eng._append_eval_row("pump1", {"i": i})
        rows = _rows(p)
        assert len(rows) == cap
        # the SURVIVING rows are the newest ones (tail), not the oldest
        assert rows[-1]["i"] == cap + 2
        assert rows[0]["i"] == 3
    finally:
        eval_mod._EVAL_LEDGER_CAP = orig


# --------------------------------------------------------------------------- #
# D4: hot-path snapshot cache
# --------------------------------------------------------------------------- #
def test_latest_snapshot_cache_hit_and_invalidate(tmp_path: Path) -> None:
    """Second read is the SAME parsed object; a new file (new name) reparses."""
    store = _make_store(tmp_path)
    store.save_snapshot("pump1", {"asset_id": "pump1", "v": 1})
    first = store.latest_snapshot("pump1")
    assert first == {"asset_id": "pump1", "v": 1}
    second = store.latest_snapshot("pump1")
    assert second is first, "cache hit must return the cached dict object"

    # a newer snapshot is a NEW FILE (window_end-named), so the cache
    # invalidates naturally even within the same mtime second. window_end is
    # derived from wall clock so the name always sorts after the wall-clock
    # named first file regardless of when the test runs.
    later_we = (datetime.now(UTC) + timedelta(hours=1)).isoformat(timespec="seconds")
    store.save_snapshot("pump1", {"asset_id": "pump1", "v": 2,
                                   "window_end": later_we})
    third = store.latest_snapshot("pump1")
    assert third == {"asset_id": "pump1", "v": 2,
                     "window_end": later_we}
    assert third is not first


def test_latest_snapshot_handles_rewrite_and_missing(tmp_path: Path) -> None:
    """In-place rewrites (mtime bump) re-read; missing asset -> None."""
    store = _make_store(tmp_path)
    assert store.latest_snapshot("ghost") is None

    store.save_snapshot("pump1", {"v": 1})
    p = store.list_snapshots("pump1", limit=1)[0]
    # in-place rewrite of the SAME file: mtime/size change invalidates
    import os
    import time as _time

    p.write_text(json.dumps({"v": 2}), encoding="utf-8")
    _time.sleep(0.01)
    os.utime(p)  # force an mtime bump on coarse-resolution filesystems
    assert store.latest_snapshot("pump1") == {"v": 2}


def test_snapshot_listing_cache_tracks_creates_and_deletes(tmp_path: Path) -> None:
    """The (dir mtime, size)-keyed listing cache must never hide a new file,
    a prune, or an out-of-band deletion — /stats counts and the QA read gate
    both trust list_snapshots to reflect the directory truth."""
    store = _make_store(tmp_path)
    base = datetime.now(UTC)
    for i in range(4):
        we = (base + timedelta(seconds=i)).isoformat(timespec="seconds")
        store.save_snapshot("pump1", {"v": i, "window_end": we})
    assert len(store.list_snapshots("pump1", limit=100)) == 4

    # prune through the store — deleted entries disappear immediately
    store.prune_snapshots("pump1", keep=2)
    assert len(store.list_snapshots("pump1", limit=100)) == 2

    # a NEW file is visible right away (no TTL grace period)
    later = (base + timedelta(hours=1)).isoformat(timespec="seconds")
    p = store.save_snapshot("pump1", {"v": 9, "window_end": later})
    files = store.list_snapshots("pump1", limit=100)
    assert len(files) == 3 and files[0] == p

    # out-of-band deletion (operator cleanup) is picked up on the next call
    p.unlink()
    assert len(store.list_snapshots("pump1", limit=100)) == 2


# --------------------------------------------------------------------------- #
# D5: FTS5 retrieval
# --------------------------------------------------------------------------- #
_FTS_MEMORY = """# Memory

## temp drift over time
temperature climbed from 70 to 85 degrees under load; correlation with feed rate.

## pump vibration baseline
vibration stays around 2.5 mm/s. spikes above 4 when bearing is worn.

## 电机振动观察
电机在高速运行时振动升高，与负载电流相关。
"""


def _write_memory(tmp_path: Path, content: str) -> Path:
    d = tmp_path / "assets" / "pump1" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "MEMORY.md"
    p.write_text(content, encoding="utf-8")
    return p


@pytest.mark.skipif(not _fts5_available(), reason="sqlite build lacks FTS5")
def test_fts_ranks_relevant_section_over_irrelevant(tmp_path: Path) -> None:
    p = _write_memory(tmp_path, _FTS_MEMORY)
    idx = FtsMemoryIndex()
    hits = idx.query(p, "vibration bearing worn", top_k=2)
    assert hits, "FTS must match English terms"
    titles = [h[1] for h in hits]
    assert "pump vibration baseline" in titles


@pytest.mark.skipif(not _fts5_available(), reason="sqlite build lacks FTS5")
def test_fts_matches_two_char_chinese_query(tmp_path: Path) -> None:
    """The reason self-tokenization exists: 2-char CJK queries must match."""
    p = _write_memory(tmp_path, _FTS_MEMORY)
    idx = FtsMemoryIndex()
    hits = idx.query(p, "振动", top_k=3)
    assert hits, "2-char Chinese query must match CJK 2-gram tokenization"
    titles = " ".join(h[1] for h in hits)
    assert "振动" in titles


@pytest.mark.skipif(not _fts5_available(), reason="sqlite build lacks FTS5")
def test_fts_no_match_falls_back_to_recent(tmp_path: Path) -> None:
    p = _write_memory(tmp_path, _FTS_MEMORY)
    idx = FtsMemoryIndex()
    hits = idx.query(p, "zzz qqq xyz", top_k=2)
    assert hits, "unmatched query must fall back to recent sections"
    sections = split_sections(p.read_text(encoding="utf-8"))
    assert [h[0] for h in hits] == list(
        range(len(sections) - 2, len(sections)))  # the newest 2, oldest-first


@pytest.mark.skipif(not _fts5_available(), reason="sqlite build lacks FTS5")
def test_fts_rebuilds_on_mtime_change(tmp_path: Path) -> None:
    p = _write_memory(tmp_path, _FTS_MEMORY)
    idx = FtsMemoryIndex()
    idx.query(p, "vibration", top_k=2)
    # rewrite with an extra section; new mtime (content mtime granularity is
    # seconds on some filesystems — force it) -> index must rebuild
    import os
    import time as _time

    p.write_text(_FTS_MEMORY + "\n## brand new section\nfresh knowledge\n",
                 encoding="utf-8")
    _time.sleep(0.01)
    os.utime(p)
    hits = idx.query(p, "brand new section fresh", top_k=2)
    assert hits and hits[0][1] == "brand new section"


def test_new_memory_index_fallback_routing() -> None:
    idx, mode = _new_memory_index("keywords")
    assert isinstance(idx, KeywordMemoryIndex) and mode == "keywords"
    idx, mode = _new_memory_index("off")
    assert isinstance(idx, KeywordMemoryIndex) and mode == "off"
    idx, mode = _new_memory_index("fts")
    if _fts5_available():
        assert isinstance(idx, FtsMemoryIndex) and mode == "fts"
    else:
        assert isinstance(idx, KeywordMemoryIndex) and mode == "keywords"


def test_memory_service_retrieve_fts_mode(tmp_path: Path) -> None:
    """MemoryService routes 'fts' through the FTS index end-to-end."""
    _write_memory(tmp_path, _FTS_MEMORY)
    asset = AssetSpec(asset_id="pump1", name="Pump")
    svc = MemoryService(asset, tmp_path, index="fts", conflict_policy="off")
    out = svc.retrieve(query="vibration bearing", top_k=2)
    assert out, "fts-mode retrieval must return knowledge blocks"
    joined = "\n".join(out)
    assert "vibration baseline" in joined


def test_memory_service_off_mode_unchanged(tmp_path: Path) -> None:
    """off = legacy most-recent behavior, byte-for-byte."""
    _write_memory(tmp_path, _FTS_MEMORY)
    asset = AssetSpec(asset_id="pump1", name="Pump")
    svc = MemoryService(asset, tmp_path, index="off", conflict_policy="off")
    out = svc.retrieve(query="vibration", top_k=1, max_chars=10_000)
    # legacy mode ignores the query and returns the NEWEST section
    assert len(out) == 1
    assert out[0].startswith("## 电机振动观察")


def test_same_second_snapshot_collision_sorts_latest_first(tmp_path: Path) -> None:
    """HIGH: the disambiguation suffix must sort strictly after the base name.

    Regression: the suffix contains '-' (ASCII 45) while the base name's
    fraction separator is '.' (46), so reverse-name order returned the
    EARLIER same-second snapshot as latest_snapshot — the exact run-now vs
    scheduler race the disambiguation exists to protect.
    """
    store = _make_store(tmp_path)
    first = store.save_snapshot("pump1", {"asset_id": "pump1", "v": 1,
                                          "window_end": "2026-12-07T10:01:00.123+00:00"})
    second = store.save_snapshot("pump1", {"asset_id": "pump1", "v": 2,
                                           "window_end": "2026-12-07T10:01:00.123+00:00"})
    assert second != first, "collision must be disambiguated, not overwritten"
    latest = store.latest_snapshot("pump1")
    assert latest == {"asset_id": "pump1", "v": 2,
                      "window_end": "2026-12-07T10:01:00.123+00:00"}
    # and the listing is newest-first across the collision pair
    files = store.list_snapshots("pump1", limit=2)
    assert files[0] == second and files[1] == first
