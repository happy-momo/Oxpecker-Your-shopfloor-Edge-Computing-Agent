"""Domain models and configuration for Oxpecker.

This is the contract everything else in the system builds against: the asset
registry (what equipment exists, its parameter specs, normal ranges and alarm
thresholds), the data sources that feed it, and the provider/LLM settings for
online vs offline model routing.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


# --------------------------------------------------------------------------- #
# Enums / value objects
# --------------------------------------------------------------------------- #
class SourceKind(str, Enum):
    MQTT = "mqtt"
    OPCUA = "opcua"
    MODBUS = "modbus"
    REST = "rest"


class TrendKind(str, Enum):
    SAWTOOTH = "sawtooth"
    WANDER = "wander"
    SHIFT = "shift"
    SPIKE = "spike"
    CLEAN = "clean"


class AlertLevel(str, Enum):
    INFO = "info"
    WARN = "warn"
    CRITICAL = "critical"
    # Trustworthiness-first additions: these do NOT mean a real alarm fired.
    # Real production data still yields only info/warn/critical. INSUFFICIENT
    # (n>0 but below min_samples) and UNKNOWN (n==0) are data-coverage verdicts
    # so that sparse/empty windows are never reported as "nominal".
    INSUFFICIENT = "insufficient"
    UNKNOWN = "unknown"


class AssetState(str, Enum):
    """Machine/data-state verdict used across snapshot + read-gates + learn gate.

    ``healthy``/``partial`` are the only states where the data is trustworthy
    enough for confident conclusions. The rest are data-integrity verdicts that
    must stop (or downgrade) model interpretation.
    """
    HEALTHY = "healthy"            # data sufficient + fresh
    PARTIAL = "partial"            # data present but coverage below threshold
    INSUFFICIENT = "insufficient"  # data present but below min_samples
    UNKNOWN = "unknown"            # no data at all (n==0)
    OFFLINE = "offline"            # consecutive empty windows -> abnormal disconnection
    STALE = "stale"                # data exists but read past its freshness window
    PLANNED_DOWNTIME = "planned_downtime"  # inside a configured planned-downtime window


class TrustLevel(str, Enum):
    """Deterministic trust mapping from AssetState (pure logic, not LLM-judged)."""
    FULL = "full"
    PARTIAL = "partial"
    LOW = "low"
    NONE = "none"


class ModelRole(str, Enum):
    ONLINE = "online"   # strong model, e.g. hosted API
    OFFLINE = "offline"  # local Ollama
    ROUTINE = "routine"  # cheap local path for routine monitoring


# --------------------------------------------------------------------------- #
# Metric spec: one measurable parameter of an asset.
# --------------------------------------------------------------------------- #
@dataclass
class MetricSpec:
    key: str
    unit: str = ""
    norm_min: float | None = None
    norm_max: float | None = None
    # alarm bands: a warning fires above warn_max / below warn_min, etc.
    warn_min: float | None = None
    warn_max: float | None = None
    crit_min: float | None = None
    crit_max: float | None = None
    description: str = ""
    # how long a value must stay outside a band (in samples/window) before it counts
    persist: int = 1
    # minimum number of samples required before this metric yields a confident
    # (info/warn/critical) verdict. 0 = no lower bound (legacy behavior). Below
    # this the metric is tagged INSUFFICIENT so sparse data is never reported
    # as nominal — a data-quality gate, not an alarm.
    min_samples: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- #
# Trustworthiness badge / metadata + audit ledger record.
# --------------------------------------------------------------------------- #
@dataclass
class MetaData:
    """Machine-generated ground-truth about a snapshot's data scope.

    Rendered as the front-matter of a report so the LLM references *deterministic*
    facts about coverage/provider/degradation instead of re-deriving (and possibly
    inventing) them. Constructor-level fields are set by the allocator; the rest
    default to a safe/empty state so a minimal dict never crashes rendering.
    """
    asset_id: str = ""
    status: AssetState = AssetState.HEALTHY
    trust: TrustLevel = TrustLevel.FULL
    sample_count: int = 0
    expected_samples: int = 0
    coverage: float = 0.0              # 0..1 ratio of actual / expected samples
    window_start: str = ""
    window_end: str = ""
    actual_span_s: float = 0.0
    data_source: str = ""
    provider: str = ""
    degraded: bool = False
    generated_at: str = ""
    state_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["trust"] = self.trust.value
        return d


@dataclass
class RunLogEntry:
    """One append-only audit record saying what happened (incl. failures) so a
    missing report day is traceable instead of silently absent."""
    asset_id: str = ""
    date: str = ""            # YYYY-MM-DD
    kind: str = ""            # run_once|monitor|deep_report|learn|qa|ack|feedback|notify|serve_start
    outcome: str = ""         # ok|no_data|provider_failed|exception|gated
    reason: str = ""
    detail: str = ""
    timestamp: str = ""
    # audit enrichment: who/what triggered the action and how long it took.
    # "cron" vs "hmi" distinguishes scheduled from manual runs; elapsed_s makes
    # a stuck provider visible; window_end links the row to the analyzed data.
    actor: str = ""
    elapsed_s: float | None = None
    window_end: str = ""
    # v0.8.7: token accounting for the LLM row kinds (qa/deep_report/learn/
    # monitor). Without this the "cost by design" claim is unobservable —
    # usage was captured per call but never persisted anywhere. Sum over the
    # audited rows to get per-asset spend; None = row involved no model call.
    tokens_in: int | None = None
    tokens_out: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- #
# Asset spec: one piece of equipment.
# --------------------------------------------------------------------------- #
@dataclass
class AssetSpec:
    asset_id: str
    name: str
    description: str = ""
    kind: str = "machine"
    metrics: list[MetricSpec] = field(default_factory=list)
    # free-text scene metadata injected as context (the "background knowledge")
    scenario_notes: list[str] = field(default_factory=list)
    # sampling
    sample_freq_s: float = 1.0
    window_s: int = 60
    # planned-downtime windows during which an empty window is EXPECTED (not an
    # offline fault). Each entry: {"start": iso, "end": iso}. Empty = no windows.
    downtime_windows: list[dict] = field(default_factory=list)
    enabled: bool = True

    def metric(self, key: str) -> MetricSpec | None:
        return next((m for m in self.metrics if m.key == key), None)


# --------------------------------------------------------------------------- #
# Data source spec
# --------------------------------------------------------------------------- #
@dataclass
class SourceSpec:
    kind: SourceKind
    asset_id: str
    # protocol-specific params (node_map / register_map / json_path ...)
    params: dict[str, Any] = field(default_factory=dict)
    # transport
    url: str = ""
    topic: str = ""
    poll_interval_s: float = 1.0
    credential_id: str = ""
    credentials: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Provider spec (online vs offline model routing)
# --------------------------------------------------------------------------- #
@dataclass
class ProviderSpec:
    role: ModelRole
    model_preset: str = ""
    model: str = ""
    api_base: str = ""
    # A3: 120 s was too tight for deep reports on a small local model — live
    # 30-metric reports ran 90–135 s (200 s+ under contention), and a client
    # timeout does NOT stop the provider generating: the compute is burned
    # anyway and the retry chain then trips freshness gates. 240 s covers the
    # observed tail; stagger report/learn crons to avoid contention.
    # 2026-12-21: semantics narrowed to a SINGLE agent-iteration budget — a
    # watchdog hook aborts a stuck iteration at this deadline, while healthy
    # multi-turn continuation (thinking models burn 2 truncated turns before
    # the answer) gets the full total_timeout_s instead of being killed by
    # elapsed wall time. 300 s covers one qwen3-class thinking turn on GPU.
    timeout_s: float = 300.0
    # Hard ceiling for the WHOLE run (all iterations + tools). 0 = auto:
    # timeout_s × 3, mirroring nanobot's truncated-output continuation cap
    # (3 turns). Guards stalls the iteration-boundary watchdog cannot see
    # (hung tool execution, silent stream).
    total_timeout_s: float = 0.0
    max_tokens: int = 4096
    # total context window (input + output tokens) the provider accepts.
    # Used to budget large prompts (e.g. the learn evidence pack) BEFORE the
    # call, so an oversized prompt fails honestly instead of burning a
    # provider round-trip and tripping the circuit breaker. 0 = unknown.
    context_tokens: int = 0


# --------------------------------------------------------------------------- #
# Notification channel spec (outbound alert webhook, v0.11)
# --------------------------------------------------------------------------- #
@dataclass
class NotificationChannelSpec:
    """One outbound webhook destination for alerts (generic JSON POST).

    The endpoint URL may embed a secret (DingTalk access_token lives in the
    query string), so it is NEVER stored in the config JSON: ``secret_ref``
    names a CredentialVault entry holding {"url": ..., "headers": json-str}.
    The config only carries routing + rendering, which are safe to display.
    """
    id: str
    name: str = ""
    enabled: bool = True
    secret_ref: str = ""
    # routing: "warn" admits warn+critical, "critical" admits critical — and
    # BOTH admit the offline/stale data faults (a dead PLC is always worth a
    # push; subjects can narrow that explicitly).
    min_level: str = "critical"      # warn | critical
    assets: list[str] = field(default_factory=list)    # empty = all assets
    subjects: list[str] = field(default_factory=list)  # empty = all subjects
    # JSON body template with {placeholder} slots; empty = built-in default
    # (a text-message shape that WeCom accepts as-is; DingTalk/mail gateways
    # supply their own template — see docs/manual.md).
    template: str = ""
    timeout_s: float = 10.0
    # per (channel, dedup_key) suppression window on top of the ledger dedup
    cooldown_s: int = 300

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- #
# Top-level advisor config
# --------------------------------------------------------------------------- #
@dataclass
class AdviserConfig:
    workspace: Path = Path(".")

    defaults: dict[str, Any] = field(default_factory=dict)
    providers: dict[str, ProviderSpec] = field(default_factory=dict)
    assets: list[AssetSpec] = field(default_factory=list)
    sources: list[SourceSpec] = field(default_factory=list)
    # v0.11: outbound alert webhook channels (empty = feature off, zero
    # behavior change). Configured live from the HMI Settings page.
    notification_channels: list[NotificationChannelSpec] = field(default_factory=list)

    monitor_interval_s: float = 60.0
    # v0.8.1: how the scheduler turns periodic pulls into analysis windows.
    # "legacy" (default) = pull the full [now-window_s, now) window every tick;
    # behavior unchanged. "watermark" = pull only [last_pull_end, now) each tick
    # and assemble the analysis window in the scheduler — for buffered
    # connectors (MQTT / OPC UA) whose `pull` is a destructive drain, the legacy
    # mode double-counts the overlap when interval < window_s (every overlapping
    # sample is consumed by the first pull that covers it, halving coverage);
    # the watermarked assembly hands every sample to exactly one window.
    window_assembly: str = "legacy"
    deep_report_cron: str = "0 6 * * *"  # daily 6am deep report
    learn_cron: str = "0 3 * * *"        # daily 3am history learning
    # v0.7: retrospective evaluation loop (measures whether the learned
    # knowledge actually improves answers). Empty string = disabled (default):
    # the loop costs local-model calls daily, so it must be opted into.
    eval_cron: str = ""                  # e.g. "0 4 * * *" — after learn (3am)
    eval_cases_per_asset: int = 5        # stratified sample size per pass
    eval_reviewer_role: str = "routine"  # reviewer model role (local by default)
    # P0 (scale-out): deep-report/learn/eval cron jobs run as background tasks
    # (fire-and-forget with a semaphore cap) instead of blocking the scheduler
    # tick. Local models (Ollama) are safest at concurrency 1-2: 2 balances
    # throughput against per-call timeout inflation. With N assets hitting the
    # same cron slot, the tick stays ~N×(pull+analyze) while LLM calls queue in
    # the background — without this, a 100-asset day-jobs tick runs ~50 minutes
    # and every snapshot goes STALE past data_freshness_s (the 03:00 avalanche).
    max_concurrent_jobs: int = 2
    # P2 (scale-out): assets are pulled/analyzed per tick in shards of this size
    # (asyncio.gather). run_once is already per-asset serialized and the numeric
    # work runs in the thread pool, so sharding cuts tick time ~N×(pull+analyze)
    # to ~N/shard without changing any ordering guarantee per asset. The tick
    # has ALWAYS been best-effort (monitor_interval_s is a floor, not a deadline)
    # — sharding only stops it from stretching linearly with the fleet size.
    # 1 reproduces legacy strictly-serial behavior for debugging.
    max_shard_size: int = 8

    # v0.8.4 (reliability): LLM gateway governance — per-provider circuit
    # breaker + interactive-vs-batch priority lane.
    # After provider_breaker_threshold consecutive failures a provider is
    # skipped for provider_breaker_cooldown_s seconds (doubling up to 15 min
    # on repeated outages). Without this, every request against a dead
    # online provider pays the full timeout_s before degrading — an operator
    # asking a question during an outage waits 30+ s for EVERY ask.
    provider_breaker_threshold: int = 3
    provider_breaker_cooldown_s: float = 60.0
    # Gateway-level concurrency cap across ALL LLM calls (QA, reports, learn,
    # eval). The local-model sweet spot is 1-2; the default leaves one spare
    # permit so an interactive QA can slip past two in-flight background jobs
    # (priority lane) instead of queueing behind them. Tune with your model's
    # real concurrency budget, not your CPU count.
    llm_max_concurrent: int = 3

    # context budget for offline model routing
    history_top_k: int = 6
    history_max_chars: int = 2400

    # ---- trustworthiness / data-integrity tuning (defaults == legacy behavior) ----
    # P1: how old a snapshot (window_end vs now) may be before it is treated as
    # missing/stale by the read gates (ask/monitor/report) and the learn gate.
    data_freshness_s: int = 3600
    # N2: coverage ratio (actual/expected samples) below this marks the snapshot
    # PARTIAL (analyzable but low-confidence).
    coverage_threshold: float = 0.8
    # P1 (real-source calibration): coverage within this fraction of 1.0 still
    # counts as HEALTHY in the STATE verdict — a real polled source (OPC UA)
    # can never reach exactly 1.0 because its samples carry the DEVICE clock
    # while the analysis window is cut on the LOCAL clock (measured 0.967 on
    # a healthy device). Affects the state/trust verdict ONLY: the numeric
    # coverage stays honest in the snapshot. Must stay well below
    # coverage_threshold / 2 so a genuinely thin window can never be promoted
    # to HEALTHY (validated at load time).
    coverage_full_tol: float = 0.05
    # N4: consecutive empty windows before the machine is judged OFFLINE
    # (abnormal disconnection), as opposed to a transient gap.
    max_empty_windows: int = 3
    # N9: regime label injected by the scheduler (replaces the hardcoded
    # "degrade"); a transport label for the analysis snapshot.
    analysis_regime: str = "clean"
    # v0.8: read gate strictness. "strict" (default) = the read gate also
    # rejects snapshots whose state classifies as offline/unknown/insufficient
    # or whose coverage is below the threshold — only trustworthy data reaches
    # the LLM. "off" = legacy freshness-only check.
    read_gate: str = "strict"
    # v0.8: report number verification. "stamp" (default) = a report whose
    # numbers don't match the snapshot is archived with a machine stamp and its
    # conclusion is withheld from the learning loop; "strict" = refuse to
    # archive; "off" = legacy unconditional archive.
    report_number_check: str = "stamp"
    # N7: learn input gate. off = legacy unconditional; soft = inject a
    # deterministic [confidence: low] declaration and write back; strict = skip
    # the learn pass (no LLM, no MEMORY.md write) on untrustworthy input.
    learn_gate: str = "soft"
    # v0.8: learn output validation gate — deterministic checks on the LLM's
    # returned MEMORY.md before persistence (structure, growth, section
    # deletion, numeric traceability against the injected evidence). "off"
    # restores the legacy zero-validation write.
    learn_validation: str = "on"
    # how many recent snapshot windows are rendered into the learner's
    # evidence block (and form the allowed-number set for validation)
    learn_evidence_snapshots: int = 6
    # character budget for the learn evidence block. The pack is trimmed
    # newest-window-first down to this size BEFORE prompting, and the
    # validator's allowed-number set is built from the SAME trimmed pack —
    # a fleet of 30+ metrics x 6 windows otherwise overruns small-model
    # context windows (measured 19k-27k tokens vs 16384 available).
    learn_evidence_max_chars: int = 12000
    # disk-fallback depth when the in-memory snapshot buffer is empty
    learn_snapshot_limit: int = 12
    # validation caps: numbers not traceable to injected evidence
    learn_validate_max_untraceable: int = 3
    learn_validate_max_untraceable_ratio: float = 0.15
    # old sections missing from the new memory beyond this ratio → reject
    learn_validate_max_section_deletion: float = 0.34
    # new memory may not exceed max(old * growth, 4000) characters
    learn_validate_max_growth: float = 3.0
    # numeric traceability tolerance (shared by learn validator and the
    # report number verifier): |v-a| <= max(tol_abs, tol_rel * |v|)
    learn_trace_tol_abs: float = 0.5
    learn_trace_tol_rel: float = 0.05
    # N6: memory retrieval. off = legacy "most recent" retrieval; keywords = a
    # lightweight stdlib relevance index (query-driven top-k); fts = SQLite
    # FTS5 bm25 ranking (v0.8.4, opt-in) — same interface, better ranking once
    # MEMORY.md grows past a few dozen sections. Falls back to keywords when
    # the sqlite build has no FTS5 support.
    memory_index: str = "off"
    # N8: memory conflict/staleness handling. off = ignore; flag = track claims
    # and mark numeric contradictions + expired facts for the retriever.
    # v0.8 default "conservative": a new claim contradicting an old one stays
    # "contested" (excluded from retrieval) unless its value is corroborated by
    # snapshot evidence — hallucinated corrections can no longer auto-win.
    memory_conflict_policy: str = "conservative"
    # N8: a claim older than this (seconds) is considered stale during retrieval.
    memory_decay_s: int = 7776000  # 90 days
    # P2: record append-only runlog.jsonl for every asset.
    runlog_enabled: bool = True
    # Retention: keep at most this many snapshot files / runlog+alert rows per
    # asset. Older files are pruned on each archived snapshot so a long-running
    # edge deployment cannot fill its disk (0 = unlimited, legacy behavior).
    max_snapshots: int = 2000
    max_runlog_rows: int = 10000
    # M-1 (0.8.8): archived deep reports (one dir per asset per day) were
    # the one unbounded store on disk. 90 days of daily reports ≈ default.
    max_reports: int = 90
    # M-1 (0.8.8): operator feedback ledger cap (rows per asset).
    max_feedback_rows: int = 2000
    # Triage chronic facts look back this many DAYS of archived snapshots
    # ("multi-day drift" must mean days at any sampling cadence — a row-count
    # window silently shrinks to minutes when collection gets dense). 7 aligns
    # with the card's 本周 recurrence wording. A hard row cap inside the triage
    # builder bounds the disk reads; 0 = span filter off (cap only).
    chronic_span_days: float = 7.0
    # Whole-workspace disk budget in MB (0 = off, default — zero behavior
    # change). The per-store retention caps bound ROWS/FILES, not bytes: a
    # fleet of dense-sampling assets can still outgrow a small edge disk.
    # When the workspace exceeds the budget the self-monitor prunes the
    # OLDEST snapshots across assets (facts, regenerable by waiting) — never
    # MEMORY/feedback/claims (the learned knowledge is the product's asset).
    workspace_budget_mb: int = 0
    # Self-monitoring: the agent watches the machines; these knobs let it
    # watch ITSELF and push a "self" alert through the same webhook channels
    # when a health condition persists. 0 = self-checks off (default).
    # Interval floor 30s; conditions must hold for 2 consecutive checks
    # before firing (a single slow tick is not an incident).
    selfcheck_interval_s: float = 0.0
    # Provider success rate below this (over the recent audited window,
    # minimum sample size enforced in code) raises a self alert.
    selfcheck_llm_success_min: float = 0.5
    # Queued LLM waiters above this signal a saturated gateway.
    selfcheck_queue_max: int = 8

    # ---- HMI (human-machine interface) settings ----------------------------
    # Shared access PIN for the single-user B/S web UI. "none" (default) = LAN
    # open (read-only remote). Any other string enables the PIN gate: the UI
    # exchanges it for a short-lived HMAC token via POST /api/auth/pin, and can
    # rotate it at runtime via POST /api/auth/change-pin (new PINs must be ≥8
    # chars; short legacy values keep working but should be upgraded).
    hmi_pin: str = "none"
    # Host-header allowlist (FastAPI TrustedHostMiddleware). Empty list (the
    # default) disables the check entirely — today's behavior, the LAN is the
    # boundary. Entries are BARE hostnames (starlette strips the request port
    # before matching): ["adviser.plant.local"] behind a reverse proxy so a
    # forged Host header cannot smuggle cache poisoning or password resets.
    trusted_hosts: list[str] = field(default_factory=list)
    # Web server bind config for the built-in `oxpecker serve --web` mode.
    hmi_host: str = "0.0.0.0"
    hmi_port: int = 8000
    # Optional native TLS for the built-in web server (PEM paths). Both must
    # be set together; empty (default) serves plain HTTP — put a reverse proxy
    # in front for HTTPS, or use these for a self-contained TLS deployment.
    hmi_ssl_certfile: str = ""
    hmi_ssl_keyfile: str = ""

    # Demo mode: inject a deterministic MockGateway (no nanobot/LLM needed) and
    # seed the workspace with rich historical data on startup. For local testing
    # and offline presentations; production configs leave this false.
    demo: bool = False

    def asset(self, asset_id: str) -> AssetSpec | None:
        return next((a for a in self.assets if a.asset_id == asset_id), None)