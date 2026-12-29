<div align="center">

<img src="docs/pixel-loop.gif" alt="Oxpecker shopfloor trust loop — CNC, kiln, pump and conveyor stream samples over OPC UA, Modbus TCP, MQTT and REST into one edge agent; deterministic facts pass a trust gate, a local LLM explains, answers reach the operator beside an andon light, one-click quality votes grow the QUALITY bars, a SELF heartbeat and disk-budget gauge watch the agent itself, feedback grows a versioned memory ledger, a BACKUP dock ships the learned knowledge off-box, and every step lands in the audit runlog" width="960"/>


<img src="docs/cover.png" alt="Oxpecker cover — the oxpecker perched on a rhino amid factory telemetry: robotic arms, conveyors, dashboards and a knowledge graph of hexagonal cells" width="960"/>

# Oxpecker

<img src="docs/readme-hero-en.svg" alt="Evidence before inference — industrial signals become deterministic numpy facts, pass a trust gate, and reach the LLM only as bounded context; every outcome is recorded for audit" width="1200"/>

**Shopfloor edge computing agent — industrial LLM observability for OPC UA, Modbus TCP, MQTT and REST telemetry.**

Deterministic measurement · data-trust gates · grounded LLM interpretation · per-asset knowledge · full audit trail

[中文说明](docs/README.zh-CN.md) · [Quick start](#quick-start) · [10-min guide](docs/quickstart.md) · [Learning guide](docs/learning-guide.md) · [How it works](#how-it-works) · [Manual](docs/manual.md) · [Deploy](#deployment) · [Design notes](DESIGN.md)

[![CI](https://img.shields.io/github/actions/workflow/status/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent?style=flat-square&label=release&color=0E9C97)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/releases)
[![Tests](https://img.shields.io/badge/tests-861%20collected-2ea44f?style=flat-square)](tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Backend](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](oxpecker/server/app.py)
[![HMI](https://img.shields.io/badge/HMI-Vue%203-42B883?style=flat-square&logo=vuedotjs&logoColor=white)](hmi/)
[![Deploy](https://img.shields.io/badge/Deploy-Docker%20%7C%20systemd%20%7C%20Windows-2496ED?style=flat-square&logo=docker&logoColor=white)](deploy/README.md)

</div>

---

Oxpecker is a self-hosted edge agent that watches industrial equipment and
answers questions about it in plain language — without letting a language
model anywhere near the measurements. A numpy engine computes every number;
trust gates decide whether the data deserves an answer at all; the LLM only
explains what the gates let through. It runs on a fanless industrial PC,
speaks OPC UA / Modbus TCP / MQTT / REST, works with a local Ollama model or
an online API, and records every decision — including every refusal — in an
append-only audit log.

> [!IMPORTANT]
> Oxpecker is an advisory and observability system, not a safety controller.
> It never writes to the plant. Keep PLC interlocks, protective trips, and
> site safety procedures independent, and validate outputs with qualified
> personnel.
>
> Oxpecker 用于辅助分析与观测，不是安全控制器。请由专业人员验证结果，并保持
> PLC 联锁、保护跳闸和现场安全规程独立有效。

## Quick start

**One command on the target machine.** Linux (`deploy/install.sh`) and
Windows (`deploy\install.ps1`) installers auto-detect Docker or fall back to
a native install, generate the HMI PIN and credential-encryption key, start
the service with the press-line demo (add `--with-sim` / `-WithSim` to also
run the standalone OPC UA simulator on a native install), health-check it,
and print the URL:

```bash
# Linux edge host
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh --with-llm     # optional: also deploys Ollama + models
```

```powershell
# Windows industrial PC
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithLLM
```

**Try the full product offline — no model account, no plant network:**

```bash
docker run -p 8000:8000 ghcr.io/happy-momo/oxpecker:latest
# open http://localhost:8000
```

The image boots a seeded eight-asset automotive press-line demo — destacker,
2000t draw press, three 800t presses, transfer shuttle, unload robot, and
hydraulic power unit. The entrypoint starts the built-in
[press-line simulator](simulation/README.md) and the agent collects from it
over the **same real OPC UA path used in production**: live charts,
deterministic verdicts, alerts with acknowledgement, Q&A, knowledge pages,
and the audit log. The UI speaks English and 简体中文.

| Fleet overview | Alert center |
|---|---|
| <img src="docs/screenshots/overview.png" alt="Oxpecker fleet overview — equipment status cards, coverage, trends" width="100%"> | <img src="docs/screenshots/alerts.png" alt="Oxpecker alert center — filtering and acknowledgement with operator notes" width="100%"> |

<img src="docs/screenshots/asset-detail.png" alt="Oxpecker asset detail — live metric charts, deterministic verdict, separate AI interpretation" width="100%">

*Screenshots come from the seeded offline demo; values are synthetic.
Chinese UI screenshots are in the [中文说明](docs/README.zh-CN.md#快速开始).*

**New here?** The [10-minute quick start](docs/quickstart.md) walks the demo
line end to end — first vote, first self alert, first knowledge export. The
[learning guide](docs/learning-guide.md) then pairs every concept with a
hands-on exercise and a checkpoint.

## The problem it solves

Feeding raw time series into an LLM produces confident answers nobody can
verify: was the data complete, fresh, or even there? On a shopfloor a
hallucinated measurement is worse than no answer.

Oxpecker separates the two jobs:

- **Measurement is code.** Every collection window becomes an
  `AnalyticsSnapshot` — statistics, threshold-band exceedance runs, trends,
  coverage, sample counts, freshness — computed deterministically in numpy.
  No model touches a number.
- **Interpretation is the model's only job.** The LLM reads the snapshot and
  the asset's knowledge file. It cannot write, edit, or invent a measurement.
- **Trust gates stand between them.** Missing or stale data stops the model
  call *before* it happens, with the reason recorded. Refusal is a documented
  behavior, not an error path.

| | Raw telemetry → LLM | Grafana / SCADA | **Oxpecker** |
|---|---|---|---|
| Numbers come from | the model (can hallucinate) | deterministic panels | **numpy — the model never computes a measurement** |
| Stale / missing data | answered anyway | blank panel | **refused before the model call, reason audited** |
| Plain-language answers | yes, untrustworthy | no | **status lines, deep reports, Q&A — grounded in the snapshot** |
| Cost per window | full series through the model | no model cost | **zero-token fact layer; two local 4B models split fast Q&A from deep thinking** |
| Audit trail | prompt logs at best | panel history | **snapshot JSON + append-only runlog + git-versioned knowledge** |
| Learns each machine | no | no | **per-asset `MEMORY.md`, operator feedback, quality-gated** |

Oxpecker sits alongside your SCADA/Grafana stack: it adds the interpretation
and knowledge layer on top of telemetry you already collect.

### When NOT to use Oxpecker

Honest fit matters more than a pitch. Reach for something else when:

- **You only need dashboards and threshold alerts.** Grafana + alert rules
  or Node-RED already do that well, with zero LLM cost. Oxpecker earns its
  keep when someone has to *interpret* the telemetry — status lines, deep
  reports, plain-language Q&A, and per-machine memory — not just plot it.
- **You need fleet-wide historical analytics or ML training.** This is an
  edge agent for one line or cell; ship your data to a historian/data lake
  for cross-plant analytics.
- **You need multi-user auth, RBAC, or compliance reporting out of the
  box.** The HMI is a single shared PIN (single-seat by design); per-user
  roles are on the roadmap, not shipped.
- **Your devices speak S7 or EtherNet/IP.** Today's connectors are Modbus
  TCP, OPC UA, MQTT, and REST/HTTP; the others are roadmap items.
- **You need hard real-time control or safety functions.** Oxpecker is
  advisory-only and read-only toward equipment; interlocks and safety stay
  in the PLC.

Known limitations in the current release: the Modbus frozen-value watchdog
is opt-in (`frozen_after_s`) — enable it for registers that should always
move; LLM throughput, not the scheduler, sets the practical fleet size per
box (a local 4B model digests ~2.4 questions/min — see the
[capacity note](docs/benchmarks/2026-12-23-single-instance-capacity.md));
and one instance watches one workspace — beyond ~40 devices, split into
one instance per line.

## How it works

Per monitored asset, on the edge host:

```
connect → collect → analyze (numpy) → gate (trust decision) → interpret (LLM) → report / alert / learn
```

1. **Connect.** Four built-in connectors — `REST`, `MQTT`, `OPC UA`,
   `Modbus TCP` — behind one async interface. Credentials live in
   an encrypted vault, never in config responses or logs. For demos and
   drills, the external [press-line simulator](simulation/README.md) speaks
   standard OPC UA — the demo path is the deployment path.
2. **Analyze.** The deterministic engine archives the snapshot and classifies
   the window: `healthy / partial / insufficient / unknown / offline /
   planned_downtime`. Trust levels are computed, never LLM-judged.
3. **Gate.** Before Q&A or a deep report, the read gate checks snapshot
   presence, freshness, coverage, and sample sufficiency. One deliberate
   exception: a thin window that already carries a deterministic
   warn/critical verdict passes *degraded* with an explicit low-confidence
   annotation — a real alarm is never buried by a coverage verdict.
4. **Interpret.** Task-routed providers: interactive Q&A and routine
   summaries on a fast non-thinking local model (seconds), learning and
   deep reports on a thinking model — local or online. On timeout or API
   failure the gateway falls back locally and stamps `degraded: true` plus
   the provider actually used. Context is bounded: compressed snapshot,
   asset profile, a relevance-ranked slice of knowledge, all under a
   declared total-context gate — never raw series.
5. **Learn.** A scheduled pass distills observed behavior — real operating
   limits, fault precursors, maintenance outcomes — into a git-versioned
   per-asset `MEMORY.md`. A configurable soft/strict learn gate keeps
   low-quality input out of verified knowledge; a retrospective evaluation
   loop scores whether the knowledge actually improves answers.
6. **Serve.** FastAPI REST + SSE with a Vue 3 browser HMI (overview, asset
   detail, alert center, audit log, configuration editor, English/中文),
   plus a CLI for scripting and commissioning.
7. **Watch itself.** A rate-limited self-check audits the agent's own
   heartbeat, LLM queue, and model success rate; a workspace disk budget
   thins the oldest snapshots but never learned knowledge. Agent incidents
   surface as signed-ack self alerts, separate from machine alerts.

What the gates do when data can't be trusted:

| Data condition | Behavior |
|---|---|
| Fresh snapshot, sufficient samples and coverage | Analysis + interpretation, data-scope metadata attached |
| Fresh but thin (low coverage / few samples) | Refused — unless a deterministic warn/critical verdict exists, then degraded pass with low-confidence annotation |
| No snapshot, or stale | **Refused before any model call**, reason written to the runlog |

### Runtime sequence

One monitoring cycle, then an operator question — the same gates guard both paths:

```mermaid
sequenceDiagram
    autonumber
    participant DEV as Device
    participant ING as Connector
    participant SCH as Scheduler
    participant ANA as numpy engine
    participant WS as Workspace
    participant API as FastAPI + HMI
    participant GATE as Read gate
    participant LLM as LLM gateway
    participant OP as Operator

    loop every monitor interval
        SCH->>ING: poll asset
        ING->>DEV: read (OPC UA / Modbus / MQTT / REST)
        DEV-->>ING: raw samples
        ING->>ANA: window samples
        ANA->>WS: archive AnalyticsSnapshot
        ANA-->>SCH: state + trust level
        SCH->>WS: append audit line
        SCH-->>API: event bus → SSE push
    end

    OP->>API: ask about the asset
    API->>GATE: snapshot + freshness + coverage check
    alt data trusted
        GATE->>WS: fetch bounded context (snapshot + MEMORY.md slice)
        GATE->>LLM: task-routed request
        LLM-->>API: grounded answer + evidence + provider metadata
        API-->>OP: answer with data scope
    else missing / stale / thin
        GATE->>WS: record refusal reason
        GATE-->>API: refused — no model call
        API-->>OP: refusal with reason
    end
    OP->>API: feedback / ack
    API->>WS: append to audit runlog
    Note over WS: scheduled learning distills verified facts into MEMORY.md
```

### Architecture

```mermaid
flowchart LR
  subgraph Edge["Edge host"]
    DS["Plant sources<br/>REST · MQTT · OPC UA · Modbus TCP"] --> ING["Connectors"]
    ING --> SUP["Supervisor<br/>per-asset schedule and locks"]
    SUP --> ANA["numpy engine<br/>stats · bands · trends · coverage"]
    ANA --> SNAP["AnalyticsSnapshot"]
    SNAP --> GATE{"Trust gate"}
    GATE -->|fresh and sufficient| LLM["LLM gateway<br/>task routing · fallback"]
    GATE -->|missing or stale| DENY["Refusal recorded<br/>no model call"]
    LLM --> USE["Reports · Q&A · Learning"]
    SNAP --> STORE["Workspace<br/>snapshots · MEMORY.md · runlog"]
    USE --> STORE
    SUP --> BUS["Bounded event bus"]
    BUS --> API["FastAPI REST + SSE"]
    API --> UI["Vue 3 HMI"]
  end
```

| Layer | Responsibility | Package |
|---|---|---|
| Facts | Deterministic per-window analytics | `oxpecker/analytics/` |
| Trust | Classification, freshness, read/learn gates, planned downtime | `oxpecker/analytics/gates.py` |
| Orchestration | Provider routing, bounded context, degradation metadata | `oxpecker/llm/` |
| Services | Reports + HTML export, Q&A, learning, evaluation | `oxpecker/report/` `qa/` `learn/` `eval/` |
| Core | Scheduler, asset store, credential vault, audit runlog, event bus | `oxpecker/core/` |
| Serving | REST/SSE API + browser HMI | `oxpecker/server/`, `hmi/` |

Per-asset state is plain files under the workspace — snapshots as JSON,
knowledge as Markdown, ledgers as append-only JSONL:

```text
workspace/assets/<asset_id>/
├── ASSET.md                 # generated asset profile
├── MEMORY.md                # learned, revisable equipment knowledge
├── snapshots/<window>.json  # deterministic fact records
├── reports/<date>/          # report.md + snapshot.json
├── runlog.jsonl             # append-only task/audit records
├── alerts.jsonl             # alert lifecycle and acknowledgements
└── feedback.jsonl           # operator feedback
```

The [operations manual](docs/manual.md) covers the task sequence, workspace
layout, configuration reference, API surface, and day-2 operations in depth.
[DESIGN.md](DESIGN.md) records the architectural rationale.

## Product capabilities

**Ingestion** — four connectors with a unified async interface; HMI-guided
point discovery (scan → suggest → confirm) for OPC UA and Modbus; encrypted
credential vault with connection testing; an opt-in Modbus frozen-value
watchdog (`frozen_after_s`) flags silent devices whose registers stop
changing while the server still answers; custom sources implement
`DataSource.pull(window_start, window_end)` + `aclose()`.

**Trust and audit** — deterministic window classification; read gates that
refuse before model calls; degraded-pass annotations; planned-downtime
windows; append-only runlog covering successes, refusals, and failures with
provider and token usage.

**AI orchestration** (via the [nanobot](https://github.com/HKUDS/nanobot)
SDK) — task-based provider routing, automatic local fallback with
`degraded: true` stamping, bounded context injection, interactive priority
lane so operator questions never queue behind batch jobs, circuit breaker
for failing providers.

**Knowledge loop** — per-asset `MEMORY.md` with conservative conflict
policy; operator feedback and alert acknowledgements feed learning;
soft/strict learn gates; retrospective evaluation scores answer quality
against historical snapshots. The whole learned corpus travels as one
**knowledge bundle** (export/restore in Settings): merge appends unseen
feedback, replace is double-confirmed disaster recovery — when a box dies,
the knowledge moves to replacement hardware; snapshots and credentials are
excluded by design.

**Advice quality, quantified** — every triage card lands in a run ledger;
workers vote 有用/没用 with one click. `/api/stats` and Settings → Triage
quality aggregate honest numbers from those ledgers: card hit rate
(degraded deliveries included), honest refusals listed separately, useful
rate from **explicit votes only** — silence is never approval — totals,
per-asset, and weekly for the last 8 ISO weeks. No new storage, no black box.

**Quality evidence** — `oxpecker benchmark` replays the press-line simulator
offline through the real analytics engine and scores confusion matrices for
both the deterministic layer (zero LLM) and the real-model judgment layer,
with per-fault detection latency; same-seed reruns are byte-identical.
Measured on 4,320 windows (6 scenarios × 3 seeds, local `qwen3.5:4b`, 153 LLM
cases): engine false-alarm rate **0.0%**, miss rate 13.2% (all pre-threshold
ramp-up windows of gradual wear; sudden die crashes detected within 60 s,
100% recall); LLM layer 96.9% agreement with the engine. Full report:
[docs/benchmarks/](docs/benchmarks/). A measured
[single-instance capacity note](docs/benchmarks/2026-12-23-single-instance-capacity.md)
answers "how many devices per box": the observation path held 80 assets at
<1.5 s per 60 s tick — the LLM interpretation lane, not the scheduler, sets
the practical fleet size per hardware tier.

**Operations** — browser HMI (PIN-protectable, desktop + mobile, EN/中文);
alert acknowledgement with notes retained as feedback and a mandatory
operator signature (remembered per shift, audited as `hmi:<name>`);
HMI-configurable alert webhook channels (generic JSON POST — WeCom/DingTalk/
mail gateways via templates, secrets in the encrypted vault, retries, audit,
and test send; works headless too); cron-scheduled
reports/learning/evaluation identical across web, headless, and CLI modes;
retention-capped storage sized for fanless PCs, plus a global workspace
**disk budget** that prunes only regenerable snapshots; **self-monitoring**
raises agent-incident alerts (scheduler stall, queue backlog, success-rate
collapse, budget overrun) that survive fleet-wide acknowledge; one-command
installers for Linux (Docker/systemd) and Windows (Docker/native venv);
optional `--with-llm` deploys Ollama and pulls the configured models;
upgrade/rollback compatibility is exercised by an automated rehearsal test
on every release, with a copy-ready drill in the deployment guide.

## Deployment

**Published image** (multi-arch amd64/arm64, no checkout needed):

```bash
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.14.0
curl -fsS http://localhost:8000/api/health
```

**Docker Compose** — `deploy/docker-compose.yml` pulls the published image,
persists `deploy/data`, and offers an optional `llm` profile
(`docker compose --profile llm up -d`) that runs Ollama alongside and pulls
the models automatically.

**Bare metal** — hardened systemd unit for Linux; `install.ps1` native venv
path with logon autostart for Windows industrial PCs.

Security model: trusted LAN + PIN bearer by default. Any network-exposed
deployment requires `hmi_pin`; terminate TLS at a reverse proxy (SSE needs
`proxy_buffering off` and a long read timeout — copy-ready nginx/Caddy
configs are in the deployment guide). Without a PIN, write endpoints are
loopback-only, and only when the server binds a loopback address.

Full guide: [deploy/README.md](deploy/README.md) — installers, commissioning
checklists per protocol, TLS, upgrades, rollback.

## Documentation

| Guide | Contents |
|---|---|
| [Documentation index](docs/README.md) | All guides organized by task — start here |
| [Quick start (10 min)](docs/quickstart.md) · [中文](docs/quickstart.zh-CN.md) | Boot the demo, five-stop guided tour: vote → quality numbers → self alert → knowledge export |
| [Learning guide](docs/learning-guide.md) · [中文](docs/learning-guide.zh-CN.md) | Six chapters, each concept paired with a hands-on exercise and a checkpoint |
| [Operations manual](docs/manual.md) | Concepts, configuration reference, CLI/API, workspace layout, day-2 operations |
| [Connect your first device](docs/tutorials/connect-your-first-device.md) | Modbus TCP walkthrough, point discovery, OPC UA certificates, go-live checklist |
| Connector walkthroughs | [OPC UA](docs/tutorials/connect-opcua.md) · [MQTT](docs/tutorials/connect-mqtt.md) · [REST/HTTP](docs/tutorials/connect-rest.md) — each with a full Chinese edition |
| [API reference](docs/api-reference.md) | Static endpoint tables with auth/protection classes (live version at `/docs`) |
| [LLM setup](docs/llm-setup.md) | Local Ollama and online API provider configs, verification |
| [Deployment guide](deploy/README.md) | One-command installers, Docker/systemd/Windows, TLS, commissioning |
| [Troubleshooting](docs/troubleshooting.md) | Symptom-indexed fixes for connectors, providers, proxies, Windows |
| [DESIGN.md](DESIGN.md) | Why deterministic facts + LLM interpretation; degradation policy; learning loop |
| [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) | Release history, workflow, private reporting |

### CLI

All commands take the config path first:

| Command | Purpose |
|---|---|
| `oxpecker setup config.json` | Validate config, materialize `ASSET.md` profiles |
| `oxpecker run config.json <asset>` | Collect, analyze, archive one window (no LLM needed) |
| `oxpecker monitor config.json <asset>` | Routine status line (routine/local provider) |
| `oxpecker report config.json <asset>` | Deep report (strong/online provider) |
| `oxpecker learn config.json [asset]` | Distill run history into `MEMORY.md` |
| `oxpecker eval config.json [asset]` | One retrospective evaluation pass |
| `oxpecker benchmark config.json [--llm]` | Offline quality benchmark: confusion matrices + detection latency |
| `oxpecker ask config.json <asset> "question"` | Q&A against snapshot + knowledge |
| `oxpecker feedback config.json <asset> "note"` | Record operator feedback |
| `oxpecker serve config.json` | Supervisor loop, no HMI |
| `oxpecker web config.json [--demo]` | Supervisor + FastAPI HMI |

With the backend running, the interactive API reference is at `/docs`
(OpenAPI JSON at `/openapi.json`).

## Development

```bash
python3.11 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q
ruff check oxpecker/ && mypy oxpecker/    # both clean before pushing

cd hmi && npm ci && npm run typecheck && npm test && npm run build
```

The suite runs without plant hardware — an in-process real OPC UA server
(the press-line simulator) and the mock gateway cover the pipeline, gates,
server, and end-to-end flow. For HMI development, start
`python -m simulation.pressline` in one terminal, run
`oxpecker web config.demo.json --demo` on :8000, and `npm run dev` in `hmi/`
(proxies API/SSE, open `http://localhost:5173/dist/`).

Extension points: new connectors in `oxpecker/ingest/` (register in the
factory); new facts in `oxpecker/analytics/` (never ask the LLM to compute a
measurement); new interpretation tasks route through `LLMGateway` behind a
trust gate and keep provider/degraded metadata. Ground rules in
[CONTRIBUTING.md](CONTRIBUTING.md).

## Roadmap

Directions, not commitments:

- More plant protocols: Siemens S7, EtherNet/IP, MQTT Sparkplug B
- Per-metric gate policies; streaming edge-case coverage in the trust gate
- Larger evaluation datasets and interpretation-quality tracking
- Per-user roles and audit identities beyond the shared HMI PIN

## Community

Issues for bugs and use cases ([workflow](CONTRIBUTING.md)),
[Discussions](../../discussions) for questions and deployment stories,
[`good first issue`](../../issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
for a scoped start. Security reports go through [SECURITY.md](SECURITY.md),
never a public issue. If Oxpecker earns a place in your stack, a star helps
other engineers find it — and an anonymized deployment story in Discussions
directly shapes which connectors and gates get built next.

## License

MIT — see [LICENSE](LICENSE). Built on the
[nanobot](https://github.com/HKUDS/nanobot) Python SDK for provider
abstraction and context injection; Oxpecker does not modify nanobot's source.
