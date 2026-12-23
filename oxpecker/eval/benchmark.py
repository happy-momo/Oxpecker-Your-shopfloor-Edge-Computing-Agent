"""Benchmark harness — reproducible quality evidence for the whole pipeline.

One-shot evidence production (the daily eval loop in eval/engine.py stays
untouched): replay the press-line simulator OFFLINE (pure `values(asset, t)`,
no OPC UA server), analyze every window with the REAL deterministic engine,
label each window from the model's own fault_code/mode (seed-determined ground
truth — no human annotation), and score two layers:

  A. deterministic engine layer — zero LLM, seconds-fast confusion matrix +
     detection latency per fault episode;
  B. LLM judgment layer (opt-in --llm) — the shared QA path answers stratified
     windows, a deterministic classifier buckets answers alarm/nominal/unclear
     (reviewer LLM only as fallback), compared against the same ground truth.

Honesty discipline mirrors the eval loop: a provider outage never fabricates
scores, unclear/provider_failed cases stay out of every denominator, and the
report carries model preset / seeds / version so a run is reproducible.

The simulator ships in the repo (`simulation/`), not in the wheel — the CLI
reports a clear "run from the repository" error when it is not importable.
"""

from __future__ import annotations

import dataclasses
import json
import random
import re
from datetime import datetime, timedelta, UTC
from pathlib import Path
from typing import Any

from .. import __version__
from ..analytics.engine import analyze, empty_snapshot
from ..analytics.gates import classify_snapshot_state, trust_from_state
from ..config.model import AdviserConfig, AssetSpec, AssetState, ModelRole
from ..core.asset_store import AssetStore
from ..server.alerts import derive_alert

DEFAULT_SCENARIOS = ("healthy", "wear", "crash", "story", "network", "estop")
DEFAULT_SEEDS = (42, 7, 2026)
DEFAULT_DURATION_S = 1800.0
DEFAULT_WINDOW_S = 60.0
DEFAULT_CASES = 2          # LLM cases per (scenario, seed, asset, stratum)

# fixed replay epoch: window timestamps derive from it so a same-seed rerun
# produces byte-identical snapshots and report rows (reproducibility contract)
_BASE_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)

_TRUTH_LABELS = ("nominal", "fault", "planned", "data_fault")
# fault-code names for latency grouping (simulation model constants)
_FAULT_NAMES = {101: "wear", 201: "die_crash", 301: "overheat",
                401: "vacuum_leak", 900: "estop"}


# --------------------------------------------------------------------------- #
# ground truth — pure functions of the seed-determined model
# --------------------------------------------------------------------------- #
def _estop_overlaps(model: Any, t_start: float, t_end: float) -> bool:
    """True if any declared e-stop window overlaps the half-open [t_start, t_end).

    An instant probe at t_end misses an e-stop that ended inside the window
    (e.g. stop [30, 150) vs window [120, 180)) — the restart transient would
    then be mislabeled nominal while the engine still sees stop-band values.
    """
    return any(s < t_end and e > t_start for s, e in model._estop_windows)


def _diechange_overlaps(model: Any, asset_id: str,
                        t_start: float, t_end: float) -> bool:
    until = model._states[asset_id].diechange_until
    return until is not None and until > t_start


def label_window(model: Any, asset_id: str, t_start: float,
                 t_end: float) -> tuple[str, str]:
    """(truth label, detail) for the window [t_start, t_end).

    Precedence mirrors the product's own semantics: declared planned downtime
    (die change / e-stop) exempts a window before any fault code; a silent
    device is a data fault, not a process fault; the station fault code decides
    the rest. Planned downtime uses interval overlap, not an instant probe at
    t_end — a window straddling the end of a stop still contains stop data.
    """
    if _estop_overlaps(model, t_start, t_end):
        return "planned", "estop"
    if _diechange_overlaps(model, asset_id, t_start, t_end):
        return "planned", "diechange"
    if model.silent(asset_id):
        return "data_fault", "network_silent"
    code = model.fault_code(asset_id, t_end)
    if code == 0:
        return "nominal", ""
    return "fault", _FAULT_NAMES.get(code, f"code_{code}")


def engine_verdict(snap: dict[str, Any]) -> str:
    """The product's operator-facing decision for one archived window.

    Uses the SAME derivation as the alert pipeline (derive_alert): warn/critical
    levels or offline/stale states are operator alarms; the pipeline's exempt
    statuses (planned_downtime/unknown/insufficient) are exempt; everything
    else reads nominal.
    """
    alert = derive_alert(str(snap.get("asset_id", "")), snap)
    if alert is not None:
        subject = str(alert["subject"])
        return subject if subject in ("offline", "stale") else "alarm"
    if snap.get("status") in ("planned_downtime", "unknown", "insufficient"):
        return "exempt"
    return "nominal"


# --------------------------------------------------------------------------- #
# matrix arithmetic
# --------------------------------------------------------------------------- #
def confusion(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """TP/FP/FN/TN + precision/recall/FPR/FNR over scorable rows.

    Scorable = truth nominal|fault AND prediction alarm|nominal. Exempt
    windows (planned/unknown/insufficient verdicts, planned/data_fault truth)
    and unclear/failed predictions are counted separately, never scored.
    """
    tp = fp = fn = tn = 0
    exempt = 0
    for r in rows:
        pred, truth = r["pred"], r["truth"]
        if pred not in ("alarm", "nominal") or truth not in ("nominal", "fault"):
            exempt += 1
            continue
        if truth == "fault":
            if pred == "alarm":
                tp += 1
            else:
                fn += 1
        else:
            if pred == "alarm":
                fp += 1
            else:
                tn += 1
    n = tp + fp + fn + tn

    def _ratio(num: int, den: int) -> float | None:
        return round(num / den, 4) if den else None

    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn, "n": n, "exempt": exempt,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "fpr": _ratio(fp, fp + tn),
        "fnr": _ratio(fn, fn + tp),
    }


def detection_latency(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per fault episode: seconds from injection to the first alarm window.

    An episode is a contiguous run of truth=fault rows for one (scenario,
    seed, asset, fault detail); the reported latency is the first alarming
    window_end minus the episode's injection time (first fault window's
    start). Missed episodes carry latency_s=None — honest, not dropped.
    """
    ordered = sorted(rows, key=lambda r: (r["scenario"], r["seed"],
                                          r["asset_id"], r["t_end"]))
    episodes: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for r in ordered:
        key = (r["scenario"], r["seed"], r["asset_id"], r["truth_detail"])
        if r["truth"] == "fault":
            if cur is None or cur["_key"] != key or r["t_start"] > cur["_last_end"]:
                cur = {"_key": key, "_last_end": r["t_end"],
                       "scenario": r["scenario"], "seed": r["seed"],
                       "asset_id": r["asset_id"], "fault": r["truth_detail"],
                       "inject_t": r["t_start"], "windows": 0,
                       "latency_s": None}
                episodes.append(cur)
            cur["windows"] += 1
            cur["_last_end"] = r["t_end"]
            if cur["latency_s"] is None and r["pred"] == "alarm":
                cur["latency_s"] = round(r["t_end"] - cur["inject_t"], 1)
        else:
            cur = None
    for ep in episodes:
        ep.pop("_key"), ep.pop("_last_end")
    return episodes


# --------------------------------------------------------------------------- #
# offline window generation — real analytics over pure-model samples
# --------------------------------------------------------------------------- #
def _pressline() -> Any:
    try:
        from simulation.pressline import model as sim  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError(
            "benchmark needs the press-line simulator (simulation/pressline); "
            "run from the repository checkout — the wheel ships only oxpecker/"
        ) from exc
    return sim


def _demo_assets() -> list[AssetSpec]:
    """Asset profiles + bands from config.demo.json (the shipped 8-device set)."""
    from ..config import load_config  # noqa: PLC0415 — avoid import cycle at module load
    cfg_path = Path(__file__).resolve().parents[2] / "config.demo.json"
    if not cfg_path.exists():
        raise RuntimeError(f"benchmark asset profiles not found: {cfg_path}")
    return list(load_config(cfg_path).assets)


def _samples_for(sim: Any, model: Any, device: Any,
                 t_start: float, t_end: float) -> list[dict[str, Any]]:
    """Device-clock samples in [t_start, t_end), stamped at the device tick.

    A silent device stops re-stamping: its last value persists with the old
    SourceTimestamp, exactly like a dead PLC segment behind a live connection.
    """
    if model.silent(device.asset_id):
        ts = (_BASE_EPOCH + timedelta(seconds=t_start)).isoformat()
        return [{"ts": ts, **model.values(device.asset_id, t_start)}]
    samples: list[dict[str, Any]] = []
    t = t_start
    while t < t_end:
        ts = (_BASE_EPOCH + timedelta(seconds=t)).isoformat()
        samples.append({"ts": ts, **model.values(device.asset_id, t)})
        t += device.tick_s
    return samples


def _analyze_window(asset: AssetSpec, samples: list[dict[str, Any]],
                    t_start: float, t_end: float, consecutive_empty: int,
                    config: AdviserConfig, model: Any) -> tuple[dict[str, Any], int]:
    """One window through the real engine + the scheduler's state overlays."""
    start = _BASE_EPOCH + timedelta(seconds=t_start)
    end = _BASE_EPOCH + timedelta(seconds=t_end)
    if samples and not model.silent(asset.asset_id):
        snap = analyze(asset, samples, source="benchmark", regime="clean",
                       window_start=start.isoformat(), window_end=end.isoformat(),
                       config=config).to_dict()
        consecutive_empty = 0
    else:
        consecutive_empty += 1
        snap = empty_snapshot(asset, end, state=AssetState.INSUFFICIENT)
        snap["source"] = "benchmark"
    # same precedence as the live scheduler: declared planned downtime wins
    # over the data verdict; empty windows run the offline/freshness machine.
    # Interval overlap (not an instant probe): the scheduler evaluates the
    # state at every tick inside the window, so a stop ending mid-window
    # still marks the window planned — label_window uses the same rule.
    if (_diechange_overlaps(model, asset.asset_id, t_start, t_end)
            or _estop_overlaps(model, t_start, t_end)):
        snap["status"] = AssetState.PLANNED_DOWNTIME.value
        snap["trust"] = trust_from_state(AssetState.PLANNED_DOWNTIME).value
    else:
        state = classify_snapshot_state(asset, snap, consecutive_empty, end, config)
        snap["status"] = state.value
        snap["trust"] = trust_from_state(state).value
    return snap, consecutive_empty


def generate_rows(config: AdviserConfig, scenarios: tuple[str, ...],
                  seeds: tuple[int, ...], *,
                  duration_s: float = DEFAULT_DURATION_S,
                  window_s: float = DEFAULT_WINDOW_S,
                  store: AssetStore | None = None,
                  progress: Any = None) -> tuple[list[dict[str, Any]],
                                                list[dict[str, Any]],
                                                dict[tuple, dict[str, Any]]]:
    """Replay every (scenario, seed) offline.

    Returns (window rows, fault episodes, snapshots) where snapshots maps
    (scenario, seed, asset_id, window_index) → the analyzed window dict (only
    non-empty windows — LLM judgment cases need real data).

    Sample generation order is fixed (scenario → seed → window → device order)
    because the model's noise RNG is stateful — a same-seed rerun replays the
    exact same numbers only under the same call order.
    """
    sim = _pressline()
    assets = {a.asset_id: a for a in _demo_assets()}
    devices = [d for d in sim.DEVICES if d.asset_id in assets]
    rows: list[dict[str, Any]] = []
    snapshots: dict[tuple, dict[str, Any]] = {}
    n_windows = int(duration_s // window_s)
    for scenario in scenarios:
        for seed in seeds:
            model = sim.PressLineModel(scenario=scenario, seed=seed)
            empty_counts: dict[str, int] = {d.asset_id: 0 for d in devices}
            for w in range(n_windows):
                t0, t1 = w * window_s, (w + 1) * window_s
                for dev in devices:
                    asset = assets[dev.asset_id]
                    samples = _samples_for(sim, model, dev, t0, t1)
                    snap, empty_counts[dev.asset_id] = _analyze_window(
                        asset, samples, t0, t1, empty_counts[dev.asset_id],
                        config, model)
                    if store is not None:
                        store.save_snapshot(dev.asset_id, snap)
                    if int(snap.get("sample_count", 0) or 0) > 0:
                        snapshots[(scenario, seed, dev.asset_id, w)] = snap
                    truth, detail = label_window(model, dev.asset_id, t0, t1)
                    rows.append({
                        "scenario": scenario, "seed": seed,
                        "asset_id": dev.asset_id, "window_index": w,
                        "t_start": t0, "t_end": t1,
                        "window_end": snap.get("window_end", ""),
                        "truth": truth, "truth_detail": detail,
                        "pred": engine_verdict(snap),
                        "overall_level": snap.get("overall_level", ""),
                        "status": snap.get("status", ""),
                        "coverage": snap.get("coverage", 0.0),
                        "headline": snap.get("headline", ""),
                    })
            if progress is not None:
                progress(f"[benchmark] {scenario} seed={seed}: "
                         f"{n_windows * len(devices)} windows analyzed")
    return rows, detection_latency(rows), snapshots


# --------------------------------------------------------------------------- #
# LLM judgment layer — deterministic classifier, reviewer only as fallback
# --------------------------------------------------------------------------- #
_ALARM_PATTERNS = (
    "告警", "报警", "异常", "超限", "超出警告", "超出临界", "超过警告",
    "超过临界", "超出正常范围", "故障", "崩刃", "过热", "磨损",
    "泄漏", "需要立即", "立即停机", "建议停机", "需要停机",
    "warn", "critical", "alarm", "exceed", "fault", "overheat",
)
_NOMINAL_PATTERNS = (
    "正常", "无异常", "未见异常", "未发现异常", "无明显异常", "无告警", "无报警",
    "健康", "平稳运行", "运行平稳", "nominal", "healthy", "normal",
)
# negated alarm mentions: the negator may sit before or after the alarm word
# ("未见异常" / "异常不明显") — either way it must not read as an alarm claim
_HEDGE_RE = re.compile(
    r"(无明显|未见|未发现|没有|不存在|不认为|排除了?|而非|不属于|并非|无)"
    r"[^。！？.!?\n]{0,14}?(异常|告警|报警|超限|故障|磨损|崩刃|过热|泄漏)"
    r"|(异常|告警|报警|故障|磨损|崩刃|过热|泄漏)[^。！？.!?\n]{0,4}?(不明显|不显著|不存在)")


def classify_answer(answer: str) -> str:
    """Deterministic alarm/nominal/unclear bucketing of a QA answer.

    Keyword rules with negation guards ("未见异常" must not read as an alarm);
    an answer asserting BOTH sides, or neither, is unclear — it stays out of
    the scored denominator instead of being coerced. The reviewer LLM is only
    consulted for these unclear cases (no LLM-grades-LLM circularity for the
    clear majority).
    """
    text = (answer or "").strip().lower()
    if not text:
        return "unclear"
    stripped = _HEDGE_RE.sub("", text)
    alarm = any(p in stripped for p in _ALARM_PATTERNS)
    nominal = any(p in text for p in _NOMINAL_PATTERNS)
    if alarm and not nominal:
        return "alarm"
    if nominal and not alarm:
        return "nominal"
    return "unclear"


async def _reviewer_fallback(question: str, answer: str, snap: dict[str, Any],
                             engine: Any, asset_id: str) -> str:
    """One reviewer call for an unclear answer; ground truth = the snapshot's
    own deterministic verdict (same pack the daily eval loop uses)."""
    from .reviewer import ground_truth_pack, review  # noqa: PLC0415
    asset = engine.config.asset(asset_id)
    if asset is None:
        return "unclear"
    gt = ground_truth_pack(asset, snap, engine.store)
    verdict = await review(question, answer, gt, engine.gateway,
                           role=ModelRole(engine.reviewer_role),
                           session_key=f"benchmark:reviewer:{asset_id}")
    if verdict.verdict == "correct":
        return engine_verdict(snap)
    if verdict.verdict == "wrong":
        v = engine_verdict(snap)
        return "nominal" if v == "alarm" else "alarm"
    return "unclear"  # partial/unknown: honest, unscored


def _pick_cases(rows: list[dict[str, Any]], snapshots: dict[tuple, dict[str, Any]],
                cases: int, seed_key: str) -> list[dict[str, Any]]:
    """Stratified sample: per (scenario, seed, asset) up to ``cases`` incident
    (truth=fault) + ``cases`` nominal windows; deterministic via seed_key.

    Only windows with archived non-empty snapshots qualify — the QA path needs
    real data to answer from (empty windows are engine-layer evidence only).
    """
    rng = random.Random(seed_key)
    groups: dict[tuple[str, int, str], dict[str, list[dict[str, Any]]]] = {}
    for r in rows:
        if r["truth"] not in ("nominal", "fault"):
            continue  # planned/data_fault windows are not judgment cases
        if (r["scenario"], r["seed"], r["asset_id"], r["window_index"]) not in snapshots:
            continue
        g = groups.setdefault((r["scenario"], r["seed"], r["asset_id"]),
                              {"fault": [], "nominal": []})
        g[r["truth"]].append(r)
    picked: list[dict[str, Any]] = []
    for key in sorted(groups):
        for stratum in ("fault", "nominal"):
            pool = groups[key][stratum]
            if pool:
                take = min(cases, len(pool))
                picked.extend(rng.sample(sorted(pool, key=lambda r: r["t_end"]), take))
    return picked


async def run_llm_layer(rows: list[dict[str, Any]],
                        snapshots: dict[tuple, dict[str, Any]],
                        config: AdviserConfig, store: AssetStore, gateway: Any, *,
                        cases: int = DEFAULT_CASES,
                        seed_key: str = "benchmark",
                        progress: Any = None) -> dict[str, Any]:
    """Matrix B: the shared QA path answers stratified windows; failures are
    honest (provider outage → provider_failed, no fabricated score).

    ``snapshots`` maps (scenario, seed, asset_id, window_index) → the exact
    analyzed window; store.latest_snapshot would collapse every window of an
    asset onto the run's last one.
    """
    from ..qa.engine import QAEngine  # noqa: PLC0415
    from .sampler import _question_for  # noqa: PLC0415 — same question templates

    qa = QAEngine(config, store, gateway)
    reviewer = _ReviewerShim(config, store, gateway)
    assets = {a.asset_id: a for a in config.assets}
    picked = _pick_cases(rows, snapshots, cases, seed_key)
    llm_rows: list[dict[str, Any]] = []
    agree = disagree = 0
    providers: set[str] = set()
    for i, r in enumerate(picked):
        asset = assets[r["asset_id"]]
        snap = snapshots[(r["scenario"], r["seed"], r["asset_id"], r["window_index"])]
        question, kind = _question_for(snap)
        res = await qa.ask_with_snapshot(asset, question, snap,
                                         role=ModelRole.ROUTINE,
                                         session_mode="eval")
        if res.error and not res.content.strip():
            pred, answer = "provider_failed", ""
        else:
            answer = (res.content or "")[:2000]
            providers.add(res.used_provider or "")
            pred = classify_answer(answer)
            if pred == "unclear":
                pred = await _reviewer_fallback(question, answer, snap, reviewer,
                                                r["asset_id"])
        if pred in ("alarm", "nominal") and r["pred"] in ("alarm", "nominal"):
            if pred == r["pred"]:
                agree += 1
            else:
                disagree += 1
        llm_rows.append({
            "scenario": r["scenario"], "seed": r["seed"],
            "asset_id": r["asset_id"], "window_end": r["window_end"],
            "truth": r["truth"], "truth_detail": r["truth_detail"],
            "engine_pred": r["pred"], "question_kind": kind,
            "pred": pred, "answer": answer,
        })
        if progress is not None:
            progress(f"[benchmark] llm {i + 1}/{len(picked)} "
                     f"{r['scenario']}/{r['asset_id']} → {pred}")
    return {
        "matrix": confusion(llm_rows),
        "agreement_with_engine": (round(agree / (agree + disagree), 4)
                                  if agree + disagree else None),
        "providers": sorted(p for p in providers if p),
        "n_cases": len(llm_rows),
        "rows": llm_rows,
    }


class _ReviewerShim:
    """Minimal EvalEngine-shaped view for _reviewer_fallback (no ledger writes:
    the benchmark must not pollute the daily eval loop's evals.jsonl)."""

    def __init__(self, config: AdviserConfig, store: AssetStore, gateway: Any):
        self.config = config
        self.store = store
        self.gateway = gateway
        self.reviewer_role = config.eval_reviewer_role or "routine"


# --------------------------------------------------------------------------- #
# orchestration + report
# --------------------------------------------------------------------------- #
def _truth_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {label: sum(1 for r in rows if r["truth"] == label)
            for label in _TRUTH_LABELS}


async def run_benchmark(config: AdviserConfig, *,
                        scenarios: tuple[str, ...] = DEFAULT_SCENARIOS,
                        seeds: tuple[int, ...] = DEFAULT_SEEDS,
                        duration_s: float = DEFAULT_DURATION_S,
                        window_s: float = DEFAULT_WINDOW_S,
                        cases: int = DEFAULT_CASES,
                        llm: bool = False,
                        gateway: Any = None,
                        workspace: Path,
                        out_dir: Path,
                        progress: Any = None) -> dict[str, Any]:
    """Full run in an ISOLATED workspace (never the production one).

    Returns the report dict; also writes benchmark-report.json / .md under
    ``out_dir``. The caller owns the gateway lifecycle (CLI starts/stops it).
    """
    workspace = Path(workspace).resolve()
    prod = Path(config.workspace).resolve()
    if workspace == prod or prod in workspace.parents:
        raise ValueError("benchmark workspace must be isolated from the "
                         f"production workspace ({prod})")
    sim = _pressline()
    for s in scenarios:
        if s not in sim.SCENARIOS:
            raise ValueError(f"unknown scenario: {s!r} "
                             f"(choose from {', '.join(sim.SCENARIOS)})")
    bench_cfg = dataclasses.replace(config, workspace=workspace, assets=_demo_assets())
    store = AssetStore(workspace)
    for asset in bench_cfg.assets:
        store.ensure_asset(asset)

    rows, episodes, snapshots = generate_rows(bench_cfg, scenarios, seeds,
                                              duration_s=duration_s, window_s=window_s,
                                              store=store, progress=progress)
    report: dict[str, Any] = {
        "version": __version__,
        "scenarios": list(scenarios), "seeds": list(seeds),
        "duration_s": duration_s, "window_s": window_s,
        "assets": [a.asset_id for a in bench_cfg.assets],
        "n_windows": len(rows),
        "truth_counts": _truth_counts(rows),
        "matrix_engine": confusion(rows),
        "latency": episodes,
        "llm": None,
        "rows": rows,
    }
    if llm:
        if gateway is None:
            raise ValueError("--llm requires a started gateway")
        report["llm"] = await run_llm_layer(rows, snapshots, bench_cfg, store,
                                            gateway, cases=cases, progress=progress)
        routine = config.providers.get("routine")
        report["llm"]["model_preset"] = (routine.model_preset if routine else "")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "benchmark-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "benchmark-report.md").write_text(
        render_markdown(report), encoding="utf-8")
    if progress is not None:
        progress(f"[benchmark] report written to {out_dir}")
    return report


# --------------------------------------------------------------------------- #
# markdown rendering
# --------------------------------------------------------------------------- #
def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.1%}" if v <= 1.0 else f"{v:g}"
    return str(v)


def _matrix_table(title: str, m: dict[str, Any]) -> list[str]:
    return [
        f"### {title}", "",
        "| TP | FP | FN | TN | 计分样本 | 豁免/不计分 | Precision | Recall | 误报率 FPR | 漏报率 FNR |",
        "|---|---|---|---|---|---|---|---|---|---|",
        f"| {m['tp']} | {m['fp']} | {m['fn']} | {m['tn']} | {m['n']} | {m['exempt']} "
        f"| {_fmt(m['precision'])} | {_fmt(m['recall'])} | {_fmt(m['fpr'])} | {_fmt(m['fnr'])} |",
        "",
    ]


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Oxpecker 质量证据 — 冲压线基准报告", "",
        f"- 版本: {report['version']}",
        f"- 场景: {', '.join(report['scenarios'])}",
        f"- Seeds: {', '.join(str(s) for s in report['seeds'])}",
        f"- 窗口: {report['n_windows']} 个 × {report['window_s']:g}s"
        f"（每场景时长 {report['duration_s']:g}s，设备 {len(report['assets'])} 台）",
        "- 真值分布: " + ", ".join(f"{k}={v}" for k, v in report["truth_counts"].items()),
        "- 真值来源: `simulation/pressline/model.py` 的 fault_code/mode（seed 决定，纯函数）",
        "",
        *_matrix_table("矩阵 A — 确定性引擎层（零 LLM）", report["matrix_engine"]),
    ]
    llm = report.get("llm")
    if llm:
        lines += _matrix_table("矩阵 B — LLM 判断层（真实模型）", llm["matrix"])
        lines += [
            f"- 模型 preset: {llm.get('model_preset', '')}"
            f"（实际 provider: {', '.join(llm.get('providers') or []) or '—'}）",
            f"- 抽样: {llm['n_cases']} 例（分层：incident+nominal），"
            f"与引擎层一致率 {_fmt(llm['agreement_with_engine'])}",
            "- unclear/provider_failed 不入分母（诚实原则，同 eval 循环）",
            "",
        ]
    lines += ["### 检测延迟（故障注入 → 首个告警窗口）", "",
              "| 场景 | seed | 设备 | 故障 | 注入 t(s) | 延迟(s) | 故障窗口数 |",
              "|---|---|---|---|---|---|---|"]
    for ep in report["latency"]:
        lat = "未检出" if ep["latency_s"] is None else f"{ep['latency_s']:g}"
        lines.append(f"| {ep['scenario']} | {ep['seed']} | {ep['asset_id']} "
                     f"| {ep['fault']} | {ep['inject_t']:g} | {lat} | {ep['windows']} |")
    lines += ["", "### 每场景引擎层汇总", "",
              "| 场景 | Precision | Recall | FPR | FNR | 计分样本 |",
              "|---|---|---|---|---|---|"]
    rows = report["rows"]
    for scenario in report["scenarios"]:
        m = confusion([r for r in rows if r["scenario"] == scenario])
        lines.append(f"| {scenario} | {_fmt(m['precision'])} | {_fmt(m['recall'])} "
                     f"| {_fmt(m['fpr'])} | {_fmt(m['fnr'])} | {m['n']} |")
    lines += ["", "> 复现：`oxpecker benchmark <config> --scenarios "
              + ",".join(report["scenarios"]) + " --seeds "
              + ",".join(str(s) for s in report["seeds"]) + "`", ""]
    return "\n".join(lines)