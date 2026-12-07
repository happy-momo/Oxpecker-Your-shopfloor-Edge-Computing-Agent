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
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import pytest  # noqa: E402

from oxpecker.config.model import AdviserConfig, AssetSpec  # noqa: E402
from oxpecker.core.asset_store import AssetStore  # noqa: E402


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
    # invalidates naturally even within the same mtime second
    store.save_snapshot("pump1", {"asset_id": "pump1", "v": 2,
                                   "window_end": "2026-12-07T10:01:00+00:00"})
    third = store.latest_snapshot("pump1")
    assert third == {"asset_id": "pump1", "v": 2,
                     "window_end": "2026-12-07T10:01:00+00:00"}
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
