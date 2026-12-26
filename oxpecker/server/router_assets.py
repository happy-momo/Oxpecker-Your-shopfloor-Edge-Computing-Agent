"""Read-side API: assets, per-asset latest snapshot, snapshots history, knowledge.

These endpoints surface the deterministic fact spine (snapshots, status, trust,
coverage) as-is. They do NOT call the model.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi import Request
from pydantic import BaseModel

from ..analytics.gates import gate_snapshot_for_read
from ..core.ledger_migrate import normalize_records
from .deps import AppState
from .schemas import asset_to_dict, fail, metric_to_dict, ok, source_to_dict
from ..errors import _MSG

router = APIRouter(prefix="/api", tags=["assets"])


async def _state(request: Request) -> AppState:
    return request.app.state.edge


def _client_assets(state: AppState) -> list[dict[str, Any]]:
    out = []
    for a in state.config.assets:
        d = asset_to_dict(a)
        # runtime facts glued onto the static profile
        gate = gate_snapshot_for_read(state.store, a, state.config)
        snap = gate.snapshot or {}
        d["runtime"] = {
            "status": gate.state.value,
            "trust": snap.get("trust", "none"),
            "coverage": snap.get("coverage", 0.0),
            "overall_level": snap.get("overall_level", "unknown"),
            "sample_count": snap.get("sample_count", 0),
            "window_end": snap.get("window_end", ""),
            "state_reason": gate.reason or snap.get("state_reason", ""),
        }
        source = next((s for s in state.config.sources if s.asset_id == a.asset_id), None)
        d["source_kind"] = source.kind.value if source else None
        d["credential_configured"] = bool(source and source.credential_id)
        out.append(d)
    return out


@router.get("/assets")
async def list_assets(request: Request) -> Any:
    state: AppState = await _state(request)
    return ok(data=_client_assets(state))


@router.get("/assets/{asset_id}")
async def get_asset(request: Request, asset_id: str) -> Any:
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    d = asset_to_dict(asset)
    d["asset_md"] = state.store.read_asset_md(asset_id)
    d["downtime_windows"] = asset.downtime_windows
    src = next((s for s in state.config.sources if s.asset_id == asset_id), None)
    d["source_kind"] = src.kind.value if src else None
    d["source"] = ({
        **source_to_dict(src, redact_secrets=True, include_credential_id=False),
        "credential_configured": bool(src.credential_id),
    } if src else None)
    return ok(data=d)


@router.get("/assets/{asset_id}/latest-snapshot")
async def latest_snapshot(request: Request, asset_id: str) -> Any:
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    gate = gate_snapshot_for_read(state.store, asset, state.config)
    return ok(data={
        "ok": gate.ok,
        "state": gate.state.value,
        "reason": gate.reason,
        "snapshot": gate.snapshot,
    })


@router.get("/assets/{asset_id}/snapshots")
async def snapshots(request: Request, asset_id: str, limit: int = 50,
                    include_metrics: int = 0) -> Any:
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    files = state.store.list_snapshots(asset_id, limit=limit)
    # `list_snapshots` is newest-first (for "latest snapshot" reads); charts want
    # oldest-first, matching the overview sparkline convention, so reverse here.
    files = list(reversed(files))
    rows = []
    for f in files:
        s = state.store.read_persisted_snapshot(asset_id, f.name)
        if s is None:
            continue
        row = {
            "filename": f.name,
            "window_end": s.get("window_end", ""),
            "status": s.get("status", "unknown"),
            "trust": s.get("trust", "none"),
            "coverage": s.get("coverage", 0.0),
            "overall_level": s.get("overall_level", "unknown"),
            "sample_count": s.get("sample_count", 0),
            "headline": s.get("headline", ""),
        }
        # opt-in: Monitor needs per-metric series to draw history curves; the
        # default payload stays lean for list views.
        if include_metrics:
            row["metrics"] = s.get("metrics", [])
        rows.append(row)
    return ok(data=rows)


@router.get("/assets/{asset_id}/snapshots/{filename}")
async def snapshot_detail(request: Request, asset_id: str, filename: str) -> Any:
    state: AppState = await _state(request)
    s = state.store.read_persisted_snapshot(asset_id, filename)
    if s is None:
        return fail("snapshot not found", status=404)
    return ok(data=s)


@router.get("/assets/{asset_id}/knowledge")
async def knowledge(request: Request, asset_id: str) -> Any:
    """MEMORY.md as rendered + claims/conflicts ledger for the Knowledge page."""
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    mem = state.store.read_memory_md(asset_id)
    claims: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for cls, path_fn in (("claim", "memory_claims"), ("conflict", "memory_conflicts")):
        p = state.store.asset_dir(asset_id) / f"{path_fn}.jsonl"
        if not p.exists():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    import json
                    rec = json.loads(line)
                    # legacy v1 rows (demo seed pre-0.6.0) are normalized at
                    # the boundary so the HMI reads one spelling
                    rec = normalize_records([rec], cls=cls)[0]
                    rec.setdefault("cls", cls)
                    (claims if cls == "claim" else conflicts).append(rec)
        except Exception:  # noqa: BLE001
            pass
    return ok(data={
        "memory_md": mem,
        "claims": claims,
        "conflicts": conflicts,
        "learn_gate": state.config.learn_gate,
    })


@router.get("/assets/{asset_id}/metadata")
async def asset_metadata(request: Request, asset_id: str) -> Any:
    """Latest snapshot's MetricResult rows (for the Monitor multi-curve view)."""
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    gate = gate_snapshot_for_read(state.store, asset, state.config)
    if not gate.ok:
        return ok(data={"ok": False, "reason": gate.reason, "metrics": []})
    snap = gate.snapshot or {}
    metrics = []
    for m in snap.get("metrics", []):
        spec = state.config.asset(asset_id).metric(m["key"])
        metrics.append({"metric": m, "spec": metric_to_dict(spec) if spec else None})
    return ok(data={"ok": True, "metrics": metrics})


# --------------------------------------------------------------------------- #
# threshold editing — the highest-frequency field change, previously requiring
# SSH + JSON edit + restart. Writes are validated, atomic, and audited.
# --------------------------------------------------------------------------- #
class ThresholdIn(BaseModel):
    replace: bool = False
    norm_min: float | None = None
    norm_max: float | None = None
    warn_min: float | None = None
    warn_max: float | None = None
    crit_min: float | None = None
    crit_max: float | None = None


def _find_config_file(state: AppState) -> Path | None:
    """Locate the JSON config this state was built from (defaults._source_file)."""
    src = state.config.defaults.get("_source_file")
    if src and Path(src).exists():
        return Path(src)
    return None


_CONFIG_BACKUP_KEEP = 5


def _backup_config(cfg_path: Path) -> Path | None:
    """Copy the config aside before an HMI write mutates it.

    The threshold PATCH is the one endpoint that writes the live config file;
    a bad band edited at midnight must be one `cp` away from recovery. Keeps
    the newest 5 timestamped copies next to the config (same directory, no
    hidden dotfiles — an operator greps for *.bak- without docs).
    """
    import shutil
    import uuid as _uuid
    from datetime import datetime
    if not cfg_path.is_file():
        return None
    # second-granularity stamp + short uuid: two edits in the same second must
    # not overwrite each other's recovery point
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = cfg_path.with_name(f"{cfg_path.name}.bak-{stamp}-{_uuid.uuid4().hex[:6]}")
    try:
        shutil.copy2(cfg_path, bak)
    except OSError:
        return None
    # prune to the newest _CONFIG_BACKUP_KEEP copies (name sorts by timestamp)
    baks = sorted(cfg_path.parent.glob(f"{cfg_path.name}.bak-*"))
    for old in baks[:-_CONFIG_BACKUP_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass
    return bak


@router.get("/assets/{asset_id}/metrics/{key}/calibration")
async def suggest_calibration(request: Request, asset_id: str, key: str) -> Any:
    """Deterministic alarm-band suggestion from measured snapshot statistics.

    Aggregates the recent persisted snapshots' per-metric stats (p50/p95/std)
    and derives warn/crit bands from the distribution — no LLM involved, so
    the suggestion is reproducible and auditable. This is the natural
    companion of scan-configured assets: collect first, then calibrate the
    bands from observed data instead of hand-filling six numbers at intake.

    Suggestion policy (high-side only by default):
      warn_max = p95 + 0.5·std   crit_max = p95 + 2·std
    A low side is suggested only when the observed distribution clearly sits
    away from zero (min > 0 → low trip plausible; min < 0 → negative values
    are normal for this metric, skip the low side).

    Guard rails:
      * fewer than MIN_SNAPSHOTS usable snapshots → insufficient (fail-closed,
        never fabricate bands from a handful of samples)
      * the latest snapshot must be HEALTHY-ish — calibrating over an offline
        or excursion window would bake the fault into the "normal" range
    """
    import math
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    metric = asset.metric(key)
    if metric is None:
        return fail(f"unknown metric: {key}")

    MIN_SNAPSHOTS = 10
    MIN_SAMPLES = 200

    rows = []
    for f in state.store.list_snapshots(asset_id, limit=60):
        s = state.store.read_persisted_snapshot(asset_id, f.name)
        if s is None:
            continue
        if str(s.get("status", "")) not in ("healthy", "warn"):
            continue  # skip offline/stale/downtime windows: not "normal" evidence
        m = next((x for x in s.get("metrics", []) if x.get("key") == key), None)
        if not m or m.get("n", 0) <= 0:
            continue
        rows.append(m)
        if len(rows) >= MIN_SNAPSHOTS * 3:
            break
    if len(rows) < MIN_SNAPSHOTS:
        return ok(data={"sufficient": False,
                        "snapshots": len(rows),
                        "needed": MIN_SNAPSHOTS})

    total_n = sum(m.get("n", 0) for m in rows)
    if total_n < MIN_SAMPLES:
        return ok(data={"sufficient": False,
                        "snapshots": len(rows),
                        "needed": MIN_SNAPSHOTS,
                        "total_samples": total_n,
                        "needed_samples": MIN_SAMPLES})

    # distribution aggregates across windows: median of p50/p95 (robust to a
    # few windows with local excursions) and pooled std via mean of stds
    def _median(vals: list[float]) -> float:
        s = sorted(vals)
        n = len(s)
        return (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)

    p50s = [m["p50"] for m in rows if isinstance(m.get("p50"), (int, float)) and math.isfinite(m["p50"])]
    p95s = [m["p95"] for m in rows if isinstance(m.get("p95"), (int, float)) and math.isfinite(m["p95"])]
    stds = [m["std"] for m in rows if isinstance(m.get("std"), (int, float)) and math.isfinite(m["std"]) and m["std"] > 0]
    mins = [m["min"] for m in rows if isinstance(m.get("min"), (int, float)) and math.isfinite(m["min"])]
    if not p50s or not p95s:
        return ok(data={"sufficient": False,
                        "snapshots": len(rows),
                        "total_samples": total_n,
                        "reason": "no percentile stats in snapshots"})

    std = _median(stds) if stds else max(1e-9, (_median(p95s) - _median(p50s)) / 1.645)
    from .calibration import complete_calibration_candidate
    suggest, reason = complete_calibration_candidate(
        p50=_median(p50s), p95=_median(p95s), std=std,
        observed_min=min(mins) if mins else None,
        low_side=bool(mins and all(v > 0 for v in mins)),
    )

    return ok(data={
        "sufficient": True,
        "snapshots": len(rows),
        "total_samples": total_n,
        "basis": {
            "p50": round(_median(p50s), 4),
            "p95": round(_median(p95s), 4),
            "std": round(std, 4),
            "observed_min": round(min(mins), 4) if mins else None,
        },
        "suggest": suggest,
        "reason": reason,
    })


@router.patch("/assets/{asset_id}/metrics/{key}/thresholds")
async def patch_thresholds(request: Request, asset_id: str, key: str,
                           body: ThresholdIn) -> Any:
    """Update one metric's normal/alarm bounds; persist config JSON atomically.

    Validation: values must be finite, each bounded range ordered, and critical
    boundaries must preserve escalation against normal/warning bounds. The edit
    lands in runlog (what changed, from → to) for operator traceability.
    """
    import math
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    metric = asset.metric(key)
    if metric is None:
        return fail(f"unknown metric: {key}")

    vals = {"norm_min": body.norm_min, "norm_max": body.norm_max,
            "warn_min": body.warn_min, "warn_max": body.warn_max,
            "crit_min": body.crit_min, "crit_max": body.crit_max}
    for name, v in vals.items():
        if v is not None and not math.isfinite(v):
            return fail(f"{name} must be a finite number")

    # Incremental edits inherit omitted/null bounds. Calibration replacement
    # validates the exact six-field snapshot which will be persisted instead.
    merged = dict(vals) if body.replace else {
        name: value if value is not None else getattr(metric, name)
        for name, value in vals.items()
    }
    if merged["norm_min"] is not None and merged["norm_max"] is not None \
            and merged["norm_min"] > merged["norm_max"]:
        return fail("norm_min must be <= norm_max")
    if merged["warn_min"] is not None and merged["warn_max"] is not None \
            and merged["warn_min"] > merged["warn_max"]:
        return fail("warn_min must be <= warn_max")
    if merged["crit_min"] is not None and merged["crit_max"] is not None \
            and merged["crit_min"] > merged["crit_max"]:
        return fail("crit_min must be <= crit_max")
    # warn/crit overlap + crit/norm overlap: the normal layout is crit ABOVE
    # warn and crit above norm (high-side trip), but a low-side trip (crit band
    # below warn/norm, e.g. pressure collapse) is a legitimate configuration —
    # reject only genuine overlaps, which make the level derivation ambiguous.
    from .band_check import validate_band_overlap
    overlap_err = validate_band_overlap(merged, metric_key=key)
    if overlap_err:
        return fail(overlap_err)

    cfg_path = _find_config_file(state)
    if cfg_path is None:
        return fail("config file not found; threshold editing unavailable "
                    "(config loaded from memory or demo)")

    # The read-modify-write below races device PUT / asset CRUD, which hold
    # state.configuration_lock over the same file. Without this lock a
    # concurrent PUT is silently overwritten by our stale snapshot (classic
    # lost update), and two concurrent PATCHes shared one .json.tmp path and
    # clobbered each other's replace. The whole transaction is lock-scoped.
    async with state.configuration_lock:
        return await _patch_thresholds_locked(
            state, cfg_path, asset_id, key, vals, metric, asset, metric_to_dict,
            replace=body.replace)


async def _patch_thresholds_locked(state: Any, cfg_path: Path, asset_id: str,
                                   key: str, vals: dict[str, float | None],
                                   metric: Any, asset: Any, metric_to_dict,
                                   *, replace: bool = False) -> Any:
    import json as _json
    import time as _time
    started = _time.time()
    raw = _json.loads(cfg_path.read_text(encoding="utf-8"))
    assets = raw.get("assets", [])
    target = next((a for a in assets if a.get("asset_id") == asset_id), None)
    if target is None:
        return fail("asset not found in config file")
    metrics = target.get("metrics", [])
    mrec = next((m for m in metrics if m.get("key") == key), None)
    if mrec is None:
        return fail("metric not found in config file")

    changes: dict[str, list[Any]] = {}
    # guardrail 2: type fidelity — an int input (68) must not drift to 68.0;
    # json.dumps would otherwise rewrite every future diff as a type change
    def _typed(name: str, v: float) -> float:
        old = mrec.get(name)
        if isinstance(old, int) and not isinstance(old, bool) \
                and float(v).is_integer():
            return int(v)
        return v

    for name, v in vals.items():
        if v is None and not replace:
            continue
        old = mrec.get(name)
        if old == v:
            continue
        changes[name] = [old, v]
        mrec[name] = _typed(name, v) if v is not None else None

    if not changes:
        return ok(data={"changed": {}, "metric": metric_to_dict(metric)})

    # Apply to a detached in-memory candidate first. The shared store commits
    # config + ASSET.md together and restores both on failure; live state moves
    # only after that commit succeeds.
    from dataclasses import replace as _replace_dataclass
    next_metric = _replace_dataclass(metric)
    for name, v in vals.items():
        if v is not None or replace:
            setattr(next_metric, name, _typed(name, v) if v is not None else None)
    next_asset = _replace_dataclass(asset, metrics=[
        next_metric if m.key == key else m for m in asset.metrics])
    try:
        state.store.persist_configuration(
            cfg_path, _json.dumps(raw, ensure_ascii=False, indent=2), next_asset)
    except (OSError, RuntimeError) as exc:
        return fail(str(exc), status=400, code="cfg_persist_failed")
    for name in vals:
        setattr(metric, name, getattr(next_metric, name))

    from ..core.runlog import log_run_event
    log_run_event(state.store, asset_id, "threshold_edit", "ok", actor="hmi",
                  reason=f"{key}: " + ", ".join(
                      f"{k} {old}->{new}" for k, (old, new) in changes.items())[:200],
                  elapsed_s=round(_time.time() - started, 3))
    return ok(data={"changed": changes, "metric": metric_to_dict(metric)})