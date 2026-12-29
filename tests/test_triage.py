"""Triage card tests — unit (pure skeleton), module (API), system (hit rate).

Layering under test:
  * the deterministic skeleton (candidates / experience / vote note) is pure;
  * the API reuses the ask discipline: gate refusal never drives the model,
    provider failure degrades to the fact card, every call is audited;
  * the system path injects a KNOWN band exceedance and asserts the card's
    top candidate hits the injected metric (the eval hit-rate criterion);
  * votes land in feedback.jsonl but never masquerade as handling records
    in the learner's ledger.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from oxpecker.config.model import AssetSpec, MetricSpec
from oxpecker.qa.triage import experience_notes, triage_candidates, vote_note
from oxpecker.server.app import create_app


# --------------------------------------------------------------------------- #
# unit: deterministic skeleton
# --------------------------------------------------------------------------- #
def _asset() -> AssetSpec:
    return AssetSpec(asset_id="pump1", name="test pump", metrics=[
        MetricSpec(key="temp", unit="degC", norm_max=68, warn_max=68, crit_max=73),
        MetricSpec(key="vib", unit="mm/s", norm_max=3.0, warn_max=3.0, crit_max=4.5),
    ])


def _snap(metrics: list[dict], *, status: str = "healthy",
          level: str = "warn") -> dict:
    return {
        "asset_id": "pump1",
        "window_start": "2026-12-29T11:59:00Z",
        "window_end": "2026-12-29T12:00:00Z",
        "status": status, "overall_level": level, "trust": "full",
        "state_reason": "", "metrics": metrics,
    }


def test_candidates_critical_first_then_exceed_strength():
    snap = _snap([
        {"key": "temp", "unit": "degC", "level": "warn", "mean": 70.0, "max": 71.0},
        {"key": "vib", "unit": "mm/s", "level": "critical", "mean": 4.8, "max": 5.0},
    ], level="critical")
    cands = triage_candidates(_asset(), snap)
    assert [c["metric"] for c in cands] == ["vib", "temp"]
    assert cands[0]["band"]["crit_max"] == 4.5
    assert cands[0]["evidence"]["window_end"] == snap["window_end"]


def test_candidates_warn_ranked_by_normalized_excess():
    snap = _snap([
        {"key": "temp", "level": "warn", "mean": 69.0, "max": 69.5},   # +1.5/68
        {"key": "vib", "level": "warn", "mean": 3.9, "max": 4.2},      # +1.2/3.0
    ])
    cands = triage_candidates(_asset(), snap)
    assert [c["metric"] for c in cands] == ["vib", "temp"]


def test_candidates_capped_at_three():
    asset = AssetSpec(asset_id="a", name="a", metrics=[
        MetricSpec(key=f"m{i}", warn_max=10) for i in range(5)])
    snap = _snap([{"key": f"m{i}", "level": "warn", "mean": 11.0 + i, "max": 12.0 + i}
                  for i in range(5)])
    assert len(triage_candidates(asset, snap)) == 3


def test_candidates_data_link_when_offline_without_crossings():
    snap = _snap([], status="offline", level="info")
    snap["state_reason"] = "no samples in window"
    cands = triage_candidates(_asset(), snap)
    assert len(cands) == 1
    assert cands[0]["kind"] == "data_link"
    assert cands[0]["reason"] == "no samples in window"


def test_candidates_empty_when_healthy():
    snap = _snap([{"key": "temp", "level": "info", "mean": 60.0, "max": 62.0}],
                 level="info")
    assert triage_candidates(_asset(), snap) == []


def test_experience_same_subject_and_metric_rank_first():
    alerts = [
        {"subject": "offline", "ts": 300.0, "acked_at": 301.0,
         "ack_note": "重连了交换机", "ack_by": "李四"},
        {"subject": "warn", "ts": 100.0, "acked_at": 101.0,
         "ack_note": "temp 高，清理了冷却滤网", "ack_by": "张三"},
        {"subject": "warn", "ts": 200.0, "acked_at": 201.0,
         "ack_note": "换了轴承润滑脂"},
    ]
    notes = experience_notes(alerts, [], subject="warn", metric_keys=["temp"])
    assert notes[0]["note"] == "temp 高，清理了冷却滤网"
    assert notes[0]["source"] == "ack"
    assert notes[0]["by"] == "张三"
    assert all(n["subject"] != "offline" for n in notes[:1])


def test_experience_excludes_votes_and_caps():
    feedback = [
        {"timestamp": "2026-12-29T10:00:00+00:00", "note": "定位卡片反馈：有用",
         "kind": "triage_vote"},
        {"timestamp": "2026-12-29T11:00:00+00:00", "note": "vib 高时先查联轴器"},
    ]
    notes = experience_notes([], feedback, subject="warn", metric_keys=["vib"], limit=1)
    assert len(notes) == 1
    assert notes[0]["source"] == "feedback"
    assert "联轴器" in notes[0]["note"]


def test_experience_recency_breaks_ties():
    alerts = [
        {"subject": "warn", "ts": 100.0, "acked_at": 100.0, "ack_note": "旧处置"},
        {"subject": "warn", "ts": 200.0, "acked_at": 200.0, "ack_note": "新处置"},
    ]
    notes = experience_notes(alerts, [], subject="warn")
    assert notes[0]["note"] == "新处置"


def test_vote_note_deterministic():
    assert vote_note("useful", "warn") == "定位卡片反馈：有用（warn）"
    assert vote_note("not_useful") == "定位卡片反馈：没用"


# --------------------------------------------------------------------------- #
# module/system: real app + stub gateway
# --------------------------------------------------------------------------- #
class StubGateway:
    def __init__(self, *, fail: bool = False, content: str = "stub triage answer"):
        self.calls = 0
        self.prompts: list[str] = []
        self.blocks: list[list] = []
        self._fail = fail
        self._content = content

    async def astart(self):
        pass

    async def aclose(self):
        pass

    async def run(self, prompt, *, role=None, session_key=None, blocks=None,
                  parse_json=False, model_preset=None, attributes=None,
                  ephemeral=False):
        self.calls += 1
        self.prompts.append(prompt)
        self.blocks.append(list(blocks or []))
        from oxpecker.llm.gateway import LLMResult
        if self._fail:
            return LLMResult(content="", error="connection refused", used_provider="stub")
        return LLMResult(content=self._content, used_provider="stub", degraded=False)


def _write_config(tmp: Path) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "hmi_host": "127.0.0.1",
        "assets": [{
            "asset_id": "pump1", "name": "test pump",
            "window_s": 60, "sample_freq_s": 1.0,
            "metrics": [{
                "key": "temp", "unit": "degC", "norm_max": 68,
                "warn_max": 68, "crit_max": 73, "persist": 5,
                "min_samples": 30, "description": "bearing temp",
            }],
        }],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
        "data_freshness_s": 1800,
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _seed_snapshot(ws: Path, *, mean: float, level: str,
                   end: datetime | None = None) -> dict:
    end = end or datetime.now(UTC)
    start = end - timedelta(minutes=1)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    snap = {
        "asset_id": "pump1",
        "window_start": start.strftime(fmt), "window_end": end.strftime(fmt),
        "source": "test", "regime": "clean",
        "overall_level": level,
        "status": "healthy", "trust": "full", "coverage": 1.0,
        "expected_samples": 60, "sample_count": 60,
        "headline": "temp beyond warn band" if level != "info" else "Nominal",
        "metrics": [{"key": "temp", "unit": "degC", "n": 60, "mean": mean,
                     "min": mean - 2, "max": mean + 2, "p95": mean + 1,
                     "level": level}],
    }
    d = ws / "assets" / "pump1" / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    safe = snap["window_end"].replace(":", "-").replace("/", "-")
    (d / f"{safe}.json").write_text(json.dumps(snap), encoding="utf-8")
    return snap


def _make_client(tmp: Path, stub: StubGateway) -> TestClient:
    return TestClient(create_app(_write_config(tmp), gateway=stub))


def test_triage_refuses_without_snapshot_and_audits(tmp_path: Path):
    stub = StubGateway()
    c = _make_client(tmp_path, stub)
    r = c.post("/api/assets/pump1/triage", json={})
    body = r.json()
    assert body["ok"] is False
    assert body["error"].startswith("no_fresh_snapshot")
    assert stub.calls == 0  # gate refusal must never drive the model
    rows = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
    assert any(x["kind"] == "triage" and x["outcome"] == "gated" for x in rows)


def test_triage_unknown_asset(tmp_path: Path):
    c = _make_client(tmp_path, StubGateway())
    r = c.post("/api/assets/nope/triage", json={})
    assert r.json()["ok"] is False
    assert r.json()["code"] == "cfg_unknown_asset"


def test_triage_card_hits_injected_fault(tmp_path: Path):
    """System criterion: a KNOWN injected exceedance is the top candidate."""
    stub = StubGateway()
    c = _make_client(tmp_path, stub)
    ws = tmp_path / "ws"
    now = datetime.now(UTC)
    # history: healthy → warn → still warn (recurrence + chronic evidence)
    _seed_snapshot(ws, mean=60.0, level="info", end=now - timedelta(minutes=30))
    _seed_snapshot(ws, mean=70.0, level="warn", end=now - timedelta(minutes=10))
    _seed_snapshot(ws, mean=71.0, level="warn")
    state = c.app.state.edge
    from oxpecker.server.alerts import ingest_alert
    snap_old = state.store.read_persisted_snapshot(
        "pump1", state.store.list_snapshots("pump1", limit=2)[1].name)
    alert = ingest_alert(state, "pump1", snap_old)
    assert alert is not None
    import asyncio
    asyncio.run(_ack(state, alert["ts"]))

    r = c.post("/api/assets/pump1/triage", json={"alert_ts": alert["ts"], "lang": "zh"})
    body = r.json()
    assert body["ok"] is True
    card = body["data"]
    assert card["candidates"][0]["metric"] == "temp"       # hit the injected fault
    assert card["candidates"][0]["level"] == "warn"
    assert card["chronic"]["window_count"] == 3
    assert card["experience"][0]["note"] == "清理了冷却滤网，temp 回落"
    assert card["content"] == "stub triage answer"
    assert card["degraded"] is False
    assert card["snapshot"]["window_end"]
    assert stub.calls == 1
    # the triage output contract + chronic/experience blocks reached the model
    assert "TRIAGE CARD" in stub.prompts[0]
    sources = [getattr(b, "source", "") for b in stub.blocks[0]]
    assert any(s.startswith("chronic-facts:") for s in sources)
    assert any(s.startswith("experience:") for s in sources)
    rows = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
    assert any(x["kind"] == "triage" and x["outcome"] == "ok" for x in rows)


async def _ack(state, ts: float) -> None:
    from oxpecker.server.alerts import acknowledge
    await acknowledge(state, "pump1", ts, note="清理了冷却滤网，temp 回落", operator="张三")


def test_triage_degrades_to_fact_card_on_provider_failure(tmp_path: Path):
    stub = StubGateway(fail=True)
    c = _make_client(tmp_path, stub)
    _seed_snapshot(tmp_path / "ws", mean=71.0, level="warn")
    r = c.post("/api/assets/pump1/triage", json={})
    body = r.json()
    assert body["ok"] is True                     # facts remain usable
    card = body["data"]
    assert card["degraded"] is True
    assert card["candidates"][0]["metric"] == "temp"
    assert card["content"]                        # deterministic degraded note
    assert stub.calls == 1
    rows = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
    assert any(x["kind"] == "triage" and x["outcome"] == "degraded" for x in rows)


def test_triage_lang_en_reaches_prompt(tmp_path: Path):
    stub = StubGateway()
    c = _make_client(tmp_path, stub)
    _seed_snapshot(tmp_path / "ws", mean=71.0, level="warn")
    r = c.post("/api/assets/pump1/triage", json={"lang": "en"})
    assert r.json()["ok"] is True
    assert "English" in stub.prompts[0]


def test_triage_vote_lands_but_not_in_handling_ledger(tmp_path: Path):
    stub = StubGateway()
    c = _make_client(tmp_path, stub)
    _seed_snapshot(tmp_path / "ws", mean=71.0, level="warn")
    state = c.app.state.edge
    from oxpecker.server.alerts import ingest_alert
    snap = state.store.latest_snapshot("pump1")
    alert = ingest_alert(state, "pump1", snap)
    r = c.post("/api/assets/pump1/triage/vote",
               json={"verdict": "useful", "alert_ts": alert["ts"], "operator": "张三"})
    assert r.json()["ok"] is True
    rows = state.store.read_feedback("pump1")
    vote = rows[-1]
    assert vote["kind"] == "triage_vote"
    assert vote["verdict"] == "useful"
    assert vote["subject"] == "warn"
    assert vote["note"] == "定位卡片反馈：有用（warn）"
    # the learner must NOT treat the vote as an operator handling record
    pending, _ = state.learner._pending_feedback("pump1")
    assert all(x.get("kind") != "triage_vote" for x in pending)
    assert state.learner._ledger_rows("pump1") == []
    # audit
    rl = c.get("/api/assets/pump1/runlog").json()["data"]["rows"]
    assert any(x["kind"] == "triage_vote" and x["actor"] == "hmi:张三" for x in rl)


def test_triage_vote_zero_burden_without_signature(tmp_path: Path):
    c = _make_client(tmp_path, StubGateway())
    r = c.post("/api/assets/pump1/triage/vote", json={"verdict": "not_useful"})
    assert r.json()["ok"] is True
    rows = c.app.state.edge.store.read_feedback("pump1")
    assert rows[-1]["note"] == "定位卡片反馈：没用"


def test_triage_vote_rejects_unknown_verdict(tmp_path: Path):
    c = _make_client(tmp_path, StubGateway())
    r = c.post("/api/assets/pump1/triage/vote", json={"verdict": "maybe"})
    assert r.status_code == 422


def test_qa_regression_unaffected_by_triage_params(tmp_path: Path):
    stub = StubGateway(content="qa answer")
    c = _make_client(tmp_path, stub)
    _seed_snapshot(tmp_path / "ws", mean=60.0, level="info")
    r = c.post("/api/assets/pump1/ask", json={"question": "现在状态如何？"})
    assert r.json()["ok"] is True
    assert r.json()["data"]["content"] == "qa answer"
    # plain QA keeps its own system prompt (no triage contract leak)
    assert "TRIAGE CARD" not in stub.prompts[0]


# --------------------------------------------------------------------------- #
# chronic retrieval: TIME SPAN + row cap + filename stamp parsing
# --------------------------------------------------------------------------- #
def test_stamp_epoch_parses_base_and_collision_names():
    from oxpecker.qa.triage import _stamp_epoch
    base = _stamp_epoch("2026-12-29T12-00-00+00-00.json")
    coll = _stamp_epoch("2026-12-29T12-00-00+00-00-120001123456.json")
    assert base is not None and base == coll   # collision suffix ignored
    assert _stamp_epoch("garbage.json") is None


def test_chronic_files_span_filter_and_cap():
    from oxpecker.qa.triage import _chronic_files
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC).timestamp()

    def f(age_days: float) -> Path:
        stamp = datetime.fromtimestamp(now - age_days * 86400, UTC)
        return Path(stamp.strftime("%Y-%m-%dT%H-%M-%S+00-00") + ".json")

    files = [f(0), f(1), f(6.9), f(7.1), f(30)]   # newest-first
    kept = _chronic_files(files, span_days=7.0, cap=500, now=now)
    assert kept == files[:3]                       # 7.1d/30d filtered by NAME
    capped = _chronic_files(files, span_days=7.0, cap=2, now=now)
    assert capped == files[:2]                     # cap keeps the NEWEST rows
    off = _chronic_files(files, span_days=0.0, cap=500, now=now)
    assert off == files                            # 0 = span filter off
    odd = Path("legacy-name.json")
    assert odd in _chronic_files([odd, f(30)], span_days=7.0, cap=500, now=now)


def test_triage_chronic_spans_days_not_row_count(tmp_path: Path):
    """System criterion: at a DENSE cadence the card's drift still spans DAYS.

    6 days of 2-minute windows (4320 rows — well past the read cap): the old
    48-row retrieval saw ~1.6 hours ("multi-day drift" was minutes); the
    span retrieval + even thinning must keep the multi-day span, and the
    hourly aggregation must bound the fitted points.
    """
    stub = StubGateway()
    c = _make_client(tmp_path, stub)
    ws = tmp_path / "ws"
    now = datetime.now(UTC)
    n, step = 4320, 120                            # 6 days @ 2 min
    for i in range(n):
        end = now - timedelta(seconds=step * (n - 1 - i))
        mean = 50.0 + 21.0 * i / (n - 1)           # 50 → 71, crosses warn late
        level = "warn" if mean > 68 else "info"
        _seed_snapshot(ws, mean=round(mean, 3), level=level, end=end)
    r = c.post("/api/assets/pump1/triage", json={"lang": "zh"}).json()
    assert r["ok"] is True, r
    chronic = r["data"]["chronic"]
    assert chronic["span_days"] >= 5.5             # DAYS, not 0.02
    assert chronic["window_count"] <= 500          # read cap honored
    d = next(x for x in chronic["drifts"] if x["metric"] == "temp")
    assert d["direction"] == "rising"
    assert d["span_days"] >= 5.5
    assert d["windows"] <= 160                     # hourly aggregation bound


def test_triage_chronic_span_config_bounds_lookback(tmp_path: Path):
    """chronic_span_days is a real config knob: a 1-day span drops old rows."""
    stub = StubGateway()
    cfg_path = _write_config(tmp_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["chronic_span_days"] = 1
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    c = TestClient(create_app(cfg_path, gateway=stub))
    ws = tmp_path / "ws"
    now = datetime.now(UTC)
    for days in (5, 3):                            # outside the 1-day span
        _seed_snapshot(ws, mean=50.0, level="info", end=now - timedelta(days=days))
    for hours in (5, 4, 3, 2):                     # inside
        _seed_snapshot(ws, mean=69.0 + hours * 0.1, level="warn",
                       end=now - timedelta(hours=hours))
    _seed_snapshot(ws, mean=71.0, level="warn")
    r = c.post("/api/assets/pump1/triage", json={}).json()
    assert r["ok"] is True, r
    chronic = r["data"]["chronic"]
    assert chronic["window_count"] == 5            # 2 old rows filtered by name
    assert chronic["span_days"] < 1