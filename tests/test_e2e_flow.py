"""End-to-end business-flow tests (0.4.4, migrated to real OPC UA in 0.10.0).

These walk the FULL pipeline the way a plant shift actually uses it, against
the real HTTP surface with the REAL press-line OPC UA simulator (session
fixture) and the real analysis engine — no mocked analytics:

  Flow 1  collect→analyze→alert→ack(note)→feedback→audit
          a robot servo overheat (injected through the writable LineControl
          node) produces a real critical snapshot, a real alert, the
          operator's handling note lands in the feedback ledger and the
          audit runlog, and a re-run does NOT re-alert while the ack is
          active (dedup).
  Flow 2  QA gate: no data → deterministic refusal, model untouched;
          with a fresh snapshot → answer returned with snapshot provenance.
  Flow 3  threshold PATCH → next analysis honors the new band → audited.
  Flow 4  dead PLC segment: a source pointing at an unlistened endpoint →
          consecutive empty windows → OFFLINE status → data-fault alert →
          fleet stats reflect the MTTA/alerts.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, UTC
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from fastapi.testclient import TestClient  # noqa: E402

from oxpecker.config.model import AdviserConfig, AssetSpec, MetricSpec, SourceKind, SourceSpec  # noqa: E402
from oxpecker.core.asset_store import AssetStore  # noqa: E402
from oxpecker.core.scheduler import Supervisor  # noqa: E402
from oxpecker.ingest import create_source  # noqa: E402
from simulation.pressline.server import control_node_id  # noqa: E402


def _node_map() -> dict[str, str]:
    """pump1 aliases the OP60 unload robot: temp=servo temp, vibration=arm."""
    from conftest import device_node_map
    dev = device_node_map("robot_out")
    return {"temp": dev["temp"], "vibration": dev["vibration"]}


def _metrics() -> list[dict]:
    # persist=2 over the device's 1 s re-stamp cadence: a 2.5 s window carries
    # ~3 unique samples — enough for the overheat step to persist as critical
    return [{"key": "temp", "unit": "degC", "warn_max": 68,
             "crit_max": 73, "persist": 2},
            {"key": "vibration", "unit": "mm/s", "warn_max": 7.1,
             "crit_max": 9.0, "persist": 2}]


def _config(tmp: Path, endpoint: str) -> dict:
    return {
        "workspace": str(tmp / "ws"),
        # loopback bind: keeps the no-PIN loopback write exemption (0.8.8 P0-3)
        "hmi_host": "127.0.0.1",
        "data_freshness_s": 300,
        "assets": [{
            "asset_id": "pump1", "name": "Unload Robot", "kind": "robot",
            # 5 s analysis window @ 1 Hz matches the robot's 1 s device tick:
            # a short warm-up fills it past the 0.8 read-gate coverage bar
            "window_s": 5, "sample_freq_s": 1.0,
            "metrics": _metrics(),
        }],
        "sources": [{
            "kind": "opcua", "asset_id": "pump1", "url": endpoint,
            "poll_interval_s": 0.2, "params": {"node_map": _node_map()},
        }],
    }


class _StubGateway:
    async def astart(self): pass
    async def aclose(self): pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub interpretation", used_provider="stub",
                         degraded=False)


def _client(tmp: Path, cfg: dict) -> TestClient:
    from oxpecker.server.app import create_app

    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return TestClient(create_app(p, gateway=_StubGateway()))


def _supervisor(tmp: Path, endpoint: str) -> tuple[Supervisor, AssetSpec]:
    """A Supervisor wired against the SAME workspace as the HTTP config."""
    ws = tmp / "ws"
    asset = AssetSpec(
        asset_id="pump1", name="Unload Robot", kind="robot", window_s=5,
        sample_freq_s=1.0,
        metrics=[MetricSpec(key="temp", unit="degC", warn_max=68, crit_max=73,
                            persist=2),
                 MetricSpec(key="vibration", unit="mm/s", warn_max=7.1,
                            crit_max=9.0, persist=2)],
    )
    config = AdviserConfig(workspace=ws, assets=[asset],
                           sources=[SourceSpec(kind=SourceKind.OPCUA,
                                               asset_id="pump1", url=endpoint,
                                               poll_interval_s=0.2,
                                               params={"node_map": _node_map()})])
    store = AssetStore(ws)
    sup = Supervisor(config=config, store=store,  # type: ignore[arg-type]
                     gateway=_StubGateway(), report_gen=None,  # type: ignore[arg-type]
                     learner=type("_L", (), {"buffer_snapshot": lambda *a, **k: None})())
    return sup, asset


def _spec(endpoint: str) -> SourceSpec:
    return SourceSpec(kind=SourceKind.OPCUA, asset_id="pump1", url=endpoint,
                      poll_interval_s=0.2, params={"node_map": _node_map()})


async def _warm_source(endpoint: str):
    """A connected source whose poll loop is already accumulating samples.

    run_once pulls [now-60s, now) — the deployed shape: the scheduler's source
    has been polling for a while BEFORE the analysis tick. A fresh source
    would see an empty buffer at tick time (the old simulator returned rows
    synchronously; a real connector cannot). MUST be created inside the same
    event loop that later pulls/closes it — the poll task is loop-bound.
    """
    src = create_source(_spec(endpoint))
    now = datetime.now(UTC)
    await src.pull(now - timedelta(seconds=1), now + timedelta(seconds=1))
    return src


async def _drain(src) -> None:
    """Consume the post-run accumulation so the NEXT run_once window is fresh."""
    end = datetime.now(UTC) + timedelta(seconds=1)
    await src.pull(end - timedelta(seconds=120), end)


def _snapshot_via_pipeline(sup: Supervisor, asset: AssetSpec,
                           endpoint: str) -> dict:
    """One real collect→analyze→archive round against the live simulator."""
    async def run():
        src = await _warm_source(endpoint)
        try:
            await asyncio.sleep(4.5)   # ~5 unique device stamps ≈ full 5 s window
            snap = await sup.run_once(asset, src)
            await _drain(src)
            return snap
        finally:
            await src.aclose()
    return asyncio.run(run())


def _inject_overheat(sim, on: bool) -> None:
    """Drive the REAL writable LineControl nodes (the HMI-side fault path)."""
    if on:
        sim.ua_write(control_node_id("InjectAsset"), "robot_out")
        sim.ua_write(control_node_id("InjectFault"), 301)
    else:
        sim.ua_write(control_node_id("ClearFaults"), 1)
    # _watch_control polls at 0.5 s — let it apply before the next window
    import time
    time.sleep(1.0)


# --------------------------------------------------------------------------- #
# Flow 1: collect→analyze→alert→ack(note)→feedback→audit + dedup
# --------------------------------------------------------------------------- #
def test_flow_collect_alert_ack_feedback_audit(tmp_path: Path,
                                               pressline_server) -> None:
    tmp = tmp_path
    cfg = _config(tmp, pressline_server.endpoint)
    c = _client(tmp, cfg)
    sup, asset = _supervisor(tmp, pressline_server.endpoint)

    _inject_overheat(pressline_server, on=True)
    try:
        # 1. a real overheat window through the real engine → critical snapshot
        snap = _snapshot_via_pipeline(sup, asset, pressline_server.endpoint)
        assert snap["asset_id"] == "pump1"
        assert snap["sample_count"] > 0
        assert snap["status"] in ("healthy", "partial")
        # servo temp ≈94℃ above crit_max=73 → critical level
        assert snap["overall_level"] == "critical", snap["headline"]

        # 2. the alert loop derives + persists one critical alert
        from oxpecker.server.alerts import publish_alert
        state = c.app.state.edge
        asyncio.run(publish_alert(state, "pump1", snap))
        alerts = c.get("/api/assets/pump1/alerts").json()["data"]
        assert len(alerts) == 1 and alerts[0]["subject"] == "critical"

        # 3. run the same snapshot again → dedup holds (one active critical alert)
        asyncio.run(publish_alert(state, "pump1", snap))
        assert len(c.get("/api/assets/pump1/alerts").json()["data"]) == 1

        # 4. operator acks WITH a handling note
        ts_val = alerts[0]["ts"]
        r = c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
                   json={"ts": ts_val, "operator": "E2E Operator",
                         "note": "更换轴承后振动恢复正常"})
        assert r.json()["data"]["acked"] is True

        # 5. the note reached the feedback ledger (learn-loop raw material)…
        fb = c.get("/api/assets/pump1/feedback").json()["data"]
        assert any("告警处理" in f["note"] and "轴承" in f["note"] for f in fb)
        # …and the ack is audited with actor + elapsed
        rl = c.get("/api/assets/pump1/runlog", params={"limit": 50}).json()["data"]["rows"]
        ack_rows = [e for e in rl if e["kind"] == "ack"]
        assert ack_rows and ack_rows[0]["outcome"] == "ok"

        # 6. a NEW critical alert may now fire (ack freed the dedup key)…
        snap2 = _snapshot_via_pipeline(sup, asset, pressline_server.endpoint)
        asyncio.run(publish_alert(state, "pump1", snap2))
        fresh = [a for a in c.get("/api/assets/pump1/alerts").json()["data"]
                 if a["subject"] == "critical"]
        assert len(fresh) == 1, "after ack, a new critical must alert exactly once"
    finally:
        _inject_overheat(pressline_server, on=False)


# --------------------------------------------------------------------------- #
# Flow 2: QA gate — refusal without data, provenance with data
# --------------------------------------------------------------------------- #
def test_flow_qa_gate_then_answer_with_provenance(tmp_path: Path,
                                                  pressline_server) -> None:
    tmp = tmp_path
    cfg = _config(tmp, pressline_server.endpoint)
    c = _client(tmp, cfg)
    state = c.app.state.edge
    asset = state.config.asset("pump1")

    # cold workspace → deterministic refusal, model untouched
    r = c.post("/api/assets/pump1/ask", json={"question": "当前状态如何？"}).json()
    assert r["ok"] is False
    assert r["error"].startswith("no_fresh_snapshot")
    # refusal is audited
    rl = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
    assert any(e["kind"] == "qa" and e["outcome"] == "gated" for e in rl)

    # seed a fresh snapshot via the app's real pipeline → answer with provenance
    async def seed():
        src = await _warm_source(pressline_server.endpoint)
        try:
            await asyncio.sleep(4.5)
            return await state.supervisor.run_once(asset, src)
        finally:
            await src.aclose()
    snap = asyncio.run(seed())
    assert snap["sample_count"] > 0
    r = c.post("/api/assets/pump1/ask", json={"question": "当前状态如何？"}).json()
    assert r["ok"] is True
    assert r["data"]["content"]
    # the answer carries the snapshot it was built from — the badge truth
    assert r["data"]["snapshot"]["window_end"] == snap["window_end"]
    assert r["data"]["snapshot"]["trust"] == snap["trust"]

    # allow_stale path: ONLY stale data on disk + allow → answered (not refused)
    stale_end = (datetime.now(UTC) - timedelta(hours=2)).isoformat(
        timespec="seconds")
    state.store.save_snapshot("pump1", {"asset_id": "pump1", "window_end": stale_end,
                                        "status": "healthy", "trust": "full",
                                        "overall_level": "info", "sample_count": 30,
                                        "coverage": 1.0, "metrics": []})
    # the stale snapshot is now the ONLY one the gate can pick (fresh one was
    # saved earlier — prune everything newer to simulate a long outage)
    for f in list(state.store.list_snapshots("pump1", limit=100)):
        if json.loads(f.read_text(encoding="utf-8")).get("window_end") != stale_end:
            f.unlink()
    r = c.post("/api/assets/pump1/ask",
               json={"question": "历史状态？", "allow_stale": True}).json()
    assert r["ok"] is True
    assert r["data"]["snapshot"]["window_end"] == stale_end
    # the override surfaces as a degraded answer (never a full-trust verdict)
    assert r["data"]["degraded"] is True
    assert "[confidence: low" in r["data"]["content"]
    # strict default still refuses the same workspace
    r2 = c.post("/api/assets/pump1/ask", json={"question": "历史状态？"}).json()
    assert r2["ok"] is False and r2["error"].startswith("no_fresh_snapshot")


# --------------------------------------------------------------------------- #
# Flow 3: threshold PATCH → next analysis honors the new band → audited
# --------------------------------------------------------------------------- #
def test_flow_threshold_edit_changes_verdict(tmp_path: Path,
                                             pressline_server) -> None:
    tmp = tmp_path
    cfg = _config(tmp, pressline_server.endpoint)
    c = _client(tmp, cfg)
    state = c.app.state.edge
    asset = state.config.asset("pump1")

    _inject_overheat(pressline_server, on=True)
    try:
        async def run():
            src = await _warm_source(pressline_server.endpoint)
            try:
                await asyncio.sleep(4.5)
                first = await state.supervisor.run_once(asset, src)
                assert first["overall_level"] == "critical"  # temp above 73

                # raise crit_max above the overheat step → same data, no critical
                r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                            json={"warn_max": 150, "crit_max": 200}).json()
                assert r["ok"] is True and "crit_max" in r["data"]["changed"]
                # the edit landed on the LIVE spec the next analysis reads
                await _drain(src)
                await asyncio.sleep(4.5)
                second = await state.supervisor.run_once(asset, src)
                await _drain(src)
                return second
            finally:
                await src.aclose()
        snap2 = asyncio.run(run())
        assert snap2["overall_level"] != "critical"
    finally:
        _inject_overheat(pressline_server, on=False)

    # audited with from→to
    rl = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
    row = next(e for e in rl if e["kind"] == "threshold_edit")
    assert "crit_max" in row["reason"]


# --------------------------------------------------------------------------- #
# Flow 4: disconnection → OFFLINE → data-fault alert → stats
# --------------------------------------------------------------------------- #
def test_flow_offline_alert_and_stats(tmp_path: Path, dead_opcua_url) -> None:
    tmp = tmp_path
    # a REAL dead segment: valid OPC UA endpoint, nothing listening
    cfg = _config(tmp, dead_opcua_url)
    c = _client(tmp, cfg)
    sup, asset = _supervisor(tmp, dead_opcua_url)

    state = c.app.state.edge
    from oxpecker.server.alerts import publish_alert

    # 4 consecutive failed pulls (max_empty_windows default 3) → OFFLINE
    async def four_rounds():
        src = create_source(_spec(dead_opcua_url))
        # fast-fail the connect wait: this test wants the empty-window path,
        # not four full 10 s connection timeouts
        src._timeout_s = 1.0
        statuses = []
        try:
            for _ in range(4):
                snap = await sup.run_once(asset, src)
                statuses.append(snap["status"])
                await publish_alert(state, "pump1", snap)
        finally:
            await src.aclose()
        return statuses
    statuses = asyncio.run(four_rounds())
    assert statuses[-1] == "offline"
    # the offline data-fault produced exactly one alert
    alerts = c.get("/api/assets/pump1/alerts").json()["data"]
    assert len(alerts) == 1 and alerts[0]["subject"] == "offline"

    # operator acknowledges → MTTA shows up in /api/stats
    ts_val = alerts[0]["ts"]
    c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
           json={"ts": ts_val, "operator": "E2E Operator",
                 "note": "网线松动已插回"})
    stats = c.get("/api/stats").json()["data"]
    assert stats["alerts"]["unacked"] == 0
    assert stats["alerts"]["mtta_s"] is not None
    a = next(x for x in stats["assets"] if x["asset_id"] == "pump1")
    assert a["alert_count"] == 1
    # the offline windows were archived (audit trail of the outage)
    assert a["snapshot_count"] >= 4


# --------------------------------------------------------------------------- #
# Flow 5: triage card — inject a KNOWN fault → collect → alert → card hits it,
#         ack note becomes experience, vote lands (zero-burden loop)
# --------------------------------------------------------------------------- #
def test_flow_triage_card_hits_injected_fault_and_loops_experience(
        tmp_path: Path, pressline_server) -> None:
    cfg = _config(tmp_path, pressline_server.endpoint)
    c = _client(tmp_path, cfg)
    state = c.app.state.edge
    asset = state.config.asset("pump1")

    _inject_overheat(pressline_server, on=True)
    try:
        # 1. a real overheat window through the real engine → critical snapshot
        async def seed():
            src = await _warm_source(pressline_server.endpoint)
            try:
                await asyncio.sleep(4.5)
                return await state.supervisor.run_once(asset, src)
            finally:
                await src.aclose()
        snap = asyncio.run(seed())
        assert snap["overall_level"] == "critical", snap["headline"]

        # 2. the alert loop derives + persists one critical alert
        from oxpecker.server.alerts import publish_alert
        asyncio.run(publish_alert(state, "pump1", snap))
        alerts = c.get("/api/assets/pump1/alerts").json()["data"]
        assert len(alerts) == 1 and alerts[0]["subject"] == "critical"
        ts_val = alerts[0]["ts"]

        # 3. the triage card's TOP candidate is the injected fault metric (temp)
        r = c.post("/api/assets/pump1/triage",
                   json={"alert_ts": ts_val, "lang": "zh"}).json()
        assert r["ok"] is True, r
        card = r["data"]
        assert card["candidates"], "a critical window must yield candidates"
        assert card["candidates"][0]["metric"] == "temp"
        assert card["candidates"][0]["level"] == "critical"
        assert card["subject"] == "critical"
        assert card["chronic"]["window_count"] >= 1
        assert card["content"] == "stub interpretation"
        assert card["degraded"] is False
        assert card["snapshot"]["window_end"] == snap["window_end"]
        # the card is audited
        rl = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
        assert any(e["kind"] == "triage" and e["outcome"] == "ok" for e in rl)

        # 4. operator acks WITH a handling note naming the metric…
        c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
               json={"ts": ts_val, "operator": "E2E Operator",
                     "note": "temp 过高，清理了伺服冷却滤网"})
        # …and a NEW critical alert fires (ack freed the dedup key)
        snap2 = asyncio.run(seed())
        asyncio.run(publish_alert(state, "pump1", snap2))
        fresh = [a for a in c.get("/api/assets/pump1/alerts").json()["data"]
                 if not a["acked"]]
        assert len(fresh) == 1
        new_ts = fresh[0]["ts"]

        # 5. re-triage: the past handling note now surfaces as experience
        r2 = c.post("/api/assets/pump1/triage",
                    json={"alert_ts": new_ts, "lang": "zh"}).json()
        assert r2["ok"] is True
        exp = r2["data"]["experience"]
        assert any("冷却滤网" in x["note"] and x["source"] == "ack" for x in exp)

        # 6. zero-burden vote lands in feedback but NOT in the handling ledger
        rv = c.post("/api/assets/pump1/triage/vote",
                    json={"verdict": "useful", "alert_ts": new_ts,
                          "operator": "E2E Operator"}).json()
        assert rv["ok"] is True
        fb = state.store.read_feedback("pump1")
        assert any(f.get("kind") == "triage_vote" and f["verdict"] == "useful"
                   for f in fb)
        pending, _ = state.learner._pending_feedback("pump1")
        assert all(x.get("kind") != "triage_vote" for x in pending)
    finally:
        _inject_overheat(pressline_server, on=False)