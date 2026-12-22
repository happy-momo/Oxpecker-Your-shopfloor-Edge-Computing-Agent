# LLM setup 模型接入

Two copy-ready routes: a local Ollama model (offline, free) and an online API
provider. Both wire into the same task-routing scheme. Collection and
deterministic analysis need **no** model at all — this page is only for the
interpretation layer (status lines, reports, Q&A, learning).

[Back to README](../README.md) · [Troubleshooting](troubleshooting.md)

---

## How the two config files relate

| File | Owns |
|---|---|
| `config.json` (Oxpecker) | assets, sources, thresholds, and **task → preset routing** (`providers.online/offline/routine`) |
| `nanobot.runtime.json` (nanobot SDK) | **preset definitions** (`modelPresets`) and **provider endpoints/keys** (`providers`) |

`defaults.config_path` in the Oxpecker config points at the nanobot runtime
file (normally `nanobot.runtime.json`). If it is missing, nanobot falls back
to `~/.nanobot/config.json` — which usually does not exist, and the gateway
silently degrades. The preset names referenced by `providers.*.model_preset`
**must exist** in the runtime file.

Task routing (defaults from `config.sample.json`):

- `routine` — interactive Q&A and routine summaries → **fast non-thinking
  model** (`ollama-instruct`), so operator questions come back in seconds
- `offline` — fallback when the online provider fails → local thinking model
- `online` — deep reports and learning → **thinking model** (`ollama-qwen`)
  for the best grounded quality

On timeout/API failure the gateway falls back to the local tier and stamps
`degraded: true` plus the provider actually used on the output.

## Route A: local Ollama (offline)

1. Install [Ollama](https://ollama.com) and pull the two production models:

```bash
ollama pull qwen3.5:4b          # thinking — learn / deep reports (quality tier)
ollama pull qwen3:4b-instruct   # non-thinking — Q&A / routine (speed tier)
```

2. `nanobot.runtime.json` — note that `apiBase`/`apiKey` live under
   `providers.ollama`, **not** inside a preset (a misplaced field is silently
   ignored by the schema):

```json
{
  "providers": {
    "ollama": {
      "apiBase": "http://127.0.0.1:11434/v1",
      "apiKey": "ollama"
    }
  },
  "modelPresets": {
    "ollama-qwen": {
      "provider": "ollama",
      "model": "qwen3.5:4b",
      "max_tokens": 8192,
      "temperature": 0.1
    },
    "ollama-instruct": {
      "provider": "ollama",
      "model": "qwen3:4b-instruct",
      "max_tokens": 4096,
      "temperature": 0.1
    }
  },
  "agents": { "defaults": { "modelPreset": "ollama-qwen" } },
  "tools": {
    "web": { "enable": false }, "exec": { "enable": false },
    "file": { "enable": false }, "cli_apps": { "enable": false },
    "my": { "enable": false }
  },
  "channels": { "websocket": { "enabled": false } }
}
```

> **Thinking models need real headroom.** Models like `qwen3.5` spend
> output tokens on an internal reasoning chain first, and nanobot continues
> a truncated turn up to 3 times. Field-tested: with `max_tokens: 4096` a
> learn pass burned all 3 continuations on reasoning and hit the deadline;
> `8192` finished in one turn. Keep thinking presets at **`max_tokens >=
> 8192`**. Non-thinking models are fine at 4096.

3. `config.json` — route tasks by tier (fully offline operation, the
   shipped sample defaults):

```json
{
  "defaults": { "config_path": "nanobot.runtime.json" },
  "memory_index": "fts",
  "providers": {
    "online":  { "model_preset": "ollama-qwen",     "timeout_s": 600, "max_tokens": 8192, "context_tokens": 16384 },
    "offline": { "model_preset": "ollama-qwen",     "timeout_s": 600, "max_tokens": 8192, "context_tokens": 16384 },
    "routine": { "model_preset": "ollama-instruct", "timeout_s": 300, "max_tokens": 4096, "context_tokens": 16384 }
  }
}
```

Two knobs worth keeping:

- **`context_tokens: 16384`** — the total context gate (input + output).
  Report/QA/learn share one pre-flight: auxiliary blocks are trimmed to fit
  and an oversized prompt is refused *before* the provider call, audited as
  `prompt_too_large`. `0` (the legacy default) disables the check entirely.
- **`memory_index: "fts"`** — retrieved knowledge is ranked by SQLite FTS5
  BM25 relevance to the question instead of "most recent sections": better
  grounding, fewer wasted context tokens. Falls back to keyword ranking
  automatically when the sqlite build lacks FTS5.

`timeout_s` budgets a **single agent iteration**, not the whole run; the
_total_ ceiling is `timeout_s × 3` (nanobot's continuation cap). That is why
the thinking tier gets 600 s — see the
[deployment guide](../deploy/README.md#1-manual-deployment-prepare-the-configuration).

### Reference hardware and latency (field-measured)

Measured on a laptop RTX 2000 Ada (8 GB VRAM), both models 4B-class, Ollama
GPU inference, warm model:

| Task | Tier | Typical latency |
|---|---|---|
| Interactive Q&A | `qwen3:4b-instruct` | **6–20 s** |
| Learn pass | `qwen3.5:4b` thinking | 1–5 min (long reasoning chains) |
| Deep report | `qwen3.5:4b` thinking | minutes — run on cron, not interactively |

Peak VRAM ~5.8 GB with one model resident — an 8 GB card fits; two 4B
models do NOT fit simultaneously, so Ollama swaps them (first call after a
swap pays a reload). CPU-only inference works but multiplies these numbers
several-fold — for Docker GPU passthrough see the
[deployment guide](../deploy/README.md#21-optional-local-inference-llm-profile).
The fact layer never calls a model at all.

## Route B: online API provider

nanobot resolves `${VAR}` references in the runtime config from environment
variables (and fails loudly when a referenced variable is missing) — so the
key never lives in a file you might commit:

```json
{
  "providers": {
    "openai": {
      "apiKey": "${OPENAI_API_KEY}",
      "apiBase": "https://api.openai.com/v1"
    },
    "ollama": {
      "apiBase": "http://127.0.0.1:11434/v1",
      "apiKey": "ollama"
    }
  },
  "modelPresets": {
    "primary": {
      "provider": "openai",
      "model": "gpt-4o-mini",
      "max_tokens": 4096,
      "temperature": 0.1
    },
    "ollama-qwen": {
      "provider": "ollama",
      "model": "qwen3.5:4b",
      "max_tokens": 8192,
      "temperature": 0.1
    }
  }
}
```

Inject the key in the service environment (never in version control):

```bash
# systemd: Environment= or an EnvironmentFile outside the repo
# Docker Compose: deploy/.env (gitignored)
OPENAI_API_KEY=sk-...
```

Keep the local presets as the `offline`/`routine` tier so degradation stays
free and automatic (point `routine` at `ollama-instruct` as in Route A).
Other providers follow the same shape — see the
[nanobot provider docs](https://github.com/HKUDS/nanobot) for the supported
list and their `apiBase` conventions.

## Verify it actually works

1. **Gateway type:** `curl http://localhost:8000/api/health` →
   `data.gateway` should be `LLMGateway`. `MockGateway` means demo mode or a
   missing provider config — no real model is wired.
2. **One real call:**

```bash
oxpecker monitor config.json press_op20     # routine status line
oxpecker ask config.json press_op20 "What is the current oil temperature trend?"
```

3. **Degradation visibility:** outputs carry the provider actually used and
   a `degraded` flag; the audit page records refusals with their reason. If
   an answer is empty, check `max_tokens` first (thinking models), then the
   preset/provider field placement — see
   [Troubleshooting](troubleshooting.md#the-llm-answered-but-nothing-came-back--模型空回答).