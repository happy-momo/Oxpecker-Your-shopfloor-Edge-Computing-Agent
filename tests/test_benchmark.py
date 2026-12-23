"""Benchmark harness tests — truth labeling, matrix arithmetic, latency,
deterministic answer classification, the --no-llm end-to-end path and the
same-seed reproducibility contract (plan §2.2 / test plan)."""

from __future__ import annotations

import json

import pytest

from oxpecker.config.model import AdviserConfig
from oxpecker.eval import benchmark as bm
from oxpecker.llm.gateway import LLMResult
from simulation.pressline.model import PressLineModel


# --------------------------------------------------------------------------- #
# ground-truth labeling
# --------------------------------------------------------------------------- #
def test_label_healthy_is_nominal() -> None:
    m = PressLineModel(scenario="healthy", seed=1)
    assert bm.label_window(m, "press_op20", 60.0, 120.0) == ("nominal", "")


def test_label_wear_timeline() -> None:
    m = PressLineModel(scenario="wear", seed=1)  # wear injected at t=0
    assert bm.label_window(m, "press_op20", 0.0, 60.0) == ("fault", "wear")
    assert bm.label_window(m, "hydraulic", 0.0, 60.0) == ("fault", "wear")
    # untouched stations stay nominal
    assert bm.label_window(m, "press_op30", 0.0, 60.0) == ("nominal", "")


def test_label_story_precedence_and_timing() -> None:
    m = PressLineModel(scenario="story", seed=42)
    # OP40 die change covers [0, 600): planned beats everything
    assert bm.label_window(m, "press_op40", 240.0, 300.0) == ("planned", "diechange")
    assert bm.label_window(m, "press_op40", 600.0, 660.0) == ("nominal", "")
    # OP30 crash at t=150: window ending 120 is still healthy, 180 is fault
    assert bm.label_window(m, "press_op30", 60.0, 120.0) == ("nominal", "")
    assert bm.label_window(m, "press_op30", 120.0, 180.0) == ("fault", "die_crash")
    assert bm.label_window(m, "robot_out", 240.0, 300.0) == ("fault", "overheat")


def test_label_network_and_estop() -> None:
    net = PressLineModel(scenario="network", seed=1)
    assert bm.label_window(net, "press_op50", 0.0, 60.0) == ("data_fault", "network_silent")
    es = PressLineModel(scenario="estop", seed=1)  # e-stop [30, 150)
    assert bm.label_window(es, "press_op20", 0.0, 60.0) == ("planned", "estop")
    # window straddling the stop end still contains stop data → planned, not
    # nominal (instant-probe labeling mislabeled the restart transient)
    assert bm.label_window(es, "press_op20", 120.0, 180.0) == ("planned", "estop")
    assert bm.label_window(es, "press_op20", 180.0, 240.0) == ("nominal", "")


def test_engine_verdict_mirrors_alert_pipeline() -> None:
    base = {"asset_id": "press_op20", "status": "healthy", "state_reason": ""}
    assert bm.engine_verdict({**base, "overall_level": "critical"}) == "alarm"
    assert bm.engine_verdict({**base, "overall_level": "warn"}) == "alarm"
    assert bm.engine_verdict({**base, "overall_level": "info"}) == "nominal"
    assert bm.engine_verdict({**base, "status": "offline",
                              "overall_level": "unknown"}) == "offline"
    assert bm.engine_verdict({**base, "status": "stale",
                              "overall_level": "info"}) == "stale"
    assert bm.engine_verdict({**base, "status": "planned_downtime",
                              "overall_level": "critical"}) == "exempt"
    assert bm.engine_verdict({**base, "status": "insufficient",
                              "overall_level": "unknown"}) == "exempt"


# --------------------------------------------------------------------------- #
# matrix arithmetic + latency
# --------------------------------------------------------------------------- #
def _row(truth: str, pred: str, **kw) -> dict:
    r = {"scenario": "wear", "seed": 1, "asset_id": "press_op20",
         "truth": truth, "truth_detail": kw.get("detail", "wear"),
         "pred": pred, "t_start": kw.get("t0", 0.0), "t_end": kw.get("t1", 60.0),
         "window_index": kw.get("w", 0)}
    return r


def test_confusion_counts_and_rates() -> None:
    rows = [_row("fault", "alarm"), _row("fault", "alarm"),
            _row("fault", "nominal"), _row("nominal", "alarm"),
            _row("nominal", "nominal"), _row("nominal", "nominal"),
            _row("nominal", "nominal"),
            _row("planned", "exempt"), _row("data_fault", "offline"),
            _row("fault", "unclear")]
    m = bm.confusion(rows)
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (2, 1, 1, 3)
    assert m["n"] == 7 and m["exempt"] == 3
    assert m["precision"] == round(2 / 3, 4)
    assert m["recall"] == round(2 / 3, 4)
    assert m["fpr"] == 0.25 and m["fnr"] == round(1 / 3, 4)


def test_confusion_empty_is_honest_none() -> None:
    m = bm.confusion([_row("planned", "exempt")])
    assert m["n"] == 0
    assert m["precision"] is None and m["recall"] is None


def test_detection_latency_first_alarm_and_miss() -> None:
    rows = [
        _row("fault", "nominal", t0=0.0, t1=60.0, w=0),
        _row("fault", "nominal", t0=60.0, t1=120.0, w=1),
        _row("fault", "alarm", t0=120.0, t1=180.0, w=2),
        _row("fault", "alarm", t0=180.0, t1=240.0, w=3),
        # a second asset whose fault is never detected
        {**_row("fault", "nominal", t0=0.0, t1=60.0), "asset_id": "hydraulic"},
        {**_row("fault", "nominal", t0=60.0, t1=120.0, w=1), "asset_id": "hydraulic"},
    ]
    eps = bm.detection_latency(rows)
    assert len(eps) == 2
    op20 = next(e for e in eps if e["asset_id"] == "press_op20")
    assert op20["latency_s"] == 180.0 and op20["windows"] == 4
    hyd = next(e for e in eps if e["asset_id"] == "hydraulic")
    assert hyd["latency_s"] is None and hyd["windows"] == 2


# --------------------------------------------------------------------------- #
# deterministic answer classification
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("answer", [
    "滑块振动超过警告阈值 4.0 mm/s，建议立即检查导轨润滑。",
    "The slide vibration exceeds the critical band; alarm recommended.",
    "伺服电机过热（94℃），超出临界阈值。",
    "检测到模具崩刃冲击特征，存在故障风险。",
])
def test_classify_alarm(answer: str) -> None:
    assert bm.classify_answer(answer) == "alarm"


@pytest.mark.parametrize("answer", [
    "截至该窗口设备运行正常，未见异常。",
    "各项指标均在正常范围内，无告警。",
    "All metrics are nominal; the press is healthy.",
    "设备健康，磨损迹象不存在。",
])
def test_classify_nominal(answer: str) -> None:
    assert bm.classify_answer(answer) == "nominal"


@pytest.mark.parametrize("answer", [
    "",
    "数据不足，无法判断。",
    "振动超限，但整体仍处于正常运行范围。",  # both sides → unclear
])
def test_classify_unclear(answer: str) -> None:
    assert bm.classify_answer(answer) == "unclear"


def test_classify_near_band_is_nominal() -> None:
    # "接近警告边界" is NOT an exceedance claim — per the QA discipline a
    # near-band value inside the normal range reads nominal, not alarm
    assert bm.classify_answer(
        "振动偏高接近警告边界，但整体仍处于正常运行范围。") == "nominal"


# --------------------------------------------------------------------------- #
# end-to-end: --no-llm deterministic path + reproducibility
# --------------------------------------------------------------------------- #
@pytest.fixture
def bench_run(tmp_path):
    """One short deterministic run (2 scenarios × 1 seed × 300 s)."""
    cfg = AdviserConfig(workspace=tmp_path / "prod-ws")
    out = tmp_path / "out"
    report = _run(cfg, out, tmp_path / "bench-ws")
    return cfg, out, report


def _run(cfg, out, ws):
    import asyncio
    return asyncio.run(bm.run_benchmark(
        cfg, scenarios=("healthy", "wear"), seeds=(42,),
        duration_s=300.0, workspace=ws, out_dir=out))


def test_no_llm_end_to_end(bench_run) -> None:
    _, out, report = bench_run
    # 2 scenarios × 1 seed × 5 windows × 8 devices
    assert report["n_windows"] == 80
    assert report["llm"] is None
    assert report["truth_counts"]["nominal"] > 0
    assert report["truth_counts"]["fault"] > 0
    m = report["matrix_engine"]
    assert m["n"] > 0 and m["tp"] > 0
    # healthy scenario contributes zero false positives on scorable rows
    healthy = bm.confusion([r for r in report["rows"] if r["scenario"] == "healthy"])
    assert healthy["fp"] == 0
    # the op20 wear ramp crosses the warn band within the 300 s replay;
    # the hydraulic slow drift may honestly stay undetected this early —
    # a miss is reported as latency_s=None, never dropped or faked
    wear_eps = [e for e in report["latency"] if e["fault"] == "wear"]
    assert wear_eps
    op20 = next(e for e in wear_eps if e["asset_id"] == "press_op20")
    assert op20["latency_s"] is not None and op20["latency_s"] <= 300.0
    # report artifacts exist and parse
    data = json.loads((out / "benchmark-report.json").read_text(encoding="utf-8"))
    assert data["n_windows"] == 80
    md = (out / "benchmark-report.md").read_text(encoding="utf-8")
    assert "矩阵 A" in md and "检测延迟" in md


def test_same_seed_rerun_is_byte_identical(tmp_path) -> None:
    cfg = AdviserConfig(workspace=tmp_path / "prod-ws")
    r1 = _run(cfg, tmp_path / "out1", tmp_path / "ws1")
    r2 = _run(cfg, tmp_path / "out2", tmp_path / "ws2")
    assert r1 == r2
    for name in ("benchmark-report.json", "benchmark-report.md"):
        assert (tmp_path / "out1" / name).read_bytes() == \
               (tmp_path / "out2" / name).read_bytes()


def test_workspace_isolation_guard(tmp_path) -> None:
    import asyncio
    prod = tmp_path / "prod-ws"
    cfg = AdviserConfig(workspace=prod)
    with pytest.raises(ValueError, match="isolated"):
        asyncio.run(bm.run_benchmark(cfg, workspace=prod / "nested",
                                     out_dir=tmp_path / "out"))


def test_unknown_scenario_rejected(tmp_path) -> None:
    import asyncio
    cfg = AdviserConfig(workspace=tmp_path / "prod-ws")
    with pytest.raises(ValueError, match="unknown scenario"):
        asyncio.run(bm.run_benchmark(cfg, scenarios=("nope",),
                                     workspace=tmp_path / "ws",
                                     out_dir=tmp_path / "out"))


# --------------------------------------------------------------------------- #
# LLM layer with a scripted gateway (no real model in tests)
# --------------------------------------------------------------------------- #
class _ScriptedGateway:
    """Answers from the snapshot's own level (alarm vs nominal prose); can be
    switched to outage mode. Reviewer calls get an 'unknown' verdict."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.ask_calls = 0

    async def run(self, prompt, *, role=None, session_key="", blocks=None,
                  parse_json=False, model_preset=None, attributes=None,
                  ephemeral=False):
        if session_key.startswith("benchmark:reviewer"):
            return LLMResult(content='{"verdict": "unknown", "reason": "r"}',
                             used_provider="stub")
        self.ask_calls += 1
        if self.fail:
            return LLMResult(content="", error="provider outage",
                             used_provider="stub")
        # the incident question template asks for anomaly mechanisms; the
        # nominal one asks "is it running normally" — scripted answers agree
        alarm = "哪些指标异常" in prompt
        text = ("滑块振动超限，超过警告阈值，建议检查。" if alarm
                else "截至该窗口设备运行正常，未见异常。")
        return LLMResult(content=text, used_provider="stub-model")


def _llm_report(tmp_path, gateway):
    import asyncio
    cfg = AdviserConfig(workspace=tmp_path / "prod-ws")
    return asyncio.run(bm.run_benchmark(
        cfg, scenarios=("wear",), seeds=(42,), duration_s=300.0,
        llm=True, gateway=gateway, cases=1,
        workspace=tmp_path / "ws", out_dir=tmp_path / "out"))


def test_llm_layer_scores_and_agrees(tmp_path) -> None:
    report = _llm_report(tmp_path, _ScriptedGateway())
    llm = report["llm"]
    assert llm is not None and llm["n_cases"] > 0
    assert llm["matrix"]["n"] == llm["n_cases"]  # scripted answers all clear
    assert llm["matrix"]["tp"] > 0 and llm["matrix"]["tn"] > 0
    assert llm["agreement_with_engine"] == 1.0
    assert llm["providers"] == ["stub-model"]
    md = (tmp_path / "out" / "benchmark-report.md").read_text(encoding="utf-8")
    assert "矩阵 B" in md


def test_llm_provider_outage_is_honest(tmp_path) -> None:
    report = _llm_report(tmp_path, _ScriptedGateway(fail=True))
    llm = report["llm"]
    assert llm["matrix"]["n"] == 0            # nothing scored
    assert llm["matrix"]["precision"] is None
    assert llm["agreement_with_engine"] is None
    assert all(r["pred"] == "provider_failed" for r in llm["rows"])


def test_llm_requires_gateway(tmp_path) -> None:
    import asyncio
    cfg = AdviserConfig(workspace=tmp_path / "prod-ws")
    with pytest.raises(ValueError, match="gateway"):
        asyncio.run(bm.run_benchmark(
            cfg, scenarios=("healthy",), seeds=(1,), duration_s=60.0,
            llm=True, gateway=None,
            workspace=tmp_path / "ws", out_dir=tmp_path / "out"))


# --------------------------------------------------------------------------- #
# CLI wiring
# --------------------------------------------------------------------------- #
def test_cli_benchmark_parses_and_defaults() -> None:
    # parse through the real main parser; stub _build so nothing executes.
    # SystemExit(0) from the stub proves argparse accepted the full flag set.
    from oxpecker import cli

    def fake_build(_path):
        raise SystemExit(0)

    orig = cli._build
    cli._build = fake_build
    try:
        with pytest.raises(SystemExit) as ei:
            cli.main(["benchmark", "cfg.json", "--scenarios", "wear",
                      "--seeds", "42,7", "--no-llm", "--out", "x"])
        assert ei.value.code == 0
    finally:
        cli._build = orig