# Oxpecker Operations Manual · 操作手册

For operators, commissioning engineers, and integrators. The
[README](../README.md) explains what Oxpecker is; this manual explains how to
run it. Defaults quoted here come from `oxpecker/config/model.py` — the code
is the authority if they ever disagree.

面向操作员、联调工程师与集成开发者。[README](../README.md) 说明产品是什么，
本手册说明怎么把它跑好。文中默认值以 `oxpecker/config/model.py` 为准。

> **语言约定 Language policy.** 本手册与故障排查为双语（英文在前，中文在后）；
> 教程以英文为主，每篇附完整中文版；README 与部署指南提供独立中文版。
> This manual and the troubleshooting guide are bilingual (English first,
> Chinese second); tutorials are English-first with a full Chinese edition
> each; README and the deployment guide ship standalone Chinese versions.

| Section 章节 | Contents 内容 |
|---|---|
| [1. Concepts 核心概念](#1-concepts-核心概念) | Windows, snapshots, states, trust, gates |
| [2. Configuration reference 配置参考](#2-configuration-reference-配置参考) | Every config key, grouped by concern |
| [3. Connectors 连接器](#3-connectors-连接器) | Per-protocol params and credentials |
| [4. Providers and routing 模型与路由](#4-providers-and-routing-模型与路由) | Roles, presets, fallback, breaker |
| [5. Daily operations 日常运维](#5-daily-operations-日常运维) | HMI workflows, CLI, API map |
| [6. Audit and knowledge 审计与知识](#6-audit-and-knowledge-审计与知识) | Runlog, feedback, MEMORY.md, evaluation |
| [7. Storage and retention 存储与保留](#7-storage-and-retention-存储与保留) | Workspace layout, caps, backup |
| [8. Security 安全](#8-security-安全) | PIN, tokens, TLS, credential vault |

Static API reference 静态接口参考: [api-reference.md](api-reference.md) ·
文档索引 [docs index](README.md)

Related guides 相关指南:
[Quick start 快速上手](quickstart.md) ·
[Learning guide 学习手册](learning-guide.md) ·
[Connect your first device 接入第一台设备](tutorials/connect-your-first-device.md) ·
[LLM setup 模型接入](llm-setup.md) ·
[Deployment 部署](../deploy/README.md) ·
[Troubleshooting 故障排查](troubleshooting.md) ·
[Design rationale 设计论证](../DESIGN.md)

---

## 1. Concepts 核心概念

**Window 窗口.** Each asset declares `sample_freq_s` (expected sampling
period) and `window_s` (analysis window length). Expected samples per window
= `window_s / sample_freq_s`. The scheduler collects every
`monitor_interval_s`; with `window_assembly: "watermark"` each sample lands
in exactly one analysis window (required for buffered connectors — MQTT and
OPC UA drain their buffers on pull).

每个资产声明 `sample_freq_s`（期望采样周期）与 `window_s`（分析窗口长度），
期望样本数 = `window_s / sample_freq_s`。调度器按 `monitor_interval_s` 采集；
`window_assembly: "watermark"` 保证每个样本恰好进入一个分析窗口（MQTT/OPC UA
这类拉取即清空缓冲的连接器必须用它）。

**Snapshot 快照.** The numpy engine turns a window into an
`AnalyticsSnapshot`: per-metric statistics, threshold-band exceedance runs
(gated by `persist` consecutive samples), trends, coverage, sample counts,
freshness. This JSON is the fact source for everything downstream. No model
computes any of it.

numpy 引擎把窗口变成 `AnalyticsSnapshot`：逐指标统计量、超限区间（须连续
`persist` 个样本越限才计数）、趋势、覆盖率、样本数、新鲜度。这份 JSON 是下游
一切内容的事实依据，全部不经模型之手。

**State and trust 状态与可信度.** Every window is classified
deterministically:

| State | Meaning 含义 | Trust |
|---|---|---|
| `healthy` | sufficient samples, coverage ≥ threshold (within `coverage_full_tol` of 1.0) 样本充足、覆盖达标 | `full` |
| `partial` | fresh data, coverage below `coverage_threshold` 数据新鲜但覆盖率不足 | `partial` |
| `insufficient` | samples below a metric's `min_samples` 样本数低于指标下限 | `low` |
| `unknown` | no samples at all (n=0) 完全没有样本 | `none` |
| `offline` | `max_empty_windows` consecutive empty windows 连续空窗达到上限 | `none` |
| `stale` | latest snapshot older than `data_freshness_s` 最新快照超过新鲜度期限 | `none` |
| `planned_downtime` | inside a configured downtime window 处于配置的计划停机窗口 | — |

Metric-level verdicts are separate from window state: `info / warn /
critical` are real alarm levels; `insufficient / unknown` are data-coverage
verdicts — a sparse metric is never reported as "nominal".

指标级判定与窗口状态相互独立：`info / warn / critical` 是真实告警级别；
`insufficient / unknown` 是数据覆盖判定——样本稀疏的指标绝不报"正常"。

**Gates 门禁.**
- *Read gate* (`read_gate: strict`): Q&A and deep reports require a present,
  fresh, trustworthy snapshot. Exception: a thin window carrying a real
  deterministic warn/critical verdict passes **degraded** with a
  low-confidence annotation — alarms are never buried by coverage verdicts.
  读取门禁：问答与深度报告要求快照存在、新鲜、可信。例外：携带真实
  warn/critical 判定的单薄窗口降级放行并附低置信标注——告警不会被覆盖率吞掉。
- *Learn gate* (`learn_gate: soft|strict|off`): decides whether untrustworthy
  input may update `MEMORY.md`. `soft` writes with a `[confidence: low]`
  declaration; `strict` skips the pass entirely.
  学习门禁：决定不可信输入能否更新知识。soft 带低置信声明写入，strict 直接跳过。
- *Learn validation* (`learn_validation: on`): deterministic checks on the
  LLM's returned memory — structure, growth cap, section-deletion cap, and
  numeric traceability against the injected evidence snapshots.
  学习校验：对模型返回的知识做确定性检查——结构、增长上限、章节删除上限、
  数字必须能追溯到注入的证据快照。
- *Report number check* (`report_number_check: stamp|strict|off`): report
  numbers are verified against the snapshot; `stamp` archives mismatches
  with a machine stamp and withholds the conclusion from learning.
  报告数字核对：与快照比对；stamp 模式给不匹配的报告盖章归档，且其结论
  不进入学习闭环。

## 2. Configuration reference 配置参考

One JSON file (start from [`config.sample.json`](../config.sample.json)).
Relative paths resolve against the config file's directory. The HMI
configuration editor writes back to the same file and audits every change.

单一 JSON 文件（从样例复制起步）。相对路径以配置文件所在目录为基准。HMI
配置编辑器写回同一文件，每次修改都留审计记录。

### Assets and metrics 资产与指标

Per-asset keys 每个资产（`assets[]`）：

| Key | Default | Meaning 说明 |
|---|---|---|
| `asset_id` / `name` | — | Stable id (used in paths/API) and display name 稳定标识与显示名 |
| `kind` | `"machine"` | Equipment class label 设备类型标签 |
| `description` / `scenario_notes` | `""` / `[]` | Free-text background injected into prompts 注入提示词的背景知识 |
| `sample_freq_s` | `1.0` | Expected sampling period (sets expected samples) 期望采样周期 |
| `window_s` | `60` | Analysis window length 分析窗口长度 |
| `downtime_windows` | `[]` | `{"start": iso, "end": iso}` — empty windows inside are `planned_downtime`, not offline 计划停机窗口 |
| `enabled` | `true` | Skip scheduling when false 停用开关 |

Per-metric keys 每个指标（`metrics[]`）：

| Key | Default | Meaning 说明 |
|---|---|---|
| `key` / `unit` | — / `""` | Metric name — must match the connector's mapping keys 指标名，须与连接器映射键一致 |
| `norm_min` / `norm_max` | `null` | Normal-range bounds; editable in the asset Settings tab 正常范围上下限，可在设备“设置”页编辑 |
| `warn_min` / `warn_max` | `null` | Warning band edges 警告阈值 |
| `crit_min` / `crit_max` | `null` | Critical band edges 严重阈值 |
| `persist` | `1` | Consecutive out-of-band samples before an exceedance counts 连续越限样本数才计数 |
| `min_samples` | `0` | Below this the metric is `insufficient`, never "nominal" (0 = no bound) 样本下限，不足则判 insufficient |
| `description` | `""` | Engineering description for prompts 工程描述 |

### Sources 数据源

Top-level `sources[]`, one per asset 顶层数组，每资产一条：

| Key | Default | Meaning 说明 |
|---|---|---|
| `kind` | — | `modbus` / `opcua` / `mqtt` / `rest` |
| `asset_id` | — | Asset this source feeds 供数对象 |
| `url` | `""` | Protocol endpoint (MQTT: broker only, no credentials in URL) 协议地址 |
| `topic` | `""` | MQTT subscription topic (wildcards allowed) MQTT 订阅主题 |
| `poll_interval_s` | `1.0` | Connector-internal polling cadence 连接器内部轮询节拍 |
| `params` | `{}` | Per-kind params — see [Connectors](#3-connectors-连接器) 按类型的参数白名单 |
| `credential_id` | `""` | Vault entry reference (values never in config JSON) 保险库凭据引用 |

### Cadence and scheduling 节拍与调度

| Key | Default | Meaning 说明 |
|---|---|---|
| `monitor_interval_s` | `60` | Collection tick period 采集节拍（下限而非硬实时期限） |
| `window_assembly` | `"legacy"` | `"watermark"` for buffered sources 缓冲型数据源用 watermark |
| `deep_report_cron` | `"0 6 * * *"` | Deep report schedule 深度报告 cron |
| `learn_cron` | `"0 3 * * *"` | Learning pass schedule 学习 cron |
| `eval_cron` | `""` (off) | Retrospective evaluation, opt-in 回顾评估（默认关闭） |
| `eval_cases_per_asset` | `5` | Sampled cases per eval pass 每轮评估抽样数 |
| `eval_reviewer_role` | `"routine"` | Reviewer model role 评审模型角色 |
| `max_concurrent_jobs` | `2` | Background LLM job semaphore 后台任务并发上限 |
| `max_shard_size` | `8` | Assets pulled per shard each tick 每 tick 分片采集的资产数 |

Cron jobs dispatch as background tasks: a slow model never blocks the
collection tick. One queued job per (asset, kind) — a slow pass causes the
next slot to be skipped and audited, not stacked.

cron 任务以后台任务派发：慢模型不会阻塞采集节拍。同一（资产, 任务类型）
只允许一个在途任务——上一轮没跑完时下一时隙跳过并留审计，不会堆积。

### Trust tuning 信任调优

| Key | Default | Meaning 说明 |
|---|---|---|
| `data_freshness_s` | `3600` | Snapshot age limit for read gates 读取门禁的新鲜度期限（秒） |
| `coverage_threshold` | `0.8` | Below this a fresh window is `partial` 低于此覆盖率判 partial |
| `coverage_full_tol` | `0.05` | Clock-skew tolerance for `healthy` 设备时钟偏差容忍（只影响状态判定，数值覆盖率保持诚实） |
| `max_empty_windows` | `3` | Consecutive empty windows → `offline` 连续空窗判离线 |
| `read_gate` | `"strict"` | `strict` / `off` (freshness only) 读取门禁严格度 |
| `analysis_regime` | `"clean"` | Transport label injected into snapshots 快照的工况标签 |
| `learn_gate` | `"soft"` | `soft` / `strict` / `off` 学习输入门禁 |
| `learn_validation` | `"on"` | Output validation on learned memory 学习输出校验 |
| `report_number_check` | `"stamp"` | `stamp` / `strict` / `off` 报告数字核对 |

### Knowledge 知识

| Key | Default | Meaning 说明 |
|---|---|---|
| `learn_evidence_snapshots` | `6` | Evidence windows injected into learning 注入学习的证据窗口数 |
| `learn_evidence_max_chars` | `12000` | Evidence pack char budget (trimmed newest-first before prompting) 证据包字符预算，超限先裁剪 |
| `learn_snapshot_limit` | `12` | Disk-fallback snapshot depth when the buffer is empty 缓冲为空时的磁盘回退深度 |
| `learn_validate_max_untraceable` | `3` | Untraceable-number cap 不可追溯数字上限 |
| `learn_validate_max_untraceable_ratio` | `0.15` | …as a ratio …占比上限 |
| `learn_validate_max_section_deletion` | `0.34` | Old-section deletion cap 旧章节删除上限 |
| `learn_validate_max_growth` | `3.0` | Memory growth cap (× old size) 知识增长上限 |
| `learn_trace_tol_abs` / `_rel` | `0.5` / `0.05` | Numeric traceability tolerance 数字追溯容差 |
| `memory_index` | `"off"` | `off` / `keywords` / `fts` (SQLite FTS5) 检索索引 |
| `memory_conflict_policy` | `"conservative"` | Contradicting claims stay contested unless corroborated 矛盾断言须证据佐证才生效 |
| `memory_decay_s` | `7776000` | Claim staleness (90 days) 断言过期时间 |
| `history_top_k` / `history_max_chars` | `6` / `2400` | Retrieved-knowledge budget in context 上下文中的知识预算 |

### LLM governance 模型治理

| Key | Default | Meaning 说明 |
|---|---|---|
| `provider_breaker_threshold` | `3` | Consecutive failures before a provider is skipped 熔断阈值 |
| `provider_breaker_cooldown_s` | `60` | Initial cooldown, doubling to 15 min 冷却时间（指数退避） |
| `llm_max_concurrent` | `3` | Gateway-wide LLM concurrency; interactive QA has priority 全局并发上限；交互问答优先 |

### Retention 保留上限

| Key | Default | Applies to 对象 |
|---|---|---|
| `max_snapshots` | `2000` | Snapshot files per asset 每资产快照文件数 |
| `max_runlog_rows` | `10000` | Runlog rows per asset 审计行数 |
| `max_reports` | `90` | Archived report dirs per asset 归档报告数 |
| `max_feedback_rows` | `2000` | Feedback rows per asset 反馈行数 |
| `runlog_enabled` | `true` | Append-only audit ledger 审计账本开关 |

`0` = unlimited (not recommended on edge disks). Pruning runs on each
archived snapshot. 0 表示不限（边缘磁盘不建议）；剪枝随每次快照归档执行。

### Self-monitoring and disk budget 自监控与磁盘预算

| Key | Default | Meaning 说明 |
|---|---|---|
| `workspace_budget_mb` | `0` (off) | Global workspace disk budget; over budget the OLDEST snapshots are thinned round-robin (≥1 per asset kept). MEMORY/feedback/claims are never touched; knowledge-dominated overruns raise a critical self alert instead of deleting knowledge 工作区磁盘预算；超预算抽稀最老快照（每资产至少留 1），知识永不动，知识主导超支发 critical 自身告警 |
| `selfcheck_interval_s` | `0.0` (off) | Self-check period, floor 30 s 自检周期，下限 30 秒 |
| `selfcheck_llm_success_min` | `0.5` | Provider success-rate floor (minimum 5 audited samples) 模型成功率下限（最少 5 个审计样本） |
| `selfcheck_queue_max` | `8` | Queued LLM waiters above this = saturated gateway 队列积压阈值 |

Self-check discipline 自检纪律: a condition must hold for **2 consecutive
checks** before firing (one slow tick is not an incident); recovery clears
the streak; unacknowledged self alerts dedupe with a 30-min resend cooldown.
Self alerts land in the `_system` pseudo-asset ledger (`subject="self"`),
show in the alert center as “Oxpecker itself / Oxpecker 自身”, and are **not**
cleared by fleet-wide acknowledge — they need their own signed ack. Machine
webhook channels do not receive them unless explicitly subscribed to the
`self` subject / `_system` asset. Budget measurement reads the disk (no
cache), so pruning is never misjudged.

连续 2 次命中才告警（一次慢 tick 不算事故）；恢复清零；未确认告警去重 +
30 分钟重发冷却。自身告警落 `_system` 伪资产账本，告警中心显示为
“Oxpecker 自身”，**不被全场确认清掉**——需单独签名确认。机器 webhook 通道
默认不收，除非显式订阅 `self` 主题 / `_system` 资产。预算判定读盘不走缓存。

### HMI and security 界面与安全

| Key | Default | Meaning 说明 |
|---|---|---|
| `hmi_pin` | `"none"` | Shared access PIN; required for any network exposure 网络暴露必设 |
| `trusted_hosts` | `[]` | Bare-hostname allowlist behind a proxy 反代后的 Host 白名单 |
| `hmi_host` / `hmi_port` | `"0.0.0.0"` / `8000` | Bind address 绑定地址 |
| `hmi_ssl_certfile` / `hmi_ssl_keyfile` | `""` | Native TLS PEM paths (set both together) 原生 TLS 证书对 |
| `workspace` | `"."` | Workspace root (or `OXPECKER_WORKSPACE`) 工作区根目录 |
| `demo` | `false` | Mock gateway + seeded workspace 演示模式 |

### Environment variables 环境变量

| Variable | Purpose 用途 |
|---|---|
| `OXPECKER_WORKSPACE` | Override the workspace path (mounted volume) 覆盖工作区路径 |
| `OXPECKER_CREDENTIAL_KEY` | Fernet key for the connector credential vault 凭据保险库密钥 |
| `OXPECKER_OLLAMA_API_BASE` | Rewrite loopback `apiBase` in a workspace copy of the runtime config (compose reaches Ollama by service name) 容器内重写 Ollama 地址 |
| `OXPECKER_HMI_DIST` | Path to the built HMI bundle HMI 静态包路径 |
| `OXPECKER_ALLOW_OPEN_HMI` | Documented escape hatch for PIN-less network binding (avoid) 无 PIN 网络暴露的显式逃生口（不建议） |

## 3. Connectors 连接器

Four kinds ship today: `opcua`, `modbus`, `mqtt`, `rest`. Demos and drills
are fed by the external [press-line simulator](../simulation/README.md),
which exposes the SAME physics over all four protocols (`--protocol
opcua|modbus|mqtt|rest`) — the demo path is the deployment path.
`config.demo.mixed.json` wires the 8 demo assets across all four kinds
(Modbus register maps generated from `simulation/pressline/registers.py`
via `scripts/gen_demo_configs.py`); start one simulator process per
protocol, then `oxpecker serve config.demo.mixed.json`.

内置四种连接器：`opcua`、`modbus`、`mqtt`、`rest`。演示与演练由外部
[冲压线仿真器](../simulation/README.md)供数——同一物理模型提供全部四种
协议接口（`--protocol opcua|modbus|mqtt|rest`），演示链路即部署链路。
`config.demo.mixed.json` 把 8 个 demo 资产分布到四种协议（Modbus 寄存器表
由 registers.py 经 `scripts/gen_demo_configs.py` 生成）；每协议起一个仿真
进程后 `oxpecker serve config.demo.mixed.json` 即可全链路演练。

Sources are top-level entries referencing their asset by ID:

```jsonc
{ "kind": "modbus", "asset_id": "kiln1",
  "url": "tcp://192.168.1.50:502",
  "params": { "unit_id": 1, "timeout_s": 10,
              "register_map": {
                "temp": { "area": "holding_registers", "address": 0,
                          "type": "uint16", "scale": 0.1 } } } }
```

The HMI's configuration editor validates params against a per-kind
allowlist, tests connections live, and supports point discovery
(scan → suggest → confirm) for OPC UA and Modbus. The
[device tutorial](tutorials/connect-your-first-device.md) walks through a
full Modbus commissioning and the OPC UA certificate section.

HMI 配置编辑器按连接器类型校验参数白名单、在线测试连接，并对 OPC UA 与
Modbus 支持点位发现（扫描 → 建议 → 确认）。完整 Modbus 联调与 OPC UA 证书
步骤见[设备教程](tutorials/connect-your-first-device.md)。

Per-connector walkthroughs 逐连接器教程:
[Modbus](tutorials/connect-your-first-device.md) ·
[OPC UA](tutorials/connect-opcua.md) ·
[MQTT](tutorials/connect-mqtt.md) ·
[REST/HTTP](tutorials/connect-rest.md) (each with a Chinese edition 均附中文版)

Protocol notes worth knowing before commissioning:

- **Modbus TCP** has no device clock: samples are stamped at read-completion
  time. A responsive server holding frozen register values would read as
  healthy — enable the opt-in watchdog `params.frozen_after_s` (seconds,
  1–3600; 0/omitted = off): when ALL mapped values stay identical for that
  long, samples carry a `frozen_s` annotation and the snapshot's
  `state_reason` shows `values_frozen=<x>s`; any value change resets it.
  Still verify engineering values against the device — watch value-change
  behavior, not just connectivity.
  Modbus 无设备时钟：以读取完成时刻打戳。服务器应答但寄存器冻结时会误判
  healthy——启用可选看门狗 `params.frozen_after_s`（秒，1–3600；0/缺省=关）：
  全部映射值连续不变超过阈值后样本附 `frozen_s` 注解，快照 `state_reason`
  显示 `values_frozen=<x>s`，值一变化立即复位。联调时仍应对照工程值核对，
  关注值变化而非仅连通性。
- **MQTT** buffers between pulls; disconnect backfill is not guaranteed.
  Use `window_assembly: "watermark"`.
  MQTT 在拉取间隙缓冲；断线期间的补发不保证。使用 watermark 装配。
- **OPC UA** samples carry the device clock; coverage on a healthy device
  typically lands slightly below 1.0 — that is what `coverage_full_tol`
  absorbs. Security mode, trust chain, and client certificates must match
  the deployment's PKI.
  OPC UA 样本带设备时钟；健康设备覆盖率通常略低于 1.0，由
  `coverage_full_tol` 吸收。安全模式、信任链、客户端证书须与现场 PKI 匹配。
- **REST** pulls a time range per tick; verify time parameters, response
  path, timestamp/metric field mapping against a read-only endpoint first.
  REST 每 tick 拉取时间区间；先用只读端点核对时间参数、响应路径与字段映射。
- **Credentials**: reference a vault entry via `credential_id`; values are
  Fernet-encrypted with `OXPECKER_CREDENTIAL_KEY` and never appear in config
  responses, logs, or deletion backups. A bound credential cannot be deleted
  (409) until its sources release it.
  凭据经 `credential_id` 引用保险库条目，Fernet 加密，绝不出现在配置响应、
  日志或删除备份中。被引用的凭据不可删除（409），须先解除绑定。

## 4. Providers and routing 模型与路由

Two files cooperate: the adviser config's `providers` map assigns a
**role → preset**, and the nanobot runtime config
(`defaults.config_path`, normally `nanobot.runtime.json` next to the adviser
config) defines **preset → provider/model**. Copy-ready setups for local
Ollama and online APIs are in [llm-setup.md](llm-setup.md).

两个文件配合：adviser 配置的 `providers` 把**角色映射到预设**；nanobot 运行时
配置（`defaults.config_path`，通常与 adviser 配置同目录）把**预设映射到
Provider/模型**。可直接复制的配置见 [llm-setup.md](llm-setup.md)。

| Role | Used by | Typical tier |
|---|---|---|
| `routine` | status lines, eval reviewer | local small model 本地小模型 |
| `offline` | fallback for any role; routine work | local Ollama 本地模型 |
| `online` | deep reports, complex Q&A | hosted API 在线强模型 |

Per-provider keys 每个 Provider 的可配键：

| Key | Default | Meaning 说明 |
|---|---|---|
| `model_preset` / `model` | — | Runtime preset name, or a direct model override 预设名或直接指定模型 |
| `timeout_s` | `300` | Budget for a **single agent iteration**; the total ceiling is `total_timeout_s` (0 = auto = `timeout_s` × 3, nanobot's continuation cap). Thinking models can burn 2 truncated turns on reasoning — the sample gives them 600 s; setting this too low burns the generation anyway, the provider keeps producing after the client leaves. 单轮迭代预算，总兜底 ×3；thinking 模型样本配 600s，过小只会白烧算力 |
| `max_tokens` | `4096` | Output budget; runaway output is hard-truncated and flagged. Thinking presets need **≥ 8192** (reasoning tokens count against the same budget). 输出预算，超出截断并标记；thinking 预设需 ≥8192 |
| `context_tokens` | `0` (unknown) | Declared total context window (input+output). When set, report/QA/learn share one pre-flight: auxiliary blocks are trimmed to fit, and a prompt whose facts alone cannot fit is refused BEFORE the call and audited as `prompt_too_large`. `0` keeps the legacy no-budget behavior. 声明后三路共用同一预算预检，超限先拒后审，不烧 Provider |

Scheduling advice 调度建议: stagger `deep_report_cron` and `learn_cron`
(e.g. `*/5` vs `3-59/7`) so two LLM jobs never compete for the same local
model — contention doubles report latency and can push calls past
`timeout_s`. 错峰两条 cron，避免本地模型争用拉长报告耗时。

Behavior guarantees 行为保证:

- Fallback stamps `degraded: true` and the provider actually used — every
  report says which tier wrote it. 降级必盖章并记录实际 Provider。
- A provider failing `provider_breaker_threshold` times is skipped during
  cooldown instead of paying the full timeout on every call.
  连续失败的 Provider 在冷却期被跳过，不再每次都付满超时。
- Operator-initiated calls run on the interactive priority lane and never
  queue behind batch jobs. 操作员请求走交互优先通道。
- Context is bounded: compressed snapshot + asset profile + capped knowledge
  slice. Raw series never enter a prompt. 上下文有界，原始时序不进提示词。
- Report and Q&A turns are stateless (`ephemeral`): they never persist into
  the model session, so history cannot replay stale conclusions into later
  answers or inflate token usage. 报告/问答单轮无状态，会话历史不回灌。
- Trend direction words (上升/下降/波动（拟合弱）) are machine-decided from
  slope fit quality and injected into prompts; the model quotes them instead
  of re-deriving direction from raw numbers. 趋势方向词由机器判定注入。

## 5. Daily operations 日常运维

### HMI workflows 界面工作流

- **Overview 总览** — fleet state, coverage, trends, items needing attention.
- **Asset detail 资产详情** — live charts with threshold bands; the
  deterministic verdict and the AI interpretation are visually separate.
  确定性判定与 AI 解读分开呈现。
- **Alerts 告警** — filter, acknowledge with an optional handling note
  (kept as operator feedback), bulk-ack. **Self alerts** (agent incidents:
  scheduler stall, queue backlog, success-rate collapse, budget overrun)
  appear as “Oxpecker 自身” rows with a dedicated `self` chip and no triage
  button; fleet-wide ack does not clear them. 自身告警（agent 事故）单独成行、
  专属 self 芯片、无定位按钮；全场确认不清 agent 事故。Every HMI and API acknowledgement
  requires a non-blank **operator signature** (up to 64 characters,
  remembered per browser for the shift); the audit row records
  `hmi:<name>` and the note is prefixed 【name】. A blank signature is
  rejected with HTTP 400 / `ack_operator_required` before any alert,
  feedback, or audit write. This is an intentional API contract change;
  the separate feedback endpoint still accepts an optional signature.
  确认备注选填并留作反馈。HMI 与三个告警确认接口均必填**操作员署名**
  （最长 64 字符，浏览器记住整班）；审计行记录 `hmi:<名字>`，备注加
  【名字】前缀。空署名返回 HTTP 400 / `ack_operator_required`，且不会写入
  告警、反馈或审计。此为有意的接口契约变更；独立反馈接口的署名仍可选。
  署名是审计增强，不是身份认证（单席位 PIN 模型不变）。
- **Triage card 快速定位卡片** — per alert (acked rows too): ranked likely
  causes from the snapshot, past handling experience from the knowledge
  ledger, and an interpretation; a one-click **有用 / 没用** vote at the
  bottom (optional, signature optional). Only explicit votes count toward
  the useful rate — silence is never approval. 每张告警可开“先看哪里”卡片；
  底部一键投票可选，只有显式投票计入有用率——沉默不是认可。
- **Q&A 问答** — answers cite the snapshot they were built from; refusals
  show the gate reason. 答案标注所据快照；拒绝显示门禁原因。
- **Audit 审计** — the runlog with actor (cron/hmi/hmi:署名/system), outcome,
  elapsed time, token usage; CSV export. 含触发者、结果、耗时、token 用量，
  可导出 CSV。
- **Settings 设置** — configuration editor, connection tests, credential
  vault, **alert notification channels**, provider health, disk usage;
  **Triage quality 定位质量** (card hit rate / honest refusals / useful
  rate — totals, per-asset, last 8 ISO weeks, from the on-disk triage ledger
  and votes); **Knowledge backup & restore 知识备份与恢复** (PIN-gated
  export + merge/replace restore, see [§7](#7-storage-and-retention-存储与保留));
  runtime stats show the disk-budget gauge and self-check parameters.
  配置编辑、连接测试、凭据、告警通知通道、模型健康、磁盘；定位质量三格
  （命中率/诚实拒答/有用率，全量+按资产+最近 8 周）；知识备份与恢复面板
  （需 PIN）；运行统计含预算量规与自检参数。

### API map 接口速览

Interactive reference at `/docs`; OpenAPI JSON at `/openapi.json`. A static,
versioned endpoint table lives in [api-reference.md](api-reference.md). PIN mode:
`POST /api/auth/pin` exchanges the PIN for a short-lived HMAC token used as
`Authorization: Bearer <token>`; SSE streams accept `?token=` (12 h expiry).

| Area | Endpoints |
|---|---|
| Health & fleet 健康与机群 | `GET /api/health` `/api/version` `/api/overview` `/api/config` `/api/stats` `/api/metrics` |
| Assets 资产 | `GET /api/assets` `/api/assets/{id}` `/api/assets/{id}/latest-snapshot` `/api/assets/{id}/snapshots` |
| Actions 动作 | `POST /api/assets/{id}/run-now` `/report` `/learn` `/ask` `/triage` `/triage/vote` |
| Knowledge 知识 | `GET /api/assets/{id}/knowledge` `/metadata` |
| Reports 报告 | `GET /api/assets/{id}/reports[/{date}]` + `download.md/.json/.html` |
| Audit 审计 | `GET /api/assets/{id}/runlog[.csv]` `/alerts` `/feedback` · `POST .../alerts/{ts}/ack` `.../alerts/ack-all` `.../feedback` |
| Self-monitoring 自监控 | `GET /api/self/alerts` · `POST /api/self/alerts/{ts}/ack` `/api/self/alerts/ack-all` (own signature required) |
| Knowledge bundle 知识包 | `GET /api/workspace/knowledge.json` (class C, PIN required) · `POST /api/workspace/knowledge/restore` |
| Configuration 配置 | `GET /api/configuration` · `PUT /api/assets/{id}/configuration` · `PATCH /api/assets/{id}/metrics/{key}/thresholds` · `POST /api/connectors/test` · `PUT/DELETE /api/connector-credentials/{id}` |
| Notifications 通知 | `GET/POST /api/notifications` · `PUT/DELETE /api/notifications/{id}` · `POST /api/notifications/{id}/test` (configuration-protected) |
| Live 实时 | `GET /stream/telemetry` `/stream/alerts` `/stream/task/{token}` (SSE) |

The metric-bound PATCH writes back to config.json and leaves a `threshold_edit`
audit row — configuration rollback follows those records. The device Settings
tab can edit normal, warning, and critical bounds together.
指标边界 PATCH 写回 config.json 并留 `threshold_edit` 审计行——配置回滚按记录恢复。
设备“设置”页支持一起编辑正常、警告和严重边界。

### Alert notifications 告警通知

Outbound alert push over a **generic JSON webhook** — one POST per new alert,
configurable live from Settings → 告警通知 (no restart). Both serving modes
are covered: the web loop and headless `oxpecker serve` (night shifts without
a browser still get pushed). 告警经通用 JSON webhook 外发，Settings 页即时
配置即时生效；web 与无头 serve 两条路径都推送。

Prerequisite: `OXPECKER_CREDENTIAL_KEY` must be set — the endpoint URL may
embed a secret (DingTalk `access_token` lives in the query string), so the
whole URL + headers are stored Fernet-encrypted in the credential vault
(`notify-<id>`); config JSON only carries routing and a masked echo.
前提是设置 `OXPECKER_CREDENTIAL_KEY`：URL 可能含密钥，整体入保险库，配置只存
路由与掩码回显。

Channels are normally created from the HMI (which writes the vault entry for
you). A hand-written config entry references an existing vault entry via
`secret_ref`; the URL itself never appears in config JSON:
通道通常由 HMI 创建（自动写保险库）；手写配置用 `secret_ref` 引用已有凭据，
URL 本身绝不落配置：

```json
"notification_channels": [
  { "id": "wecom-ops", "name": "运维群", "enabled": true,
    "secret_ref": "notify-wecom-ops", "min_level": "warn",
    "assets": [], "subjects": [], "template": "",
    "timeout_s": 10, "cooldown_s": 300 }
]
```

Per-channel keys 通道配置项（`notification_channels[]`）:

| Key | Default | Meaning 说明 |
|---|---|---|
| `id` / `name` | — | Channel id (letters/digits/`_-`, ≤64) and display name |
| `enabled` | `true` | Toggle without deleting 启用开关 |
| `min_level` | `"critical"` | `warn` admits warn+critical; both admit `offline`/`stale` data faults 数据故障始终放行 |
| `assets` / `subjects` | `[]` | Empty = all; subjects: warn/critical/offline/stale |
| `template` | `""` | JSON body template, ≤8192 chars; empty = built-in text shape |
| `timeout_s` | `10` | POST timeout, 1–30 s |
| `cooldown_s` | `300` | Per channel+dedup_key suppression window 同通道同告警抑重 |

Template placeholders 模板占位符（白名单，其余保存时拒绝）:
`{asset_id}` `{asset_name}` `{subject}` `{level}` `{headline}` `{reason}`
`{window_end}` `{ts_iso}` `{hmi_url}` — values are JSON-escaped before
substitution (an alert headline can never inject JSON structure).
值替换前经 JSON 转义，告警文本无法注入 JSON 结构。

Delivery discipline 投递纪律: 2xx = success; non-2xx/timeout retried twice
(2 s / 8 s); final failure lands in the runlog (`kind=notify`,
`actor=system`) and never blocks the alert pipeline or other channels.
Every channel edit leaves a `notify_config` audit row; the **测试发送**
button posts a `[TEST]` sample synchronously and shows the status code.
非 2xx/超时重试 2 次，最终失败落审计不阻塞管线；通道编辑留审计；测试发送
同步返回状态码。

Ready-made templates 现成模板（钉钉用“自定义关键词”安全模式，关键词
`Oxpecker`，默认模板已含；本版本不做加签）:

- **WeCom 企业微信群机器人** — the built-in default works as-is:
  ```json
  {"msgtype":"text","text":{"content":"[Oxpecker {level}] {asset_name}({asset_id}) {headline} @{ts_iso}"}}
  ```
- **DingTalk 钉钉群机器人**（安全设置选自定义关键词 `Oxpecker`）:
  ```json
  {"msgtype":"text","text":{"content":"[Oxpecker {level}] {asset_name}({asset_id}) {headline} @{ts_iso}"}}
  ```
- **Mail gateway 邮件网关**（自建/第三方 HTTP→SMTP 网关，字段名按网关文档改）:
  ```json
  {"to":"ops@example.com","subject":"[Oxpecker {level}] {asset_name}","body":"{headline}\n{reason}\n窗口: {window_end}\n{hmi_url}"}
  ```

In-flight notifications are not persisted: a process crash may drop a push
(the alert ledger itself survives — the HMI still shows the alert after
restart). 在途通知不持久化：进程崩溃可丢推送，但告警账本仍在。

### Quality benchmark 质量基准

`oxpecker benchmark <config>` replays the press-line simulator offline (pure
model values, no OPC UA server) through the real analytics engine in an
isolated workspace, labels every window from the model's seed-determined
fault codes, and writes `benchmark-report.json` + `.md`: a deterministic
engine-layer confusion matrix (precision / recall / FPR / FNR) with detection
latency per fault episode, plus — with `--llm` — a real-model judgment matrix
over stratified windows answered through the shared QA path. Unclear answers
and provider failures stay out of every denominator (same honesty rule as
the eval loop). Flags: `--scenarios --seeds --duration --cases
--llm/--no-llm --out`. Requires the repository checkout (the simulator ships
in `simulation/`, not the wheel). Archived evidence runs live under
[docs/benchmarks/](benchmarks/).

离线重放冲压线仿真→真实分析引擎→双混淆矩阵（引擎层零 LLM；`--llm` 加真实
模型判断层）+ 逐故障检测延迟；unclear/Provider 失败不入分母；同 seed 重跑
逐字节一致。需仓库检出运行；实测报告归档于 docs/benchmarks/。

### Commissioning checklist 上线清单

The [deployment guide](../deploy/README.md#5-verification-checklist-5-minutes-before-go-live)
carries the 5-minute go-live check and per-protocol commissioning steps.
Minimum: `/api/health` scheduler heartbeat ticking → live charts moving →
forced outage produces OFFLINE + alert → acknowledge with note → one Q&A
row in the audit page.

## 6. Audit and knowledge 审计与知识

**Runlog.** One append-only row per task: `kind` (run_once / monitor /
deep_report / learn / qa / triage / triage_vote / ack / feedback / eval /
notify / notify_config / selfcheck / knowledge_export / knowledge_restore),
`outcome` (ok / no_data /
provider_failed / prompt_too_large / exception / gated / skipped), `reason`,
`actor` (cron / hmi / hmi:署名 / system), `elapsed_s`, `tokens_in/out`.
Refusals are rows, not
silence — a missing report day is traceable. `prompt_too_large` means the
context pre-flight refused BEFORE any provider call (prompt-size problem,
not a provider fault). 拒绝也是记录而非沉默；`prompt_too_large` 是预检拒绝，
非 Provider 故障。

**Feedback loop.** Alert acknowledgements and free-text notes land in
`feedback.jsonl` and feed the next learning pass. 告警确认与备注进入反馈账本，
汇入下一轮学习。Feedback is consumed when a learn pass RUNS — it does not
trigger one automatically (each learn costs a model call); notes recorded
before a learn call land verbatim in MEMORY.md's 运维反馈记录 section even
when the model pass fails or is rejected. 反馈在 learn 执行时被消费，不会自动
触发学习（每次 learn 消耗一次模型调用）；learn 调用前记录的备注会确定性地落
入 MEMORY.md 的运维反馈记录章节，即使模型轮次失败或被拒。

**MEMORY.md.** Git-versioned per-asset knowledge. The learner injects recent
evidence snapshots; validation rejects untraceable numbers, excessive
growth, and section deletion; the conservative conflict policy keeps
contradicting claims "contested" (excluded from retrieval) unless snapshot
evidence corroborates them.

git 版本化的逐资产知识。学习注入近期证据快照；校验拒绝不可追溯数字、过度
增长与章节删除；保守冲突策略下，矛盾断言保持"存疑"（不参与检索）除非有快照
证据佐证。

**Evaluation.** Opt-in via `eval_cron`. Samples historical snapshots, asks
the model, has a reviewer role score the answers, and archives an evaluation
ledger — the observable answer to "did learning actually help?"
经 `eval_cron` 启用：抽样历史快照、模型作答、评审角色打分、归档评估台账——
"学习到底有没有用"的可观测答案。

**Triage quality baseline 定位质量基线.** `/api/stats` carries a `triage`
aggregate — totals, per-asset, and per-ISO-week (last 8 weeks) — computed
entirely from the on-disk triage run ledger and worker `triage_vote`
feedback; no new storage. Honest denominators: hit rate = delivered cards
(degraded included) ÷ all requests; refusals are honest behavior, listed
separately; the useful rate counts **explicit votes only** (no votes → `—`,
not 0%). Settings → 定位质量 renders the same numbers.

`/api/stats` 的 `triage` 聚合——全量、按资产、按 ISO 周（最近 8 周）——全部
来自已落盘的定位运行账本与工人投票，无新存储。口径诚实：命中率 = 交付
卡片（含降级）÷ 全部请求；拒答是诚实行为单列；有用率只计显式投票（无票
显示 — 而非 0%）。设置页“定位质量”渲染同一组数字。

## 7. Storage and retention 存储与保留

```text
workspace/
├── assets/<asset_id>/       # per-asset state (see README layout)
├── nanobot.runtime.effective.json  # only when OXPECKER_OLLAMA_API_BASE is set
└── .hmi_secret              # persisted HMAC secret (tokens survive restarts)
```

Everything is plain files: JSON snapshots, Markdown knowledge, JSONL
ledgers. Backup = copy the workspace + config + credential key. Upgrade =
replace the code/image; the workspace volume is untouched. Retention caps
(§2) prune on write, so disk usage converges instead of growing.

全部是普通文件。备份 = 工作区 + 配置 + 凭据密钥。升级 = 换代码/镜像，工作区
卷不动。保留上限在写入时剪枝，磁盘占用收敛而非增长。

**Knowledge bundle 知识包.** The workspace copy above is the full-fidelity
backup; the knowledge bundle is the *portable* one: Settings → 知识备份与恢复
(or `GET /api/workspace/knowledge.json`, class C — PIN required even for
reads) exports every asset's MEMORY (both copies), claim/conflict ledgers,
feedback, learn state, and ASSET.md as one JSON file
(`format: oxpecker-knowledge-backup`). Snapshots, audit rows, and credentials
are deliberately excluded — snapshots regenerate, credentials belong to your
key-management process. Restore (`POST /api/workspace/knowledge/restore`)
validates the WHOLE bundle before the first write (all-or-nothing; size,
row-count, and asset-id traversal guards):

- **merge** — keep current knowledge, append only unseen feedback rows
  (deduplicated, idempotent; local MEMORY wins).
- **replace** — disaster recovery / version rollback: the bundle wins;
  double confirmation (operator signature + typing the confirmation word
  “覆盖恢复”). Cross-version bundles are normalized on restore — an older
  export restores cleanly onto a newer box (exercised by the upgrade/rollback
  rehearsal test).

工作区整体拷贝是全保真备份；知识包是*可携带*的那份：导出全部资产的
MEMORY（双份）/经验与冲突账本/反馈/学习状态/ASSET.md，不含快照、审计、
凭据。恢复先全量校验后落盘（all-or-nothing，尺寸/条数/资产 id 防穿越）：
merge 仅追加去重后的新反馈（本地 MEMORY 优先）；replace 是灾难恢复/版本
回滚，签名 + 确认词双重确认；旧版本包可恢复到新盒子（升级回滚演练测试
覆盖）。

**Disk budget 磁盘预算.** `workspace_budget_mb` (§2) caps the whole
workspace: over budget, the oldest snapshots are thinned round-robin (at
least one per asset survives); learned knowledge is never pruned — a
knowledge-dominated overrun raises a critical self alert for a human
instead. Settings → 运行统计 shows budget usage and how many snapshots were
thinned. 预算超支抽稀最老快照（每资产留 1）；知识绝不剪枝——知识主导超支
发 critical 自身告警交给人处理。设置页显示预算占用与已抽稀数。

## 8. Security 安全

- **PIN**: required for any network-exposed binding. Without it, write/scan
  endpoints are loopback-only *and only when the server binds loopback*.
  The built-in demo config is exempt (press-line simulation + mock gateway).
  网络暴露必设 PIN；无 PIN 时写/扫描端点仅限 loopback 且服务须绑定 loopback。
  内置 demo 配置豁免（冲压线仿真 + mock 网关）。
- **TLS**: terminate at a reverse proxy; SSE needs `proxy_buffering off`
  and a read timeout above the task ceiling. Copy-ready nginx/Caddy configs
  in the [deployment guide](../deploy/README.md#7-secure-access--tls-required-in-production).
- **Credential vault**: Fernet-encrypted at rest; key injected via
  environment, never committed. Losing the key means re-entering
  credentials — back it up through your key-management process.
  凭据静态加密；密钥经环境注入、绝不入库。丢密钥 = 重录凭据——按密钥管理
  流程备份。
- **SSE tokens in query strings**: EventSource cannot send headers, so
  stream URLs carry a signed 12 h token. Strip query strings at the proxy
  if access logs leave the host.
  SSE URL 携带 12 小时签名 token；访问日志外发时在代理层剥离查询串。
- **Reporting vulnerabilities**: [SECURITY.md](../SECURITY.md), privately.