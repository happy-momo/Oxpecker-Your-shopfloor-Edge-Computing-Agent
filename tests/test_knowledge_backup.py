"""W3 — workspace knowledge export / restore.

The learned knowledge (MEMORY.md, claim/conflict ledgers, operator feedback,
learn cursor) is the product's most valuable asset — a dead edge box must not
take it along. These tests pin the bundle contract:
  * export is knowledge-only (no credentials, config, snapshots, runlog);
  * restore validates the WHOLE bundle before the first write (all-or-nothing);
  * replace = disaster recovery, merge = append unseen feedback only;
  * malicious bundles (path traversal, unknown assets, oversized fields) are
    refused with stable error codes;
  * the export route is PIN-protected like backup.json — knowledge is an asset.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oxpecker.core.asset_store import AssetStore, _atomic_write
from oxpecker.core.knowledge_backup import (
    FORMAT,
    export_workspace,
    restore_workspace,
)
from oxpecker.errors import OxError
from oxpecker.server.app import create_app


def _seed_knowledge(store: AssetStore, asset_id: str = "pump1",
                    *, memory: str = "# 学到的知识\n换滤芯后振动下降。") -> None:
    d = store.asset_dir(asset_id)
    (d / "memory").mkdir(parents=True, exist_ok=True)
    _atomic_write(d / "memory" / "MEMORY.md", memory)
    _atomic_write(d / "MEMORY.md", memory)
    store.rewrite_rows(d / "memory_claims.jsonl", [
        {"id": "c1", "heading": "滤芯周期", "text": "约 30 天",
         "created_at": "2026-11-01T00:00:00+00:00",
         "source_window": "w1", "status": "active"},
    ])
    store.rewrite_rows(d / "memory_conflicts.jsonl", [
        {"id": "k1", "heading": "滤芯周期", "old": "60 天", "new": "30 天",
         "created_at": "2026-11-02T00:00:00+00:00"},
    ])
    store.append_row(d / "feedback.jsonl",
                     {"kind": "note", "note": "换了滤芯", "ts": 1.0})
    store.write_learn_state(asset_id, {"cursor": 7})
    _atomic_write(d / "ASSET.md", "# pump1 档案")


def test_export_is_knowledge_only(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    _seed_knowledge(store)
    store.save_snapshot("pump1", {"window_end": "2026-11-23T10:00:00+00:00"})
    store.append_row(store.runlog_path("pump1"), {"kind": "qa", "outcome": "ok"})
    bundle = export_workspace(store, ["pump1"])
    assert bundle["format"] == FORMAT and bundle["version"] == 1
    assert bundle["exported_at"] and bundle["app_version"]
    rec = bundle["assets"]["pump1"]
    assert "换滤芯" in rec["memory_md"]
    assert rec["memory_authoritative"] == rec["memory_md"]
    assert len(rec["claims"]) == 1 and len(rec["conflicts"]) == 1
    assert len(rec["feedback"]) == 1
    assert rec["learn_state"] == {"cursor": 7}
    assert "档案" in rec["asset_md"]
    # regenerable / audit-only / secret material never travels in the bundle
    text = json.dumps(bundle, ensure_ascii=False)
    assert "snapshot" not in text and "runlog" not in text
    assert "credential" not in text and "secret" not in text


def test_replace_roundtrip_restores_everything(tmp_path: Path) -> None:
    src = AssetStore(tmp_path / "src")
    _seed_knowledge(src)
    bundle = export_workspace(src, ["pump1"])
    dst = AssetStore(tmp_path / "dst")   # replacement hardware, empty workspace
    result = restore_workspace(dst, bundle, ["pump1"], mode="replace")
    assert result["mode"] == "replace"
    summary = result["restored"]["pump1"]
    assert summary["memory_restored"] is True
    assert summary["claims"] == 1 and summary["conflicts"] == 1
    assert summary["feedback"] == 1 and summary["learn_state_restored"] is True
    d = dst.asset_dir("pump1")
    assert (d / "memory" / "MEMORY.md").read_text(encoding="utf-8") == \
        (d / "MEMORY.md").read_text(encoding="utf-8")
    assert "换滤芯" in (d / "MEMORY.md").read_text(encoding="utf-8")
    assert dst.read_learn_state("pump1") == {"cursor": 7}
    assert len(dst.read_feedback("pump1")) == 1
    # exporting the restored box reproduces the same knowledge
    again = export_workspace(dst, ["pump1"])
    assert again["assets"]["pump1"]["claims"] == bundle["assets"]["pump1"]["claims"]
    assert again["assets"]["pump1"]["feedback"] == bundle["assets"]["pump1"]["feedback"]


def test_merge_keeps_memory_and_dedups_feedback(tmp_path: Path) -> None:
    src = AssetStore(tmp_path / "src")
    _seed_knowledge(src)
    bundle = export_workspace(src, ["pump1"])
    dst = AssetStore(tmp_path / "dst")
    _seed_knowledge(dst, memory="# 本地更新的知识 — 不能被覆盖")
    result = restore_workspace(dst, bundle, ["pump1"], mode="merge")
    summary = result["restored"]["pump1"]
    assert summary["memory_restored"] is False   # local knowledge wins
    assert summary["feedback_added"] == 0        # identical row already present
    assert "本地更新" in (dst.asset_dir("pump1") / "MEMORY.md").read_text(encoding="utf-8")
    # a genuinely new operator note from the other box gets appended once
    bundle["assets"]["pump1"]["feedback"].append(
        {"kind": "note", "note": "另一台盒子的经验", "ts": 2.0})
    result = restore_workspace(dst, bundle, ["pump1"], mode="merge")
    assert result["restored"]["pump1"]["feedback_added"] == 1
    result = restore_workspace(dst, bundle, ["pump1"], mode="merge")
    assert result["restored"]["pump1"]["feedback_added"] == 0   # idempotent
    assert len(dst.read_feedback("pump1")) == 2


def test_merge_into_empty_box_adopts_memory(tmp_path: Path) -> None:
    src = AssetStore(tmp_path / "src")
    _seed_knowledge(src)
    bundle = export_workspace(src, ["pump1"])
    dst = AssetStore(tmp_path / "dst")
    result = restore_workspace(dst, bundle, ["pump1"], mode="merge")
    assert result["restored"]["pump1"]["memory_restored"] is True


def test_validation_is_all_or_nothing(tmp_path: Path) -> None:
    """A bad record in the LAST asset must not half-restore the first."""
    store = AssetStore(tmp_path / "ws")
    bundle = {
        "format": FORMAT, "version": 1,
        "assets": {
            "pump1": {"memory_md": "# 不该落盘"},
            "pump2": {"memory_md": "x" * 2_000_001},   # oversized → invalid
        },
    }
    with pytest.raises(OxError) as ei:
        restore_workspace(store, bundle, ["pump1", "pump2"], mode="replace")
    assert ei.value.code == "knowledge_field_invalid"
    assert not (store.asset_dir("pump1") / "MEMORY.md").exists()


@pytest.mark.parametrize("mutate,code", [
    (lambda b: b.update(format="something-else"), "knowledge_format_invalid"),
    (lambda b: b.update(version=99), "knowledge_version_unsupported"),
    (lambda b: b.update(assets={}), "knowledge_assets_empty"),
    (lambda b: b["assets"].update({"../evil": {"memory_md": "x"}}),
     "knowledge_asset_id_invalid"),
    (lambda b: b["assets"].update({"ghost": {"memory_md": "x"}}),
     "knowledge_asset_unknown"),
    (lambda b: b["assets"]["pump1"].update(claims="not-a-list"),
     "knowledge_field_invalid"),
    (lambda b: b["assets"]["pump1"].update(learn_state=[]),
     "knowledge_field_invalid"),
])
def test_bad_bundles_refused_with_stable_codes(tmp_path: Path, mutate, code) -> None:
    store = AssetStore(tmp_path / "ws")
    _seed_knowledge(store)
    bundle = export_workspace(store, ["pump1"])
    mutate(bundle)
    with pytest.raises(OxError) as ei:
        restore_workspace(store, bundle, ["pump1"], mode="replace")
    assert ei.value.code == code


def test_invalid_mode_refused(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    _seed_knowledge(store)
    bundle = export_workspace(store, ["pump1"])
    with pytest.raises(OxError) as ei:
        restore_workspace(store, bundle, ["pump1"], mode="wipe")
    assert ei.value.code == "knowledge_mode_invalid"


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #
class _StubGateway:
    async def astart(self): pass
    async def aclose(self): pass


def _http_client(tmp: Path, *, pin: str = "none") -> tuple[TestClient, dict]:
    cfg = {
        "workspace": str(tmp / "ws"),
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [],
        "hmi_pin": pin,
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    c = TestClient(create_app(p, gateway=_StubGateway()))
    if pin == "none":
        return c, {}
    token = c.post("/api/auth/pin", json={"pin": pin}).json()["data"]["token"]
    return c, {"Authorization": f"Bearer {token}"}


def test_knowledge_export_requires_pin(tmp_path: Path) -> None:
    """Knowledge IS the product's asset — an open (no-PIN) HMI must not hand
    it out, same class as per-asset backup.json."""
    c, _ = _http_client(tmp_path, pin="none")
    assert c.get("/api/workspace/knowledge.json").status_code == 403


def test_knowledge_http_roundtrip(tmp_path: Path) -> None:
    c, headers = _http_client(tmp_path, pin="24681357")
    store: AssetStore = c.app.state.edge.store
    _seed_knowledge(store)
    r = c.get("/api/workspace/knowledge.json", headers=headers)
    assert r.status_code == 200
    assert "oxpecker-knowledge.json" in r.headers["content-disposition"]
    bundle = r.json()
    assert bundle["format"] == FORMAT
    # simulate the disaster: knowledge wiped on the live box (sizes change,
    # so the store's mtime/size read cache cannot serve stale content)
    d = store.asset_dir("pump1")
    (d / "MEMORY.md").write_text("# wiped", encoding="utf-8")
    (d / "memory" / "MEMORY.md").write_text("# wiped", encoding="utf-8")
    store.rewrite_rows(d / "feedback.jsonl", [])
    r = c.post("/api/workspace/knowledge/restore", headers=headers,
               json={"bundle": bundle, "mode": "replace", "operator": "王工"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["data"]["restored"]["pump1"]["memory_restored"] is True
    # the Knowledge page reads the restored content immediately (with a PIN
    # configured, ALL /api reads require the token — not just writes)
    k = c.get("/api/assets/pump1/knowledge", headers=headers).json()["data"]
    assert "换滤芯" in k["memory_md"]
    assert len(k["claims"]) == 1
    # both actions are audited in the system runlog
    kinds = [row.get("kind") for row in store.read_runlog("_system", limit=0)]
    assert "knowledge_export" in kinds and "knowledge_restore" in kinds


def test_knowledge_restore_rejects_bad_bundle_via_api(tmp_path: Path) -> None:
    c, headers = _http_client(tmp_path, pin="24681357")
    r = c.post("/api/workspace/knowledge/restore", headers=headers,
               json={"bundle": {"format": "nope"}, "mode": "replace"})
    assert r.status_code == 400
    assert r.json()["code"] == "knowledge_format_invalid"
    # mode is schema-validated before the handler even runs
    r = c.post("/api/workspace/knowledge/restore", headers=headers,
               json={"bundle": {}, "mode": "wipe"})
    assert r.status_code == 422