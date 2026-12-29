# API Reference · 接口参考

Static endpoint reference for Oxpecker 0.14.x. The authoritative, always-current
reference is the running server's interactive docs at `/docs` (OpenAPI JSON at
`/openapi.json`); this page exists for reading without a running instance.
Endpoint set verified against `oxpecker/server/` routers at 0.14.0.

Oxpecker 0.14.x 静态接口参考。权威且始终最新的参考是运行实例的 `/docs`
（OpenAPI JSON 在 `/openapi.json`）；本页用于无实例时的离线阅读。端点集合已按
0.14.0 的 `oxpecker/server/` 路由逐一核对。

[Manual 操作手册](manual.md) · [Docs index 文档索引](README.md)

## Conventions 约定

- **Envelope 响应包裹**: JSON endpoints return `{"ok": bool, "data": ..., "error": ...}`.
  Errors carry a stable machine `code` (e.g. `http_pin_required_configuration`).
  JSON 端点统一返回 ok/data/error 包裹，错误带稳定机器码。
- **Auth 认证**: with `hmi_pin` set, exchange the PIN via `POST /api/auth/pin`
  for a short-lived HMAC token; send `Authorization: Bearer <token>`. SSE
  streams accept `?token=<token>` (12 h expiry). PIN 模式下先换 token，
  SSE 用 `?token=` 查询参数。
- **Protection classes 保护级别** (enforced by middleware, see
  `oxpecker/server/app.py`):
  - **R** — read, open when no PIN is configured 读接口。
  - **W** — state-changing write; loopback exemption only on a loopback-bound
    server without PIN 写接口；仅回环绑定且无 PIN 时豁免本机调用。
  - **C** — configuration class (connector topology / vault / notifications);
    **refused without a PIN for everyone, no loopback exception** 配置类：
    无 PIN 一律 403，本机也不例外。
  - **S** — scan/suggest; same exemption rule as W 扫描/建议类，豁免规则同 W。

## Health & fleet 健康与机群

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/health` | R | Liveness + scheduler heartbeat 存活与调度心跳 |
| GET | `/api/version` | R | Version, demo flag, PIN state, asset count 版本与运行态摘要 |
| GET | `/api/overview` | R | Fleet cards; `?history=N` embeds trend series 机群卡片；history 参数带趋势序列 |
| GET | `/api/stats` | R | Fleet aggregates; includes the `triage` quality baseline (totals / per-asset / last 8 ISO weeks) 机群统计；含定位质量基线（全量/按资产/最近 8 周） |
| GET | `/api/config` | R | Redacted runtime config view 脱敏配置视图 |
| GET | `/api/metrics` | R | Runtime observability counters 运行时观测计数 |

## Assets & snapshots 资产与快照

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/assets` | R | Asset list 资产列表 |
| POST | `/api/assets` | C | Create asset 新建资产 |
| GET | `/api/assets/{id}` | R | Asset profile 资产档案 |
| GET | `/api/assets/{id}/latest-snapshot` | R | Newest analytics snapshot 最新快照 |
| GET | `/api/assets/{id}/snapshots` | R | Snapshot index 快照索引 |
| GET | `/api/assets/{id}/snapshots/{filename}` | R | One archived snapshot 单个归档快照 |
| GET | `/api/assets/{id}/knowledge` | R | `MEMORY.md` content 设备知识 |
| GET | `/api/assets/{id}/metadata` | R | Snapshot metadata / trust badge 元数据与可信度 |
| GET | `/api/assets/{id}/metrics/{key}/calibration` | R | Deterministic alarm-band suggestion from measured snapshots 基于实测快照的告警阈值建议 |

## Actions 动作

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| POST | `/api/assets/{id}/run-now` | W | Collect + analyze one window (no LLM) 立即采集分析一窗 |
| POST | `/api/assets/{id}/report` | W | Deep report (async task token) 深度报告（异步任务） |
| POST | `/api/assets/{id}/learn` | W | Learning pass 学习一轮 |
| POST | `/api/assets/{id}/ask` | W | Q&A against snapshot + knowledge 问答 |
| POST | `/api/assets/{id}/triage` | W | Triage card: ranked causes + past experience + interpretation; read-gated, interactive priority lane 快速定位卡片；读门禁拦截，交互优先通道 |
| POST | `/api/assets/{id}/triage/vote` | W | One-click `useful`/`not_useful` vote (signature optional) 一键有用/没用投票（署名可选） |

Triage bodies 定位请求体: `{"alert_ts": <float|null>, "lang": "zh"|"en"}`
anchors the card on one alert episode (null = latest snapshot); votes take
`{"verdict": "useful"|"not_useful", "alert_ts": <float|null>, "operator": ""}`.
Votes land as `kind="triage_vote"` feedback rows — counted by the quality
baseline, excluded from the learning handling ledger. 投票落
`triage_vote` 反馈行——计入质量基线，不进学习处置账本。

## Reports 报告

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/assets/{id}/reports` | R | Archived report index 报告索引 |
| GET | `/api/assets/{id}/reports/{date}` | R | One report (JSON) 单日报告 |
| GET | `/api/assets/{id}/reports/{date}/download.md` | R | Markdown download 下载 md |
| GET | `/api/assets/{id}/reports/{date}/download.json` | R | JSON download 下载 json |
| GET | `/api/assets/{id}/reports/{date}/download.html` | R | HTML download 下载 html |

## Audit & feedback 审计与反馈

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/assets/{id}/runlog` | R | Append-only audit rows 审计账本 |
| GET | `/api/assets/{id}/runlog.csv` | R | CSV export CSV 导出 |
| GET | `/api/assets/{id}/alerts` | R | Alert ledger 告警账本 |
| POST | `/api/assets/{id}/alerts/{ts}/ack` | W | Acknowledge one alert (required `operator`, optional `note`) 确认单条告警（署名必填，备注选填） |
| POST | `/api/assets/{id}/alerts/ack-all` | W | Acknowledge all for one asset (required `operator`, optional `note`) 单资产全确认（署名必填，备注选填） |
| POST | `/api/alerts/ack-all` | W | Fleet-wide acknowledge (required `operator`, optional `note`) 全机群确认（署名必填，备注选填） |
| GET | `/api/assets/{id}/feedback` | R | Operator feedback ledger 反馈账本 |
| POST | `/api/assets/{id}/feedback` | W | Record operator feedback (optional signature) 记录反馈（署名可选） |

For all three acknowledgement endpoints, `operator` must contain at least one
non-whitespace character after sanitization (maximum 64 characters). A missing
or blank signature returns HTTP 400 with stable code `ack_operator_required`
before any alert, feedback, or audit write. The handling `note` is optional;
when blank, no feedback row is created. This requirement is an intentional
contract change, not a backwards-compatible optional field.

三个确认接口的 `operator` 清理首尾空白后必须非空，最长 64 个字符。缺失、
空字符串或纯空白均在任何告警、反馈、审计写入之前返回 HTTP 400 与稳定码
`ack_operator_required`。处理备注 `note` 选填，空备注不生成反馈记录。此强制
署名要求是有意的契约变更，不再兼容省略署名。批量接口可额外传 `subject` 过滤；
单资产接口与全场接口的请求体分别为 `{"operator":"姓名","note":"","subject":null}`。

## Self-monitoring 自监控

Agent incidents (scheduler stall, LLM queue backlog, success-rate collapse,
disk-budget overrun) live in the `_system` pseudo-asset ledger with
`subject="self"`. The per-asset routes above intentionally refuse `_system`;
these dedicated routes expose the same read/ack semantics. Fleet-wide
`/api/alerts/ack-all` does NOT clear them. Handling notes on self alerts are
never fed to the learner.

agent 事故（调度停滞、队列积压、成功率坍塌、预算超支）落 `_system` 伪资产
账本（subject=self）。上方逐资产路由有意拒绝 `_system`；以下专用路由提供
相同的读/确认语义。全场确认不清自身告警；自身告警的备注不进学习闭环。

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/self/alerts` | R | Self-alert ledger (`?include_acked=true` for history) 自身告警账本 |
| POST | `/api/self/alerts/{ts}/ack` | W | Acknowledge one (required `operator`, optional `note`) 确认单条（署名必填） |
| POST | `/api/self/alerts/ack-all` | W | Bulk-ack self alerts only (required `operator`) 仅自身告警全确认（署名必填） |

## Configuration & credentials 配置与凭据

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/configuration` | C | Full editable configuration 可编辑配置 |
| PUT | `/api/assets/{id}/configuration` | C | Update asset + source (validated allowlists) 更新资产与数据源 |
| DELETE | `/api/assets/{id}/configuration` | C | Delete asset (backup first) 删除资产 |
| GET | `/api/assets/{id}/backup.json` | C | Deletion backup download 删除备份下载 |
| PATCH | `/api/assets/{id}/metrics/{key}/thresholds` | W | Metric normal/warn/critical bounds → config write-back + audit row 指标正常/警告/严重边界回写并留审计 |
| POST | `/api/connectors/test` | C | Live connection test, nothing saved 在线连接测试不落盘 |
| PUT | `/api/connector-credentials/{id}` | C | Upsert vault credential (Fernet-encrypted) 写入凭据保险库 |
| DELETE | `/api/connector-credentials/{id}` | C | Delete credential (409 while bound) 删除凭据（被引用时 409） |

## Knowledge backup & restore 知识备份与恢复

The knowledge bundle is the product's accumulated asset — export is class
**C** (no PIN → refused, not even reads, no loopback exception); restore is
a state-changing write (**W**) plus in-body double confirmation for
`replace`.

知识包是产品积累的资产——导出为配置类（无 PIN 一律拒绝，本机也不例外）；
恢复是写类，replace 模式另需请求体内双重确认。

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/workspace/knowledge.json` | C | Export every asset's MEMORY/claims/conflicts/feedback/learn_state/ASSET.md as one bundle; no snapshots, no credentials 导出全部资产知识包；不含快照与凭据 |
| POST | `/api/workspace/knowledge/restore` | W | Restore a bundle: `{"bundle": {...}, "mode": "replace"\|"merge", "operator": "姓名"}` |

Restore discipline 恢复纪律: the WHOLE bundle is validated before the first
write (all-or-nothing; size / row-count / asset-id traversal guards).
`merge` appends only unseen feedback rows (idempotent; local MEMORY wins);
`replace` is disaster recovery / version rollback — the HMI additionally
requires typing the confirmation word “覆盖恢复” next to the operator
signature. Both leave a `_system` runlog row (`knowledge_export` /
`knowledge_restore`). 先全量校验后落盘；merge 仅追加去重反馈（本地 MEMORY
优先）；replace 为灾难恢复/回滚，HMI 需签名 + 确认词；均留 `_system` 审计行。

## Point discovery 点位发现

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| POST | `/api/connectors/scan` | S | Start a scan (Modbus probe / OPC UA browse / MQTT observe); progress via SSE 启动扫描 |
| GET | `/api/connectors/scan/{token}` | R | Scan status/result 扫描状态与结果 |
| POST | `/api/connectors/suggest` | S | LLM mapping suggestions — fail-closed validated, never auto-written 映射建议，绝不直写配置 |

## Notifications 告警通知

All notification endpoints are class **C** (channel list exposes topology).
全部通知端点为配置类（通道列表即拓扑）。

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/api/notifications` | C | Channel list (masked) 通道列表（掩码） |
| POST | `/api/notifications` | C | Create channel (vault entry written for you) 新建通道 |
| PUT | `/api/notifications/{id}` | C | Update channel 更新通道 |
| DELETE | `/api/notifications/{id}` | C | Delete channel + vault entry 删除通道与凭据 |
| POST | `/api/notifications/{id}/test` | C | Send a test push 测试推送 |

## Auth 认证

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| POST | `/api/auth/pin` | — | PIN → HMAC token exchange (rate-limited, lockout) PIN 换 token（限流+锁定） |
| POST | `/api/auth/change-pin` | W | Rotate PIN (new PIN ≥ 8 chars) 轮换 PIN |
| POST | `/api/auth/logout` | W | Invalidate the current token 注销当前 token |

## Live streams (SSE) 实时流

| Method | Path | Class | Purpose 用途 |
|---|---|---|---|
| GET | `/stream/telemetry` | R | Live snapshot/chart events 实时快照与图表事件 |
| GET | `/stream/alerts` | R | New alert events 新告警事件 |
| GET | `/stream/task/{token}` | R | Async task progress (report/learn/scan) 异步任务进度 |

SSE through a reverse proxy needs buffering disabled — see
[Troubleshooting 故障排查](troubleshooting.md#hmi-live-view-feels-delayed-behind-a-proxy--反代后实时变延时).
反代后须关闭缓冲，见故障排查对应条目。