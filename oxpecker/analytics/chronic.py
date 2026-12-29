"""Cross-window chronic facts — deterministic, auditable, zero LLM.

The triage card needs facts a single window cannot show: "4th warn this
week, intervals shortening", a multi-day mean drift, and whether the metric
actually fell back after the last alert (data self-evidence — the operator
never has to fill anything in). These are FACTS, not predictions: every
number here is recomputable from the archived snapshots + alert ledger.

Pure functions only: no clock (``now`` is passed in), no IO, no model. The
caller reads snapshots via the same path as ``build_trend_block``
(list_snapshots + read_persisted_snapshot) and alerts via store.read_alerts.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import numpy as np

# Interval-trend thresholds: with the last three alerts, compare the two
# gaps. A gap shrinking to <=70% (or stretching to >=140%) of the previous
# one is a material change worth telling the operator; anything between is
# steady. Fewer than three alerts → no interval claim at all.
_SHORTEN_RATIO = 0.7
_LENGTHEN_RATIO = 1.4

# Drift significance mirrors the in-window trend_word discipline (B4):
# r2 >= 0.5 AND the fitted change is material versus the series' own noise.
_DRIFT_MIN_R2 = 0.5
_DRIFT_MIN_WINDOWS = 4

_WEEK_S = 7 * 86400.0
_NO_FACT_STATUSES = {"offline", "stale", "unknown", "insufficient"}


def _parse_epoch(stamp: Any) -> float | None:
    """ISO window stamp → epoch seconds, or None when unparseable."""
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _metric_rows(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for m in snapshot.get("metrics", []):
        if isinstance(m, dict) and m.get("key"):
            out[str(m["key"])] = m
    return out


def _recurrences(alerts: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """Per-subject recurrence counts + interval trend from the alert ledger."""
    by_subject: dict[str, list[float]] = {}
    for a in alerts:
        subject = str(a.get("subject") or "")
        ts = a.get("ts")
        if not subject or not isinstance(ts, (int, float)) or not math.isfinite(ts):
            continue
        by_subject.setdefault(subject, []).append(float(ts))
    out: list[dict[str, Any]] = []
    for subject, stamps in by_subject.items():
        stamps.sort()
        trend = "unknown"
        if len(stamps) >= 3:
            g1 = stamps[-2] - stamps[-3]
            g2 = stamps[-1] - stamps[-2]
            if g1 > 0:
                ratio = g2 / g1
                if ratio <= _SHORTEN_RATIO:
                    trend = "shortening"
                elif ratio >= _LENGTHEN_RATIO:
                    trend = "lengthening"
                else:
                    trend = "steady"
        out.append({
            "subject": subject,
            "count_7d": sum(1 for t in stamps if now - t <= _WEEK_S),
            "count_total": len(stamps),
            "last_ts": stamps[-1],
            "interval_trend": trend,
        })
    out.sort(key=lambda r: (-r["count_7d"], -r["last_ts"]))
    return out


def _bucket_series(pts: list[tuple[float, float, str]],
                   bucket_s: float) -> list[tuple[float, float, str]]:
    """Time-bucket aggregate for the drift fit: mean per bucket, x at the
    bucket's mean epoch. Bounds the fitted series when snapshots arrive at a
    dense cadence (a week of 30 s windows is 20k rows — the fit only needs
    the hourly shape). Unit carries from the bucket's newest point.
    """
    buckets: dict[int, list[tuple[float, float, str]]] = {}
    for x, y, unit in pts:
        buckets.setdefault(int(x // bucket_s), []).append((x, y, unit))
    out: list[tuple[float, float, str]] = []
    for _b, rows in sorted(buckets.items()):
        out.append((sum(r[0] for r in rows) / len(rows),
                    sum(r[1] for r in rows) / len(rows),
                    rows[-1][2]))
    return out


def _drifts(snapshots: list[dict[str, Any]],
            bucket_s: float | None = None) -> list[dict[str, Any]]:
    """Per-metric cross-window mean drift, significance-gated (B4 discipline).

    Only materials with >=4 points, r2 >= 0.5 and a fitted change at least
    as large as the series' own std get a direction word — a weak fit is
    noise, not a fact. Weak/short series produce NO entry (the card shows
    signal, not every possible slope).

    ``bucket_s``: optional time-bucket aggregation (seconds). With it, the
    fit runs on bucket means — ``windows`` then counts AGGREGATED POINTS,
    not raw windows; None (default) fits the raw series exactly as before.
    """
    series: dict[str, list[tuple[float, float, str]]] = {}
    for idx, s in enumerate(snapshots):
        we = _parse_epoch(s.get("window_end"))
        x = we if we is not None else float(idx)
        for key, m in _metric_rows(s).items():
            mean = m.get("mean")
            if isinstance(mean, (int, float)) and math.isfinite(mean):
                series.setdefault(key, []).append((x, float(mean), str(m.get("unit") or "")))
    out: list[dict[str, Any]] = []
    for key, pts in series.items():
        if bucket_s and bucket_s > 0:
            pts = _bucket_series(pts, bucket_s)
        if len(pts) < _DRIFT_MIN_WINDOWS:
            continue
        xs = np.asarray([p[0] for p in pts], dtype=np.float64)
        ys = np.asarray([p[1] for p in pts], dtype=np.float64)
        std = float(np.std(ys))
        if std <= 0 or float(xs[-1] - xs[0]) <= 0:
            continue  # constant series / no time span: no drift claim
        slope, intercept = np.polyfit(xs, ys, 1)
        resid = ys - (slope * xs + intercept)
        ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
        r2 = 1.0 - float(np.sum(resid ** 2)) / ss_tot if ss_tot > 0 else 0.0
        change = float(slope * (xs[-1] - xs[0]))
        if r2 < _DRIFT_MIN_R2 or abs(change) < std:
            continue
        span_s = float(xs[-1] - xs[0])
        out.append({
            "metric": key,
            "unit": pts[-1][2],
            "direction": "rising" if slope > 0 else "falling",
            "windows": len(pts),
            "first": round(float(ys[0]), 2),
            "last": round(float(ys[-1]), 2),
            "change": round(change, 2),
            "r2": round(r2, 3),
            "span_days": round(span_s / 86400.0, 2),
            # significance margin — how many noise-std the drift covers
            "_strength": abs(change) / std,
        })
    out.sort(key=lambda r: -r["_strength"])
    for r in out:
        r.pop("_strength")
    return out[:5]


def _recoveries(snapshots: list[dict[str, Any]],
                alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Data self-evidence: did the offending metric fall back after the alert?

    For each recent alert, locate its snapshot by window_end, then scan the
    LATER windows: warn/critical subjects recover when every offending
    metric is back to info; offline/stale subjects recover when the data
    status is real again. No later window → recovered=None (unknown, never
    guessed). Offending metrics unidentifiable → None as well.
    """
    stamped: list[tuple[float, dict[str, Any]]] = []
    for s in snapshots:
        we = _parse_epoch(s.get("window_end"))
        if we is not None:
            stamped.append((we, s))
    if not stamped:
        return []
    out: list[dict[str, Any]] = []
    recent = [a for a in alerts
              if isinstance(a.get("ts"), (int, float)) and a.get("subject")]
    recent.sort(key=lambda a: float(a["ts"]))
    for a in recent[-5:]:
        ts = float(a["ts"])
        subject = str(a["subject"])
        # the alert's own window: exact window_end match, else the newest
        # window at/before the alert timestamp (derivation lag tolerance)
        alert_we = _parse_epoch(a.get("window_end"))
        base_idx = None
        for i, (we, _s) in enumerate(stamped):
            if alert_we is not None and abs(we - alert_we) < 1.0:
                base_idx = i
                break
            if we <= ts:
                base_idx = i
        if base_idx is None:
            continue  # alert predates every archived window: no evidence
        base_snap = stamped[base_idx][1]
        offending: list[str] = []
        if subject in ("warn", "critical"):
            offending = [k for k, m in _metric_rows(base_snap).items()
                         if m.get("level") in ("warn", "critical")]
            if not offending:
                continue  # cannot name the offending metric: no claim
        later = stamped[base_idx + 1:]
        rec: dict[str, Any] = {
            "subject": subject,
            "alert_ts": ts,
            "recovered": None,
            "recovery_windows": None,
            "recovery_s": None,
        }
        if later:
            rec["recovered"] = False
            for j, (we, s) in enumerate(later, start=1):
                if subject in ("warn", "critical"):
                    rows = _metric_rows(s)
                    ok = all(k in rows and rows[k].get("level") == "info"
                             and isinstance(rows[k].get("mean"), (int, float))
                             for k in offending)
                else:
                    ok = str(s.get("status") or "") not in _NO_FACT_STATUSES
                if ok:
                    rec["recovered"] = True
                    rec["recovery_windows"] = j
                    rec["recovery_s"] = round(we - ts, 1)
                    break
        out.append(rec)
    out.reverse()  # newest alert first — the card reads the latest episode
    return out


def chronic_facts(snapshots: list[dict[str, Any]], alerts: list[dict[str, Any]],
                  *, now: float,
                  bucket_s: float | None = None) -> dict[str, Any]:
    """Cross-window chronic facts for the triage card (deterministic).

    ``snapshots``: archived analytics snapshot dicts, OLDEST-FIRST (same
    convention as build_trend_block). ``alerts``: alert ledger rows
    (acked included — recurrence is about history, not the open set).
    ``now``: epoch seconds, supplied by the caller (no clock here).
    ``bucket_s``: optional drift-fit aggregation bucket (seconds). Only the
    drift fit aggregates — recoveries keep raw-window precision (they scan
    the neighbourhood of the last few alerts) and recurrences read alert
    stamps only. None (default) reproduces the raw-window behavior exactly.
    Empty inputs yield empty fact arrays — never a fact without evidence.
    """
    snapshots = [s for s in snapshots if isinstance(s, dict)]
    alerts = [a for a in alerts if isinstance(a, dict)]
    ends = [we for s in snapshots if (we := _parse_epoch(s.get("window_end"))) is not None]
    span_days = round((ends[-1] - ends[0]) / 86400.0, 2) if len(ends) >= 2 else None
    return {
        "window_count": len(snapshots),
        "span_days": span_days,
        "recurrences": _recurrences(alerts, now),
        "drifts": _drifts(snapshots, bucket_s),
        "recoveries": _recoveries(snapshots, alerts),
    }