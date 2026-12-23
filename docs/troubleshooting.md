# Troubleshooting 故障排查

Symptom → cause → fix, ordered by where problems actually happen. Everything
here is grounded in the shipped code and tests; nothing requires plant
hardware to reproduce except the connector sections.

[Back to README](../README.md) · [中文说明](README.zh-CN.md) · [Docs index 文档索引](README.md)

> 本页为双语（英文在前，中文在后），无需单独的中文版。
> This page is bilingual (English first, Chinese second) — no separate
> Chinese edition needed.

---

## The browser UI is missing / 浏览器界面缺失

**Symptom:** `oxpecker web` runs, but opening `http://localhost:8000` shows a
guidance page instead of the HMI.

**Cause:** the Vue SPA is a build artifact (`hmi/dist/`, gitignored). A plain
`pip install -e .` does not build it.

**Fix:** build once and restart the server:

```bash
cd hmi && npm ci && npm run build && cd ..
```

Or use the published Docker image, which bundles the built HMI. The REST API
(`/docs`) works either way.

## The LLM "answered" but nothing came back / 模型空回答

**Symptom:** a monitor/report/Q&A task completes but the text is empty, or the
gateway reports success with blank content.

**Cause (most common with local thinking models):** models such as
`qwen3.5` spend output tokens on an internal reasoning chain first, and
nanobot continues a truncated turn up to 3 times. With a small `max_tokens`
the whole budget goes to reasoning: below ~2048 the answer comes back
empty; at 4096 a learn pass can burn all 3 continuations and hit the
deadline (field-observed).

**Fix:** give thinking presets **`max_tokens >= 8192`** and
**`timeout_s >= 600`** (see [LLM setup](llm-setup.md) — the shipped sample
defaults already do). Routine tasks on non-thinking models are fine at
4096 / 300 s.

## The answer is just a receipt / 回答只有一句“已完成输出”

**Symptom:** Q&A returns a short acknowledgement ("已根据当前数据完成回答
与建议输出。", ~20 chars) instead of the actual answer; the runlog says `ok`.

**Cause:** the model delivered the real answer through the `message()` tool
and left only a chat receipt as its final text. The gateway recovers
tool-delivered documents, but only when the payload is substantially larger
than the final text — a short answer delivered that way slipped through
(observed with non-thinking instruct models).

**Fix:** the shipped QA system prompt now carries an explicit delivery
discipline ("write the complete answer as your final reply text; do NOT
deliver via message()"). If you customized the prompt, keep that clause.
Also check you are on a release that includes it (≥ 0.10.1).

## Configured a provider but the gateway ignores it / 配置不生效

**Symptom:** you edited the model configuration, restarted, and behavior did
not change — no error anywhere.

**Cause:** nanobot's config schema silently accepts unknown fields
(pydantic `extra=allow`). Two classic misplacements:

- `apiBase` / `apiKey` written inside a `modelPresets` entry — they belong
  under `providers.<name>` in the nanobot runtime config.
- `defaults.config_path` not set in the Oxpecker config — nanobot then falls
  back to `~/.nanobot/config.json`, which usually does not exist.

**Fix / self-check:**

1. `curl http://localhost:8000/api/health` and look at `data.gateway`:
   `MockGateway` means no real LLM is wired (demo mode or missing provider
   config); `LLMGateway` means the real gateway is active.
2. Verify the preset names referenced by `providers.online/offline/routine`
   in your Oxpecker config all exist in `nanobot.runtime.json`.
3. Follow the copy-ready examples in [LLM setup](llm-setup.md) rather than
   guessing field placement.

## OPC UA: connection refused or BadCertificate / OPC UA 连接失败

**Symptom:** connection test fails with certificate or security errors, or
reads return Bad status codes.

**Checklist (in order):**

1. **Security mode:** `security_mode` defaults to `"none"`. If the server
   requires Sign/SignAndEncrypt, set it explicitly and provide
   `client_certificate` / `client_private_key`; the server must trust the
   client certificate (server-side trust list), and the client must trust the
   server certificate (`server_certificate`).
2. **NodeIds:** verify each `node_map` entry against the server's address
   space (browse with any OPC UA client). A wrong namespace index is the most
   common cause of BadNodeIdUnknown.
3. **Timestamps:** confirm the server provides source timestamps; snapshots
   record data freshness from them.
4. After saving, wait one collection cycle and check the new snapshot; after
   a service restart, re-verify the connection (certificates are re-loaded).

The HMI's scan (`POST /api/connectors/scan`) browses readable numeric variable
nodes and is the fastest way to discover correct NodeIds.

## Modbus: values are wrong (not connection errors) / Modbus 读数错值

**Symptom:** connection works, but readings are nonsense — huge numbers,
negative temperatures, values off by a factor of 10.

**Causes and fixes, by frequency:**

| Wrong reading | Likely cause | Fix |
|---|---|---|
| Off by exactly 1 register | 1-based vs 0-based addressing | `register_map.address` is **zero-based**; device manuals often list 40001-style 1-based addresses — subtract the base |
| Garbage float values | word order | 32-bit types (`float32`/`int32`/`uint32`) span two registers; try `"word_order": "little"` (default `"big"`) |
| Value ×10 or ÷10 | scaling | set `"scale"` (e.g. `0.1`) and `"offset"` in the register entry |
| Reads a different sensor | function area | `"area"` must match: `holding_registers` vs `input_registers` (vs coils/discrete inputs for `bool`) |
| Wrong device entirely | Unit ID | `unit_id` defaults to 1; gateways behind a serial bridge often use other IDs |

Always compare the first snapshot against the device's own display /
engineering values before trusting thresholds.

## MQTT: gaps after a disconnect / MQTT 断线缺数

**Symptom:** after a broker or network outage, the timeline has a hole.

**Cause:** the connector subscribes live; **message backfill during
disconnects is not guaranteed** (documented limitation). Empty windows are
classified `insufficient`/`offline` and gated honestly — they are not
silently filled.

**Fix / mitigation:** use a broker-side persistent session / retained
messages where appropriate, and rely on the offline classification + alerts
to surface the gap. After a service restart, confirm re-subscription by
publishing one test message with a valid timestamp and the configured metric
fields.

## REST: empty windows despite a working endpoint / REST 空窗

**Symptom:** the endpoint returns data in a browser, but snapshots are empty
or `insufficient`.

**Checklist:**

1. `start_param` / `end_param` (defaults `start` / `end`) must match the
   query parameter names the API expects, and the timestamp format it
   accepts.
2. `response_path` must point at the array of samples inside the JSON
   (dot-separated, e.g. `data.items`).
3. `timestamp_field` (default `ts`) and `field_map` must match the actual
   field names; metric `key`s in the asset config must match the mapped
   names.
4. Samples outside the requested window are dropped — verify the device/API
   clock and timezone.

## HMI live view feels delayed behind a proxy / 反代后实时变延时

**Symptom:** alerts and live charts arrive in bursts, seconds to minutes
late, only when accessed through nginx/Caddy.

**Cause:** SSE is being buffered or cut by the proxy.

**Fix:** two mandatory settings — `proxy_buffering off` and a
`proxy_read_timeout` larger than the task ceiling (600 s); see the nginx
example in the [deployment guide](../deploy/README.md#7-secure-access--tls-required-in-production).

## Writes return 403 although I'm on the same machine / 同机写被拒

**Symptom:** PATCH/scan endpoints return 403 `http_pin_required` even for
loopback clients, when the server is behind a same-host reverse proxy.

**Cause:** this is the write-protection policy, not a bug: without a PIN,
writes are only trusted from loopback **when the server itself binds a
loopback address**. A server bound to `0.0.0.0` cannot distinguish a local
operator from a remote attacker forwarded through the proxy.

**Fix:** set a strong `hmi_pin` (recommended for any network-exposed
deployment), or bind to `127.0.0.1`. The demo config is exempt;
`OXPECKER_ALLOW_OPEN_HMI=1` is the documented explicit escape hatch.

## Windows: activation and port conflicts / Windows 环境问题

- Activate the venv with `.venv\Scripts\activate` (PowerShell), not
  `source .venv/bin/activate`.
- If port 8000 is occupied after stopping a dev server: `uvicorn --reload`
  runs a supervisor **plus** a spawned worker; killing only the supervisor
  leaves the worker serving. Find and stop the child process (e.g.
  `Get-CimInstance Win32_Process | Where-Object CommandLine -match uvicorn`).
- `os.replace` sharing violations under concurrent reads are handled by a
  bounded retry since 0.8.9 — if you see transient `WinError 5` in older
  versions, upgrade.

## Where to look next

- Audit page / `runlog.jsonl`: every refusal and failure is recorded with its
  reason — start here for "why did it refuse".
- `workspace/assets/<id>/snapshots/`: the snapshot JSON is the fact source;
  compare model prose against it.
- [Deployment verification checklist](../deploy/README.md#5-verification-checklist-5-minutes-before-go-live).
- Still stuck? Open an issue with the snapshot JSON attached — see
  [CONTRIBUTING](../CONTRIBUTING.md).