"""W4 — upgrade / rollback drill: old workspace → new binary → back again.

The image-tag upgrade path exists, but cross-version DATA compatibility needs
a systematic rehearsal of the full path an edge box actually walks:

  1. an OLD (0.11-era) workspace with v1-spelled claim/conflict ledgers;
  2. the NEW binary's migration rewrites them to v2 (idempotently);
  3. the new read paths (knowledge API, stats, knowledge export) serve it;
  4. a knowledge bundle exported on the NEW version restores cleanly onto a
     box running the OLD data layout — the rollback — with v1 rows inside
     the bundle normalized defensively on landing;
  5. an old binary's read path still understands the v2 subset it needs.

No mocks of the migration itself: every step runs the real code against real
on-disk ledgers, exactly what a version bump does to a live workspace.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from oxpecker.core.asset_store import AssetStore, _atomic_write
from oxpecker.core.knowledge_backup import export_workspace, restore_workspace
from oxpecker.core.ledger_migrate import migrate_file, normalize_claim, normalize_conflict
from oxpecker.server.app import create_app

# authentic v1 demo spellings (pre-v2 producers)
_V1_CLAIM = {"claim_id": "c1", "claim": "滤芯寿命约 60 天",
             "reason": "三个月运行记录", "ts": "2026-09-01T00:00:00+00:00",
             "source": "demo-seed"}
_V1_CONFLICT = {"claim_id": "c0", "reason": "新证据：实际 30 天",
                "ts": "2026-09-15T00:00:00+00:00"}
_V2_CLAIM = {"id": "c2", "heading": "振动阈值", "text": "warn 3.0",
             "created_at": "2026-10-01T00:00:00+00:00",
             "source_window": "w2", "status": "active"}


def _old_workspace(tmp: Path) -> AssetStore:
    """A 0.11-era workspace: v1 ledgers + root-only MEMORY.md."""
    store = AssetStore(tmp / "ws")
    d = store.asset_dir("pump1")
    d.mkdir(parents=True, exist_ok=True)
    store.rewrite_rows(d / "memory_claims.jsonl", [_V1_CLAIM])
    store.rewrite_rows(d / "memory_conflicts.jsonl", [_V1_CONFLICT])
    # old layout: only the root MEMORY.md existed (no memory/ dir)
    _atomic_write(d / "MEMORY.md", "# 0.11 学到的知识\n滤芯 60 天一换。")
    store.append_row(d / "feedback.jsonl",
                     {"kind": "note", "note": "老盒子上的运维记录", "ts": 1.0})
    store.write_learn_state("pump1", {"cursor": 3})
    return store


class _StubGateway:
    async def astart(self): pass
    async def aclose(self): pass


def _new_binary_client(tmp: Path, ws: Path) -> TestClient:
    cfg = {
        "workspace": str(ws),
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [],
        "hmi_host": "127.0.0.1",   # loopback bind → local writes allowed
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return TestClient(create_app(p, gateway=_StubGateway()))


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_upgrade_migrates_v1_ledgers_idempotently(tmp_path: Path) -> None:
    store = _old_workspace(tmp_path)
    d = store.asset_dir("pump1")
    claims_p, conflicts_p = d / "memory_claims.jsonl", d / "memory_conflicts.jsonl"
    changed = migrate_file(claims_p)
    assert changed == 1
    changed += migrate_file(conflicts_p)
    assert changed == 2
    claim = _rows(claims_p)[0]
    assert claim["heading"] == "滤芯寿命约 60 天"
    assert claim["text"] == "滤芯寿命约 60 天"
    assert claim["created_at"] == _V1_CLAIM["ts"]
    assert claim["source_window"] == "demo-seed"
    conflict = _rows(conflicts_p)[0]
    assert conflict["old"] == "c0" and conflict["new"] == "新证据：实际 30 天"
    # second run: nothing left to change (an upgrade may re-run migration)
    assert migrate_file(claims_p) == 0
    assert migrate_file(conflicts_p) == 0


def test_new_read_paths_serve_the_upgraded_workspace(tmp_path: Path) -> None:
    store = _old_workspace(tmp_path)
    d = store.asset_dir("pump1")
    migrate_file(d / "memory_claims.jsonl")
    migrate_file(d / "memory_conflicts.jsonl")
    c = _new_binary_client(tmp_path, tmp_path / "ws")
    k = c.get("/api/assets/pump1/knowledge").json()["data"]
    assert "0.11 学到的知识" in k["memory_md"]
    assert k["claims"][0]["heading"] == "滤芯寿命约 60 天"
    assert k["conflicts"][0]["new"] == "新证据：实际 30 天"
    # stats aggregates over the upgraded workspace without error
    assert c.get("/api/stats").json()["ok"] is True


def test_full_drill_upgrade_export_rollback_restore(tmp_path: Path) -> None:
    """0.11 workspace → 0.13 upgrade → knowledge export → replacement box
    with OLD-layout data → restore (the rollback) → old read path intact."""
    # -- step 1+2: upgrade the old workspace in place
    old = _old_workspace(tmp_path / "live")
    d = old.asset_dir("pump1")
    migrate_file(d / "memory_claims.jsonl")
    migrate_file(d / "memory_conflicts.jsonl")
    # the new version keeps learning after the upgrade: one v2 claim appended
    old.append_row(d / "memory_claims.jsonl", _V2_CLAIM)

    # -- step 3: the NEW binary exports the knowledge bundle
    bundle = export_workspace(old, ["pump1"])
    assert len(bundle["assets"]["pump1"]["claims"]) == 2
    assert all("heading" in r and "created_at" in r
               for r in bundle["assets"]["pump1"]["claims"])

    # -- step 4: roll back onto a box that still holds OLD-spelled data
    # (the operator downgraded the image; the workspace on the replacement
    # hardware came from an even older backup with mixed v1 rows)
    back = AssetStore(tmp_path / "rollback")
    bd = back.asset_dir("pump1")
    bd.mkdir(parents=True, exist_ok=True)
    back.rewrite_rows(bd / "memory_claims.jsonl", [_V1_CLAIM])
    _atomic_write(bd / "MEMORY.md", "# 更老的备份")
    # a bundle can itself carry mixed spellings (exported mid-migration):
    # restore must land ONE v2 spelling on disk regardless
    bundle["assets"]["pump1"]["claims"].append(dict(_V1_CLAIM, claim_id="c3"))
    result = restore_workspace(back, bundle, ["pump1"], mode="replace")
    assert result["restored"]["pump1"]["claims"] == 3
    rows = _rows(bd / "memory_claims.jsonl")
    assert all("heading" in r and "created_at" in r for r in rows)
    assert all("claim" not in r and "ts" not in r for r in rows)
    assert "0.11 学到的知识" in (bd / "MEMORY.md").read_text(encoding="utf-8")
    assert (bd / "memory" / "MEMORY.md").exists()   # new layout dual-write
    assert back.read_learn_state("pump1") == {"cursor": 3}
    assert len(back.read_feedback("pump1")) == 1

    # -- step 5: an OLD binary's read path (normalize at the boundary, no
    # migration) still renders the restored v2 rows — v2 passes through
    for r in rows:
        assert normalize_claim(r) == r
    for r in _rows(bd / "memory_conflicts.jsonl"):
        assert normalize_conflict(r) == r


def test_rollback_restore_via_api_on_downgraded_box(tmp_path: Path) -> None:
    """The same drill through the HTTP surface the operator actually uses."""
    old = _old_workspace(tmp_path / "live")
    d = old.asset_dir("pump1")
    migrate_file(d / "memory_claims.jsonl")
    migrate_file(d / "memory_conflicts.jsonl")
    bundle = export_workspace(old, ["pump1"])

    # replacement box: fresh config, OLD-layout workspace, downgraded image
    back_ws = tmp_path / "back" / "ws"
    back = AssetStore(back_ws)
    bd = back.asset_dir("pump1")
    bd.mkdir(parents=True, exist_ok=True)
    _atomic_write(bd / "MEMORY.md", "# 空盒子")
    c = _new_binary_client(tmp_path / "back", back_ws)
    r = c.post("/api/workspace/knowledge/restore",
               json={"bundle": bundle, "mode": "replace", "operator": "王工"})
    assert r.status_code == 200 and r.json()["ok"] is True
    k = c.get("/api/assets/pump1/knowledge").json()["data"]
    assert "0.11 学到的知识" in k["memory_md"]
    assert k["claims"][0]["heading"] == "滤芯寿命约 60 天"
    # and the box can immediately re-export what it just restored (the
    # export route is PIN-class protected — same as backup.json)
    r = c.get("/api/workspace/knowledge.json")
    assert r.status_code == 403   # open HMI: knowledge is an asset, no export
    # with a PIN configured the operator carries the bundle off the box
    # (a fresh process re-reads the config — same as restarting the service)
    cfg_p = tmp_path / "back" / "config.json"
    raw = json.loads(cfg_p.read_text(encoding="utf-8"))
    raw["hmi_pin"] = "24681357"
    cfg_p.write_text(json.dumps(raw), encoding="utf-8")
    c2 = TestClient(create_app(cfg_p, gateway=_StubGateway()))
    tok = c2.post("/api/auth/pin", json={"pin": "24681357"}).json()["data"]["token"]
    auth = {"Authorization": f"Bearer {tok}"}
    r = c2.get("/api/workspace/knowledge.json", headers=auth)
    assert r.status_code == 200
    assert r.json()["assets"]["pump1"]["claims"][0]["heading"] == "滤芯寿命约 60 天"