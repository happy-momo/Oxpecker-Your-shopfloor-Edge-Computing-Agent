<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/oxpecker-dark.svg"/>
  <img src="docs/oxpecker.svg" alt="Oxpecker mark" width="104"/>
</picture>

# Oxpecker

### The industrial LLM agent that refuses to hallucinate your measurements.

**Measure with code. Explain with an LLM. Refuse when the data can't be trusted.**

*Your machines already produce the data. Oxpecker turns it into trustworthy,
plain-language answers — on a fanless edge PC, with every number auditable.*

**啄牛鸟：先算清楚，再解释；数据不可信时，诚实拒绝。**

[中文说明](docs/README.zh-CN.md) · [Why Oxpecker](#why-oxpecker) · [Quick Start](#quick-start) · [Screenshots](#see-it-running) · [Architecture](#architecture) · [Deployment](#deployment) · [Design notes](DESIGN.md)

[![CI](https://img.shields.io/github/actions/workflow/status/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent?style=flat-square&label=release&color=0E9C97)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/releases)
[![Tests](https://img.shields.io/badge/tests-494%20passing-2ea44f?style=flat-square)](tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Backend](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](oxpecker/server/app.py)
[![HMI](https://img.shields.io/badge/HMI-Vue%203-42B883?style=flat-square&logo=vuedotjs&logoColor=white)](hmi/)
[![Deploy](https://img.shields.io/badge/Deploy-Docker%20%7C%20systemd-2496ED?style=flat-square&logo=docker&logoColor=white)](deploy/README.md)

**⭐ If trust-first industrial AI is worth building, star the repo — it tells us
which direction to take next, and helps other engineers find it.**

</div>

## See it running

One command, no model account, no plant network — the offline demo seeds a
five-asset fleet with live charts, alerts, Q&A, and an audit trail:

```bash
docker run -p 8000:8000 ghcr.io/happy-momo/oxpecker:latest
# open http://localhost:8000
```

| **Fleet overview** | **Alert center** |
|---|---|
| <img src="docs/screenshots/overview.png" alt="Oxpecker demo fleet overview" width="100%"> | <img src="docs/screenshots/alerts.png" alt="Oxpecker demo alert center" width="100%"> |

<img src="docs/screenshots/asset-detail.png" alt="Oxpecker demo asset detail — live charts, deterministic verdict, separate AI interpretation" width="100%">

*Captured from the seeded offline demo; values are synthetic. The UI speaks
English and 简体中文 — [more screenshots below](#system-screenshots).*

| **FACTS** | **TRUST** | **INTERPRETATION** | **OPERATIONS** |
|---|---|---|---|
| Deterministic NumPy snapshots | Freshness and quality gates | Bounded, task-routed LLM context | FastAPI · Vue 3 · CLI |

> [!IMPORTANT]
> Oxpecker is an **advisory and observability system, not a safety controller**. Keep PLC interlocks, protective trips, and site safety procedures independent, and validate outputs with qualified personnel.
>
> Oxpecker 用于辅助分析与观测，**不是安全控制器**。请由专业人员验证结果，并保持 PLC 联锁、保护跳闸和现场安全规程独立有效。

<img src="docs/readme-hero-en.svg" alt="Oxpecker engineering atlas — evidence before inference" width="100%"/>

## Why Oxpecker

Most industrial LLM demos fail the same way: raw time series go straight into the
prompt, the model answers confidently, and nobody can tell whether the data behind
the answer was complete, fresh, or even present.

Oxpecker decouples **facts** from **interpretation**:

- **Facts are computed, not generated.** A deterministic numpy engine turns every
  collection window into an auditable `AnalyticsSnapshot` — statistics, threshold
  runs, trends, coverage, freshness. No model touches the numbers.
- **The LLM only explains.** Interpretation reads the snapshot; it can never write,
  edit, or invent a measurement.
- **Data quality gates the model.** Missing or stale data stops the model call
  *before* it happens, with the reason recorded. **Honest refusal is the feature** —
  an agent that says "I don't have trustworthy data right now" is worth more on a
  shopfloor than one that always answers.

**The oxpecker bird rides the rhino and warns it.** It doesn't steer the rhino —
it watches, and when danger approaches, it is the first to call out. That is the
contract this agent keeps with your equipment: observed facts, explicit
data-quality signals, and alarms that operators can inspect.

### How it compares

| | Raw telemetry → LLM | Grafana / SCADA dashboards | **Oxpecker** |
|---|---|---|---|
| Where numbers come from | Model-generated (can hallucinate) | Deterministic | **Deterministic numpy — the model never touches a measurement** |
| Stale / missing data | Answered anyway, confidently | Blank panel, no explanation | **Refuses before the model call, reason recorded** |
| Plain-language answers | ✅ but untrustworthy | ❌ charts only | ✅ status lines, deep reports, Q&A — grounded in the snapshot |
| Cost per answer | Every window through the model | No model cost | **Zero-token fact layer; a free local 7B model handles routine work** |
| Auditability | Prompt logs at best | Panel history | **Snapshot JSON + append-only runlog + git-versioned knowledge** |
| Learns each machine | ❌ | ❌ | ✅ per-asset `MEMORY.md`, operator feedback, quality-gated |

Oxpecker complements your SCADA/Grafana stack — it adds the interpretation and
knowledge layer on top of the telemetry you already collect, and never writes
to the plant.

## Who this is for / Who this is NOT for

**For:**

- Automation and process engineers who want plain-language status lines and daily
  reports on top of existing plant telemetry (OPC UA / Modbus / MQTT / REST).
- Edge-AI developers building LLM agents for manufacturing and OT environments,
  where a hallucinated measurement is worse than no answer.
- Operations teams that need **auditable** observability — snapshot JSON as the
  fact source, an append-only runlog, and versioned knowledge — not a black box.
- Developers of industrial observability platforms evaluating a connector →
  deterministic-analysis → gated-LLM → HMI architecture on modest edge hardware.

**NOT for:**

- **Safety-critical control.** Oxpecker never writes to PLCs and must never
  replace interlocks, protective trips, or emergency stops.
- **High-speed closed-loop control.** The loop is window-based analysis plus LLM
  interpretation, not millisecond-level control.
- **Compliance-grade measurement.** Generated prose is interpretation to be
  reviewed; the snapshot is the fact source, and qualified personnel validate
  both.

## What the agent actually does

Oxpecker runs a closed loop on an edge host, per monitored asset:

```
connect → collect → analyze (deterministic) → gate (trust decision) → interpret (LLM) → report / alert / learn
```

1. **Connect** — pull a collection window from the plant network through one of
   five built-in connectors: `simulator`, `REST`, `MQTT`, `OPC UA`, `Modbus TCP`.
2. **Analyze, deterministically** — a numpy engine turns the raw window into an
   `AnalyticsSnapshot`: statistics, band-exceedance runs, trends, coverage,
   sample counts, data freshness. **Every source metric and data-scope value in
   the snapshot is computed by this code, never generated by a model.** The
   narrative is model-generated and must still be checked against the snapshot
   and qualified personnel's judgment.
3. **Classify data quality and gate reads** — deterministic analysis records
   sample sufficiency, coverage, freshness, and consecutive-empty state in each
   snapshot. Before Q&A or report interpretation, a read gate refuses when the
   latest snapshot is missing, stale, or below the quality bar — the one
   exception being a thin window that already carries a deterministic
   warn/critical verdict, which passes degraded with an explicit low-confidence
   annotation so a real alarm is never buried by a coverage verdict. A fresh
   snapshot marked partial is never silently promoted to healthy: its
   trust/status metadata accompanies interpretation. The learning path applies
   its own configurable soft/strict gate before updating `MEMORY.md`.
4. **Interpret** — only for gate-passed snapshots, an LLM explains the facts:
   routine status lines, scheduled deep reports, and engineering Q&A. The
   snapshot, asset profile, and retrieved knowledge are injected as context —
   never the raw time series.
5. **Learn** — a scheduled daily pass distills "how this machine actually
   behaves" (observed limits, fault precursors, maintenance outcomes) into a
   per-asset `MEMORY.md` knowledge base, versioned with git and informed by
   operator feedback.
6. **Serve** — FastAPI REST + SSE with a browser HMI (overview, alerts, audit
   log, per-asset detail, configuration editor), plus a CLI for scripted
   operation and a demo mode that runs fully offline.

### What happens when data can't be trusted

| Data condition | Behavior |
|---|---|
| Fresh snapshot, sufficient samples and coverage | Deterministic analysis + interpretation, with the snapshot's data-scope metadata attached |
| Fresh snapshot, low coverage or insufficient samples | The read gate refuses **unless** the deterministic layer already computed a real warn/critical verdict — then it passes degraded with an explicit low-confidence annotation; the learning gate applies its configured soft/strict policy |
| No snapshot, or latest snapshot is stale | Q&A and deep-report read gates **refuse before a model call** and record the reason |

Consecutive empty windows are classified as insufficient/offline and recorded as
such. They are not equivalent to a missing/stale read-gate result: operators
should review the explicit state and confidence metadata before acting. This is
what makes outputs auditable: the snapshot JSON is the source of truth for
measurements, and report data-scope metadata is stamped by code. Review
model-written explanations against those facts; generated prose is not itself a
validated measurement.

### Performance and cost by design

Rather than quoting benchmark numbers that depend on your hardware and model
choice, Oxpecker's performance story is structural and verifiable in code:

- **Zero-token fact extraction.** The entire fact layer (statistics,
  exceedance, trends, coverage) runs in numpy with no model calls — the same
  window costs the same regardless of which LLM you pair with it.
- **Small context, not raw data.** Only the compressed snapshot JSON, the
  asset profile, and a capped slice of retrieved knowledge are injected
  (`history_max_chars` bounds it). A 7B-class local model can do routine work.
- **Task-based provider routing with automatic degradation.** Routine
  monitoring can run on a free local Ollama model; deep reports route to a
  stronger online model; if the network or API fails, the gateway falls back
  to the local model and stamps `degraded: true` on the output, so you always
  know which tier of model wrote a given report (compliance-friendly).
- **Runs on modest edge hardware.** Pure Python + numpy, no GPU required for
  the fact layer; bounded event bus and retention-capped storage (snapshots,
  audit runlog, alerts, archived reports, feedback, and task journal are all
  pruned or compacted by configured caps) are designed for fanless industrial
  PCs, not workstations.

## Features

**Protocol & ingestion**

- Connect to plant data through **5 built-in connectors** — `simulator`
  (drift + fault injection), `REST` pull, `MQTT`, `OPC UA`, `Modbus TCP` —
  behind one unified async collection interface.
- Add a custom source by implementing `DataSource.pull(window_start, window_end)`
  and `aclose()` and registering it in the source factory.

**Deterministic observation & trust gates**

- Compute per-window snapshots with statistics, threshold-band exceedance runs,
  trends, coverage, sample counts, and freshness — entirely in numpy.
- Classify every window: `healthy / partial / insufficient / unknown / offline /
  planned_downtime`, with trust levels derived deterministically (not LLM-judged).
- Refuse Q&A and deep reports on missing or stale snapshots **before** a model
  call, and record the refusal reason in the audit runlog.
- Recognize configured planned-downtime windows so an expected empty window is
  not reported as a fault.

**AI orchestration (via [nanobot](https://github.com/HKUDS/nanobot))**

- Route each task to the right provider tier: routine monitoring on a local
  model, deep reports on a stronger online model.
- Degrade automatically on timeout or API failure, stamping the output with
  `degraded: true` and the provider actually used.
- Inject bounded context only: compressed snapshot JSON, asset profile, and a
  capped slice of retrieved knowledge — never the raw time series.

**Serving & operations**

- Serve a browser HMI from FastAPI (REST + SSE): fleet overview, asset detail,
  alert center with acknowledgement, audit log, configuration editor — PIN
  protectable, responsive desktop and mobile layouts.
- Switch the HMI between Simplified Chinese and English. The first visit follows
  the browser language when supported; the operator's choice is saved locally
  in that browser.
- Operate from the CLI: one-shot collect/monitor/report/learn/ask/feedback
  commands for scripting, commissioning, and CI.
- Schedule deep reports, learning, and retrospective evaluation by cron — all
  three fire identically in web mode, headless `oxpecker serve`, and the CLI.
- Deploy as a single Docker Compose container or bare-metal systemd (hardened
  unit included); retention-capped storage fits fanless industrial PCs.

**Auditable knowledge loop**

- Distill each asset's observed behavior into a git-versioned `MEMORY.md`
  knowledge base — observed limits, fault precursors, maintenance outcomes.
- Record operator feedback and alert acknowledgements into the learning loop.
- Keep low-quality input out of verified knowledge with the configurable
  soft/strict learn gate.
- Score whether learned knowledge actually improves answers with the optional
  retrospective evaluation loop.
- Evaluate the full product surface offline: demo mode seeds a workspace and
  uses a mock gateway — no model account, no plant network.

## Quick Start

Requirements: Python 3.11+. For interpretation tasks, configure an online
model provider or [Ollama](https://ollama.com) with a local model. Collection
and deterministic analysis work without a model account. Install Node.js/npm
only when building or developing the HMI.

### Deploy in 30 seconds (Linux edge host)

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh
```

The installer auto-detects the deployment shape (Docker → Compose, otherwise
bare-metal systemd), generates a random HMI PIN and credential-encryption key,
starts the service with a simulator data source, health-checks it, and prints
the URL and PIN. Re-running is idempotent. See the
[deployment guide](deploy/README.md) for options (`--docker`, `--systemd`,
`--demo`, `--port`) and for swapping in real devices afterwards.

### Try it offline in 60 seconds (any OS, self-contained)

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
python3 -m venv .venv
source .venv/bin/activate        # POSIX (Windows: .venv\Scripts\activate)
pip install -e .
cd hmi && npm ci && npm run build && cd ..   # browser HMI (needs Node.js)
oxpecker web config.demo.json --demo
```

Open `http://localhost:8000`. Demo mode seeds a workspace and uses a mock
gateway — no model account, no plant network. Evaluate the full product
surface, then swap in real config. Skip the `npm` line only if you don't need
the browser UI (the API at `/docs` still works; the root page then shows
build instructions).

### Developer / custom install

#### 1. Install

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent

python3 -m venv .venv
source .venv/bin/activate        # POSIX (Windows: .venv\Scripts\activate)
pip install -e .
# optional but recommended — build the browser HMI once:
cd hmi && npm ci && npm run build && cd ..
```

> Every `oxpecker` command below assumes this venv is **activated**. From a new
> terminal, re-activate it first before running anything.

#### 2. Configure

```bash
cp config.sample.json config.json
$EDITOR config.json   # assets / metrics / sources / providers / trust thresholds
oxpecker setup config.json
```

The checked-in sample is a complete simulator configuration. A minimal
single-asset configuration has this shape (sources are top-level and reference
their asset by ID):

```jsonc
{
  "workspace": "workspace",
  "monitor_interval_s": 30,        // collection cadence, per asset
  "data_freshness_s": 1800,        // older snapshots fail the read gate
  "coverage_threshold": 0.8,       // below this a fresh snapshot is "partial"
  "hmi_pin": "replace-with-a-strong-pin",
  "assets": [
    {
      "asset_id": "pump1",
      "name": "Feed pump",
      "kind": "pump",
      "window_s": 60,              // analysis window
      "metrics": [
        {
          "key": "temperature",    // must match the field name your source emits
          "unit": "degC",
          "norm_max": 70,
          "warn_max": 75,
          "crit_max": 85,
          "persist": 5,            // consecutive out-of-band samples before it counts
          "min_samples": 30        // below this the metric is INSUFFICIENT, never "nominal"
        }
      ]
    }
  ],
  "sources": [
    { "kind": "simulator", "asset_id": "pump1" }
  ]
}
```

The JSON above is illustrative; for a ready-to-run starting point, copy
[`config.sample.json`](config.sample.json) and edit it. Model presets referenced
by `providers` must exist in the nanobot runtime config at the path configured
by `defaults.config_path` (normally `nanobot.runtime.json`). Keep provider
credentials and deployment PINs out of version control. See the
[nanobot provider docs](https://github.com/HKUDS/nanobot) for supported
providers. Copy-ready provider configurations (local Ollama and online API)
are in the [LLM setup guide](docs/llm-setup.md).

#### 3. Run

```bash
# One window (collect → deterministic analysis → snapshot archive):
oxpecker run config.json pump1

# Continuous supervisor loop + browser HMI on :8000:
oxpecker web config.json --host 0.0.0.0 --port 8000
```

`oxpecker run` collects, analyzes, and archives one window; it does not require
an LLM. The web command starts the recurring collector, cron jobs, API, and
HMI. Open `http://localhost:8000` to use the fleet overview, asset details,
alerts, engineering Q&A, audit log, and settings. Every REST endpoint is
self-documented: with the backend running, browse the interactive API reference
at `http://localhost:8000/docs` (the OpenAPI JSON is at
`http://localhost:8000/openapi.json`) to integrate Oxpecker into your own tools.
The SPA must be built first
for this production-serving mode. Set a non-default `hmi_pin` and terminate
TLS before exposing the service to a network; see [Deployment](#deployment).
Use the language switch at the top of the navigation rail to choose
`zh-CN` or `en-US`; the selection persists in the current browser.

**Next steps:** [connect your first real device](docs/tutorials/connect-your-first-device.md)
(Modbus TCP walkthrough + OPC UA certificates) ·
[LLM setup](docs/llm-setup.md) · [Troubleshooting](docs/troubleshooting.md).

## System screenshots

Captured on 2026-12-10 from the seeded offline demo at 1600 × 1000. The values,
trends, and alerts are synthetic; asset names and descriptions come from the
demo configuration. These images show the product UI and are not evidence of
live equipment status or a production deployment. English views are shown in
[See it running](#see-it-running) above; below is the same product in 简体中文.

### 简体中文界面

| **01 / 设备总览** | **02 / 告警中心** |
|---|---|
| <img src="docs/screenshots/overview.zh-CN.png" alt="Oxpecker 演示模式中文设备总览" width="100%"> | <img src="docs/screenshots/alerts.zh-CN.png" alt="Oxpecker 演示模式中文告警中心" width="100%"> |

**03 / 资产详情 —** 指标实时趋势与阈值区间，以及设备判定、AI 解读和活跃告警。

<img src="docs/screenshots/asset-detail.zh-CN.png" alt="Oxpecker 演示模式中文资产详情，展示实时曲线和告警上下文" width="100%">

The overview surfaces fleet state, coverage, trends, and items needing
attention. The alert center supports filtering and acknowledgement; notes are
retained as operator feedback. Asset detail connects each metric's evidence to
the deterministic verdict and its separate AI interpretation.

## CLI Reference

All commands take the config path as the first argument:

| Command | Purpose |
|---|---|
| `oxpecker setup config.json` | Validate config, materialize per-asset `ASSET.md` profiles |
| `oxpecker run config.json <asset>` | Collect, analyze, and archive one snapshot window |
| `oxpecker monitor config.json <asset>` | Routine status line (routes to the routine/local provider) |
| `oxpecker report config.json <asset>` | Deep report (routes to the strong/online provider) |
| `oxpecker learn config.json [asset]` | Learning pass: distill run history into per-asset `MEMORY.md` |
| `oxpecker eval config.json [asset]` | Run one retrospective evaluation pass |
| `oxpecker ask config.json <asset> "question"` | Engineering Q&A against snapshot + knowledge base |
| `oxpecker feedback config.json <asset> "note"` | Record operator feedback into the learning loop |
| `oxpecker serve config.json` | Supervisor loop (no HMI) |
| `oxpecker web config.json [--demo]` | Supervisor + FastAPI HMI |

## Architecture

```mermaid
flowchart LR
  subgraph Edge["Edge host / 边缘主机"]
    DS["Plant sources<br/>Simulator · REST · MQTT<br/>OPC UA · Modbus TCP"] --> ING["Connectors<br/>unified async collection"]
    ING --> SUP["Supervisor<br/>per-asset schedule & mutual exclusion"]
    SUP --> ANA["Deterministic engine (numpy)<br/>stats · bands · trends · coverage"]
    ANA --> SNAP["AnalyticsSnapshot<br/>structured JSON facts"]
    SNAP --> GATE{"Data-quality classification<br/>+ missing/stale read gate"}
    GATE -->|latest present and fresh| LLM["LLM Gateway<br/>nanobot SDK · task routing"]
    GATE -->|missing or stale| DENY["Refusal recorded<br/>no model call"]
    LLM --> USE["Reports · Q&A · Learning"]
    SNAP --> STORE["Workspace<br/>snapshots · reports · MEMORY.md<br/>alerts · audit runlog"]
    USE --> STORE
    SUP --> BUS["Bounded event bus"]
    BUS --> API["FastAPI<br/>REST + SSE"]
    API --> UI["Vue 3 HMI"]
  end
```

- **Fact layer** (`oxpecker/analytics/`): numpy engine, fully deterministic.
- **Trust gates** (`oxpecker/analytics/gates.py`): classification, freshness,
  planned downtime.
- **AI orchestration** (`oxpecker/llm/`): nanobot SDK wrapping, context
  building with token/char budgets, provider routing + degradation.
- **Services** (`oxpecker/report/`, `oxpecker/qa/`, `oxpecker/learn/`):
  report generation & HTML export, Q&A engine, learning loop.
- **Server & HMI** (`oxpecker/server/`, `hmi/`): FastAPI REST/SSE + Vue 3 SPA.
- **Core** (`oxpecker/core/`): scheduler, asset store, memory service, audit
  runlog, credential vault, event bus.

[DESIGN.md](DESIGN.md) documents the "deterministic facts + LLM interpretation"
rationale, the dual-model degradation policy, and the learning loop in depth.

### Component collaboration and data flow

The system has a deliberate one-way fact path: connectors return samples,
analytics creates the snapshot, and only downstream readers may interpret that
snapshot. The model never writes the measured facts. The scheduler coordinates
assets and cron jobs; the API serves the same services used by the CLI.

| Component | Responsibility | Main package |
|---|---|---|
| Configuration and asset registry | Validate asset, metric, source, provider, and trust settings | `oxpecker/config/` |
| Ingest connectors | Convert simulator/REST/MQTT/OPC UA/Modbus data to timestamped samples | `oxpecker/ingest/` |
| Analytics and trust gates | Compute metrics and classify sample sufficiency, coverage, freshness, and state | `oxpecker/analytics/` |
| Supervisor | Serialize work per asset; collect windows and run scheduled jobs | `oxpecker/core/scheduler.py` |
| LLM gateway and context | Select provider by task, bound context, and report fallback/degraded status | `oxpecker/llm/` |
| Business services | Generate reports, answer questions, learn from history, and evaluate knowledge | `oxpecker/report/`, `oxpecker/qa/`, `oxpecker/learn/`, `oxpecker/eval/` |
| Workspace and event bus | Persist snapshots, reports, feedback, alerts, and audit records; fan out live events | `oxpecker/core/` |
| API and HMI | Expose REST actions and SSE updates; render operator workflows | `oxpecker/server/`, `hmi/` |

Per-asset state is persisted under the configured workspace:

```text
workspace/
└── assets/<asset_id>/
    ├── ASSET.md                 # generated asset profile
    ├── MEMORY.md                # learned, revisable equipment knowledge
    ├── snapshots/<window>.json  # deterministic fact records
    ├── reports/<date>/          # report.md + snapshot.json
    ├── runlog.jsonl             # append-only task/audit records
    ├── alerts.jsonl             # alert lifecycle and acknowledgements
    └── feedback.jsonl           # operator feedback
```

### Task execution sequence

The collection loop runs once per `monitor_interval_s` for each enabled asset.
Deep reports, learning, and retrospective evaluation run only when their
configured cron slots are due — dispatched as background tasks bounded by a
concurrency semaphore, so a long LLM call never blocks the collection tick.
Manual collection, report, and learning actions share the per-asset lock with
the scheduler to prevent overlapping runs; read-only Q&A uses the
latest-snapshot freshness gate.

<details>
<summary><strong>Expand: sequence diagram</strong></summary>

```mermaid
sequenceDiagram
  autonumber
  participant S as Supervisor
  participant C as Connector
  participant A as Analytics
  participant G as Trust gate
  participant W as Workspace
  participant L as LLM gateway
  participant P as Model provider
  participant B as Event bus
  participant API as FastAPI
  participant UI as HMI
  participant Q as QA / report / learning services

  loop Every monitor_interval_s, per enabled asset
    S->>C: pull(window_start, window_end)
    C-->>S: timestamped samples or empty/error
    S->>A: analyze(samples, asset thresholds)
    A-->>S: AnalyticsSnapshot (facts + coverage/state)
    S->>W: archive snapshot and runlog outcome
    S->>B: publish snapshot, derive/publish alert transitions
    B-->>API: snapshot / alert event
    API-->>UI: SSE update
    UI-->>UI: update fleet cards and live views
    opt Deep-report or learn cron slot is due
      S->>S: dispatch background job (job semaphore + per-asset lock)
      Note over S,Q: fire-and-forget — the tick never blocks on an LLM call, the job runs to completion later
      Q->>G: check latest snapshot presence/freshness or learn policy
      alt Fresh snapshot, quality policy satisfied
        Q->>L: task + snapshot + bounded asset/history context
        L->>P: routed request (task-specific provider)
        P-->>L: interpretation
        L-->>Q: result + provider/degraded metadata
        Q->>W: archive report/knowledge and audit outcome
      else Thin window (insufficient / low coverage) carrying a real alert
        G-->>Q: degraded pass, reason annotated
        Q->>L: interpret WITH the alarm, low-confidence prefix attached
        L-->>Q: result marked degraded
        Q->>W: audit the degraded pass (alarm surfaced, not gated)
      else Snapshot missing, stale, or otherwise unusable
        G-->>Q: refusal reason
        Q->>W: record gated/no-data outcome, do not call provider
      end
    end
    opt Eval cron slot is due
      S->>S: dispatch eval background job (same bounded dispatch)
      Q->>L: answer sampled history snapshots, review verdicts
      L-->>Q: evaluation results
      Q->>W: archive evaluation ledger and audit outcome
    end
  end

  opt Operator asks a question or requests an interpretation task
    UI->>API: REST ask / task action
    API->>Q: dispatch to QA/report service
    Q->>G: validate snapshot presence/freshness for interpretation
    G-->>Q: pass, degraded pass (annotated), or explicit refusal
    Q->>L: model call on the interactive priority lane
    L-->>Q: answer + provider metadata
    Q-->>API: result / task status
    API-->>UI: REST response + task SSE
  end
```

</details>

The classification and read-gate decisions are deterministic. Missing or stale
snapshots stop Q&A and deep-report generation before a model call, with the
reason recorded. A fresh-but-thin snapshot that nonetheless carries a
deterministic warn/critical verdict passes **degraded**: the alarm reaches the
operator with an explicit low-confidence annotation, while the snapshot's own
status and trust stay honest. Other low-confidence but fresh snapshots retain
their state, coverage, and trust metadata; the default learning policy can
label low-quality input as low-confidence rather than treating it as verified
knowledge. When interpretation runs, the model receives a compact snapshot and
bounded context, not the raw telemetry window. Operator-initiated requests
(ask, manual report/learn) run on the gateway's interactive priority lane, so
they are never stuck behind queued batch LLM work.

## Deployment

**Single container from the published image** (multi-arch amd64/arm64, no
checkout needed):

```bash
# config.json: copy config.sample.json from the repo (or write your own)
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.8.9
curl -fsS http://localhost:8000/api/health
```

The image bundles the built HMI; `OXPECKER_WORKSPACE=/data` is preset, so all
state lands on the mounted volume. Pin a version tag for production; `latest`
tracks the newest stable release.

**Docker Compose** (recommended for gateways/industrial PCs with a container
runtime):

```bash
cd deploy
cp ../config.sample.json config.json
$EDITOR config.json  # set hmi_pin, assets, sources, providers, trust thresholds
# Put OXPECKER_CREDENTIAL_KEY in the deployment environment/.env if connector
# credentials are managed through the HMI; never commit the key.
docker compose up -d          # pulls ghcr.io/happy-momo/oxpecker:<version>
# docker compose up -d --build  # build locally from the checkout instead
curl -fsS http://localhost:8000/api/health
```

**Bare-metal systemd** (older industrial PCs without Docker): see
[`deploy/README.md`](deploy/README.md) — a hardened unit
(`deploy/oxpecker.service`) is included, with the workspace on
`/var/lib/oxpecker`.

The Compose file persists `deploy/data` as `/data` and points
`OXPECKER_WORKSPACE` at that mount. Preserve this **workspace** and back up the
configuration/provider credentials when upgrading: the workspace holds
snapshots, reports, knowledge, alert state, feedback, and audit records.
Oxpecker serves HTTP directly; use a TLS-terminating reverse proxy for
non-localhost access, enable a strong HMI PIN, and restrict network access to
trusted operators. Note the write-protection policy: without a PIN, write and
scan endpoints are reserved for loopback callers **only when the server is
bound to a loopback address** — any network-exposed deployment (including
behind a same-host reverse proxy) requires `hmi_pin`. The built-in demo
config is exempt (simulator + mock gateway, nothing real to expose), and
`OXPECKER_ALLOW_OPEN_HMI=1` is the documented escape hatch. See the full
[deployment and commissioning guide](deploy/README.md)
for health checks, connector commissioning, TLS/SSE proxy settings, upgrades,
and recovery.

## Development

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"   # runtime + the same quality gates CI enforces
pytest -q
ruff check oxpecker/ && mypy oxpecker/   # both must be clean before pushing

cd hmi
npm ci
npm run typecheck
npm test
npm run build
```

The full suite runs without plant hardware: the simulator connector and the
mock gateway cover the deterministic pipeline, gates, server, and end-to-end
flow. The HMI dev server proxies API and SSE traffic to a backend on port 8000:

```bash
# Terminal 1 (from the repository root)
oxpecker web config.demo.json --demo --host 127.0.0.1 --port 8000

# Terminal 2
cd hmi && npm run dev
# Open http://localhost:5173/dist/
```

### Extending the system

- **Add a connector:** implement `DataSource.pull(window_start, window_end)`
  and `aclose()` in `oxpecker/ingest/`, register it in the source factory, and
  add deterministic connector tests using fake/local inputs.
- **Add or change analysis:** compute facts in `oxpecker/analytics/` and add
  them to `AnalyticsSnapshot`; do not ask the LLM to calculate measurements.
- **Add an interpretation task:** build on the QA/report/learning service and
  route through `LLMGateway`; check the latest snapshot with the trust gate
  before any provider call, and preserve provider/degraded metadata.
- **Change an API or screen:** add a typed FastAPI route under
  `oxpecker/server/` and consume it through `hmi/src/api/` and the runtime
  store. Use SSE for live task/telemetry updates rather than polling.
- **Preserve auditability:** record refusals and failures with their reason;
  cover the behavior with simulator/mock-gateway tests. See
  [`CONTRIBUTING.md`](CONTRIBUTING.md) for the architecture ground rules.

## Roadmap

Oxpecker is an **idea-first MVP**: the architecture and trust-first contract
are complete, and the following are next — not commitments or timelines:

- More plant protocols (Siemens S7, EtherNet/IP, MQTT Sparkplug B)
- Streaming/edge case coverage in the trust gate; per-metric gate policies
- Expanded evaluation datasets and interpretation-quality tracking
- Authentication beyond the shared HMI PIN (per-user roles and audit identities)

## Contributing & Community

- **Bug reports, reproduction cases, use cases, suggestions:** please open an
  issue first — see [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow.
- **Good first issues:** issues labeled [`good first issue`](../../issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
  are scoped for new contributors.
- **Questions and ideas:** [GitHub Discussions](../../discussions).
- **Security issues:** report privately via [SECURITY.md](SECURITY.md) — never
  a public issue.
- **Community standards:** [Code of Conduct](CODE_OF_CONDUCT.md)
  (Contributor Covenant v2.1).
- **Find Oxpecker useful?** Submitting it to relevant Awesome lists
  (edge computing, industrial AI, LLM agents) with a one-line entry helps other
  builders discover the project — PRs welcome.

## Show your support

A ⭐ **star** is the cheapest way to say "keep going" — it shapes the roadmap
above and surfaces the project to engineers facing the same problem. If you
pilot Oxpecker on real equipment, we'd love to hear about it in
[Discussions](../../discussions) — deployment stories (even anonymized ones)
directly influence which connectors and gates get built next.

## License

MIT — see [LICENSE](LICENSE).

Built on the [nanobot](https://github.com/HKUDS/nanobot) Python SDK for
model-provider abstraction and context injection. Oxpecker does not modify
nanobot's source.
