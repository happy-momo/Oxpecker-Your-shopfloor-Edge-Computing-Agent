# Quick start — from zero to a working shopfloor agent in 10 minutes

[中文版](quickstart.zh-CN.md) · [Docs index](README.md) ·
[Operations manual](manual.md) · [Learning guide](learning-guide.md)

This is the fastest honest path: boot the full product, walk the demo line,
and touch each of the four trust loops — measurement, interpretation,
feedback, and knowledge. No plant network, no model account, no hardware
required. Everything you see runs through the **same code path used in
production**; only the data source is a simulator.

> **Time budget:** ~5 minutes to a live HMI, ~5 more for the guided tour.
> If you are deploying to a real edge host instead, jump to the
> [deployment guide](../deploy/README.md) — the one-command installers
> generate the PIN and credential key for you.

## 1. Boot it (pick one path)

### Path A — Docker, one command (recommended)

```bash
docker run -p 8000:8000 ghcr.io/happy-momo/oxpecker:latest
# open http://localhost:8000
```

The image boots a seeded eight-asset automotive press-line demo — destacker,
2000t draw press, three 800t presses, transfer shuttle, unload robot, and
hydraulic power unit — and starts the built-in
[press-line simulator](../simulation/README.md). The agent collects from it
over the **same real OPC UA path used in production**. A mock gateway answers
LLM tasks, so interpretation works without any model account.

### Path B — one-command installer on the target machine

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

The installer auto-detects Docker or falls back to a native install,
generates the HMI PIN and credential-encryption key, starts the service,
health-checks it, and prints the URL **and PIN** — write the PIN down.

### Path C — developer checkout

```bash
python3.11 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
oxpecker web config.demo.json --demo
# open http://localhost:8000
```

**Verify the boot** (any path): `curl http://localhost:8000/api/health` —
`status` is not `error` and the scheduler heartbeat is ticking. Within one
collection cycle the overview cards start moving.

## 2. Guided tour — the five stops

### Stop 1 · Overview: the fleet at a glance

<img src="screenshots/overview.png" alt="Oxpecker fleet overview — equipment status cards, coverage, trends" width="100%">

Eight cards, one per asset. State dots are computed by the deterministic
engine, never by the model. Click the **hydraulic power unit** — it carries
the demo's fault scenarios.

### Stop 2 · Asset detail: facts and interpretation are visually separate

<img src="screenshots/asset-detail.png" alt="Oxpecker asset detail — live metric charts, deterministic verdict, separate AI interpretation" width="100%">

Live charts with threshold bands on top; the **deterministic verdict**
(numpy-computed state, coverage, freshness) and the **AI interpretation**
are separate frames. The model explains; it never computes a measurement.
Ask a question in the Q&A panel — the answer cites the snapshot it was built
from. Ask about an asset with no fresh data and the gate **refuses before
any model call**, with the reason shown. Refusal is a feature.

### Stop 3 · Alerts: acknowledge, then triage

<img src="screenshots/alerts.png" alt="Oxpecker alert center — filtering and acknowledgement with operator notes" width="100%">

Wait for a demo fault (or force one by stopping the simulator). On the alert
row:

1. **Acknowledge** — your operator signature is required (remembered per
   shift); add one sentence about what you did. That note becomes operator
   feedback and feeds the next learning pass.
2. Click **快速定位 / Triage** — a 30-second "where do I look first?" card:
   most likely causes ranked from the snapshot, past handling experience
   from the knowledge ledger, and an interpretation.
3. At the bottom of the card, answer **"Was this card helpful?"** with one
   click — **有用 / Useful** or **没用 / Not useful**. Optional, zero burden,
   and it is the only thing that counts toward the useful rate: silence is
   never counted as approval.

### Stop 4 · Settings: watch your vote become a number

Open **Settings → Triage quality (定位质量)**. Your vote from Stop 3 is
already there: card hit rate, honest refusals, and the useful rate — totals,
weekly trend (last 8 ISO weeks), and per-asset rows, all computed from the
on-disk triage ledger and vote feedback. No new storage, no black box.

While you are here, glance at the **runtime stats** panel: model success
rate, MTTA, disk usage — and, if enabled, the workspace disk-budget gauge
and self-check parameters. The agent monitors itself: scheduler stalls, LLM
queue backlog, success-rate collapse, and budget overruns raise **self
alerts** under the friendly name "Oxpecker 自身 / Oxpecker itself" in the
alert center, acknowledged separately from machine alerts.

### Stop 5 · Settings: carry the knowledge out of the box

Open **Settings → Knowledge backup & restore (知识备份与恢复)**. The panel
unlocks when an HMI PIN is enabled — the installer paths (B) generate one;
for the offline demo paths (A/C) set `"hmi_pin": "<your-pin>"` in the config
(`config.demo.json` for Path C, the mounted `config.json` for Path A) and
restart. The knowledge bundle is the product's accumulated asset, so it is
configuration-class: no PIN, no export — not even reads.

Click **Export knowledge bundle** — one JSON file carries every asset's
learned `MEMORY.md`, claim ledgers, and operator feedback. Snapshots and
credentials are deliberately excluded: snapshots regenerate, credentials
belong to your key-management process. When a box dies, this file carries
the knowledge to replacement hardware. Restore offers **merge** (append
missing feedback only) and **replace** (disaster recovery — operator
signature **plus** typing the confirmation word, double confirmation).

## 3. Where to go next

| You want to… | Read |
|---|---|
| Connect a real Modbus/OPC UA/MQTT/REST device | [Connect your first device](tutorials/connect-your-first-device.md) |
| Understand *why* the gates, memory, and votes work this way | [Learning guide](learning-guide.md) |
| Run a real local or online model | [LLM setup](llm-setup.md) |
| Deploy to production (TLS, commissioning, upgrades, rollback) | [Deployment guide](../deploy/README.md) |
| Look up any config key or API endpoint | [Operations manual](manual.md) · [API reference](api-reference.md) |
| Something is broken | [Troubleshooting](troubleshooting.md) |

*Screenshots come from the seeded offline demo; values are synthetic.
Chinese UI screenshots: [中文快速上手](quickstart.zh-CN.md).*