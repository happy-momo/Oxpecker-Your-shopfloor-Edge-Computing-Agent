"""E2E: operator feedback → learn → knowledge page (HTTP level).

The weld-line simulation test (2026-12-19) initially reported "feedback does
not reach MEMORY.md" — that was a test-timing artifact (/learn returns a task
token immediately and the feedback was recorded 16 s AFTER the learn pass had
finished), but no test covered the full chain, so the gap was real in test
coverage terms. This file pins it: feedback recorded BEFORE a learn call must
land deterministically in the knowledge page's 运维反馈记录 section, even when
the model pass fails or is rejected, and must not duplicate on a second pass.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient


def _write_config(tmp: Path) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "hmi_host": "127.0.0.1",
        "learn_gate": "soft",
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "sample_freq_s": 1.0,
                    "metrics": [{"key": "temp", "unit": "degC",
                                 "warn_max": 68, "crit_max": 73,
                                 "persist": 5}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


class _Stub:
    """Gateway returning an empty rewrite — the deterministic ledger fallback
    must land the feedback regardless of what the model pass produces."""

    async def astart(self):
        pass

    async def aclose(self):
        pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="", used_provider="stub", degraded=False)


def _client(tmp: Path) -> TestClient:
    from oxpecker.server.app import create_app
    return TestClient(create_app(_write_config(tmp), gateway=_Stub()))


_NOTE = "振动超标其实是安装底座松动，不是减速器磨损"


def _wait_for_knowledge(c: TestClient, *, deadline_s: float = 30.0) -> str:
    """Poll /knowledge until the learn task lands memory_md (learn returns a
    task token immediately — MA4 — so ok=true on /learn means queued only)."""
    deadline = time.time() + deadline_s
    last = ""
    while time.time() < deadline:
        data = c.get("/api/assets/pump1/knowledge").json()["data"]
        last = data.get("memory_md") or ""
        if last.strip():
            return last
        time.sleep(0.2)
    return last


def test_feedback_reaches_knowledge_via_learn(tmp_path: Path) -> None:
    c = _client(tmp_path)
    # 1. record the corrective note BEFORE the learn pass — the learner reads
    #    the ledger when the pass STARTS, so ordering here is what matters
    r = c.post("/api/assets/pump1/feedback", json={"note": _NOTE})
    assert r.json()["ok"] is True
    # 2. trigger learn; ok=true only means queued (task token, MA4)
    r = c.post("/api/assets/pump1/learn")
    assert r.json()["ok"] is True
    assert r.json()["data"]["token"]
    # 3. wait for the background pass to land the ledger section
    mem = _wait_for_knowledge(c)
    assert "## 运维反馈记录" in mem, "deterministic ledger section must exist"
    assert _NOTE in mem, "the corrective note must land verbatim"
    # audited as the deterministic ledger write (or a full learn ok — either
    # way a learn-kind row must exist)
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 20}).json()["data"]["rows"]
    assert any(e["kind"] == "learn" for e in rl)


def test_feedback_learn_is_idempotent(tmp_path: Path) -> None:
    c = _client(tmp_path)
    c.post("/api/assets/pump1/feedback", json={"note": _NOTE})
    c.post("/api/assets/pump1/learn")
    mem = _wait_for_knowledge(c)
    assert mem.count(_NOTE) == 1
    # second pass with no new feedback must not duplicate the entry
    c.post("/api/assets/pump1/learn")
    deadline = time.time() + 15.0
    while time.time() < deadline:
        rl = c.get("/api/assets/pump1/runlog", params={"limit": 20}).json()["data"]["rows"]
        learn_rows = [e for e in rl if e["kind"] == "learn"]
        if len(learn_rows) >= 2:
            break
        time.sleep(0.2)
    mem2 = c.get("/api/assets/pump1/knowledge").json()["data"]["memory_md"]
    assert mem2.count(_NOTE) == 1, "a second learn must not duplicate the note"
