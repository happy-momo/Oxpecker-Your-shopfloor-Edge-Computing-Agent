"""Operator signature tests (v0.11).

The shared-PIN terminal cannot authenticate individuals; the signature is
the shift-crew attribution layer: ack_by on the alert row, actor="hmi:name"
in the audit runlog, 【name】 prefix on feedback the learn loop consumes.
Alert acknowledgement requires the signature in both the HMI and API so an
audit row can never be anonymous. The standalone feedback API keeps its
optional operator field.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from oxpecker.server.alerts import clean_operator
from oxpecker.server.app import create_app


class _StubGateway:
    async def astart(self): pass
    async def aclose(self): pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub", used_provider="stub", degraded=False)


def _client(tmp: Path) -> TestClient:
    cfg = {
        "workspace": str(tmp / "ws"),
        "hmi_host": "127.0.0.1",
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC",
                                 "warn_max": 68, "crit_max": 73}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return TestClient(create_app(p, gateway=_StubGateway()))


def _seed_alerts(tmp: Path, n: int = 3, subject: str = "warn") -> None:
    from oxpecker.core.asset_store import AssetStore
    store = AssetStore(tmp / "ws")
    now = time.time()
    for i in range(n):
        rec = {"asset_id": "pump1", "state": "healthy", "subject": subject,
               "reason": "over warn band", "overall_level": subject,
               "headline": f"alert {i}", "window_end": "", "ts": now + i,
               "acked": False, "acked_at": None, "dedup_key": f"pump1:{subject}:{i}"}
        p = store.asset_dir("pump1") / "alerts.jsonl"
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _acked(c: TestClient) -> list[dict]:
    return c.get("/api/assets/pump1/alerts",
                 params={"include_acked": "true"}).json()["data"]


def _ack_rows(c: TestClient) -> list[dict]:
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 50}).json()["data"]["rows"]
    return [r for r in rl if r["kind"] == "ack"]


# --------------------------------------------------------------------------- #
# sanitation (shared by alerts + runlog actor)
# --------------------------------------------------------------------------- #
def test_clean_operator_strips_control_chars_and_bounds() -> None:
    assert clean_operator("  张三 \n") == "张三"
    assert clean_operator("a\x00b\x1fc\x7fd") == "abcd"
    assert clean_operator("x" * 100) == "x" * 64
    assert clean_operator("\t\n ") == ""
    assert clean_operator("") == ""


# --------------------------------------------------------------------------- #
# single ack: ack_by + actor + signed feedback echo
# --------------------------------------------------------------------------- #
def test_ack_with_operator_persists_signature(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=1)
    c = _client(tmp_path)
    ts_val = _acked(c)[0]["ts"]
    r = c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
               json={"ts": ts_val, "note": "更换联轴器", "operator": "张三"})
    assert r.json()["data"]["acked"] is True
    row = _acked(c)[0]
    assert row["acked"] is True and row["ack_by"] == "张三"
    assert _ack_rows(c)[-1]["actor"] == "hmi:张三"
    fb = c.get("/api/assets/pump1/feedback").json()["data"]
    assert any(f["note"].startswith("【张三】") and "联轴器" in f["note"] for f in fb)


def test_ack_without_operator_is_rejected_without_side_effects(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=3)
    c = _client(tmp_path)
    ts_val = _acked(c)[0]["ts"]
    feedback_path = c.app.state.edge.store.feedback_path("pump1")
    runlog_path = c.app.state.edge.store.runlog_path("pump1")
    original_feedback = feedback_path.read_bytes() if feedback_path.exists() else b""
    original_runlog = runlog_path.read_bytes() if runlog_path.exists() else b""
    for endpoint, bodies in (
        (f"/api/assets/pump1/alerts/{ts_val}/ack", [None, {"ts": ts_val},
         {"ts": ts_val, "operator": ""}, {"ts": ts_val, "operator": " \n\t"}]),
        ("/api/assets/pump1/alerts/ack-all", [None, {}, {"operator": ""},
         {"operator": "  "}]),
        ("/api/alerts/ack-all", [None, {}, {"operator": ""},
         {"operator": "\n"}]),
    ):
        for body in bodies:
            kwargs = {} if body is None else {"json": body}
            response = c.post(endpoint, **kwargs)
            assert response.status_code == 400, (endpoint, body, response.text)
            assert response.json()["code"] == "ack_operator_required"
    assert all(not row["acked"] and "ack_by" not in row for row in _acked(c))
    assert _ack_rows(c) == []
    assert (feedback_path.read_bytes() if feedback_path.exists() else b"") == original_feedback
    assert (runlog_path.read_bytes() if runlog_path.exists() else b"") == original_runlog


def test_ack_allows_an_empty_note_with_an_operator(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=1)
    c = _client(tmp_path)
    ts_val = _acked(c)[0]["ts"]
    response = c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
                      json={"ts": ts_val, "note": "  ", "operator": " 张三 "})
    assert response.json()["data"]["acked"] is True
    assert _acked(c)[0]["ack_by"] == "张三"
    assert c.get("/api/assets/pump1/feedback").json()["data"] == []


def test_ack_operator_is_sanitized_server_side(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=1)
    c = _client(tmp_path)
    ts_val = _acked(c)[0]["ts"]
    hostile = " 张\x00三\n"
    c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
           json={"ts": ts_val, "operator": hostile})
    assert _acked(c)[0]["ack_by"] == "张三"
    assert _ack_rows(c)[-1]["actor"] == "hmi:张三"


def test_ack_operator_over_length_is_rejected(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=1)
    c = _client(tmp_path)
    ts_val = _acked(c)[0]["ts"]
    r = c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
               json={"ts": ts_val, "operator": "x" * 65})
    assert r.status_code == 422, "pydantic max_length=64 guards the API edge"


# --------------------------------------------------------------------------- #
# bulk ack: per-asset and fleet
# --------------------------------------------------------------------------- #
def test_bulk_ack_per_asset_signs_every_row(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=3, subject="warn")
    c = _client(tmp_path)
    r = c.post("/api/assets/pump1/alerts/ack-all",
               json={"subject": "warn", "note": "风暴已过", "operator": "李四"})
    assert r.json()["data"]["acked"] == 3
    rows = _acked(c)
    assert all(x["ack_by"] == "李四" for x in rows)
    assert _ack_rows(c)[-1]["actor"] == "hmi:李四"
    fb = c.get("/api/assets/pump1/feedback").json()["data"]
    assert any(f["note"].startswith("【李四】") and "批量确认" in f["note"] for f in fb)


def test_fleet_ack_signs_rows_and_audit(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=2, subject="warn")
    c = _client(tmp_path)
    r = c.post("/api/alerts/ack-all", json={"subject": "warn", "operator": "王五"})
    assert r.json()["data"]["acked"] == 2
    assert all(x["ack_by"] == "王五" for x in _acked(c))
    assert _ack_rows(c)[-1]["actor"] == "hmi:王五"


# --------------------------------------------------------------------------- #
# feedback endpoint
# --------------------------------------------------------------------------- #
def test_feedback_with_operator_prefixes_note_and_actor(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.post("/api/assets/pump1/feedback",
               json={"note": "阈值偏保守，可上调2度", "operator": "赵六"})
    assert r.json()["ok"] is True
    fb = c.get("/api/assets/pump1/feedback").json()["data"]
    assert fb[-1]["note"] == "【赵六】阈值偏保守，可上调2度"
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 10}).json()["data"]["rows"]
    row = next(x for x in rl if x["kind"] == "feedback")
    assert row["actor"] == "hmi:赵六"


def test_feedback_without_operator_keeps_legacy_shape(tmp_path: Path) -> None:
    c = _client(tmp_path)
    c.post("/api/assets/pump1/feedback", json={"note": "plain note"})
    fb = c.get("/api/assets/pump1/feedback").json()["data"]
    assert fb[-1]["note"] == "plain note"
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 10}).json()["data"]["rows"]
    assert next(x for x in rl if x["kind"] == "feedback")["actor"] == "hmi"