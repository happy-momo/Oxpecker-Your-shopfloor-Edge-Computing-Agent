"""Configuration loading and file I/O for Oxpecker.

Adviser config is stored as JSON documents: an Oxpecker file plus per-asset
profiles (ASSET.md is rendered from the asset spec). This keeps configs
human-editable and diff-friendly while still being validated into dataclasses.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .model import (
    AdviserConfig,
    AssetSpec,
    MetricSpec,
    NotificationChannelSpec,
    ProviderSpec,
    SourceSpec,
    SourceKind,
    ModelRole,
)


def _metric_from_dict(d: dict[str, Any]) -> MetricSpec:
    return MetricSpec(
        key=d["key"],
        unit=d.get("unit", ""),
        norm_min=d.get("norm_min"),
        norm_max=d.get("norm_max"),
        warn_min=d.get("warn_min"),
        warn_max=d.get("warn_max"),
        crit_min=d.get("crit_min"),
        crit_max=d.get("crit_max"),
        description=d.get("description", ""),
        persist=d.get("persist", 1),
        min_samples=d.get("min_samples", 0),
    )


def asset_from_dict(d: dict[str, Any]) -> AssetSpec:
    return AssetSpec(
        asset_id=d["asset_id"],
        name=d.get("name", d["asset_id"]),
        description=d.get("description", ""),
        kind=d.get("kind", "machine"),
        metrics=[_metric_from_dict(m) for m in d.get("metrics", [])],
        scenario_notes=list(d.get("scenario_notes", [])),
        sample_freq_s=d.get("sample_freq_s", 1.0),
        window_s=d.get("window_s", 60),
        downtime_windows=list(d.get("downtime_windows", [])),
        enabled=bool(d.get("enabled", True)),
    )


def notification_channel_from_dict(d: dict[str, Any]) -> NotificationChannelSpec:
    """Parse + validate one notification channel (shared by loader and API).

    Raises OxError with a stable code on any invalid field — the same
    fail-fast discipline as the trust-chain enum switches: a typo must not
    silently disable the night shift's only alert outlet.
    """
    import math
    from ..errors import OxError
    from ..core.notify import validate_template

    channel_id = str(d.get("id", ""))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", channel_id):
        raise OxError("notify_id_invalid")
    name = str(d.get("name", "")).strip()
    if not name:
        raise OxError("notify_name_required")
    min_level = str(d.get("min_level", "critical"))
    if min_level not in ("warn", "critical"):
        raise OxError("notify_min_level")
    subjects = [str(s) for s in d.get("subjects", [])]
    # "self" = agent self-alerts (scheduler stall / LLM collapse / disk budget);
    # kept OUT of the machine-fault vocabulary so a channel must opt in.
    if any(s not in ("warn", "critical", "offline", "stale", "self") for s in subjects):
        raise OxError("notify_subject_invalid")
    timeout_s = d.get("timeout_s", 10.0)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) \
            or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 30:
        raise OxError("notify_timeout_range")
    cooldown_s = d.get("cooldown_s", 300)
    if isinstance(cooldown_s, bool) or not isinstance(cooldown_s, int) \
            or not 0 <= cooldown_s <= 86400:
        raise OxError("notify_cooldown_range")
    template = str(d.get("template", "") or "")
    validate_template(template)
    return NotificationChannelSpec(
        id=channel_id,
        name=name,
        enabled=bool(d.get("enabled", True)),
        secret_ref=str(d.get("secret_ref", "") or ""),
        min_level=min_level,
        assets=[str(a) for a in d.get("assets", [])],
        subjects=subjects,
        template=template,
        timeout_s=float(timeout_s),
        cooldown_s=int(cooldown_s),
    )


# keys load_config consumes at the top level (defaults/providers/assets/
# sources are consumed separately and not listed here)
_KNOWN_TOP_KEYS = frozenset({
    "workspace", "defaults", "providers", "assets", "sources",
    "notification_channels",
    "monitor_interval_s", "window_assembly", "deep_report_cron",
    "learn_cron", "eval_cron", "eval_cases_per_asset",
    "eval_reviewer_role", "max_concurrent_jobs", "max_shard_size",
    "provider_breaker_threshold", "provider_breaker_cooldown_s",
    "llm_max_concurrent", "history_top_k", "history_max_chars",
    "data_freshness_s", "coverage_threshold", "coverage_full_tol",
    "max_empty_windows", "analysis_regime", "read_gate",
    "report_number_check", "learn_gate", "learn_validation",
    "learn_evidence_snapshots", "learn_evidence_max_chars", "learn_snapshot_limit",
    "learn_validate_max_untraceable", "learn_validate_max_untraceable_ratio",
    "learn_validate_max_section_deletion", "learn_validate_max_growth",
    "learn_trace_tol_abs", "learn_trace_tol_rel",
    "memory_index", "memory_conflict_policy", "memory_decay_s",
    "runlog_enabled", "max_snapshots", "max_runlog_rows", "max_reports",
    "max_feedback_rows", "chronic_span_days",
    "workspace_budget_mb", "selfcheck_interval_s",
    "selfcheck_llm_success_min", "selfcheck_queue_max",
    "hmi_pin", "trusted_hosts", "hmi_host", "hmi_port",
    "hmi_ssl_certfile", "hmi_ssl_keyfile", "demo",
})


def _warn_unknown_keys(raw: dict[str, Any], path: Path) -> None:
    """Warn (not fail) about top-level keys load_config will never read.

    A typo like "read_gte: strict" previously fell through every raw.get to
    the default — the protective gate silently disabled with zero signal.
    Strict validation of VALUES already exists (enum fields raise); this only
    catches KEYS that do not match anything, which is always a mistake.
    """
    unknown = sorted(set(raw) - _KNOWN_TOP_KEYS)
    if unknown:
        import sys
        print(f"[config] {path}: unknown top-level keys ignored: "
              f"{', '.join(unknown)}", file=sys.stderr)


# buffered connectors drain their buffer destructively on pull: with legacy
# full-window pulls and monitor_interval_s < window_s, every overlapping
# sample is consumed by the FIRST pull that covers it — coverage silently
# pinned near interval/window forever. REST re-fetches on demand and is safe.
_BUFFERED_SOURCE_KINDS = frozenset({SourceKind.MQTT, SourceKind.OPCUA, SourceKind.MODBUS})


def _warn_legacy_window_trap(raw: dict[str, Any], path: Path,
                             sources: list[SourceSpec],
                             assets: list[AssetSpec]) -> None:
    """Warn (not fail) when legacy assembly will silently halve coverage.

    The shipped configs all declare "watermark" explicitly; a hand-written
    config that omits the key falls back to "legacy" and — for buffered
    connectors ticking faster than the analysis window — loses every
    overlapping sample with zero signal. Same discipline as
    _warn_unknown_keys: loud stderr warning, never a hard failure.
    """
    if raw.get("window_assembly", "legacy") != "legacy":
        return
    buffered = sorted({s.kind.value for s in sources
                       if s.kind in _BUFFERED_SOURCE_KINDS})
    if not buffered:
        return
    interval = float(raw.get("monitor_interval_s", 60.0))
    max_window = max((a.window_s for a in assets if a.enabled), default=0)
    if interval >= max_window:
        return
    import sys
    print(f"[config] {path}: window_assembly defaults to 'legacy' with buffered "
          f"sources ({', '.join(buffered)}) and monitor_interval_s={interval:g} "
          f"< window_s={max_window:g} — overlapping pulls drain samples once, "
          f"halving coverage. Set \"window_assembly\": \"watermark\".",
          file=sys.stderr)


def load_config(path: str | Path) -> AdviserConfig:  # noqa: C901 — flat parsing
    """Load an Oxpecker config JSON into dataclasses."""
    p = Path(path)
    with open(p, encoding="utf-8") as f:
        raw: dict[str, Any] = json.load(f)
    raw = dict(raw)
    raw.setdefault("defaults", {})
    raw["defaults"] = dict(raw["defaults"])
    raw["defaults"].setdefault("_source_file", str(p.resolve()))

    _warn_unknown_keys(raw, p)

    providers: dict[str, ProviderSpec] = {}
    for role, spec in (raw.get("providers") or {}).items():
        providers[role] = ProviderSpec(
            role=ModelRole(role),
            model_preset=spec.get("model_preset", ""),
            model=spec.get("model", ""),
            api_base=spec.get("api_base", ""),
            timeout_s=spec.get("timeout_s", 300.0),
            total_timeout_s=float(spec.get("total_timeout_s", 0.0)),
            max_tokens=spec.get("max_tokens", 4096),
            context_tokens=int(spec.get("context_tokens", 0)),
        )

    assets = [asset_from_dict(d) for d in raw.get("assets", [])]

    # Band sanity at load time: a crit band inside the norm band (or a
    # norm_min > norm_max typo) silently mis-tags in-norm samples as critical
    # (found by the weld-line simulation, 2026-12-19). The API validators catch
    # their own paths; this closes the hand-edited-JSON path.
    from ..server.band_check import validate_band_overlap
    for asset in assets:
        for m in asset.metrics:
            if m.norm_min is not None and m.norm_max is not None \
                    and m.norm_min > m.norm_max:
                raise ValueError(
                    f"asset {asset.asset_id} metric {m.key}: "
                    f"norm_min > norm_max ({m.norm_min} > {m.norm_max})")
            bands = {name: getattr(m, name) for name in (
                "norm_min", "norm_max", "warn_min", "warn_max",
                "crit_min", "crit_max")}
            overlap_err = validate_band_overlap(bands, metric_key=m.key)
            if overlap_err:
                raise ValueError(f"asset {asset.asset_id} metric {m.key}: {overlap_err}")

    # retention caps: reject obviously wrong values at load time instead of
    # silently letting the dataclass defaults win (an operator tuning these
    # down for a small disk must see the value actually take effect)
    max_snapshots = int(raw.get("max_snapshots", 2000))
    max_runlog_rows = int(raw.get("max_runlog_rows", 10000))
    max_reports = int(raw.get("max_reports", 90))
    max_feedback_rows = int(raw.get("max_feedback_rows", 2000))
    if max_snapshots < 10:
        raise ValueError(f"max_snapshots must be >= 10, got {max_snapshots}")
    if max_runlog_rows < 100:
        raise ValueError(f"max_runlog_rows must be >= 100, got {max_runlog_rows}")
    if max_reports < 7:
        raise ValueError(f"max_reports must be >= 7, got {max_reports}")
    if max_feedback_rows < 100:
        raise ValueError(
            f"max_feedback_rows must be >= 100, got {max_feedback_rows}")

    # v0.8 trust-chain switches: validate enum-valued fields at load time so a
    # typo fails fast instead of silently disabling a safety gate
    _ENUM_FIELDS = {
        "learn_validation": ("on", "off"),
        "memory_index": ("off", "keywords", "fts"),
        "memory_conflict_policy": ("off", "flag", "conservative"),
        "report_number_check": ("off", "stamp", "strict"),
        "read_gate": ("strict", "off"),
        "learn_gate": ("off", "soft", "strict"),
        "window_assembly": ("legacy", "watermark"),
    }
    for field_name, allowed in _ENUM_FIELDS.items():
        v = raw.get(field_name, None)
        if v is not None and v not in allowed:
            raise ValueError(
                f"{field_name} must be one of {allowed}, got {v!r}")

    # P1 (real-source calibration): the HEALTHY-state tolerance must stay well
    # below coverage_threshold / 2, or a genuinely thin window could be promoted
    # to HEALTHY (and FULL trust) — fail fast at load time, not silently.
    coverage_full_tol = float(raw.get("coverage_full_tol", 0.05))
    coverage_threshold = float(raw.get("coverage_threshold", 0.8))
    if not (0.0 <= coverage_full_tol < coverage_threshold / 2):
        raise ValueError(
            f"coverage_full_tol must be in [0, coverage_threshold/2) — "
            f"got {coverage_full_tol} with coverage_threshold={coverage_threshold}")

    # v0.8.4 gateway governance: sane breaker / concurrency bounds
    provider_breaker_threshold = int(raw.get("provider_breaker_threshold", 3))
    if provider_breaker_threshold < 1:
        raise ValueError(f"provider_breaker_threshold must be >= 1, got {provider_breaker_threshold}")
    provider_breaker_cooldown_s = float(raw.get("provider_breaker_cooldown_s", 60.0))
    if not (0.0 < provider_breaker_cooldown_s <= 3600.0):
        raise ValueError(f"provider_breaker_cooldown_s must be in (0, 3600], got {provider_breaker_cooldown_s}")
    llm_max_concurrent = int(raw.get("llm_max_concurrent", 3))
    if llm_max_concurrent < 1:
        raise ValueError(f"llm_max_concurrent must be >= 1, got {llm_max_concurrent}")

    sources: list[SourceSpec] = []
    for d in raw.get("sources", []):
        sources.append(SourceSpec(
            kind=SourceKind(d["kind"]),
            asset_id=d.get("asset_id", ""),
            params=d.get("params", {}),
            url=d.get("url", ""),
            topic=d.get("topic", ""),
            poll_interval_s=d.get("poll_interval_s", 1.0),
            credential_id=d.get("credential_id", ""),
            credentials=d.get("credentials", {}),
        ))

    _warn_legacy_window_trap(raw, p, sources, assets)

    notification_channels: list[NotificationChannelSpec] = []
    seen_channel_ids: set[str] = set()
    for d in raw.get("notification_channels", []) or []:
        channel = notification_channel_from_dict(d)
        if channel.id in seen_channel_ids:
            from ..errors import OxError
            raise OxError("notify_id_exists")
        seen_channel_ids.add(channel.id)
        # "_system" is the reserved self-monitor pseudo-asset (core.selfmon):
        # a channel may subscribe to agent self-alerts without a config asset.
        from ..core.selfmon import SYSTEM_ASSET_ID
        unknown_assets = (set(channel.assets) - {a.asset_id for a in assets}
                          - {SYSTEM_ASSET_ID})
        if unknown_assets:
            from ..errors import OxError
            raise OxError("notify_assets_unknown", ids=", ".join(sorted(unknown_assets)))
        notification_channels.append(channel)

    return AdviserConfig(
        workspace=Path(raw.get("workspace", ".")),
        defaults=raw.get("defaults", {}),
        providers=providers,
        assets=assets,
        sources=sources,
        notification_channels=notification_channels,
        monitor_interval_s=raw.get("monitor_interval_s", 60.0),
        window_assembly=raw.get("window_assembly", "legacy"),
        deep_report_cron=raw.get("deep_report_cron", "0 6 * * *"),
        learn_cron=raw.get("learn_cron", "0 3 * * *"),
        eval_cron=raw.get("eval_cron", ""),
        eval_cases_per_asset=int(raw.get("eval_cases_per_asset", 5)),
        eval_reviewer_role=raw.get("eval_reviewer_role", "routine"),
        max_concurrent_jobs=max(1, int(raw.get("max_concurrent_jobs", 2))),
        max_shard_size=max(1, int(raw.get("max_shard_size", 8))),
        provider_breaker_threshold=provider_breaker_threshold,
        provider_breaker_cooldown_s=provider_breaker_cooldown_s,
        llm_max_concurrent=llm_max_concurrent,
        history_top_k=raw.get("history_top_k", 6),
        history_max_chars=raw.get("history_max_chars", 2400),
        data_freshness_s=raw.get("data_freshness_s", 3600),
        coverage_threshold=coverage_threshold,
        coverage_full_tol=coverage_full_tol,
        max_empty_windows=raw.get("max_empty_windows", 3),
        analysis_regime=raw.get("analysis_regime", "clean"),
        read_gate=raw.get("read_gate", "strict"),
        report_number_check=raw.get("report_number_check", "stamp"),
        learn_gate=raw.get("learn_gate", "soft"),
        learn_validation=raw.get("learn_validation", "on"),
        learn_evidence_snapshots=int(raw.get("learn_evidence_snapshots", 6)),
        learn_evidence_max_chars=int(raw.get("learn_evidence_max_chars", 12000)),
        learn_snapshot_limit=int(raw.get("learn_snapshot_limit", 12)),
        learn_validate_max_untraceable=int(
            raw.get("learn_validate_max_untraceable", 3)),
        learn_validate_max_untraceable_ratio=float(
            raw.get("learn_validate_max_untraceable_ratio", 0.15)),
        learn_validate_max_section_deletion=float(
            raw.get("learn_validate_max_section_deletion", 0.34)),
        learn_validate_max_growth=float(raw.get("learn_validate_max_growth", 3.0)),
        learn_trace_tol_abs=float(raw.get("learn_trace_tol_abs", 0.5)),
        learn_trace_tol_rel=float(raw.get("learn_trace_tol_rel", 0.05)),
        memory_index=raw.get("memory_index", "off"),
        memory_conflict_policy=raw.get("memory_conflict_policy", "conservative"),
        memory_decay_s=raw.get("memory_decay_s", 7776000),
        runlog_enabled=raw.get("runlog_enabled", True),
        max_snapshots=max_snapshots,
        max_runlog_rows=max_runlog_rows,
        max_reports=max_reports,
        max_feedback_rows=max_feedback_rows,
        chronic_span_days=max(0.0, float(raw.get("chronic_span_days", 7.0))),
        workspace_budget_mb=max(0, int(raw.get("workspace_budget_mb", 0))),
        selfcheck_interval_s=max(0.0, float(raw.get("selfcheck_interval_s", 0.0))),
        selfcheck_llm_success_min=min(1.0, max(
            0.0, float(raw.get("selfcheck_llm_success_min", 0.5)))),
        selfcheck_queue_max=max(1, int(raw.get("selfcheck_queue_max", 8))),
        hmi_pin=raw.get("hmi_pin", "none"),
        trusted_hosts=raw.get("trusted_hosts", []),
        hmi_host=raw.get("hmi_host", "0.0.0.0"),
        hmi_port=raw.get("hmi_port", 8000),
        hmi_ssl_certfile=str(raw.get("hmi_ssl_certfile", "") or ""),
        hmi_ssl_keyfile=str(raw.get("hmi_ssl_keyfile", "") or ""),
        demo=raw.get("demo", False),
    )


def asset_to_asset_md(asset: AssetSpec) -> str:
    """Render an asset profile into ASSET.md (scene metadata / background knowledge)."""
    lines: list[str] = [
        f"# Asset: {asset.name}",
        f"id: {asset.asset_id}",
        f"kind: {asset.kind}",
        f"description: {asset.description}",
        "",
        f"sample_freq_s: {asset.sample_freq_s}",
        f"window_s: {asset.window_s}",
        "## Parameters",
    ]

    def _bound(value: float | None, absent: str) -> str:
        return str(value) if value is not None else absent

    for m in asset.metrics:
        band = ""
        if m.norm_min is not None or m.norm_max is not None:
            band += f"normal=[{_bound(m.norm_min, '-inf')},{_bound(m.norm_max, 'inf')}]"
        if m.warn_max is not None or m.warn_min is not None:
            band += f" warn=[{_bound(m.warn_min, '-inf')},{_bound(m.warn_max, 'inf')}]"
        if m.crit_max is not None or m.crit_min is not None:
            band += f" critical=[{_bound(m.crit_min, '-inf')},{_bound(m.crit_max, 'inf')}]"
        lines.append(f"- `{m.key} [{m.unit}]` {m.description} {band}".rstrip())

    if asset.downtime_windows:
        lines += ["", "## Planned Downtime"]
        lines += [f"- {json.dumps(w, ensure_ascii=False, sort_keys=True)}"
                  for w in asset.downtime_windows]
    if asset.scenario_notes:
        lines += ["", "## Scenario Background", *[f"- {n}" for n in asset.scenario_notes]]
    return "\n".join(lines)


def ensure_default_asset_md(asset: AssetSpec, assets_dir: Path) -> Path:
    """Write ASSET.md on first run; returns its path."""
    d = assets_dir / asset.asset_id
    d.mkdir(parents=True, exist_ok=True)
    p = d / "ASSET.md"
    if not p.exists():
        p.write_text(asset_to_asset_md(asset), encoding="utf-8")
    return p