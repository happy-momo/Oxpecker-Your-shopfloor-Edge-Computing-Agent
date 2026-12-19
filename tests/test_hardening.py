"""0.8.8 hardening batch — P0-1 LFI / P0-2 eval wiring / P0-3 write policy /
M-1 retention / M-2 runlog_enabled / M-3 dead poll_interval validation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.core.asset_store import AssetStore  # noqa: E402


def _store(tmp: Path) -> AssetStore:
    return AssetStore(tmp / "ws")


def _cfg_file(tmp: Path, *, eval_cron: str = "0 4 * * *") -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "eval_cron": eval_cron,
        "assets": [{
            "asset_id": "pump1", "name": "p", "window_s": 60,
            "sample_freq_s": 1.0,
            "metrics": [{"key": "temp", "unit": "degC", "norm_max": 68,
                         "persist": 5}],
        }],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


# --------------------------------------------------------------------- #
# P0-1: read_persisted_snapshot must never escape the snapshots dir
# --------------------------------------------------------------------- #
def test_snapshot_read_rejects_absolute_path(tmp_path: Path) -> None:
    store = _store(tmp_path)
    secret = tmp_path / "secret.json"
    secret.write_text('{"hmi_pin": "123456"}', encoding="utf-8")
    assert store.read_persisted_snapshot("pump1", str(secret)) is None


def test_snapshot_read_rejects_nested_relative_path(tmp_path: Path) -> None:
    store = _store(tmp_path)
    nested = tmp_path / "ws"
    nested.mkdir(parents=True)
    (nested / "leak.json").write_text('{"leak": true}', encoding="utf-8")
    # "../../leak.json" previously resolved outside via .. segments
    assert store.read_persisted_snapshot("pump1", "../../leak.json") is None


def test_snapshot_read_still_works_for_real_snapshots(tmp_path: Path) -> None:
    store = _store(tmp_path)
    p = store.snapshots_dir("pump1") / "2026-12-10T00-00-00Z.json"
    p.write_text('{"status": "healthy"}', encoding="utf-8")
    snap = store.read_persisted_snapshot("pump1", "2026-12-10T00-00-00Z.json")
    assert snap is not None and snap["status"] == "healthy"
    # full-path form (as returned by list_snapshots) also still works
    snap2 = store.read_persisted_snapshot("pump1", str(p))
    assert snap2 is not None and snap2["status"] == "healthy"


# --------------------------------------------------------------------- #
# P0-2: single service-graph factory, eval wired in EVERY entrypoint
# --------------------------------------------------------------------- #
def test_service_graph_wires_eval_engine(tmp_path: Path) -> None:
    from oxpecker.eval.engine import EvalEngine
    from oxpecker.graph import build_service_graph
    from oxpecker.config import load_config

    cfg = load_config(_cfg_file(tmp_path))
    g = build_service_graph(cfg)
    assert isinstance(g.eval_engine, EvalEngine)
    assert g.supervisor.eval_engine is g.eval_engine  # wired, not dropped


def test_service_graph_shares_one_qa_instance(tmp_path: Path) -> None:
    from oxpecker.graph import build_service_graph
    from oxpecker.config import load_config

    cfg = load_config(_cfg_file(tmp_path))
    g = build_service_graph(cfg)
    assert g.supervisor.qa is g.qa  # run_monitor reuses the graph's engine


def test_service_graph_accepts_injected_store_and_gateway(tmp_path: Path) -> None:
    from oxpecker.graph import build_service_graph
    from oxpecker.config import load_config
    from oxpecker.core.asset_store import AssetStore

    cfg = load_config(_cfg_file(tmp_path))
    store = AssetStore(tmp_path / "ws")
    stub = object()
    g = build_service_graph(cfg, store=store, gateway=stub)
    assert g.store is store
    assert g.gateway is stub


# --------------------------------------------------------------------- #
# P0-2b: the WEB entrypoint must wire eval (the regression that started
# this) and the CLI must not rebuild its supervisor per call.
# --------------------------------------------------------------------- #
def test_build_state_wires_eval_engine(tmp_path: Path) -> None:
    from oxpecker.server.deps import build_state

    state = build_state(_cfg_file(tmp_path))
    assert state.supervisor.eval_engine is not None
    assert state.supervisor.eval_engine is state.eval_engine


def test_cli_build_reuses_one_supervisor(tmp_path: Path) -> None:
    from oxpecker import cli

    c = cli._build(_cfg_file(tmp_path))
    assert c.supervisor is cli._supervisor(c)
    assert c.supervisor.eval_engine is c.eval_engine


# --------------------------------------------------------------------- #
# P0-3: no-PIN write protection must know the bind address
# --------------------------------------------------------------------- #
def _write_cfg_file(tmp: Path, *, hmi_host: str | None) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "assets": [{
            "asset_id": "pump1", "name": "p", "window_s": 60,
            "sample_freq_s": 1.0,
            "metrics": [{"key": "temp", "unit": "degC", "norm_max": 68,
                         "persist": 5}],
        }],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    if hmi_host is not None:
        cfg["hmi_host"] = hmi_host
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _no_pin_client(tmp_path: Path, *, hmi_host: str | None, demo: bool = False):
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app
    cfg = _write_cfg_file(tmp_path, hmi_host=hmi_host)
    if demo:
        d = json.loads(cfg.read_text(encoding="utf-8"))
        d["demo"] = True
        cfg.write_text(json.dumps(d), encoding="utf-8")
    return TestClient(create_app(cfg))


def test_no_pin_open_bind_refuses_remote_writes(tmp_path: Path) -> None:
    # bind 0.0.0.0 + no PIN: loopback-origin writes are NOT trustworthy
    # (a co-located reverse proxy presents exactly this face)
    client = _no_pin_client(tmp_path, hmi_host="0.0.0.0")
    r = client.post("/api/assets/pump1/feedback", json={"note": "x"})
    assert r.status_code == 403


def test_no_pin_default_bind_is_open_bind(tmp_path: Path) -> None:
    # hmi_host defaults to 0.0.0.0 — an explicit key is NOT required for
    # the write guard to engage (configs that predate the field get the
    # tightened policy too; demo configs keep their exemption).
    client = _no_pin_client(tmp_path, hmi_host=None)
    r = client.post("/api/assets/pump1/feedback", json={"note": "x"})
    assert r.status_code == 403


def test_no_pin_loopback_bind_allows_local_writes(tmp_path: Path) -> None:
    client = _no_pin_client(tmp_path, hmi_host="127.0.0.1")
    r = client.post("/api/assets/pump1/feedback", json={"note": "x"})
    assert r.status_code == 200


def test_demo_open_bind_keeps_local_write_exemption(tmp_path: Path) -> None:
    client = _no_pin_client(tmp_path, hmi_host="0.0.0.0", demo=True)
    r = client.post("/api/assets/pump1/feedback", json={"note": "x"})
    assert r.status_code == 200


def test_allow_open_hmi_restores_writes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OXPECKER_ALLOW_OPEN_HMI", "1")
    client = _no_pin_client(tmp_path, hmi_host="0.0.0.0")
    r = client.post("/api/assets/pump1/feedback", json={"note": "x"})
    assert r.status_code == 200


# --------------------------------------------------------------------- #
# M-2: runlog_enabled=false must actually stop the audit ledger
# --------------------------------------------------------------------- #
def test_runlog_disabled_stops_writes(tmp_path: Path) -> None:
    from oxpecker.core.runlog import log_run_event

    store = _store(tmp_path)
    store.runlog_enabled = False
    log_run_event(store, "pump1", "run_once", "ok", reason="x")
    assert not store.runlog_path("pump1").exists()


def test_runlog_enabled_default_writes(tmp_path: Path) -> None:
    from oxpecker.core.runlog import log_run_event

    store = _store(tmp_path)
    log_run_event(store, "pump1", "run_once", "ok", reason="x")
    assert store.runlog_path("pump1").exists()


def test_graph_propagates_runlog_flag(tmp_path: Path) -> None:
    from oxpecker.graph import build_service_graph
    from oxpecker.config import load_config

    base = json.loads(_cfg_file(tmp_path).read_text(encoding="utf-8"))
    base["runlog_enabled"] = False
    base["workspace"] = str(tmp_path / "ws2")
    p = tmp_path / "config.json"
    p.write_text(json.dumps(base), encoding="utf-8")
    g = build_service_graph(load_config(p))
    assert g.store.runlog_enabled is False


# --------------------------------------------------------------------- #
# M-1a: archived reports grow forever — prune to max_reports
# --------------------------------------------------------------------- #
def test_prune_reports_keeps_newest(tmp_path: Path) -> None:
    store = _store(tmp_path)
    rd = store.reports_dir("pump1")
    for day in ("2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"):
        d = rd / day
        d.mkdir(parents=True)
        (d / "report.md").write_text("# r", encoding="utf-8")
    removed = store.prune_reports("pump1", keep=2)
    assert removed == 2
    left = sorted(p.name for p in rd.iterdir() if p.is_dir())
    assert left == ["2026-01-03", "2026-01-04"]


def test_prune_reports_noop_within_cap(tmp_path: Path) -> None:
    store = _store(tmp_path)
    (store.reports_dir("pump1") / "2026-01-01").mkdir(parents=True)
    assert store.prune_reports("pump1", keep=5) == 0


def test_config_rejects_tiny_max_reports(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config
    base = json.loads(_cfg_file(tmp_path, eval_cron="").read_text(encoding="utf-8"))
    base["max_reports"] = 3
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="max_reports"):
        load_config(p)


# --------------------------------------------------------------------- #
# M-1b: feedback ledger capped; task journal compacted on recovery
# --------------------------------------------------------------------- #
def test_feedback_ledger_is_capped(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.max_feedback_rows = 5
    for i in range(8):
        store.append_feedback("pump1", f"note-{i}")
    rows = store.read_feedback("pump1")
    assert len(rows) == 5
    assert rows[-1]["note"] == "note-7"  # newest kept, oldest dropped


def test_task_journal_compact_keeps_newest(tmp_path: Path) -> None:
    from oxpecker.core.task_journal import TaskJournal

    j = TaskJournal(tmp_path / "ws")
    for i in range(10):
        j.append({"token": f"t{i}", "status": "done"})
    j.compact(keep=3)
    rows = j._rows()
    assert len(rows) == 3
    assert [r["token"] for r in rows] == ["t7", "t8", "t9"]


def test_config_rejects_tiny_max_feedback_rows(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config
    base = json.loads(_cfg_file(tmp_path, eval_cron="").read_text(encoding="utf-8"))
    base["max_feedback_rows"] = 10
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="max_feedback_rows"):
        load_config(p)


# --------------------------------------------------------------------- #
# M-3: poll_interval_s is a dead knob for REST/MQTT — stop validating it
# --------------------------------------------------------------------- #
def _asset_input(source_kind: str, **source_extra) -> object:
    from oxpecker.server.router_configuration import AssetInput
    return AssetInput(
        asset_id="pump1", name="p", window_s=60, sample_freq_s=1.0,
        metrics=[{"key": "temp", "unit": "degC", "norm_max": 68, "persist": 5}],
        source={"kind": source_kind, "asset_id": "pump1", **source_extra},
    )


def test_rest_source_ignores_nonsense_poll_interval(tmp_path: Path) -> None:
    from oxpecker.server.router_configuration import _validate_asset

    # poll_interval_s=0 was rejected with "采集间隔必须是大于 0 的有限数值"
    # even though REST pulls one window per scheduler tick and never polls
    body = _asset_input(
        "rest", url="http://192.0.2.10/api/data",     # TEST-NET-1, safe by RFC
        params={"field_map": {"temp": "t"}},
        poll_interval_s=0,
    )
    asset, spec = _validate_asset(body)               # must NOT raise
    assert spec.poll_interval_s == 0                  # stored as-is, unused


def test_mqtt_source_ignores_nonsense_poll_interval(tmp_path: Path) -> None:
    from oxpecker.server.router_configuration import _validate_asset

    body = _asset_input(
        "mqtt", url="mqtt://192.0.2.10:1883",         # TEST-NET-1, safe by RFC
        topic="plant/pump1/telemetry",
        poll_interval_s=-5,
    )
    asset, spec = _validate_asset(body)               # must NOT raise
    assert spec.poll_interval_s == -5                 # stored as-is, unused
